"""Puntuación en código de una ficha verificada (S3, S4 y S5).

La nota la calcula el código, nunca el modelo. El modelo solo aporta tres
subnotas con evidencia (`madurez_datos_y_stack`, `reputacion_y_conflictos`,
`salud_financiera`); `carga_desplazamiento` se calcula aquí desde `modalidad` y
`distancia_min_coche`.

Regla de cálculo, tal cual está en `config/criterios.yaml` y en `docs/01`:

    nota_encaje = SUM(peso_i * nota_i) / SUM(peso_i)   [solo criterios verificados]
    cobertura   = SUM(peso_i) / 100                    [solo criterios verificados]

**Sin valor neutro.** Un criterio no verificado no entra ni en el numerador ni
en el denominador: no puntúa. Si se le diera un 5 neutro, una empresa de la que
no se sabe nada puntuaría 5,0 ("Reserva") y ser opaco saldría más barato que ser
malo. La cobertura es la que avisa de cuánto falta, y por debajo de
`cobertura_minima_para_banda` la banda se fuerza a "Reserva".

Todo es puro y determinista: sin red, sin base de datos y sin reloj. Repetir el
cálculo con la misma ficha da exactamente el mismo resultado (S8), y por eso los
números se redondean a dos decimales antes de compararlos con las bandas. Lo
único que se lee del exterior es `config/criterios.yaml`, y solo cuando no se le
pasa el margen de desempate a `ordenar_evaluaciones`.

Los pesos, las bandas, el umbral de cobertura, los umbrales de confianza, los
cortes de los tramos de la matriz (`desplazamiento.cortes_min`), el último tramo
(`fuera_de_rango_mas_de`) y el margen de desempate
(`puntuacion.desempate_margen`) salen de `config/criterios.yaml`. Aquí no hay
ningún número de negocio escrito en el código: si cambia un criterio, se cambia
el YAML y sube `version`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from opus_auspex.agente.validador import TIPOS_CON_CITA_OBLIGATORIA
from opus_auspex.config import (
    CRITERIO_DESPLAZAMIENTO,
    CRITERIOS_DEL_MODELO,
    Criterios,
    cargar_criterios,
)

__all__ = [
    "TOTAL_PESOS",
    "DetalleCriterio",
    "Evaluacion",
    "calcular_evaluacion",
    "carga_desplazamiento",
    "ordenar_evaluaciones",
]

#: Escala de los pesos, y divisor de la cobertura: `cobertura = SUM(peso_i) /
#: 100`, tal y como está en S3 y en `config/criterios.yaml`. No es un criterio
#: de negocio (esos están todos en el YAML): es la unidad en la que se expresan
#: los pesos, y `cargar_criterios` rechaza un archivo que no sume exactamente
#: esto.
TOTAL_PESOS = 100.0

#: Modalidad que no aplica distancia: verano en el extranjero.
MODALIDAD_EXTRANJERO = "Extranjero"


@dataclass(frozen=True)
class DetalleCriterio:
    """Lo que aporta un criterio a la nota, y por qué no aporta si no cuenta."""

    criterio: str
    nota: float | None
    peso: float
    cuenta: bool
    motivo: str | None = None


@dataclass(frozen=True)
class Evaluacion:
    """Resultado de puntuar una ficha: nota, cobertura, confianza, banda y detalle."""

    nota_encaje: float
    cobertura: float
    confianza_global: str
    banda: str
    excluida: bool
    criterios: tuple[DetalleCriterio, ...] = ()

    @property
    def verificados(self) -> tuple[DetalleCriterio, ...]:
        """Criterios que cuentan en la nota."""
        return tuple(entrada for entrada in self.criterios if entrada.cuenta)

    @property
    def no_verificados(self) -> tuple[DetalleCriterio, ...]:
        """Criterios que no cuentan, con el motivo."""
        return tuple(entrada for entrada in self.criterios if not entrada.cuenta)

    def detalle(self, criterio: str) -> DetalleCriterio:
        """Detalle de un criterio concreto; falla si no está en la evaluación."""
        for entrada in self.criterios:
            if entrada.criterio == criterio:
                return entrada
        raise KeyError(f"La evaluación no detalla el criterio {criterio!r}")


def carga_desplazamiento(
    modalidad: Any, distancia_min: Any, criterios: Criterios
) -> int | None:
    """Nota de 0 a 10 del desplazamiento, o `None` si el criterio no puntúa.

    La matriz de `config/criterios.yaml` tiene una fila por modalidad y una
    columna por tramo: los tramos los abren `desplazamiento_cortes` (25 y 40
    minutos en la configuración actual) y el último llega hasta
    `desplazamiento_fuera_de_rango`. `Remoto` da el valor de su fila sea cual sea
    la distancia y `Extranjero` usa `desplazamiento_extranjero`, sin mirar la
    distancia.

    Devuelve `None` cuando no se puede puntuar: modalidad desconocida o no
    verificada, distancia no verificada, negativa o por encima de
    `desplazamiento_fuera_de_rango` (la oferta se descarta en el filtro y no
    llega a puntuarse). `None` significa "no puntúa", no "cero".
    """
    if not isinstance(modalidad, str) or not modalidad:
        return None
    if modalidad == MODALIDAD_EXTRANJERO:
        return criterios.desplazamiento_extranjero

    fila = criterios.desplazamiento_matriz.get(modalidad)
    if fila is None:
        return None

    if not isinstance(distancia_min, (int, float)) or isinstance(distancia_min, bool):
        return None
    distancia = float(distancia_min)
    if distancia < 0 or distancia > criterios.desplazamiento_fuera_de_rango:
        return None

    # Primera columna cuyo corte no supera la distancia; si no hay ninguna, la
    # última. `cargar_criterios` garantiza que la fila tiene una columna por
    # tramo, así que el índice siempre cae dentro.
    columna = len(criterios.desplazamiento_cortes)
    for indice, corte in enumerate(criterios.desplazamiento_cortes):
        if distancia <= corte:
            columna = indice
            break
    return fila[columna]


def calcular_evaluacion(
    ficha: Mapping[str, Any],
    criterios: Criterios,
    *,
    subnotas: Mapping[str, Any] | None = None,
    distancia_oferta_min: float | None = None,
) -> Evaluacion:
    """Puntúa una ficha verificada. Función pura: misma entrada, misma salida.

    `subnotas` permite sustituir las de la ficha, que es lo que hará el segundo
    pase con las subnotas corregidas; si no se pasa, se usan las de la ficha.

    `distancia_oferta_min` es la distancia al origen configurado que el código midió al
    ingerir la mejor oferta de la empresa (minutos en coche, `tiempos_por_zona`).
    El modelo no rellena `distancia_min_coche` por diseño (ninguna
    web corporativa la publica) y, sin este dato, `carga_desplazamiento` nunca
    puntuaba: medido el 2026-11-18, en 575 evaluaciones no contó ni una vez y
    la cobertura quedaba techada al 85 % por construcción. Se usa solo si la
    ficha no trae la distancia verificada por su cuenta; `None` mantiene el
    comportamiento anterior.

    Si la empresa está `excluida`, la nota es 0 y la banda es
    `banda_excluida`, aunque la cobertura sea alta. Si no, con cobertura por
    debajo de `cobertura_minima_para_banda` la banda es
    `banda_cobertura_insuficiente` ("Reserva") aunque la nota sea alta. La
    cobertura y la confianza se calculan siempre, para que la web pueda mostrar
    cuánto respaldo hay detrás de la nota.
    """
    datos = ficha.get("datos")
    datos = datos if isinstance(datos, Mapping) else {}
    subnotas_usadas = subnotas if subnotas is not None else ficha.get("subnotas")
    subnotas_usadas = subnotas_usadas if isinstance(subnotas_usadas, Mapping) else {}

    detalles: list[DetalleCriterio] = []
    for criterio in CRITERIOS_DEL_MODELO:
        nota, motivo = _subnota_verificada(criterio, subnotas_usadas)
        detalles.append(
            DetalleCriterio(
                criterio=criterio,
                nota=nota,
                peso=criterios.pesos.get(criterio, 0.0),
                cuenta=nota is not None,
                motivo=motivo,
            )
        )

    nota_desplazamiento, motivo = _desplazamiento_verificado(
        datos, criterios, distancia_oferta_min=distancia_oferta_min
    )
    detalles.append(
        DetalleCriterio(
            criterio=CRITERIO_DESPLAZAMIENTO,
            nota=(
                float(nota_desplazamiento) if nota_desplazamiento is not None else None
            ),
            peso=criterios.pesos.get(CRITERIO_DESPLAZAMIENTO, 0.0),
            cuenta=nota_desplazamiento is not None,
            motivo=motivo,
        )
    )

    peso_verificado = sum(entrada.peso for entrada in detalles if entrada.cuenta)
    if peso_verificado > 0:
        nota_encaje = (
            sum(entrada.peso * (entrada.nota or 0.0) for entrada in detalles if entrada.cuenta)
            / peso_verificado
        )
    else:
        # Sin nada verificado no hay nota que calcular: 0,0 y la cobertura manda.
        nota_encaje = 0.0

    cobertura = peso_verificado / TOTAL_PESOS
    nota_encaje = round(nota_encaje, 2)
    cobertura = round(cobertura, 2)

    excluida = bool(ficha.get("excluida"))
    if excluida:
        banda = criterios.banda_excluida
        nota_encaje = 0.0
    elif cobertura < criterios.cobertura_minima_para_banda:
        banda = criterios.banda_cobertura_insuficiente
    else:
        banda = _banda(nota_encaje, criterios)

    return Evaluacion(
        nota_encaje=nota_encaje,
        cobertura=cobertura,
        confianza_global=_confianza(cobertura, criterios),
        banda=banda,
        excluida=excluida,
        criterios=tuple(detalles),
    )


def ordenar_evaluaciones(
    evaluaciones: Sequence[Evaluacion],
    *,
    margen: float | None = None,
) -> list[Evaluacion]:
    """Ordena evaluaciones de mejor a peor aplicando el desempate por cobertura.

    Regla: se ordena por nota descendente, pero dos notas que quedan a **menos de
    `margen`** se consideran empatadas, y dentro de ese empate gana la de
    **mayor cobertura**. El margen sale de `puntuacion.desempate_margen` de
    `config/criterios.yaml` (0,3 hoy) y se puede sobrescribir al llamar. Motivo:
    una nota alta con poca cobertura está apoyada en menos datos, así que no es
    comparable con la misma nota respaldada por todo.

    El empate se agrupa por tramos consecutivos comparando cada evaluación con la
    primera de su grupo (la de mayor nota). Así el resultado no depende del orden
    de entrada, salvo para dos evaluaciones idénticas en nota y cobertura, que
    conservan su orden relativo (orden estable).

    Es la función que usará el ranking de la Fase 5.
    """
    if margen is None:
        margen = cargar_criterios().desempate_margen
    ordenadas = sorted(evaluaciones, key=lambda evaluacion: evaluacion.nota_encaje, reverse=True)

    grupos: list[list[Evaluacion]] = []
    for evaluacion in ordenadas:
        if grupos and grupos[-1][0].nota_encaje - evaluacion.nota_encaje < margen:
            grupos[-1].append(evaluacion)
        else:
            grupos.append([evaluacion])

    resultado: list[Evaluacion] = []
    for grupo in grupos:
        resultado.extend(
            sorted(grupo, key=lambda evaluacion: (-evaluacion.cobertura, -evaluacion.nota_encaje))
        )
    return resultado


def _subnota_verificada(
    criterio: str, subnotas: Mapping[str, Any]
) -> tuple[float | None, str | None]:
    """Devuelve `(nota, None)` si la subnota cuenta, o `(None, motivo)` si no."""
    bruta = subnotas.get(criterio)
    if not isinstance(bruta, Mapping):
        return None, "el modelo no dio subnota para este criterio"
    if bruta.get("no_verificado"):
        return None, "el modelo marcó el criterio como no verificado"

    nota = bruta.get("nota")
    if not isinstance(nota, (int, float)) or isinstance(nota, bool):
        return None, "la subnota no trae una nota numérica"
    if not 0 <= float(nota) <= 10:
        return None, f"la nota {nota} está fuera del rango 0-10"

    evidencia = bruta.get("evidencia")
    if not isinstance(evidencia, str) or not evidencia.strip():
        return None, "la subnota no trae evidencia que la respalde"
    return float(nota), None


def _valor_verificado(datos: Mapping[str, Any], campo: str) -> Any:
    """Valor del dato si está verificado; `None` si no lo está o no existe."""
    dato = datos.get(campo)
    if not isinstance(dato, Mapping):
        return None
    if dato.get("tipo") not in TIPOS_CON_CITA_OBLIGATORIA:
        return None
    valor = dato.get("valor")
    if valor is None or valor == "No verificado":
        return None
    return valor


def _desplazamiento_verificado(
    datos: Mapping[str, Any],
    criterios: Criterios,
    *,
    distancia_oferta_min: float | None = None,
) -> tuple[int | None, str | None]:
    """Nota del desplazamiento y, si no puntúa, el motivo legible.

    La distancia puede venir de dos sitios: la ficha (raro: ninguna web
    corporativa la publica) o `distancia_oferta_min`, la que midió el código
    sobre la mejor oferta de la empresa. La segunda solo se consulta cuando la
    primera no está verificada, y sigue pasando por `carga_desplazamiento`,
    que decide si el tramo puntúa o queda fuera de rango.
    """
    modalidad = _valor_verificado(datos, "modalidad")
    if modalidad is None:
        return None, "la modalidad no está verificada"

    distancia = _valor_verificado(datos, "distancia_min_origen")
    if distancia is None:
        distancia = _valor_verificado(datos, "distancia_min_coche")
    if distancia is None:
        distancia = _valor_verificado(datos, "distancia_min_coche_espartinas")
    fuente_distancia = "ficha"
    if distancia is None and distancia_oferta_min is not None:
        distancia = distancia_oferta_min
        fuente_distancia = "oferta"
    nota = carga_desplazamiento(modalidad, distancia, criterios)
    if nota is not None:
        return nota, None

    if modalidad == MODALIDAD_EXTRANJERO:
        return None, "la modalidad 'Extranjero' no está en la matriz de desplazamiento"
    if modalidad not in criterios.desplazamiento_matriz:
        return None, f"la modalidad {modalidad!r} no está en la matriz de desplazamiento"
    if distancia is None:
        return None, (
            "la distancia no está verificada (ni en la ficha ni medida a la "
            "mejor oferta)"
        )
    origen = "medida a la mejor oferta" if fuente_distancia == "oferta" else "de la ficha"
    return None, (
        f"la distancia {distancia} min ({origen}) queda fuera del rango "
        f"puntuable (máximo {criterios.desplazamiento_fuera_de_rango} min)"
    )


def _banda(nota: float, criterios: Criterios) -> str:
    """Primera banda cuyo mínimo no supera la nota (las bandas vienen ordenadas)."""
    for minimo, decision in criterios.bandas:
        if nota >= minimo:
            return decision
    return criterios.bandas[-1][1] if criterios.bandas else ""


def _confianza(cobertura: float, criterios: Criterios) -> str:
    """Confianza global derivada de la cobertura, no de una impresión del modelo."""
    if cobertura >= criterios.confianza_alta_desde:
        return "Alta"
    if cobertura >= criterios.confianza_media_desde:
        return "Media"
    return "Baja"
