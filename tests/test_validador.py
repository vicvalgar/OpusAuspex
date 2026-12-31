"""Pruebas del validador de fichas (S7 y S8 de `odd/tasks/fase-1b-bucle-investigador.md`).

Dos capas: el JSON Schema v2 de `schemas/ficha_empresa.schema.json` y las reglas
que un schema no puede expresar, que son las de la cita:

- un dato `confirmado` o `estimacion` sin `cita` no tiene fuente (S8);
- la `cita` tiene que aparecer en el texto descargado de **esa** URL, comparando
  con normalización de espacios y puntuación (el spike demostró que sin
  normalizar se rechazan citas válidas).

El caso que tiene que pasar es la ficha ficticia del repositorio, que es el
ejemplo de referencia del proyecto.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from opus_auspex.agente.validador import cargar_esquema, normalizar, validar_ficha

RAIZ = Path(__file__).resolve().parents[1]


def ficha_ficticia() -> dict[str, Any]:
    """Copia de `data/ejemplo_ficha_FICTICIA.json`, para poder estropearla."""
    return json.loads((RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8"))


def textos_de_la_ficha(ficha: dict[str, Any]) -> dict[str, str]:
    """Texto descargado verosímil para cada URL citada en la ficha.

    Varios datos pueden citar la misma URL, así que el texto de una página lleva
    todas las citas que la ficha le atribuye.
    """
    citas_por_url: dict[str, list[str]] = {}
    for dato in ficha["datos"].values():
        for fuente in dato["fuentes"]:
            citas_por_url.setdefault(fuente["url"], []).append(fuente["cita"])
    return {
        url: "Texto de relleno de la página. " + " ".join(citas) + " Fin del texto."
        for url, citas in citas_por_url.items()
    }


def test_el_esquema_del_repositorio_se_carga() -> None:
    esquema = cargar_esquema()

    assert esquema["title"] == "Ficha de empresa (v2)"
    assert "dato" in esquema["$defs"]


def test_acepta_la_ficha_ficticia_de_ejemplo() -> None:
    assert validar_ficha(ficha_ficticia()) == []


def test_acepta_la_ficha_ficticia_con_los_textos_descargados() -> None:
    ficha = ficha_ficticia()

    assert validar_ficha(ficha, textos_por_url=textos_de_la_ficha(ficha)) == []


def test_rechaza_un_confirmado_sin_cita_nombrando_el_campo() -> None:
    ficha = ficha_ficticia()
    ficha["datos"]["sector"]["tipo"] = "confirmado"
    ficha["datos"]["sector"]["fuentes"] = []

    errores = validar_ficha(ficha)

    assert errores
    assert any("datos.sector" in error and "cita" in error.lower() for error in errores), errores


def test_rechaza_una_estimacion_con_la_cita_vacia() -> None:
    ficha = ficha_ficticia()
    ficha["datos"]["n_empleados"]["tipo"] = "estimacion"
    ficha["datos"]["n_empleados"]["fuentes"][0]["cita"] = "   "

    errores = validar_ficha(ficha)

    assert any(
        "datos.n_empleados" in error and "cita" in error.lower() for error in errores
    ), errores


def test_no_exige_cita_a_un_dato_no_verificado() -> None:
    ficha = ficha_ficticia()

    assert ficha["datos"]["practicas_programa"]["tipo"] == "no_verificado"
    assert ficha["datos"]["practicas_programa"]["fuentes"] == []
    assert validar_ficha(ficha) == []


def test_rechaza_una_cita_que_no_aparece_en_el_texto_descargado() -> None:
    ficha = ficha_ficticia()
    url = ficha["datos"]["sector"]["fuentes"][0]["url"]
    textos = textos_de_la_ficha(ficha)
    textos[url] = "Esta página no contiene la cita que la ficha le atribuye."

    errores = validar_ficha(ficha, textos_por_url=textos)

    assert any(url in error and "cita" in error.lower() for error in errores), errores


def test_acepta_la_misma_cita_con_espacios_y_puntuacion_distintos() -> None:
    ficha = ficha_ficticia()
    fuente = ficha["datos"]["modalidad"]["fuentes"][0]
    url = fuente["url"]
    # La página trae la cita partida en líneas, con comas de más y sin el punto.
    reformateada = (
        "Modelo híbrido:\n   tres días en el centro de operaciones,  "
        "y dos días en remoto"
    )
    textos = textos_de_la_ficha(ficha)
    # El texto de esa URL se rehace sin la cita original: así la prueba demuestra
    # que la comparación normaliza, y no que la cita estaba tal cual en la página.
    otras_citas = [
        otra["cita"]
        for dato in ficha["datos"].values()
        for otra in dato["fuentes"]
        if otra["url"] == url and otra["cita"] != fuente["cita"]
    ]
    textos[url] = " ".join(otras_citas) + " " + reformateada

    assert validar_ficha(ficha, textos_por_url=textos) == []


def test_rechaza_una_cita_de_una_url_sin_texto_descargado() -> None:
    ficha = ficha_ficticia()
    url = ficha["datos"]["sector"]["fuentes"][0]["url"]
    textos = textos_de_la_ficha(ficha)
    del textos[url]

    errores = validar_ficha(ficha, textos_por_url=textos)

    assert any(url in error for error in errores), errores


def test_un_error_de_esquema_nombra_la_ruta_del_campo() -> None:
    ficha = ficha_ficticia()
    del ficha["subnotas"]

    errores = validar_ficha(ficha)

    assert any("subnotas" in error for error in errores), errores


def test_rechaza_un_no_verificado_con_fuentes() -> None:
    ficha = ficha_ficticia()
    ficha["datos"]["practicas_programa"]["fuentes"] = ficha["datos"]["sector"]["fuentes"]

    errores = validar_ficha(ficha)

    assert any("practicas_programa" in error for error in errores), errores


def test_rechaza_algo_que_no_es_un_objeto() -> None:
    assert validar_ficha(["no", "es", "una", "ficha"])  # type: ignore[arg-type]


def test_normalizar_iguala_espacios_y_quita_puntuacion() -> None:
    assert normalizar("Hola,\n  mundo.") == normalizar("hola mundo")
    assert normalizar("Texto  con   espacios") == "texto con espacios"


def test_el_error_de_una_cita_que_no_aparece_dice_cual_es() -> None:
    """Un fallo de cita sin la cita no se puede diagnosticar.

    El mensaje acaba en `ejecuciones.error` y en el log, así que lleva la cita
    recortada: sin ella no hay forma de saber si el modelo parafraseó, citó otra
    página o citó de memoria.
    """
    ficha = ficha_ficticia()
    fuente = ficha["datos"]["sector"]["fuentes"][0]
    url = fuente["url"]
    textos = textos_de_la_ficha(ficha)
    textos[url] = "Esta página no contiene la cita que la ficha le atribuye."

    errores = validar_ficha(ficha, textos_por_url=textos)

    assert any(
        normalizar(fuente["cita"])[:40] in normalizar(error) for error in errores
    ), errores
    assert all(len(error) < 400 for error in errores), errores


def test_rechaza_subnota_no_verificada_con_nota_positiva() -> None:
    ficha = ficha_ficticia()
    ficha["subnotas"]["madurez_datos_y_stack"] = {
        "nota": 2,
        "evidencia": "Microempresa con mención parcial.",
        "no_verificado": True,
    }

    errores = validar_ficha(ficha, comprobar_coherencia_subnotas=True)

    assert any(
        "subnotas.madurez_datos_y_stack" in error and "no_verificado" in error
        for error in errores
    ), errores
    # El valor por defecto mantiene compatibilidad con fichas legacy.
    assert validar_ficha(ficha) == []
