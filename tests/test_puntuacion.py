"""Pruebas de la puntuación en código (S3, S4, S5 y S6).

La nota la calcula el código, nunca el modelo: estas funciones son puras, sin
red y sin base de datos, así que repetir el cálculo con la misma ficha tiene que
dar exactamente el mismo resultado.

Los pesos, las bandas, el umbral de cobertura y la matriz de desplazamiento
salen de `config/criterios.yaml`. Cuando una prueba necesita otros números los
cambia con `dataclasses.replace`, nunca con un valor escrito en el código.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from opus_auspex.agente.puntuacion import (
    Evaluacion,
    calcular_evaluacion,
    carga_desplazamiento,
    ordenar_evaluaciones,
)
from opus_auspex.config import Criterios, cargar_criterios

CRITERIOS_DEL_MODELO = (
    "madurez_datos_y_stack",
    "reputacion_y_conflictos",
    "salud_financiera",
)


def dato(valor: Any, tipo: str = "confirmado") -> dict[str, Any]:
    """Dato de la ficha con la forma del schema v2."""
    if tipo == "no_verificado":
        return {
            "valor": "No verificado",
            "tipo": tipo,
            "confianza": "Baja",
            "fuentes": [],
        }
    return {
        "valor": valor,
        "tipo": tipo,
        "confianza": "Media",
        "fuentes": [
            {
                "url": "https://ejemplo.invalid/oferta",
                "fecha": "2026-11-05",
                "cita": "Cita literal de la página que respalda el dato.",
            }
        ],
    }


def subnota(nota: float | None = 8.0, *, no_verificado: bool = False) -> dict[str, Any]:
    """Subnota del modelo tal y como la escribe la ficha."""
    if no_verificado or nota is None:
        return {
            "nota": 0,
            "evidencia": "No se encontró evidencia suficiente en las fuentes.",
            "no_verificado": True,
        }
    return {
        "nota": nota,
        "evidencia": "La fuente citada respalda esta nota con una frase concreta.",
        "no_verificado": False,
    }


def ficha(
    *,
    modalidad: Any = "Híbrido",
    distancia: Any = 30,
    tipo_modalidad: str = "confirmado",
    tipo_distancia: str = "estimacion",
    excluida: bool = False,
    subnotas: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Ficha mínima con lo que puntúa: los dos datos del desplazamiento y las subnotas."""
    return {
        "empresa": "EMPRESA FICTICIA S.A. (ejemplo, no es real)",
        "fecha_consulta": "2026-11-05",
        "tipo_objetivo": "oferta",
        "excluida": excluida,
        "motivo_exclusion": None,
        "datos": {
            "modalidad": dato(modalidad, tipo_modalidad),
            "distancia_min_coche": dato(distancia, tipo_distancia),
        },
        "subnotas": subnotas
        if subnotas is not None
        else {criterio: subnota() for criterio in CRITERIOS_DEL_MODELO},
        "justificacion_nota": "Ficha de prueba.",
    }


def detalle(evaluacion: Evaluacion, criterio: str) -> Any:
    """Detalle de un criterio dentro de una evaluación."""
    for entrada in evaluacion.criterios:
        if entrada.criterio == criterio:
            return entrada
    raise AssertionError(f"La evaluación no detalla {criterio!r}: {evaluacion.criterios}")


@pytest.fixture()
def criterios() -> Criterios:
    return cargar_criterios()


# --- Exclusión y bandas (S5) -------------------------------------------------


def test_una_empresa_excluida_puntua_cero_y_banda_excluida(
    criterios: Criterios,
) -> None:
    evaluacion = calcular_evaluacion(ficha(excluida=True), criterios)

    assert evaluacion.excluida
    assert evaluacion.nota_encaje == 0.0
    assert evaluacion.banda == criterios.banda_excluida


def test_sin_ningun_criterio_verificado_la_cobertura_es_cero_y_la_banda_reserva(
    criterios: Criterios,
) -> None:
    sin_nada = {criterio: subnota(no_verificado=True) for criterio in CRITERIOS_DEL_MODELO}

    evaluacion = calcular_evaluacion(
        ficha(
            modalidad="No verificado",
            distancia="No verificado",
            tipo_modalidad="no_verificado",
            tipo_distancia="no_verificado",
            subnotas=sin_nada,
        ),
        criterios,
    )

    assert evaluacion.cobertura == 0.0
    assert evaluacion.nota_encaje == 0.0
    assert evaluacion.banda == "Reserva"
    assert evaluacion.confianza_global == "Baja"
    assert all(not entrada.cuenta for entrada in evaluacion.criterios)


def test_una_cobertura_de_0_39_fuerza_reserva_aunque_la_nota_sea_alta(
    criterios: Criterios,
) -> None:
    # Pesos de la prueba: madurez 24 + reputación 15 = 39 -> cobertura 0,39.
    recortados = dataclasses.replace(
        criterios,
        pesos={
            "madurez_datos_y_stack": 24.0,
            "reputacion_y_conflictos": 15.0,
            "salud_financiera": 0.0,
            "carga_desplazamiento": 0.0,
        },
    )
    subnotas = {
        "madurez_datos_y_stack": subnota(9.0),
        "reputacion_y_conflictos": subnota(9.0),
        "salud_financiera": subnota(no_verificado=True),
    }

    evaluacion = calcular_evaluacion(
        ficha(
            modalidad="No verificado",
            distancia="No verificado",
            tipo_modalidad="no_verificado",
            tipo_distancia="no_verificado",
            subnotas=subnotas,
        ),
        recortados,
    )

    assert evaluacion.cobertura == pytest.approx(0.39)
    assert evaluacion.nota_encaje == pytest.approx(9.0)
    assert evaluacion.banda == "Reserva"


def test_la_banda_sale_de_las_bandas_de_la_configuracion(criterios: Criterios) -> None:
    # Con los 3 criterios del modelo + desplazamiento (4 criterios, 65% peso): cobertura 0,65 y banda superior.
    subnotas = {criterio: subnota(9.0) for criterio in CRITERIOS_DEL_MODELO}

    evaluacion = calcular_evaluacion(ficha(subnotas=subnotas), criterios)

    assert evaluacion.cobertura == pytest.approx(0.65)
    assert evaluacion.banda == criterios.bandas[0][1]


# --- Confianza global (S3) ---------------------------------------------------


@pytest.mark.parametrize(
    ("verificados", "cobertura_esperada", "confianza"),
    [
        (CRITERIOS_DEL_MODELO, 0.50, "Media"),
        (("madurez_datos_y_stack", "reputacion_y_conflictos"), 0.35, "Baja"),
        (("madurez_datos_y_stack",), 0.25, "Baja"),
    ],
)
def test_la_confianza_global_sale_de_la_cobertura(
    criterios: Criterios,
    verificados: tuple[str, ...],
    cobertura_esperada: float,
    confianza: str,
) -> None:
    subnotas = {
        criterio: subnota(6.0 if criterio in verificados else None)
        for criterio in CRITERIOS_DEL_MODELO
    }

    evaluacion = calcular_evaluacion(
        ficha(
            modalidad="No verificado",
            distancia="No verificado",
            tipo_modalidad="no_verificado",
            tipo_distancia="no_verificado",
            subnotas=subnotas,
        ),
        criterios,
    )

    assert evaluacion.cobertura == pytest.approx(cobertura_esperada)
    assert evaluacion.confianza_global == confianza


# --- Matriz de desplazamiento (S4) ------------------------------------------


@pytest.mark.parametrize(
    ("modalidad", "distancia", "esperado"),
    [
        ("Presencial", 20, 8),
        ("Presencial", 30, 7),
        ("Presencial", 45, 4),
        ("Híbrido", 20, 9),
        ("Híbrido", 30, 8),
        ("Híbrido", 45, 6),
        ("Remoto", 20, 10),
        ("Remoto", 45, 10),
    ],
)
def test_la_matriz_de_desplazamiento_en_sus_tres_columnas(
    criterios: Criterios, modalidad: str, distancia: int, esperado: int
) -> None:
    assert carga_desplazamiento(modalidad, distancia, criterios) == esperado


def test_el_extranjero_no_depende_de_la_distancia(criterios: Criterios) -> None:
    assert (
        carga_desplazamiento("Extranjero", None, criterios)
        == criterios.desplazamiento_extranjero
    )


def test_una_distancia_fuera_de_rango_no_puntua(criterios: Criterios) -> None:
    assert criterios.desplazamiento_fuera_de_rango == 50
    assert carga_desplazamiento("Presencial", 60, criterios) is None


def test_sin_modalidad_o_sin_distancia_no_puntua(criterios: Criterios) -> None:
    assert carga_desplazamiento(None, 30, criterios) is None
    assert carga_desplazamiento("Híbrido", None, criterios) is None
    assert carga_desplazamiento("Teletrabajo parcial", 30, criterios) is None


def test_la_matriz_sale_de_la_configuracion(criterios: Criterios) -> None:
    matriz = dict(criterios.desplazamiento_matriz)
    matriz["Remoto"] = (7, 7, 7)
    cambiados = dataclasses.replace(criterios, desplazamiento_matriz=matriz)

    assert carga_desplazamiento("Remoto", 45, cambiados) == 7


def test_los_cortes_de_los_tramos_salen_de_la_configuracion(
    criterios: Criterios,
) -> None:
    # Los cortes no están escritos en el código: si el YAML dice otros, mandan
    # ellos. Con [10, 20] una distancia de 15 cae en la segunda columna.
    assert criterios.desplazamiento_cortes == (25, 40)
    otros = dataclasses.replace(criterios, desplazamiento_cortes=(10, 20))

    assert carga_desplazamiento("Presencial", 15, otros) == criterios.desplazamiento_matriz[
        "Presencial"
    ][1]
    assert carga_desplazamiento("Presencial", 15, criterios) == criterios.desplazamiento_matriz[
        "Presencial"
    ][0]


# --- Renormalización (S3) ----------------------------------------------------


def test_renormaliza_sobre_los_criterios_verificados(criterios: Criterios) -> None:
    subnotas = {
        "madurez_datos_y_stack": subnota(8.0),
        "reputacion_y_conflictos": subnota(no_verificado=True),
        "salud_financiera": subnota(6.0),
    }

    evaluacion = calcular_evaluacion(
        ficha(
            modalidad="No verificado",
            distancia="No verificado",
            tipo_modalidad="no_verificado",
            tipo_distancia="no_verificado",
            subnotas=subnotas,
        ),
        criterios,
    )

    # (25*8 + 15*6) / 40 = 7,25; cobertura 0,40 (< 0,45 y < 3 criterios) -> Reserva.
    assert evaluacion.nota_encaje == pytest.approx(7.25)
    assert evaluacion.cobertura == pytest.approx(0.40)
    assert evaluacion.banda == "Reserva"
    assert detalle(evaluacion, "reputacion_y_conflictos").cuenta is False
    assert detalle(evaluacion, "reputacion_y_conflictos").motivo


def test_una_subnota_sin_evidencia_no_cuenta(criterios: Criterios) -> None:
    subnotas = {
        "madurez_datos_y_stack": subnota(8.0),
        "reputacion_y_conflictos": {"nota": 9.0, "evidencia": ""},
        "salud_financiera": subnota(6.0),
    }

    evaluacion = calcular_evaluacion(
        ficha(
            modalidad="No verificado",
            distancia="No verificado",
            tipo_modalidad="no_verificado",
            tipo_distancia="no_verificado",
            subnotas=subnotas,
        ),
        criterios,
    )

    assert detalle(evaluacion, "reputacion_y_conflictos").cuenta is False
    assert evaluacion.cobertura == pytest.approx(0.40)


def test_el_desplazamiento_entra_con_su_peso_cuando_esta_verificado(
    criterios: Criterios,
) -> None:
    subnotas = {criterio: subnota(5.0) for criterio in CRITERIOS_DEL_MODELO}

    evaluacion = calcular_evaluacion(ficha(modalidad="Remoto", distancia=45, subnotas=subnotas), criterios)

    # (25*5 + 10*5 + 15*5 + 15*10) / 65 = 6,15
    assert evaluacion.nota_encaje == pytest.approx(6.15)
    assert evaluacion.cobertura == pytest.approx(0.65)
    assert detalle(evaluacion, "carga_desplazamiento").nota == 10


def test_la_distancia_de_la_mejor_oferta_puntua_el_desplazamiento(
    criterios: Criterios,
) -> None:
    """La ficha nunca trae la distancia (el modelo no la rellena): sin el dato
    de la oferta, `carga_desplazamiento` no contaba nunca (medido el
    2026-11-18: 0 de 575 evaluaciones)."""
    subnotas = {criterio: subnota(5.0) for criterio in CRITERIOS_DEL_MODELO}

    evaluacion = calcular_evaluacion(
        ficha(
            distancia="No verificado",
            tipo_distancia="no_verificado",
            subnotas=subnotas,
        ),
        criterios,
        distancia_oferta_min=30,
    )

    # Híbrido con 30 min: nota 8. (25*5 + 10*5 + 15*5 + 15*8) / 65 = 5,69.
    assert evaluacion.nota_encaje == pytest.approx(5.69)
    assert evaluacion.cobertura == pytest.approx(0.65)
    assert detalle(evaluacion, "carga_desplazamiento").nota == 8  # Híbrido, 26-40 min


def test_la_distancia_de_la_ficha_gana_a_la_de_la_oferta(
    criterios: Criterios,
) -> None:
    subnotas = {criterio: subnota(5.0) for criterio in CRITERIOS_DEL_MODELO}

    evaluacion = calcular_evaluacion(
        ficha(distancia=30, subnotas=subnotas),
        criterios,
        distancia_oferta_min=45,
    )

    # Híbrido con 30 min: nota 8, no la 6 de los 45 min de la oferta.
    assert detalle(evaluacion, "carga_desplazamiento").nota == 8


def test_una_distancia_de_oferta_fuera_de_rango_no_cuenta(
    criterios: Criterios,
) -> None:
    subnotas = {criterio: subnota(5.0) for criterio in CRITERIOS_DEL_MODELO}

    evaluacion = calcular_evaluacion(
        ficha(
            distancia="No verificado",
            tipo_distancia="no_verificado",
            subnotas=subnotas,
        ),
        criterios,
        distancia_oferta_min=600,
    )

    assert detalle(evaluacion, "carga_desplazamiento").cuenta is False
    assert "mejor oferta" in (detalle(evaluacion, "carga_desplazamiento").motivo or "")
    assert evaluacion.cobertura == pytest.approx(0.50)


def test_sin_distancia_de_oferta_el_comportamiento_es_el_de_antes(
    criterios: Criterios,
) -> None:
    subnotas = {criterio: subnota(5.0) for criterio in CRITERIOS_DEL_MODELO}

    evaluacion = calcular_evaluacion(
        ficha(
            distancia="No verificado",
            tipo_distancia="no_verificado",
            subnotas=subnotas,
        ),
        criterios,
    )

    assert detalle(evaluacion, "carga_desplazamiento").cuenta is False
    assert evaluacion.cobertura == pytest.approx(0.50)


def test_las_subnotas_pasadas_por_parametro_ganan_a_las_de_la_ficha(
    criterios: Criterios,
) -> None:
    subnotas = {criterio: subnota(2.0) for criterio in CRITERIOS_DEL_MODELO}

    evaluacion = calcular_evaluacion(
        ficha(subnotas={criterio: subnota(9.0) for criterio in CRITERIOS_DEL_MODELO}),
        criterios,
        subnotas=subnotas,
    )

    assert detalle(evaluacion, "madurez_datos_y_stack").nota == 2.0


def test_repetir_el_calculo_da_exactamente_lo_mismo(criterios: Criterios) -> None:
    la_ficha = ficha()

    primera = calcular_evaluacion(la_ficha, criterios)
    segunda = calcular_evaluacion(la_ficha, criterios)

    assert primera == segunda


# --- Desempate por cobertura (S3) -------------------------------------------


def evaluacion_suelta(nota: float, cobertura: float) -> Evaluacion:
    """Evaluación mínima para probar el orden, sin pasar por la ficha."""
    return Evaluacion(
        nota_encaje=nota,
        cobertura=cobertura,
        confianza_global="Media",
        banda="Candidatar",
        excluida=False,
        criterios=(),
    )


def test_a_menos_de_0_3_gana_la_de_mayor_cobertura() -> None:
    floja = evaluacion_suelta(7.0, 0.60)
    solida = evaluacion_suelta(6.8, 1.00)

    assert ordenar_evaluaciones([floja, solida]) == [solida, floja]


def test_con_0_3_o_mas_de_diferencia_manda_la_nota() -> None:
    alta = evaluacion_suelta(7.0, 0.35)
    baja = evaluacion_suelta(6.6, 1.00)

    assert ordenar_evaluaciones([baja, alta]) == [alta, baja]


def test_el_margen_de_desempate_sale_de_la_configuracion() -> None:
    from opus_auspex.config import cargar_criterios as cargar

    assert cargar().desempate_margen == 0.3
    # Con un margen de 0,5 las dos quedan empatadas y gana la de más cobertura.
    floja = evaluacion_suelta(7.0, 0.60)
    solida = evaluacion_suelta(6.8, 1.00)

    assert ordenar_evaluaciones([floja, solida]) == [solida, floja]
    assert ordenar_evaluaciones([floja, solida], margen=0.1) == [floja, solida]


def test_el_orden_es_estable_y_completo() -> None:
    primera = evaluacion_suelta(8.0, 1.00)
    segunda = evaluacion_suelta(7.9, 0.85)
    tercera = evaluacion_suelta(5.0, 1.00)

    assert ordenar_evaluaciones([tercera, segunda, primera]) == [primera, segunda, tercera]
