"""Pruebas de la lectura del `.env`."""

from __future__ import annotations

import pytest

from opus_auspex.entorno import CLAVES_OBLIGATORIAS, claves_faltantes, leer_env


def test_lee_claves_ignorando_comentarios_y_lineas_vacias(tmp_path):
    archivo = tmp_path / ".env"
    archivo.write_text(
        "# comentario\n\nLLM_API_KEY=secreto\nSEARCH_PROVIDER = brave \n",
        encoding="utf-8",
    )

    variables = leer_env(archivo)

    assert variables == {"LLM_API_KEY": "secreto", "SEARCH_PROVIDER": "brave"}


def test_quita_comillas_de_valores_entrecomillados(tmp_path):
    archivo = tmp_path / ".env"
    archivo.write_text('LLM_BASE_URL="https://api.ejemplo.com/v1"\n', encoding="utf-8")

    assert leer_env(archivo)["LLM_BASE_URL"] == "https://api.ejemplo.com/v1"


def test_sin_archivo_devuelve_diccionario_vacio(tmp_path):
    assert leer_env(tmp_path / "no-existe.env") == {}


def test_linea_sin_igual_es_error_de_parseo(tmp_path):
    archivo = tmp_path / ".env"
    archivo.write_text("LLM_API_KEY\n", encoding="utf-8")

    with pytest.raises(ValueError, match="falta el signo"):
        leer_env(archivo)


def test_claves_faltantes_nombra_ausentes_y_vacias():
    variables = {clave: "x" for clave in CLAVES_OBLIGATORIAS}
    variables["LLM_BASE_URL"] = "   "
    del variables["LLM_MODEL_VERIFICACION"]

    assert claves_faltantes(variables) == ["LLM_BASE_URL", "LLM_MODEL_VERIFICACION"]


def test_no_hay_clave_de_busqueda_porque_no_hay_proveedor_pago():
    assert "SEARCH_API_KEY" not in CLAVES_OBLIGATORIAS
