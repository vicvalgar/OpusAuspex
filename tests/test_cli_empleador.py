"""Pruebas del comando `opus-auspex empleador` (T4).

El comando extrae el empleador real de las ofertas **útiles** que todavía no lo
tienen, con una llamada al modelo por oferta, y dice cuántas procesó, cuántas
dieron empleador, cuántas quedaron en `No verificado` y cuánto costó.

Sin red (el cliente del modelo se sustituye por uno que apunta a `respx`) y con
una base temporal: ninguna prueba toca `data/` ni `data/agente.sqlite`.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import respx

from opus_auspex import cli
from opus_auspex.agente.modelo import ClienteModelo, ErrorModelo
from opus_auspex.datos.db import conectar, preparar
from opus_auspex.ofertas.guardar import guardar_ofertas

BASE = "https://mistral.example/v1"
URL_COMPLETIONS = f"{BASE}/chat/completions"
MODELO = "mistral-small-latest"

TEXTO = (
    "Prácticas en el equipo de datos de Acme Analítica, S.L. "
    "Buscamos una persona en prácticas para construir dashboards en Power BI."
)
CITA = "Prácticas en el equipo de datos de Acme Analítica, S.L."


def cliente() -> ClienteModelo:
    return ClienteModelo(
        api_key="clave-de-prueba",
        base_url=BASE,
        modelo=MODELO,
        prompt_sistema="# prompt de prueba\n",
    )


def respuesta_chat(contenido: str, *, entrada: int = 1000, salida: int = 40) -> dict[str, Any]:
    return {
        "choices": [{"message": {"role": "assistant", "content": contenido}}],
        "usage": {"prompt_tokens": entrada, "completion_tokens": salida},
    }


def json_empleador(empleador: str, cita: str) -> str:
    return json.dumps({"empleador": empleador, "cita": cita}, ensure_ascii=False)


@pytest.fixture()
def entorno(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Aísla el comando de la red del modelo y de la base real."""
    monkeypatch.setattr(cli, "abrir_base", lambda: preparar(tmp_path / "test.sqlite"))
    monkeypatch.setattr(cli, "cliente_modelo", cliente)
    return tmp_path


def oferta(url: str, **cambios: object) -> dict[str, object]:
    datos: dict[str, object] = {
        "titulo": "Prácticas de datos",
        "empresa": "Digital Talent Agency",
        "url": url,
        "ciudad": "Sevilla",
        "ubicacion": "Sevilla",
        "modalidad": "Presencial",
        "estado": "Activa",
        "descripcion": TEXTO,
        "tipo_titulo": "Válido",
        "distancia_min": 20,
    }
    datos.update(cambios)
    return datos


def guardar(entorno: Path, *ofertas: dict[str, object]) -> None:
    conexion = preparar(entorno / "test.sqlite")
    try:
        guardar_ofertas(list(ofertas), conexion=conexion)
    finally:
        conexion.close()


def filas(entorno: Path, tabla: str) -> list[sqlite3.Row]:
    conexion = conectar(entorno / "test.sqlite")
    try:
        return list(conexion.execute(f"SELECT * FROM {tabla}"))
    finally:
        conexion.close()


@respx.mock
def test_extrae_el_empleador_y_lo_cuenta(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    guardar(entorno, oferta("https://www.tecnoempleo.com/oferta/1"))
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json_empleador("Acme Analítica, S.L.", CITA))
        )
    )

    codigo = cli.main(["empleador"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Acme Analítica, S.L." in salida
    assert "Procesadas: 1" in salida
    assert "Con empleador: 1" in salida
    assert "No verificado: 0" in salida
    assert "Coste total:" in salida
    assert "EUR" in salida
    assert filas(entorno, "ofertas")[0]["empleador"] == "Acme Analítica, S.L."


@respx.mock
def test_cuenta_las_que_quedan_en_no_verificado(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    guardar(entorno, oferta("https://www.tecnoempleo.com/oferta/1"))
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json_empleador("No verificado", ""))
        )
    )

    codigo = cli.main(["empleador"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Con empleador: 0" in salida
    assert "No verificado: 1" in salida
    assert "Motivo:" in salida
    assert filas(entorno, "ofertas")[0]["empleador"] == "No verificado"


@respx.mock
def test_sin_guardar_no_escribe_nada(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    guardar(entorno, oferta("https://www.tecnoempleo.com/oferta/1"))
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json_empleador("Acme Analítica, S.L.", CITA))
        )
    )

    codigo = cli.main(["empleador", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "--sin-guardar" in salida
    assert "Con empleador: 1" in salida
    assert filas(entorno, "ofertas")[0]["empleador"] is None
    assert filas(entorno, "ejecuciones") == []


@respx.mock
def test_sin_ofertas_utiles_lo_dice_y_no_llama_al_modelo(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    guardar(
        entorno,
        oferta("https://www.tecnoempleo.com/oferta/1", tipo_titulo="Descartado"),
    )
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json_empleador("Acme Analítica, S.L.", CITA))
        )
    )

    codigo = cli.main(["empleador"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "No hay ofertas útiles" in salida
    assert ruta.call_count == 0


def test_sin_claves_del_modelo_sale_con_error(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    guardar(entorno, oferta("https://www.tecnoempleo.com/oferta/1"))

    def sin_claves() -> ClienteModelo:
        raise ErrorModelo("Faltan claves en .env para llamar al modelo: LLM_API_KEY")

    monkeypatch.setattr(cli, "cliente_modelo", sin_claves)

    codigo = cli.main(["empleador"])

    error = capsys.readouterr().err
    assert codigo == 1
    assert "LLM_API_KEY" in error
    assert filas(entorno, "ofertas")[0]["empleador"] is None


def test_una_opcion_desconocida_es_un_error_de_argumentos(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    codigo = cli.main(["empleador", "--inventada"])

    error = capsys.readouterr().err
    assert codigo == 2
    assert "--inventada" in error


def test_la_ayuda_documenta_el_comando() -> None:
    assert "empleador" in cli.AYUDA
    assert "--forzar" in cli.AYUDA


@respx.mock
def test_omite_las_ofertas_de_agencia_y_lo_dice(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    guardar(
        entorno,
        oferta("https://www.tecnoempleo.com/oferta/1"),
        oferta("https://www.tecnoempleo.com/oferta/2", publicada_por_agencia=1),
    )
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json_empleador("Acme Analítica, S.L.", CITA))
        )
    )

    codigo = cli.main(["empleador"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Procesadas: 1" in salida
    # Una sola vez: el motivo no se repite en el resumen.
    assert salida.count("omitidas por ser de agencia") == 1
    assert "1 omitidas por ser de agencia" in salida
    assert ruta.call_count == 1


@respx.mock
def test_incluir_agencias_las_procesa(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    guardar(
        entorno,
        oferta("https://www.tecnoempleo.com/oferta/1", publicada_por_agencia=1),
    )
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json_empleador("Acme Analítica, S.L.", CITA))
        )
    )

    codigo = cli.main(["empleador", "--incluir-agencias"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Procesadas: 1" in salida
    assert "omitidas por ser de agencia" not in salida
    assert ruta.call_count == 1


def test_la_ayuda_documenta_incluir_agencias() -> None:
    assert "--incluir-agencias" in cli.AYUDA


@respx.mock
def test_si_todas_son_de_agencia_lo_dice_y_no_llama_al_modelo(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Una pasada que omite todas las ofertas no puede parecer una pasada vacía."""
    guardar(
        entorno,
        oferta("https://www.tecnoempleo.com/oferta/1", publicada_por_agencia=1),
    )
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json_empleador("Acme Analítica, S.L.", CITA))
        )
    )

    codigo = cli.main(["empleador"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "No hay ofertas útiles" in salida
    assert "1 omitidas por ser de agencia" in salida
    assert ruta.call_count == 0
