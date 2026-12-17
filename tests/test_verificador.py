"""Pruebas del verificador en código (S1 y S7).

El verificador comprueba tres cosas por cada fuente de un dato `confirmado` o
`estimacion`, en este orden: el dominio está en la allowlist, la URL responde y
la cita aparece **entera** en el texto descargado. Si algo falla, el dato se
degrada a `no_verificado` con `fuentes = []`; no se borra la ficha.

Todo sin red cuando se pasa `textos_por_url`; con `respx` y una base temporal
cuando se prueba una URL que no responde. La ficha de partida es la ficticia del
repositorio, que es el ejemplo de referencia del proyecto.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from opus_auspex.agente.verificador import (
    COMPROBACION_CITA,
    COMPROBACION_DOMINIO,
    COMPROBACION_URL,
    verificar_ficha,
)
from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.datos.db import preparar

RAIZ = Path(__file__).resolve().parents[1]

#: Dominio de la ficha ficticia: no está en la allowlist de `config/fuentes.yaml`.
DOMINIO_FICTICIO = "ejemplo.invalid"


def ficha_ficticia() -> dict[str, Any]:
    """Copia de la ficha de ejemplo, para poder estropearla sin tocar el archivo."""
    return json.loads(
        (RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8")
    )


def textos_de_la_ficha(ficha: dict[str, Any]) -> dict[str, str]:
    """Texto descargado verosímil de cada URL citada: lleva todas sus citas."""
    citas_por_url: dict[str, list[str]] = {}
    for dato in ficha["datos"].values():
        for fuente in dato["fuentes"]:
            citas_por_url.setdefault(fuente["url"], []).append(fuente["cita"])
    return {
        url: "Texto de relleno de la página. " + " ".join(citas) + " Fin del texto."
        for url, citas in citas_por_url.items()
    }


def textos_sin(ficha: dict[str, Any], url: str) -> dict[str, str]:
    """Textos de la ficha dejando fuera una URL: esa se leerá de la red."""
    textos = textos_de_la_ficha(ficha)
    textos.pop(url, None)
    return textos


def politica_con(*dominios: str) -> Politica:
    """Política de descarga real ampliada con los dominios que necesita la prueba."""
    base = cargar_fuentes()
    return dataclasses.replace(
        base, dominios_permitidos=base.dominios_permitidos | frozenset(dominios)
    )


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


def campo(informe: Any, nombre: str) -> Any:
    """Entrada del informe para un campo concreto."""
    for entrada in informe.campos:
        if entrada.campo == nombre:
            return entrada
    raise AssertionError(f"El informe no habla del campo {nombre!r}: {informe.campos}")


# --- Cita presente, ausente y parcial (S7) -----------------------------------


def test_una_cita_presente_en_el_texto_conserva_el_dato(
    conexion: sqlite3.Connection,
) -> None:
    ficha = ficha_ficticia()

    informe = verificar_ficha(
        ficha,
        politica=politica_con(DOMINIO_FICTICIO),
        conexion=conexion,
        textos_por_url=textos_de_la_ficha(ficha),
    )

    sector = informe.ficha["datos"]["sector"]
    assert sector["tipo"] == "confirmado"
    assert sector["valor"] == "Logística"
    assert len(sector["fuentes"]) == 1
    assert campo(informe, "sector").sobrevive
    assert not informe.degradados


def test_no_toca_la_red_si_se_pasa_el_texto_descargado(
    conexion: sqlite3.Connection,
) -> None:
    ficha = ficha_ficticia()

    with respx.mock(assert_all_called=False) as router:
        verificar_ficha(
            ficha,
            politica=politica_con(DOMINIO_FICTICIO),
            conexion=conexion,
            textos_por_url=textos_de_la_ficha(ficha),
        )

        assert router.calls.call_count == 0


def test_una_cita_ausente_degrada_el_dato_a_no_verificado(
    conexion: sqlite3.Connection,
) -> None:
    ficha = ficha_ficticia()
    url = ficha["datos"]["sector"]["fuentes"][0]["url"]
    textos = textos_de_la_ficha(ficha)
    textos[url] = "Esta página habla de otra cosa y no contiene la cita."

    informe = verificar_ficha(
        ficha,
        politica=politica_con(DOMINIO_FICTICIO),
        conexion=conexion,
        textos_por_url=textos,
    )

    sector = informe.ficha["datos"]["sector"]
    assert sector["tipo"] == "no_verificado"
    assert sector["valor"] == "No verificado"
    assert sector["confianza"] == "Baja"
    assert sector["fuentes"] == []
    entrada = campo(informe, "sector")
    assert not entrada.sobrevive
    assert entrada.comprobacion == COMPROBACION_CITA
    assert entrada.url == url


def test_una_cita_parcial_no_vale(conexion: sqlite3.Connection) -> None:
    ficha = ficha_ficticia()
    fuente = ficha["datos"]["sector"]["fuentes"][0]
    url = fuente["url"]
    # Solo la primera mitad de la cita: está en el texto, pero no entera.
    mitad = fuente["cita"][: len(fuente["cita"]) // 2]
    textos = textos_de_la_ficha(ficha)
    textos[url] = f"Portada de la empresa. {mitad}"

    informe = verificar_ficha(
        ficha,
        politica=politica_con(DOMINIO_FICTICIO),
        conexion=conexion,
        textos_por_url=textos,
    )

    assert informe.ficha["datos"]["sector"]["tipo"] == "no_verificado"
    assert campo(informe, "sector").comprobacion == COMPROBACION_CITA


def test_la_cita_se_compara_normalizando_espacios_y_puntuacion(
    conexion: sqlite3.Connection,
) -> None:
    ficha = ficha_ficticia()
    fuente = ficha["datos"]["modalidad"]["fuentes"][0]
    url = fuente["url"]
    textos = textos_de_la_ficha(ficha)
    # La página parte la cita en líneas y cambia la puntuación.
    textos[url] = (
        "Oferta publicada.\n  Modelo híbrido:  tres días en el centro de operaciones,"
        " y dos días en remoto  \n"
    )

    informe = verificar_ficha(
        ficha,
        politica=politica_con(DOMINIO_FICTICIO),
        conexion=conexion,
        textos_por_url=textos,
    )

    assert campo(informe, "modalidad").sobrevive
    assert informe.ficha["datos"]["modalidad"]["tipo"] == "confirmado"


# --- Allowlist y URL viva ----------------------------------------------------


def test_un_dominio_fuera_de_la_allowlist_degrada_aunque_haya_texto(
    conexion: sqlite3.Connection,
) -> None:
    ficha = ficha_ficticia()

    with respx.mock(assert_all_called=False) as router:
        informe = verificar_ficha(
            ficha,
            politica=cargar_fuentes(),  # ejemplo.invalid no está permitido
            conexion=conexion,
            textos_por_url=textos_de_la_ficha(ficha),
        )

        assert router.calls.call_count == 0

    assert campo(informe, "sector").comprobacion == COMPROBACION_DOMINIO
    assert informe.ficha["datos"]["sector"]["fuentes"] == []
    assert len(informe.degradados) == len(informe.campos)


def test_una_url_que_no_responde_degrada_el_dato(
    conexion: sqlite3.Connection,
) -> None:
    ficha = ficha_ficticia()
    url = ficha["datos"]["sector"]["fuentes"][0]["url"]

    with respx.mock(assert_all_called=False) as router:
        router.get(f"https://{DOMINIO_FICTICIO}/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
        )
        router.get(url).mock(return_value=httpx.Response(404))

        informe = verificar_ficha(
            ficha,
            politica=politica_con(DOMINIO_FICTICIO),
            conexion=conexion,
            textos_por_url=textos_sin(ficha, url),
        )

    entrada = campo(informe, "sector")
    assert not entrada.sobrevive
    assert entrada.comprobacion == COMPROBACION_URL
    assert entrada.url == url
    assert informe.ficha["datos"]["sector"]["tipo"] == "no_verificado"
    # El resto de la ficha sobrevive: se degrada el dato, no la ficha.
    assert informe.ficha["datos"]["sede_local"]["tipo"] == "confirmado"


# --- Informe y no mutación ---------------------------------------------------


def test_el_informe_nombra_la_comprobacion_y_la_url_que_fallo(
    conexion: sqlite3.Connection,
) -> None:
    ficha = ficha_ficticia()
    url = ficha["datos"]["n_empleados"]["fuentes"][0]["url"]
    textos = textos_de_la_ficha(ficha)
    textos[url] = "La página no trae la cifra de plantilla."

    informe = verificar_ficha(
        ficha,
        politica=politica_con(DOMINIO_FICTICIO),
        conexion=conexion,
        textos_por_url=textos,
    )

    entrada = campo(informe, "n_empleados")
    assert entrada.comprobacion == COMPROBACION_CITA
    assert entrada.url == url
    assert entrada.motivo and "cita" in entrada.motivo.lower()
    assert url in entrada.motivo


def test_la_ficha_original_no_se_muta(conexion: sqlite3.Connection) -> None:
    ficha = ficha_ficticia()
    original = copy.deepcopy(ficha)
    textos = textos_de_la_ficha(ficha)
    textos[ficha["datos"]["sector"]["fuentes"][0]["url"]] = "Nada que ver."

    informe = verificar_ficha(
        ficha,
        politica=politica_con(DOMINIO_FICTICIO),
        conexion=conexion,
        textos_por_url=textos,
    )

    assert ficha == original
    assert informe.ficha is not ficha
    assert informe.ficha["datos"]["sector"]["tipo"] == "no_verificado"


def test_repetir_la_verificacion_da_el_mismo_informe(
    conexion: sqlite3.Connection,
) -> None:
    ficha = ficha_ficticia()
    textos = textos_de_la_ficha(ficha)

    primera = verificar_ficha(
        ficha,
        politica=politica_con(DOMINIO_FICTICIO),
        conexion=conexion,
        textos_por_url=textos,
    )
    segunda = verificar_ficha(
        ficha,
        politica=politica_con(DOMINIO_FICTICIO),
        conexion=conexion,
        textos_por_url=textos,
    )

    assert primera == segunda


def test_un_dato_ya_no_verificado_no_se_revisa_ni_se_informa(
    conexion: sqlite3.Connection,
) -> None:
    ficha = ficha_ficticia()

    informe = verificar_ficha(
        ficha,
        politica=politica_con(DOMINIO_FICTICIO),
        conexion=conexion,
        textos_por_url=textos_de_la_ficha(ficha),
    )

    assert "practicas_programa" not in {entrada.campo for entrada in informe.campos}
    assert informe.ficha["datos"]["practicas_programa"] == ficha["datos"]["practicas_programa"]


def test_un_confirmado_sin_fuentes_se_degrada(conexion: sqlite3.Connection) -> None:
    ficha = ficha_ficticia()
    ficha["datos"]["sector"]["fuentes"] = []

    informe = verificar_ficha(
        ficha,
        politica=politica_con(DOMINIO_FICTICIO),
        conexion=conexion,
        textos_por_url=textos_de_la_ficha(ficha),
    )

    entrada = campo(informe, "sector")
    assert not entrada.sobrevive
    assert informe.ficha["datos"]["sector"]["tipo"] == "no_verificado"
