"""Pruebas del enriquecedor ATS público (sin red, con respx)."""

from __future__ import annotations

from pathlib import Path

import httpx
import respx

from opus_auspex.config import cargar_fuentes
from opus_auspex.datos import db
from opus_auspex.tools.enriquecer_ats import enriquecer_desde_ats


@respx.mock
def test_enriquecer_desde_ats_greenhouse_y_cache(tmp_path: Path) -> None:
    ruta = respx.get("https://boards-api.greenhouse.io/v1/boards/demo/jobs").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "title": "Junior Data Analyst",
                        "absolute_url": "https://job-boards.greenhouse.io/demo/jobs/1",
                        "location": {"name": "Madrid, Spain"},
                        "updated_at": "2026-12-20",
                    },
                    {
                        "title": "Analytics Intern (2027 Graduates)",
                        "absolute_url": "https://job-boards.greenhouse.io/demo/jobs/2",
                        "location": {"name": "Remote, Spain"},
                        "updated_at": "2026-12-21",
                    },
                ]
            },
        )
    )
    con = db.preparar(tmp_path / "ats.sqlite")
    politica = cargar_fuentes()
    pag1, aviso1 = enriquecer_desde_ats(
        "Demo Corp",
        urls_y_textos=["https://job-boards.greenhouse.io/demo/jobs/1"],
        conexion=con,
        politica=politica,
        esperar=lambda _: None,
    )
    pag2, aviso2 = enriquecer_desde_ats(
        "Demo Corp",
        urls_y_textos=["https://job-boards.greenhouse.io/demo/jobs/1"],
        conexion=con,
        politica=politica,
        esperar=lambda _: None,
    )
    con.close()

    assert aviso1 is None and aviso2 is None
    assert pag1 is not None and pag2 is not None
    assert ruta.call_count == 1  # segunda lectura sale de cache_paginas
    assert "2 ofertas activas publicadas" in pag1.texto
    assert "España o en remoto (2)" in pag1.texto
    assert "Junior Data Analyst" in pag1.texto
    assert "Analytics Intern" in pag1.texto
    assert pag1.url == "https://boards-api.greenhouse.io/v1/boards/demo/jobs"


@respx.mock
def test_enriquecer_desde_ats_smartrecruiters(tmp_path: Path) -> None:
    respx.get("https://api.smartrecruiters.com/v1/companies/DemoSR/postings").mock(
        return_value=httpx.Response(
            200,
            json={
                "content": [
                    {
                        "id": "123",
                        "name": "BI Analyst Power BI",
                        "location": {"city": "Madrid", "country": "es", "remote": True},
                        "releasedDate": "2026-12-10",
                    }
                ]
            },
        )
    )
    con = db.preparar(tmp_path / "ats_sr.sqlite")
    politica = cargar_fuentes()
    pag, aviso = enriquecer_desde_ats(
        "DemoSR",
        urls_y_textos=["https://jobs.smartrecruiters.com/DemoSR/123"],
        conexion=con,
        politica=politica,
        esperar=lambda _: None,
    )
    con.close()

    assert aviso is None
    assert pag is not None
    assert "BI Analyst Power BI" in pag.texto
    assert "1 posiciones en remoto" in pag.texto


def test_enriquecer_desde_ats_ignora_urls_no_ats(tmp_path: Path) -> None:
    con = db.preparar(tmp_path / "no_ats.sqlite")
    pag, aviso = enriquecer_desde_ats(
        "Acme",
        urls_y_textos=["https://www.linkedin.com/jobs/view/123"],
        conexion=con,
        politica=cargar_fuentes(),
    )
    con.close()
    assert pag is None and aviso is None
