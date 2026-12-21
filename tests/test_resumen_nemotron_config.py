"""Pruebas de configuración por entorno para `resumen_nemotron`."""

from __future__ import annotations

import pytest

from opus_auspex.agente import resumen_nemotron


def test_configuracion_local_usa_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resumen_nemotron, "leer_env", lambda: {})

    url_base, modelo = resumen_nemotron.configuracion_local()

    assert url_base == resumen_nemotron.OLLAMA_BASE_URL
    assert modelo == resumen_nemotron.MODELO_NEMOTRON


def test_configuracion_local_lee_variables_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        resumen_nemotron,
        "leer_env",
        lambda: {
            "LOCAL_LLM_BASE_URL": "http://127.0.0.1:1234/",
            "LOCAL_LLM_MODEL": "gemma-3-4b",
        },
    )

    url_base, modelo = resumen_nemotron.configuracion_local()

    assert url_base == "http://127.0.0.1:1234"
    assert modelo == "gemma-3-4b"
