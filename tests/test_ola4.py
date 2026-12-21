"""Pruebas de Ola 4: Role Packs, init wizard, base demo, prompt helper y CLI."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from opus_auspex import cli
from opus_auspex.agente.prompt import componer_prompt_sistema
from opus_auspex.demo import crear_base_demo
from opus_auspex.init_wizard import ejecutar_init
from opus_auspex.profiles import cargar_pack, listar_packs
from opus_auspex.web import app as web_app


def test_role_packs_disponibles_y_validos() -> None:
    packs = listar_packs()
    ids = {p.id for p in packs}
    assert {
        "data-analyst-junior",
        "software-backend",
        "software-frontend",
        "cybersecurity-devops",
        "product-business",
    }.issubset(ids)

    backend = cargar_pack("software-backend")
    assert "Backend Developer" in backend.puesto["validos"]
    assert backend.keywords


def test_init_wizard_aplica_pack_en_directorio_aislado(tmp_path: Path) -> None:
    dir_cfg = tmp_path / "config"
    ruta_env = tmp_path / ".env"

    pack_id, ruta_crit, ruta_kw = ejecutar_init(
        pack_id="software-frontend",
        origen="Madrid",
        pais="España",
        nivel="mid",
        skills_cv=["TypeScript", "React"],
        dir_config=dir_cfg,
        ruta_env=ruta_env,
        interactivo=False,
    )
    assert pack_id == "software-frontend"
    assert ruta_crit.is_file()
    assert ruta_kw.is_file()
    assert ruta_env.is_file()

    texto_crit = ruta_crit.read_text(encoding="utf-8")
    assert "Madrid" in texto_crit
    assert "Frontend Developer" in texto_crit
    texto_kw = ruta_kw.read_text(encoding="utf-8")
    assert "TypeScript" in texto_kw
    assert "React" in texto_kw


def test_componer_prompt_sistema_con_perfil() -> None:
    base = "# Prompt base"
    assert componer_prompt_sistema(base, None) == base
    compuesto = componer_prompt_sistema(
        base,
        {
            "perfil": {"nivel": "mid", "stack_principal": ["Python", "PostgreSQL"]},
            "ubicacion": {"origen": "Valencia", "remoto": {"desde": "Europa"}},
            "puesto": {"validos": ["Backend Developer"]},
        },
    )
    assert "Valencia" in compuesto
    assert "Backend Developer" in compuesto
    assert "PostgreSQL" in compuesto


def test_demo_crea_db_sintetica_y_sirve_web_sin_api_key(tmp_path: Path) -> None:
    ruta_demo = tmp_path / "demo.sqlite"
    assert cli.main(["demo", "--solo-crear", "--ruta", str(ruta_demo)]) == 0
    assert ruta_demo.is_file()

    cliente = TestClient(web_app.crear_app(ruta_demo))
    assert cliente.get("/").status_code == 200
    assert "Aurora Analytics (Demo)" in cliente.get("/").text
    assert cliente.get("/candidaturas?vista=kanban").status_code == 200
    assert cliente.get("/candidaturas/1/preparar").status_code == 200
    assert cliente.get("/candidaturas/calendario.ics").status_code == 200
    assert cliente.get("/keywords").status_code == 200
    assert cliente.get("/triaje").status_code == 200
    assert cliente.get("/ejecuciones").status_code == 200

    # Regenerar idempotentemente también funciona.
    assert crear_base_demo(ruta_demo) == ruta_demo
