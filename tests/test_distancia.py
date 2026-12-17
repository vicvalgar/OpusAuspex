"""Pruebas de la distancia desde la ubicación de origen (S3 y S4).

La tabla de tiempos vive en `config/criterios.yaml`, en
`desplazamiento.tiempos_por_zona`: aquí no hay ni un minuto escrito en el código
de producción. Sin red y sin API de rutas, porque la tabla es una decisión
explícita: predecible, gratis y sin dependencias.

Los valores que se afirman en las pruebas son los del YAML (como en
`test_config.py`, que también fija los del archivo real). Cuando una prueba
necesita otros cortes los cambia con `dataclasses.replace`, nunca con un número
metido en el código de producción.
"""

from __future__ import annotations

import dataclasses

import pytest

from opus_auspex.config import Criterios, cargar_criterios
from opus_auspex.ofertas.distancia import (
    MARCA_DENTRO,
    MARCA_EXTRANJERO,
    MARCA_FUERA_DE_RANGO,
    MARCA_LIMITE,
    MARCA_SIN_VERIFICAR,
    esta_en_ambito,
    marca_distancia,
    medir_distancia,
    minutos_hasta_zona,
    provincia_conocida,
)


@pytest.fixture()
def criterios() -> Criterios:
    return cargar_criterios()


# --- La tabla de tiempos (S3) ------------------------------------------------


def test_la_tabla_trae_las_zonas_que_pide_el_plan(criterios: Criterios) -> None:
    """Las seis zonas de docs/04 Fase 4, más las que añade knowledge/01."""
    zonas = {zona.zona for zona in criterios.desplazamiento_tiempos}

    exigidas = ("Madrid", "Barcelona", "Valencia", "Sevilla", "Málaga", "Vizcaya", "Zaragoza")
    for exigida in exigidas:
        assert any(exigida.lower() in zona.lower() for zona in zonas), (
            f"Falta la zona {exigida!r} en desplazamiento.tiempos_por_zona: {sorted(zonas)}"
        )


def test_cada_zona_de_la_tabla_devuelve_sus_minutos(criterios: Criterios) -> None:
    """El nombre de la zona y todos sus alias llevan a los mismos minutos."""
    assert criterios.desplazamiento_tiempos, "la tabla de tiempos no puede estar vacía"

    for zona in criterios.desplazamiento_tiempos:
        assert minutos_hasta_zona(zona.zona, criterios=criterios) == zona.minutos
        for alias in zona.alias:
            assert minutos_hasta_zona(alias, criterios=criterios) == zona.minutos


def test_las_zonas_habituales_tienen_los_minutos_esperados(criterios: Criterios) -> None:
    """Los minutos de las zonas por defecto, tal y como están en el YAML."""
    assert minutos_hasta_zona("Madrid", criterios=criterios) == 20
    assert minutos_hasta_zona("Barcelona", criterios=criterios) == 25
    assert minutos_hasta_zona("Sevilla", criterios=criterios) == 20
    assert minutos_hasta_zona("Aranjuez", criterios=criterios) == 55


def test_un_alias_con_tilde_y_mayusculas_casa(criterios: Criterios) -> None:
    esperado = minutos_hasta_zona("Madrid", criterios=criterios)

    assert minutos_hasta_zona("MADRID", criterios=criterios) == esperado
    assert minutos_hasta_zona("madrid", criterios=criterios) == esperado
    assert minutos_hasta_zona("  Madrid  ", criterios=criterios) == esperado


def test_una_localidad_compuesta_usa_el_municipio_no_la_provincia(
    criterios: Criterios,
) -> None:
    """«Getafe, Madrid» se mide por el municipio conocido antes que por la provincia."""
    assert minutos_hasta_zona("Getafe, Madrid", criterios=criterios) == 20
    assert minutos_hasta_zona("Alcalá de Henares, Madrid", criterios=criterios) == 45


def test_una_localidad_desconocida_devuelve_none(criterios: Criterios) -> None:
    """Sin dato no hay estimación: no se inventa una distancia."""
    assert minutos_hasta_zona("Ciudad Real", criterios=criterios) is None
    assert minutos_hasta_zona("", criterios=criterios) is None
    assert minutos_hasta_zona("Narnia", criterios=criterios) is None


# --- Las marcas (S4) ---------------------------------------------------------


@pytest.mark.parametrize(
    ("minutos", "esperada"),
    [
        (10, MARCA_DENTRO),
        (25, MARCA_DENTRO),
        (40, MARCA_DENTRO),  # frontera: 40 todavía es Dentro
        (41, MARCA_LIMITE),  # frontera: 41 ya es Límite
        (45, MARCA_LIMITE),
        (50, MARCA_LIMITE),  # frontera: 50 todavía es Límite
        (51, MARCA_FUERA_DE_RANGO),  # frontera: 51 queda fuera
        (60, MARCA_FUERA_DE_RANGO),
    ],
)
def test_marca_distancia_en_los_tres_tramos_y_en_las_fronteras(
    minutos: int, esperada: str, criterios: Criterios
) -> None:
    assert marca_distancia(minutos, criterios=criterios) == esperada


def test_sin_minutos_la_marca_es_sin_verificar(criterios: Criterios) -> None:
    assert marca_distancia(None, criterios=criterios) == MARCA_SIN_VERIFICAR


def test_los_cortes_salen_de_la_configuracion(criterios: Criterios) -> None:
    """Con otros cortes en el YAML, las marcas cambian sin tocar el código."""
    otros = dataclasses.replace(
        criterios,
        desplazamiento_cortes=(10, 20),
        desplazamiento_fuera_de_rango=30,
    )

    assert marca_distancia(20, criterios=otros) == MARCA_DENTRO
    assert marca_distancia(21, criterios=otros) == MARCA_LIMITE
    assert marca_distancia(30, criterios=otros) == MARCA_LIMITE
    assert marca_distancia(31, criterios=otros) == MARCA_FUERA_DE_RANGO


def test_minutos_negativos_son_un_error_de_programa(criterios: Criterios) -> None:
    with pytest.raises(ValueError, match="negativ"):
        marca_distancia(-1, criterios=criterios)


# --- Extranjero --------------------------------------------------------------


def test_extranjero_no_mide_distancia(criterios: Criterios) -> None:
    """knowledge/02: en el extranjero la distancia no aplica y puntúa 10."""
    medicion = medir_distancia("Lisboa", "Extranjero", criterios=criterios)

    assert medicion.minutos is None
    assert medicion.marca == MARCA_EXTRANJERO
    assert medicion.zona is None


def test_extranjero_no_mira_la_localidad_aunque_sea_conocida(
    criterios: Criterios,
) -> None:
    """Aunque la localidad esté en la tabla, Extranjero no mide distancia."""
    medicion = medir_distancia("Madrid", "Extranjero", criterios=criterios)

    assert medicion.minutos is None
    assert medicion.marca == MARCA_EXTRANJERO


def test_una_oferta_normal_mide_su_distancia(criterios: Criterios) -> None:
    medicion = medir_distancia("Madrid", "Presencial", criterios=criterios)

    assert medicion.minutos == 20
    assert medicion.marca == MARCA_DENTRO
    assert medicion.zona == "Madrid"


def test_sin_localidad_reconocida_la_marca_queda_sin_verificar(
    criterios: Criterios,
) -> None:
    medicion = medir_distancia("Ciudad Real", "Presencial", criterios=criterios)

    assert medicion.minutos is None
    assert medicion.marca == MARCA_SIN_VERIFICAR
    assert medicion.zona is None


# --- Alcance geográfico (S5) -------------------------------------------------
#
# Reconocer una provincia es distinto de medirla: "Almería" es una provincia
# conocida y no tiene minutos en la tabla. Saber lo primero permite descartar
# con motivo; lo segundo, no inventar una distancia.


def test_una_provincia_conocida_se_reconoce_sin_tildes_ni_mayusculas(
    criterios: Criterios,
) -> None:
    assert provincia_conocida("Almería", criterios=criterios) == "Almería"
    assert provincia_conocida("ALMERIA", criterios=criterios) == "Almería"
    assert provincia_conocida("  almería  ", criterios=criterios) == "Almería"
    assert provincia_conocida("Málaga", criterios=criterios) == "Málaga"


def test_una_localidad_que_no_es_provincia_no_se_reconoce(
    criterios: Criterios,
) -> None:
    """Utrera es un municipio, no una provincia: no se confunde con una."""
    assert provincia_conocida("Utrera", criterios=criterios) is None
    assert provincia_conocida("Narnia", criterios=criterios) is None
    assert provincia_conocida("", criterios=criterios) is None
    assert provincia_conocida(None, criterios=criterios) is None


def test_una_localidad_compuesta_reconoce_su_provincia(criterios: Criterios) -> None:
    """«Roquetas de Mar, Almería» está en Almería aunque el municipio no se sepa."""
    assert provincia_conocida("Roquetas de Mar, Almería", criterios=criterios) == "Almería"
    assert provincia_conocida("Madrid, España", criterios=criterios) == "Madrid"


def test_el_ambito_es_la_decision_del_usuario(criterios: Criterios) -> None:
    """El ámbito por defecto son los grandes polos tech de España."""
    for dentro in ("Madrid", "Barcelona", "Valencia", "Sevilla", "Málaga", "Vizcaya", "Zaragoza"):
        assert esta_en_ambito(dentro, criterios=criterios), dentro
    assert not esta_en_ambito("Almería", criterios=criterios)
    assert not esta_en_ambito("Cáceres", criterios=criterios)
    assert not esta_en_ambito(None, criterios=criterios)


def test_el_ambito_no_distingue_tildes_ni_mayusculas(criterios: Criterios) -> None:
    assert esta_en_ambito("MALAGA", criterios=criterios)
    assert esta_en_ambito("málaga", criterios=criterios)


def test_una_provincia_del_ambito_puede_no_tener_minutos(criterios: Criterios) -> None:
    """Estar en el ámbito y tener tiempo medido son dos cosas distintas."""
    sin_zaragoza = dataclasses.replace(
        criterios,
        desplazamiento_tiempos=tuple(
            zona for zona in criterios.desplazamiento_tiempos if zona.zona != "Zaragoza"
        ),
    )

    assert provincia_conocida("Zaragoza", criterios=sin_zaragoza) == "Zaragoza"
    assert esta_en_ambito("Zaragoza", criterios=sin_zaragoza)
    assert minutos_hasta_zona("Zaragoza", criterios=sin_zaragoza) is None


def test_multisede_con_sevilla_prioriza_la_sede_en_ambito_y_su_tiempo(
    criterios: Criterios,
) -> None:
    """Si una oferta lista muchas ciudades separadas por `;`, prioriza Sevilla/ámbito."""
    varias = "A Coruna, Spain; Alicante, Spain; Sevilla, Spain; Valencia, Spain"

    assert provincia_conocida(varias, criterios=criterios) == "Sevilla"
    assert esta_en_ambito(provincia_conocida(varias, criterios=criterios), criterios=criterios)
    assert minutos_hasta_zona(varias, criterios=criterios) == 20
