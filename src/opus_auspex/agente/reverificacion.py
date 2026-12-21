"""Reverificación de favoritas y comprobación de ofertas vivas (Fase 6b).

La Fase 6b tiene dos mitades y solo una cuesta dinero.

**1. ¿Sigue viva la oferta? Es determinista y gratis.** Por cada oferta de una
empresa favorita se descarga su URL con `leer_url` (allowlist, `robots.txt` y
límite de tasa incluidos) y se mira si el título sigue en el texto:

- La URL responde y el título sigue → `Activa`.
- La URL responde y el título ya no está → `Posible caducada`. La página vive,
  pero esa oferta ya no se anuncia en ella.
- La URL responde `404` o `410` → `Caducada`. Es lo único que prueba que la
  oferta ya no existe.
- `403`, `401`, `429`, `5xx`, un `robots.txt` que deniega, un timeout o un texto
  que no se puede extraer → **no se cambia el estado, se anota**. Un sitio que nos
  bloquea no ha dicho nada de la oferta, y marcar caducada una oferta buena
  porque su web nos cerró la puerta es la forma más rápida de perder ofertas.

Esta mitad **no llama al modelo**: no hay cliente en juego, ni una sola petición
al proveedor. Es la mitad gratis del trabajo y tiene que seguir siéndolo.

**2. Reverificación con modelo, cada `reverificar_favoritas_cada_dias`.** Una
empresa favorita cuya última evaluación es **más antigua** que el umbral **y cuya
nota llega a `reverificar_nota_minima`** se vuelve a mirar, y se le pasa la ficha
anterior para que el modelo devuelva **solo los deltas** (ver
`bucle.INSTRUCCIONES_REVERIFICACION`). La ficha resultante se verifica, se puntúa
y se guarda como una **evaluación nueva**: la tabla `evaluaciones` versiona por
`fecha_consulta` y `version_criterios`, así que la anterior sigue ahí y las dos se
pueden comparar. Nada de pisar el historial.

El coste de la mitad con modelo está acotado por el presupuesto de siempre
(`config/precios.yaml`): `investigar` construye su `Presupuesto` por empresa y lo
consulta antes de cada llamada, y cada ejecución se registra en `ejecuciones` con
`tipo = 'reverificacion'` y su coste real.

Decisiones que no están escritas en el plan y conviene saber:

- **La comprobación de vida no usa la caché de páginas.** `leer_url` cachea
  `politica.cache_dias` días, y una página cacheada de la semana pasada no dice
  nada de si la oferta sigue viva hoy. Se pasa una copia de la política con
  `cache_dias = 0`. La caché de `robots.txt` sí se usa: ahí no cambia nada.
- **`visto_ultima_vez` solo se toca cuando la oferta se ha visto.** Una oferta
  que responde `404` se marca `Caducada` pero conserva su `visto_ultima_vez`: no
  la hemos visto, y escribir la fecha de hoy diría lo contrario. `v_resumen` usa
  esa columna para desempatar.
- **Las filas con `estado = "Sin oferta pública"` no se comprueban.** Su `url` es
  la página de empleo de la empresa, no una oferta concreta: buscar el título de
  la oferta ahí daría `Posible caducada` en todas, que es falso.
- **Una favorita sin ninguna evaluación no se reverifica.** No hay ficha anterior
  que recibir, así que no es una reverificación: se investiga con `opus-auspex lote`.
- **Una favorita por debajo de la nota mínima tampoco.** Volver a mirar una
  empresa que ya salió mal cuesta lo mismo que mirar una buena y no cambia la
  decisión: el plan pide favoritas *y* de nota ≥ `reverificar_nota_minima`. Una
  favorita **sin nota** (una evaluación sin ningún criterio verificado) tampoco
  entra: no hay nada que comparar con el umbral. Las dos cosas se cuentan aparte
  en el resumen, porque "no se revisó" sin decir por qué no sirve de nada.
- **El orden de los filtros es antigüedad y después nota.** Una favorita que
  todavía no toca no se cuenta como "fuera por nota": está al día, y su nota no
  ha tenido nada que ver.
- **El número de empresas por pasada es `max_empresas_por_lote`.** Es el mismo
  tipo de tope (N evaluaciones con modelo en una pasada) y no hay razón para
  tener dos números que digan lo mismo.
"""

from __future__ import annotations

import dataclasses
import json
import re
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from opus_auspex.agente.bucle import RESULTADO_OK, ResultadoInvestigacion, investigar
from opus_auspex.agente.confirmar_web import ResultadoConfirmacion, confirmar_web
from opus_auspex.agente.guardar import (
    DIR_FICHAS,
    FichaRechazada,
    guardar_evaluacion,
    guardar_ficha,
)
from opus_auspex.agente.modelo import ClienteModelo, ErrorModelo
from opus_auspex.agente.desplazamiento_oferta import distancia_de_la_mejor_oferta
from opus_auspex.agente.puntuacion import calcular_evaluacion
from opus_auspex.agente.segundo_pase import aplicar_a_ficha, segundo_pase
from opus_auspex.agente.validador import normalizar
from opus_auspex.agente.verificador import verificar_ficha
from opus_auspex.config import (
    Criterios,
    ErrorConfiguracion,
    Politica,
    Precios,
    cargar_fuentes,
    sin_acentos,
)
from opus_auspex.tools.cache import ahora_utc, marca
from opus_auspex.tools.fuentes import buscar_en_fuente
from opus_auspex.tools.leer_url import (
    DescargaFallida,
    Lectura,
    RobotsDeniega,
    TextoNoExtraible,
    UrlNoPermitida,
    leer_url,
)
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.resolver_web_empresa import resolver_web_empresa
from opus_auspex.tools.urls import UrlInvalida, dominio_empresa

__all__ = [
    "ESTADO_ACTIVA",
    "ESTADO_CADUCADA",
    "ESTADO_POSIBLE_CADUCADA",
    "ESTADOS_DE_CADUCIDAD",
    "Candidata",
    "InformeReverificacion",
    "InformeVida",
    "PlanReverificacion",
    "ResultadoReverificacion",
    "ResultadoVida",
    "comprobar_vida_ofertas",
    "plan_reverificacion",
    "reverificar_favoritas",
]

#: Valores de `ofertas.estado` que escribe esta fase (el CHECK de la migración
#: 001). `Sin oferta pública` también existe, pero no lo escribe este código.
ESTADO_ACTIVA = "Activa"
ESTADO_CADUCADA = "Caducada"
ESTADO_POSIBLE_CADUCADA = "Posible caducada"
ESTADO_SIN_OFERTA = "Sin oferta pública"

#: Frases inequívocas (normalizadas sin tildes ni puntuación) que indican que
#: una oferta con HTTP 200 ya está cerrada o cubierta («este puesto ya está ocupado»).
MARCADORES_OFERTA_CERRADA: tuple[str, ...] = (
    "ya no se aceptan solicitudes",
    "no se aceptan mas solicitudes",
    "esta oferta ya ha sido cerrada",
    "esta oferta ha finalizado",
    "esta oferta ha caducado",
    "oferta de empleo cerrada",
    "oferta cerrada",
    "puesto cubierto",
    "puesto ocupado",
    "puesto ya esta ocupado",
    "puesto ya ha sido cubierto",
    "vacante cubierta",
    "proceso de seleccion finalizado",
    "proceso de seleccion cerrado",
    "anuncio finalizado",
    "no longer accepting applications",
    "this job is no longer available",
    "job is no longer available",
    "this position has been filled",
    "position has been filled",
    "applications are closed",
    "this job has expired",
    "job posting has closed",
    "this role is no longer open",
)

#: Estados HTTP que prueban que la oferta ya no existe. `410 Gone` es lo que
#: devuelve un portal cuando retira el anuncio; `404` es lo habitual.
ESTADOS_DE_CADUCIDAD = frozenset({404, 410})

#: Motivos de una oferta que no se pudo comprobar. Se guardan tal cual en el
#: informe, así que se leen como parte de una frase.
MOTIVO_SIN_OFERTA = (
    "la URL es la página de empleo de la empresa, no una oferta concreta"
)
MOTIVO_ROBOTS = "robots.txt no permite comprobarlo; no es prueba de nada"
MOTIVO_ALLOWLIST = "la URL no está en la allowlist; no se descarga"
MOTIVO_SIN_RESPUESTA = "la URL no respondió ({motivo}); no es prueba de nada"
MOTIVO_BLOQUEO = (
    "el sitio respondió HTTP {estado} y nos bloquea; no es prueba de que la "
    "oferta haya caducado"
)
MOTIVO_SIN_TEXTO = "la página respondió pero no se pudo extraer texto; no es prueba de nada"
MOTIVO_URL_INVALIDA = "la URL de la oferta no es válida; no se puede comprobar"

#: `leer_url` no expone el estado HTTP como atributo de `DescargaFallida`, y
#: `src/opus_auspex/tools/` no se toca en esta fase: el estado se lee del mensaje, que
#: es estable (`"La página {url} respondió HTTP {estado}; ..."`). La prueba
#: `test_un_404_marca_la_oferta_caducada` recorre el camino real con `respx`, así
#: que si ese mensaje cambia, la prueba falla y esto se ve.
PATRON_ESTADO_HTTP = re.compile(r"respondió HTTP (\d{3})")

#: Resultado de una reverificación con modelo.
RESULTADO_REVERIFICADA = "reverificada"
RESULTADO_FALLO = "error"


# --- Mitad gratis: ¿sigue viva la oferta? -----------------------------------


@dataclass(frozen=True)
class ResultadoVida:
    """Qué pasó al comprobar una oferta.

    `estado_nuevo` es el estado que la comprobación **prueba**, o `None` cuando no
    prueba nada (bloqueo, `robots.txt`, timeout): en ese caso el estado guardado
    se queda como estaba. `visto` dice si la página se llegó a ver, que es lo que
    decide si se actualiza `visto_ultima_vez`.
    """

    oferta_id: int
    empresa: str
    titulo: str
    url: str
    estado_anterior: str | None
    estado_nuevo: str | None
    motivo: str

    @property
    def visto(self) -> bool:
        """`True` si la página respondió y se leyó: la oferta se ha visto."""
        return self.estado_nuevo in {ESTADO_ACTIVA, ESTADO_POSIBLE_CADUCADA}

    @property
    def cambiada(self) -> bool:
        """`True` si el estado guardado cambia con esta comprobación."""
        return self.estado_nuevo is not None and self.estado_nuevo != self.estado_anterior


@dataclass(frozen=True)
class InformeVida:
    """Resultado de la pasada determinista, oferta a oferta."""

    ofertas: tuple[ResultadoVida, ...] = ()

    @property
    def activas(self) -> tuple[ResultadoVida, ...]:
        """Ofertas que siguen vivas: la URL responde y el título sigue."""
        return tuple(o for o in self.ofertas if o.estado_nuevo == ESTADO_ACTIVA)

    @property
    def posibles(self) -> tuple[ResultadoVida, ...]:
        """Ofertas cuya página vive pero ya no anuncia ese título."""
        return tuple(o for o in self.ofertas if o.estado_nuevo == ESTADO_POSIBLE_CADUCADA)

    @property
    def caducadas(self) -> tuple[ResultadoVida, ...]:
        """Ofertas que respondieron 404 o 410: ya no existen."""
        return tuple(o for o in self.ofertas if o.estado_nuevo == ESTADO_CADUCADA)

    @property
    def sin_prueba(self) -> tuple[ResultadoVida, ...]:
        """Ofertas que no se pudieron comprobar: su estado no se toca."""
        return tuple(o for o in self.ofertas if o.estado_nuevo is None)

    @property
    def cambiadas(self) -> tuple[ResultadoVida, ...]:
        """Ofertas cuyo estado cambia con esta pasada."""
        return tuple(o for o in self.ofertas if o.cambiada)

    @property
    def resumen(self) -> str:
        """Línea con el recuento de la pasada, para el comando."""
        return (
            f"{len(self.ofertas)} oferta(s) comprobada(s): "
            f"{len(self.activas)} activa(s), "
            f"{len(self.posibles)} posible(s) caducada(s), "
            f"{len(self.caducadas)} caducada(s), "
            f"{len(self.sin_prueba)} sin prueba"
        )


def comprobar_vida_ofertas(
    conexion: sqlite3.Connection,
    *,
    politica: Politica | None = None,
    leer: Callable[..., Lectura] = leer_url,
    esperar: Callable[[float], None] = time.sleep,
    ahora: Callable[[], datetime] = ahora_utc,
    escribir: bool = True,
    incluir_activas_recientes: bool = False,
    dias_recientes: int = 14,
) -> InformeVida:
    """Comprueba si siguen vivas las ofertas de las favoritas (o las recientes activas).

    **No hay cliente del modelo en esta función y no puede haberlo**: la
    comprobación es determinista y gratis. `leer` se puede sustituir para probar
    el caso sin red; el valor por defecto es `leer_url`, que es la única puerta de
    descarga del proyecto y la que aplica allowlist, `robots.txt` y límite de
    tasa.

    Con `escribir=False` no se escribe `ofertas.estado` ni `visto_ultima_vez`: es
    lo que hace `--sin-guardar`. La caché de páginas sí se actualiza, como en el
    resto de comandos: es lo que evita descargar dos veces la misma página.
    """
    politica = politica or cargar_fuentes()
    # Sin caché de páginas: una copia de hace días no dice si la oferta vive hoy.
    politica = dataclasses.replace(politica, cache_dias=0)
    momento = ahora()
    limitador = limitador_desde_politica(politica, esperar=esperar)

    filas = (
        _ofertas_activas_recientes(conexion, dias=dias_recientes, hoy=momento.date())
        if incluir_activas_recientes
        else _ofertas_de_favoritas(conexion)
    )

    resultados = tuple(
        _comprobar_oferta(
            fila,
            conexion=conexion,
            politica=politica,
            leer=leer,
            limitador=limitador,
            esperar=esperar,
            ahora=ahora,
        )
        for fila in filas
    )

    if escribir:
        _guardar_estados(conexion, resultados, momento)
    return InformeVida(ofertas=resultados)


def _ofertas_de_favoritas(conexion: sqlite3.Connection) -> list[sqlite3.Row]:
    """Ofertas de las empresas favoritas no descartadas, en orden estable.

    El orden es por empresa y por id para que dos pasadas impriman lo mismo y el
    informe se pueda comparar línea a línea.
    """
    return list(
        conexion.execute(
            "SELECT o.id, o.url, o.titulo, o.estado, e.nombre AS empresa, e.web"
            " FROM ofertas AS o JOIN empresas AS e ON e.id = o.empresa_id"
            " WHERE e.favorita = 1 AND e.descartada = 0"
            " ORDER BY e.nombre, o.id"
        )
    )


def _ofertas_activas_recientes(
    conexion: sqlite3.Connection, *, dias: int, hoy: date
) -> list[sqlite3.Row]:
    """Ofertas no archivadas recientes (`<= dias`) con estado activo o dudoso."""
    from datetime import timedelta

    corte = (hoy - timedelta(days=dias)).isoformat()
    return list(
        conexion.execute(
            "SELECT o.id, o.url, o.titulo, o.estado, e.nombre AS empresa, e.web"
            " FROM ofertas AS o JOIN empresas AS e ON e.id = o.empresa_id"
            " WHERE o.archivada = 0"
            "   AND e.descartada = 0"
            "   AND o.estado IN ('Activa', 'Posible caducada')"
            "   AND COALESCE("
            "         NULLIF(substr(TRIM(o.fecha_publicacion), 1, 10), ''),"
            "         substr(TRIM(o.visto_primera_vez), 1, 10)"
            "       ) >= ?"
            " ORDER BY e.nombre, o.id",
            (corte,),
        )
    )


def _comprobar_oferta(
    fila: sqlite3.Row,
    *,
    conexion: sqlite3.Connection,
    politica: Politica,
    leer: Callable[..., Lectura],
    limitador: LimitadorPorDominio,
    esperar: Callable[[float], None],
    ahora: Callable[[], datetime],
) -> ResultadoVida:
    """Aplica la regla de vida a una oferta y devuelve qué se pudo probar."""
    oferta_id = int(fila["id"])
    url = str(fila["url"])
    titulo = str(fila["titulo"])
    estado_anterior = fila["estado"]
    empresa = str(fila["empresa"])

    def resultado(estado_nuevo: str | None, motivo: str) -> ResultadoVida:
        return ResultadoVida(
            oferta_id=oferta_id,
            empresa=empresa,
            titulo=titulo,
            url=url,
            estado_anterior=estado_anterior,
            estado_nuevo=estado_nuevo,
            motivo=motivo,
        )

    if estado_anterior == ESTADO_SIN_OFERTA:
        return resultado(None, MOTIVO_SIN_OFERTA)

    try:
        lectura = leer(
            url,
            conexion=conexion,
            politica=politica,
            dominios_empresa=_dominios_de_empresa(fila["web"]),
            limitador=limitador,
            esperar=esperar,
            ahora=ahora,
        )
    except RobotsDeniega:
        return resultado(None, MOTIVO_ROBOTS)
    except UrlNoPermitida:
        return resultado(None, MOTIVO_ALLOWLIST)
    except UrlInvalida:
        return resultado(None, MOTIVO_URL_INVALIDA)
    except TextoNoExtraible:
        return resultado(None, MOTIVO_SIN_TEXTO)
    except DescargaFallida as exc:
        return _resultado_de_fallo(resultado, str(exc))

    if _texto_indica_cerrada(lectura.texto):
        return resultado(
            ESTADO_CADUCADA,
            "la página indica que la oferta está cerrada o el puesto ya está ocupado",
        )
    if _titulo_en_texto(titulo, lectura.texto):
        return resultado(
            ESTADO_ACTIVA, "la URL responde y el título sigue en la página"
        )
    return resultado(
        ESTADO_POSIBLE_CADUCADA,
        "la URL responde pero el título ya no está en la página",
    )


def _resultado_de_fallo(
    resultado: Callable[[str | None, str], ResultadoVida], mensaje: str
) -> ResultadoVida:
    """Traduce un fallo de descarga a estado probado, o a ninguno.

    Solo `404` y `410` prueban que la oferta ya no existe. Cualquier otro estado
    (`403`, `401`, `429`, `5xx`) es un bloqueo o un fallo del sitio: se deja el
    estado como estaba y se anota por qué.
    """
    estado = _estado_http(mensaje)
    if estado in ESTADOS_DE_CADUCIDAD:
        return resultado(
            ESTADO_CADUCADA,
            f"la URL respondió HTTP {estado}: la oferta ya no existe",
        )
    if estado is not None:
        return resultado(None, MOTIVO_BLOQUEO.format(estado=estado))
    return resultado(None, MOTIVO_SIN_RESPUESTA.format(motivo=mensaje))


def _estado_http(mensaje: str) -> int | None:
    """Estado HTTP que `leer_url` cuenta en el mensaje de `DescargaFallida`."""
    encontrado = PATRON_ESTADO_HTTP.search(mensaje)
    return int(encontrado.group(1)) if encontrado else None


def _texto_indica_cerrada(texto: str) -> bool:
    """¿El texto extraído dice explícitamente que la vacante ya está cerrada u ocupada?"""
    texto_norm = sin_acentos(normalizar(texto))
    if not texto_norm:
        return False
    return any(marcador in texto_norm for marcador in MARCADORES_OFERTA_CERRADA)


def _titulo_en_texto(titulo: str, texto: str) -> bool:
    """¿El título sigue en la página, comparando como se comparan las citas?

    Se usa la misma normalización que el verificador (`validador.normalizar`:
    minúsculas, sin puntuación y con espacios colapsados) para no depender de
    cómo el portal parte el título en el HTML.
    """
    buscado = normalizar(titulo)
    return bool(buscado) and buscado in normalizar(texto)


def _dominios_de_empresa(web: object) -> frozenset[str]:
    """Dominio de la web de la empresa, para que `leer_url` la acepte.

    La web corporativa no puede estar en una allowlist fija: es de cada empresa.
    """
    if not isinstance(web, str) or not web.strip():
        return frozenset()
    try:
        return frozenset({dominio_empresa(web)})
    except UrlInvalida:
        return frozenset()


def _guardar_estados(
    conexion: sqlite3.Connection,
    resultados: Sequence[ResultadoVida],
    momento: datetime,
) -> None:
    """Escribe `ofertas.estado` y, si se vio la oferta, `visto_ultima_vez`.

    Todo en una transacción: media pasada escrita no es un estado del que se
    pueda sacar nada. Lo que no se pudo probar no se toca.
    """
    visto = marca(momento)
    with conexion:
        for resultado in resultados:
            if resultado.estado_nuevo is None:
                continue
            if resultado.visto:
                conexion.execute(
                    "UPDATE ofertas SET estado = ?, visto_ultima_vez = ? WHERE id = ?",
                    (resultado.estado_nuevo, visto, resultado.oferta_id),
                )
            elif resultado.estado_nuevo == ESTADO_CADUCADA:
                conexion.execute(
                    "UPDATE ofertas SET estado = ?, archivada = 1, archivada_en = ? WHERE id = ?",
                    (resultado.estado_nuevo, visto, resultado.oferta_id),
                )
            else:
                conexion.execute(
                    "UPDATE ofertas SET estado = ? WHERE id = ?",
                    (resultado.estado_nuevo, resultado.oferta_id),
                )


# --- Mitad con modelo: reverificar favoritas --------------------------------


@dataclass(frozen=True)
class Candidata:
    """Una favorita que toca reverificar, con la ficha que se guardó la última vez.

    `nota` es la de esa evaluación anterior: es la que decidió que la empresa
    entra en la pasada, así que se guarda para poder decir por qué.
    """

    empresa_id: int
    empresa: str
    web: str | None
    fecha_consulta: str
    dias: int
    nota: float
    ficha: dict[str, Any] = field(hash=False)


@dataclass(frozen=True)
class PlanReverificacion:
    """Qué favoritas tocan reverificación y qué se queda fuera, con el motivo.

    Los recuentos son excluyentes y se aplican en este orden: antigüedad, nota y
    tope. `al_dia` son las que todavía no toca mirar; `bajo_nota` las que tocan
    por antigüedad pero no llegan a `verificar_nota_minima`; `sin_nota` las que
    tocan y no tienen nota con la que comparar; `sin_evaluacion` las que no
    tienen ninguna evaluación; `pendientes` las que tocan y no caben en el tope de
    la pasada. Se dice todo en vez de dejar desaparecer empresas en silencio.
    """

    candidatas: tuple[Candidata, ...] = ()
    pendientes: int = 0
    al_dia: int = 0
    bajo_nota: int = 0
    sin_nota: int = 0
    sin_evaluacion: int = 0
    sin_fecha_legible: int = 0

    @property
    def hay_trabajo(self) -> bool:
        """`True` si hay al menos una empresa que reverificar."""
        return bool(self.candidatas)

    @property
    def resumen(self) -> str:
        """Línea con el recuento del plan, para el comando.

        `fuera por nota` es la suma de las que no llegan al umbral y de las que no
        tienen nota: las dos se quedan fuera por lo mismo, pero se separan porque
        "no llega" y "no se sabe" son cosas distintas.
        """
        fuera_por_nota = self.bajo_nota + self.sin_nota
        partes = [
            f"{len(self.candidatas)} a reverificar",
            f"{self.al_dia} al día",
            f"{fuera_por_nota} fuera por nota "
            f"({self.bajo_nota} por debajo del umbral, {self.sin_nota} sin nota)",
            f"{self.sin_evaluacion} sin evaluación previa",
        ]
        if self.sin_fecha_legible:
            partes.append(f"{self.sin_fecha_legible} con fecha ilegible")
        if self.pendientes:
            partes.append(f"{self.pendientes} fuera de la pasada por el tope")
        return " · ".join(partes)


def plan_reverificacion(
    conexion: sqlite3.Connection,
    *,
    hoy: date,
    cada_dias: int,
    nota_minima: float,
    tope: int,
) -> PlanReverificacion:
    """Decide qué favoritas se reverifican en esta pasada.

    Solo entran las que tienen una evaluación anterior **más antigua** que
    `cada_dias` y **una nota** que llega a `nota_minima`: sin ficha anterior no
    hay reverificación (hay investigación) y por debajo del umbral no se gasta
    dinero en volver a mirar lo que ya salió mal. El tope por pasada es el mismo
    que el de `opus-auspex lote` (`presupuesto.max_empresas_por_lote`): es el mismo
    tipo de gasto.

    Se ordenan de más antigua a más reciente: si el tope deja alguna fuera, la
    que se queda para la próxima es la que menos urge.
    """
    filas = list(
        conexion.execute(
            "SELECT e.id AS empresa_id, e.nombre, e.web, ev.fecha_consulta,"
            "       ev.nota_encaje, ev.ficha_json"
            " FROM empresas AS e"
            " JOIN evaluaciones AS ev ON ev.empresa_id = e.id"
            " WHERE e.favorita = 1 AND e.descartada = 0"
            "   AND ev.id = ("
            "       SELECT ev2.id FROM evaluaciones AS ev2"
            "       WHERE ev2.empresa_id = e.id"
            "       ORDER BY ev2.fecha_consulta DESC, ev2.id DESC LIMIT 1"
            "   )"
            " ORDER BY ev.fecha_consulta ASC, e.nombre"
        )
    )

    al_dia = 0
    bajo_nota = 0
    sin_nota = 0
    sin_fecha = 0
    candidatas: list[Candidata] = []
    for fila in filas:
        fecha = str(fila["fecha_consulta"] or "").strip()
        try:
            dias = (hoy - date.fromisoformat(fecha)).days
        except ValueError:
            sin_fecha += 1
            continue
        if dias <= cada_dias:
            al_dia += 1
            continue
        # La nota se mira antes que la ficha: una empresa que no llega al umbral
        # no necesita que su ficha anterior ni siquiera se parsee.
        nota = fila["nota_encaje"]
        if nota is None:
            sin_nota += 1
            continue
        if float(nota) < nota_minima:
            bajo_nota += 1
            continue
        ficha = _ficha_de_json(fila["ficha_json"])
        if ficha is None:
            sin_fecha += 1
            continue
        candidatas.append(
            Candidata(
                empresa_id=int(fila["empresa_id"]),
                empresa=str(fila["nombre"]),
                web=fila["web"],
                fecha_consulta=fecha,
                dias=dias,
                nota=float(nota),
                ficha=ficha,
            )
        )

    sin_evaluacion = int(
        conexion.execute(
            "SELECT COUNT(*) FROM empresas AS e"
            " WHERE e.favorita = 1 AND e.descartada = 0"
            "   AND NOT EXISTS ("
            "       SELECT 1 FROM evaluaciones AS ev WHERE ev.empresa_id = e.id"
            "   )"
        ).fetchone()[0]
    )

    return PlanReverificacion(
        candidatas=tuple(candidatas[:tope]),
        pendientes=max(0, len(candidatas) - tope),
        al_dia=al_dia,
        bajo_nota=bajo_nota,
        sin_nota=sin_nota,
        sin_evaluacion=sin_evaluacion,
        sin_fecha_legible=sin_fecha,
    )


def _ficha_de_json(bruto: object) -> dict[str, Any] | None:
    """Ficha guardada en `evaluaciones.ficha_json`, o `None` si no sirve."""
    if not isinstance(bruto, str) or not bruto.strip():
        return None
    try:
        datos = json.loads(bruto)
    except ValueError:
        return None
    return datos if isinstance(datos, dict) else None


@dataclass(frozen=True)
class ResultadoReverificacion:
    """Lo que dejó una empresa de la pasada: nota nueva, coste y resultado."""

    empresa: str
    resultado: str
    detalle: str = ""
    nota: float | None = None
    cobertura: float | None = None
    banda: str | None = None
    coste: float = 0.0
    evaluacion_id: int | None = None

    @property
    def fallo(self) -> bool:
        """`True` si esta empresa impide que la pasada salga con código 0."""
        return self.resultado == RESULTADO_FALLO


@dataclass(frozen=True)
class InformeReverificacion:
    """Resultado de la mitad con modelo: una fila por empresa y el coste total."""

    resultados: tuple[ResultadoReverificacion, ...] = ()

    @property
    def coste_total(self) -> float:
        """Coste de la pasada en euros, sumando lo que costó cada empresa."""
        return sum(resultado.coste for resultado in self.resultados)

    @property
    def fallos(self) -> tuple[ResultadoReverificacion, ...]:
        """Empresas que no se pudieron reverificar."""
        return tuple(resultado for resultado in self.resultados if resultado.fallo)

    @property
    def resumen(self) -> str:
        """Línea con el recuento y el coste de la pasada."""
        return (
            f"{len(self.resultados)} empresa(s) reverificada(s), "
            f"{len(self.fallos)} con error · coste {self.coste_total:.6f} EUR"
        )


def reverificar_favoritas(
    plan: PlanReverificacion,
    *,
    conexion: sqlite3.Connection,
    cliente: ClienteModelo,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
    escribir: bool = True,
    directorio: Path | None = None,
    ahora: Callable[[], datetime] = ahora_utc,
    resolver: Callable[..., str | None] = resolver_web_empresa,
    leer: Callable[..., Lectura] = leer_url,
    buscar: Callable[..., list[dict[str, str]]] = buscar_en_fuente,
    confirmar: Callable[..., ResultadoConfirmacion] = confirmar_web,
) -> InformeReverificacion:
    """Reverifica las empresas del plan y devuelve una fila por empresa.

    Cada empresa sigue el mismo camino que `opus-auspex evaluar`: investigar con la
    ficha anterior (deltas), verificar en código, segundo pase, puntuar y guardar.
    El segundo pase se mantiene a propósito: sin él, `reputacion_y_conflictos`
    quedaría sin puntuar y la nota bajaría por cobertura, no porque la empresa
    haya cambiado.

    Las tres herramientas se pueden sustituir (`resolver`, `leer`, `buscar`),
    igual que en `investigar`: es lo que permite probar la pasada sin red. La
    comprobación de identidad de la web (`confirmar`, S8) se sustituye igual y se
    reenvía tal cual: la reverificación no decide nada sobre ella, solo la pasa.

    Un fallo en una empresa no arrastra a las demás: la pasada programada tiene
    que terminar.
    """
    resultados: list[ResultadoReverificacion] = []
    for candidata in plan.candidatas:
        try:
            resultados.append(
                _reverificar_empresa(
                    candidata,
                    conexion=conexion,
                    cliente=cliente,
                    politica=politica,
                    criterios=criterios,
                    precios=precios,
                    escribir=escribir,
                    directorio=directorio,
                    ahora=ahora,
                    resolver=resolver,
                    leer=leer,
                    buscar=buscar,
                    confirmar=confirmar,
                )
            )
        except (ErrorModelo, ErrorConfiguracion, ValueError, sqlite3.Error) as exc:
            # Una empresa rara no puede tumbar la pasada programada: se anota y
            # se sigue con la siguiente, igual que hace `opus-auspex lote`.
            resultados.append(
                ResultadoReverificacion(
                    empresa=candidata.empresa,
                    resultado=RESULTADO_FALLO,
                    detalle=str(exc),
                )
            )
    return InformeReverificacion(resultados=tuple(resultados))


def _reverificar_empresa(
    candidata: Candidata,
    *,
    conexion: sqlite3.Connection,
    cliente: ClienteModelo,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
    escribir: bool,
    directorio: Path | None,
    ahora: Callable[[], datetime],
    resolver: Callable[..., str | None],
    leer: Callable[..., Lectura],
    buscar: Callable[..., list[dict[str, str]]],
    confirmar: Callable[..., ResultadoConfirmacion],
) -> ResultadoReverificacion:
    """Reverifica una empresa: deltas, verificación, segundo pase y guardado."""
    resultado = investigar(
        candidata.empresa,
        cliente=cliente,
        conexion=conexion,
        ficha_anterior=candidata.ficha,
        politica=politica,
        precios=precios,
        ahora=ahora,
        resolver=resolver,
        leer=leer,
        buscar=buscar,
        confirmar=confirmar,
    )
    coste = _coste(resultado, precios)
    if escribir:
        try:
            guardar_ficha(
                resultado,
                conexion=conexion,
                precios=precios,
                directorio=directorio or DIR_FICHAS,
            )
        except FichaRechazada as exc:
            return ResultadoReverificacion(
                empresa=candidata.empresa,
                resultado=RESULTADO_FALLO,
                detalle=str(exc),
                coste=coste,
            )

    if resultado.ficha is None:
        return ResultadoReverificacion(
            empresa=candidata.empresa,
            resultado=RESULTADO_FALLO,
            detalle=resultado.motivo or "la reverificación no entregó una ficha válida",
            coste=coste,
        )

    hoy = ahora().date().isoformat()
    ficha = _fechada_hoy(resultado.ficha, hoy)

    informe = verificar_ficha(
        ficha,
        politica=politica,
        conexion=conexion,
        textos_por_url=resultado.textos_por_url,
        dominios_empresa=_dominios_de_empresa(resultado.web or candidata.web),
    )
    segundo = segundo_pase(
        informe.ficha,
        conexion=conexion if escribir else None,
        precios=precios,
        textos_por_url=resultado.textos_por_url,
    )
    evaluada = aplicar_a_ficha(informe.ficha, segundo)
    evaluacion = calcular_evaluacion(
        evaluada,
        criterios,
        # La reverificación puntúa el desplazamiento con la distancia medida a
        # la mejor oferta, igual que `evaluar` y la tanda: la ficha nueva tampoco
        # trae la distancia verificada.
        distancia_oferta_min=distancia_de_la_mejor_oferta(
            conexion, candidata.empresa
        ),
    )
    coste += segundo.coste_eur

    evaluacion_id: int | None = None
    if escribir:
        evaluacion_id = guardar_evaluacion(
            evaluada,
            evaluacion,
            conexion=conexion,
            criterios=criterios,
            web=resultado.web or candidata.web,
            fecha_consulta=hoy,
        )

    # Un corte por presupuesto con ficha válida no es un fallo: la ficha se
    # evalúa igual y el motivo del corte se cuenta en el detalle.
    detalle = (
        f"la evaluación anterior era de hace {candidata.dias} días "
        f"con nota {candidata.nota:.2f}"
    )
    if resultado.resultado != RESULTADO_OK and resultado.motivo:
        detalle += f"; {resultado.motivo}"

    return ResultadoReverificacion(
        empresa=candidata.empresa,
        resultado=RESULTADO_REVERIFICADA,
        detalle=detalle,
        nota=evaluacion.nota_encaje,
        cobertura=evaluacion.cobertura,
        banda=evaluacion.banda,
        coste=coste,
        evaluacion_id=evaluacion_id,
    )


def _fechada_hoy(ficha: Mapping[str, Any], hoy: str) -> dict[str, Any]:
    """Copia de la ficha con `fecha_consulta` de hoy.

    El encargo le pide al modelo que copie lo que no cambió, y `fecha_consulta`
    no es un dato de la empresa: es la fecha de **esta** consulta. Si el modelo
    copiara la de la ficha anterior, el guardado chocaría con la evaluación
    existente y el *upsert* de `guardar_evaluacion` **sobrescribiría la
    anterior**, que es justo lo que la Fase 6b no puede hacer. Se fija en código.
    """
    copia = dict(ficha)
    copia["fecha_consulta"] = hoy
    return copia


def _coste(resultado: ResultadoInvestigacion, precios: Precios) -> float:
    """Coste de la investigación en euros, o 0 si el modelo no está tarifado."""
    try:
        return precios.coste_eur(
            resultado.modelo,
            resultado.consumo.tokens_entrada,
            resultado.consumo.tokens_salida,
        )
    except ErrorConfiguracion:
        return 0.0
