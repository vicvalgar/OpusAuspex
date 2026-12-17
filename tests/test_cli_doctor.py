"""Pruebas del comando `opus-auspex doctor` (criterio de aceptación de la Fase 0)."""

from __future__ import annotations

import sys

import pytest

from opus_auspex import cli
from opus_auspex.entorno import CLAVES_OBLIGATORIAS


@pytest.fixture
def env_completo(monkeypatch):
    """Simula un `.env` con todas las claves puestas."""
    monkeypatch.setattr(
        cli, "leer_env", lambda: {clave: "valor" for clave in CLAVES_OBLIGATORIAS}
    )


@pytest.fixture
def env_vacio(monkeypatch):
    """Simula una instalación sin `.env`."""
    monkeypatch.setattr(cli, "leer_env", lambda: {})


def test_sin_argumentos_muestra_la_ayuda(capsys):
    assert cli.main([]) == 0
    assert "doctor" in capsys.readouterr().out


def test_comando_desconocido_devuelve_2(capsys):
    # `investigar` ya es un comando: el desconocido tiene que ser otro.
    assert cli.main(["fantasma"]) == 2
    assert "Comando desconocido" in capsys.readouterr().err


def test_doctor_con_env_completo_y_sin_red_cierra_la_fase_0(env_completo, capsys):
    codigo = cli.main(["doctor", "--sin-red"])

    salida = capsys.readouterr().out
    assert codigo == 0, salida
    assert "config/fuentes.yaml" in salida
    assert "config/criterios.yaml" in salida
    assert "config/precios.yaml" in salida
    assert "Fase 0 está cerrada" in salida


def test_doctor_sin_claves_falla_y_las_nombra(env_vacio, capsys):
    codigo = cli.main(["doctor", "--sin-red"])

    salida = capsys.readouterr().out
    assert codigo == 1
    assert "LLM_API_KEY" in salida
    assert "LLM_MODEL_VERIFICACION" in salida


def test_doctor_informa_que_no_hay_busqueda_paga(env_completo, capsys):
    cli.main(["doctor", "--sin-red"])

    salida = capsys.readouterr().out
    assert "sin proveedor pago" in salida


def test_doctor_no_modifica_la_base_de_datos(env_completo, capsys):
    from opus_auspex.datos import db

    existia = db.RUTA_POR_DEFECTO.is_file()

    cli.main(["doctor", "--sin-red"])
    capsys.readouterr()

    assert db.RUTA_POR_DEFECTO.is_file() is existia


def test_opcion_desconocida_en_doctor_devuelve_2(env_completo, capsys):
    assert cli.main(["doctor", "--gastar"]) == 2
    assert "Opción desconocida" in capsys.readouterr().err


def test_python_m_opus_auspex_esta_disponible():
    """`python -m opus_auspex` necesita un `__main__.py` en el paquete."""
    import opus_auspex.__main__  # noqa: F401

    assert "opus_auspex.__main__" in sys.modules
