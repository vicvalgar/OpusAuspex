"""Pruebas de compatibilidad de esquema v3/v2, proveedor OpenAI local y concurrencia en tanda."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from opus_auspex import cli
from opus_auspex.agente.esquema_compat import (
    cargar_esquema_version,
    ficha_v2_a_v3,
    ficha_v3_a_v2,
)
from opus_auspex.agente.puntuacion import calcular_evaluacion
from opus_auspex.agente.validador import validar_ficha
from opus_auspex.config import cargar_criterios
from opus_auspex.datos.db import preparar
from opus_auspex.entorno import claves_faltantes

RAIZ = Path(__file__).resolve().parents[1]


def _ficha_v2() -> dict:
    return json.loads((RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8"))


def test_conversion_bidireccional_v2_v3_y_validacion() -> None:
    original = _ficha_v2()
    v3 = ficha_v2_a_v3(original)
    assert "sede_objetivo" in v3["datos"]
    assert "distancia_min_origen" in v3["datos"]
    assert "sede_local" not in v3["datos"]
    assert "sede_sevilla" not in v3["datos"]

    # Valida contra el JSON Schema v3 genérico.
    assert validar_ficha(v3, esquema=cargar_esquema_version(3)) == []

    # Ida y vuelta conserva las claves originales v2.
    de_vuelta = ficha_v3_a_v2(v3)
    assert de_vuelta == original


def test_puntuacion_acepta_distancia_generica_v3() -> None:
    criterios = cargar_criterios()
    v3 = ficha_v2_a_v3(_ficha_v2())
    v3["datos"]["modalidad"] = {
        "valor": "Híbrido",
        "tipo": "confirmado",
        "confianza": "Alta",
        "fuentes": [{"url": "https://a.example", "fecha": "2026-12-20", "cita": "Modalidad híbrida en oficina."}],
    }
    v3["datos"]["distancia_min_origen"] = {
        "valor": 20,
        "tipo": "confirmado",
        "confianza": "Alta",
        "fuentes": [{"url": "https://a.example", "fecha": "2026-12-20", "cita": "A 20 minutos en coche."}],
    }
    ev = calcular_evaluacion(v3, criterios)
    assert ev.detalle("carga_desplazamiento").cuenta is True
    assert ev.detalle("carga_desplazamiento").nota == 9


def test_claves_faltantes_permite_endpoint_local_sin_api_key() -> None:
    vars_local = {
        "LLM_BASE_URL": "http://127.0.0.1:11434/v1",
        "LLM_MODEL_EXTRACCION": "local-model",
        "LLM_MODEL_VERIFICACION": "local-model",
    }
    assert claves_faltantes(vars_local) == []

    vars_cloud = {
        "LLM_BASE_URL": "https://api.openai.com/v1",
        "LLM_MODEL_EXTRACCION": "gpt-4o-mini",
        "LLM_MODEL_VERIFICACION": "gpt-4o",
    }
    assert claves_faltantes(vars_cloud) == ["LLM_API_KEY"]


def test_tanda_rechaza_concurrencia_invalida() -> None:
    assert cli.main(["tanda", "--concurrencia", "0"]) == 2
    assert cli.main(["tanda", "--concurrencia", "abc"]) == 2
    assert cli.main(["tanda", "--concurrencia"]) == 2


def test_tanda_concurrencia_2_evalua_varias_empresas_con_conexiones_propias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ruta = tmp_path / "tanda_conc.sqlite"
    con = preparar(ruta)
    with con:
        for nombre in ("Alfa", "Beta", "Gamma"):
            con.execute(
                "INSERT INTO empresas (nombre, nombre_normalizado, tipo_objetivo, creada_en)"
                " VALUES (?, ?, 'prospeccion', '2026-12-20')",
                (nombre, nombre.lower()),
            )
    con.close()

    monkeypatch.setattr(cli, "abrir_base", lambda: preparar(ruta))
    monkeypatch.setattr(
        cli.descubrir_mod,
        "descubrir",
        lambda **_: type("Inf", (), {"candidatas": (), "fuentes": (), "descartes": (), "errores": (), "por_fuente": {}})(),
    )
    monkeypatch.setattr(
        cli.descubrir_mod,
        "alta_candidatas",
        lambda *_, **__: type("Alta", (), {"creadas": (), "ya_existian": (), "existentes": (), "omitidas": ()})(),
    )
    monkeypatch.setattr(cli, "_imprimir_descubrimiento", lambda *_, **__: None)
    monkeypatch.setattr(cli, "_imprimir_alta", lambda *_, **__: None)
    monkeypatch.setattr(cli, "_descartar_sin_datos", lambda *_, **__: ())

    vistas: list[str] = []

    def eval_falso(nombre: str, *, conexion, **__) -> cli.ResultadoLote:
        assert conexion is not None
        vistas.append(nombre)
        return cli.ResultadoLote(empresa=nombre, resultado=cli.RESULTADO_EVALUADA, coste=0.0)

    monkeypatch.setattr(cli, "_evaluar_en_lote", eval_falso)
    codigo = cli.tanda(["--concurrencia", "2"])
    assert codigo == 0
    assert sorted(vistas) == ["Alfa", "Beta", "Gamma"]
