"""Pruebas del importador determinista de ofertas JSON (`importar-ofertas`)."""

from __future__ import annotations

import json
from pathlib import Path

from opus_auspex import cli
from opus_auspex.datos import db
from opus_auspex.ofertas.importar_json import (
    importar_archivo_json,
    normalizar_oferta_externa,
)


def test_normaliza_google_jobs_indeed_linkedin_y_lever() -> None:
    google_job = {
        "title": "Junior Data Analyst",
        "companyName": "Acme Data SL",
        "location": "Sevilla, Spain",
        "description": "SQL, Python y Power BI para analítica de negocio.",
        "applyOptions": [{"link": "https://acme.example.com/jobs/1"}],
        "extensions": ["Work from home", "Full-time"],
        "via": "Google Jobs",
    }
    fila_g, err_g = normalizar_oferta_externa(google_job)
    assert err_g is None
    assert fila_g is not None
    assert fila_g["url"] == "https://acme.example.com/jobs/1"
    assert fila_g["empresa"] == "Acme Data SL"
    assert fila_g["ciudad"] == "Sevilla"
    assert fila_g["modalidad"] == "Remoto"
    assert fila_g["fuente"] == "Google Jobs"

    indeed_job = {
        "title": "Prácticas Business Intelligence",
        "company": "Beta Analytics",
        "city": "Madrid",
        "country": "Spain",
        "applyUrl": "https://beta.example.com/jobs/2",
        "datePublished": "2026-12-20T10:00:00Z",
        "salary": "24.000 EUR",
        "description": "Power BI y SQL.",
    }
    fila_i, err_i = normalizar_oferta_externa(indeed_job, fuente_por_defecto="Indeed (Agensi)")
    assert err_i is None
    assert fila_i is not None
    assert fila_i["fecha_publicacion"] == "2026-12-20"
    assert fila_i["retribucion_texto"] == "24.000 EUR"
    assert fila_i["fuente"] == "Indeed (Agensi)"

    lever_job = {
        "text": "Data Engineer Intern",
        "hostedUrl": "https://jobs.eu.lever.co/gamma/123",
        "categories": {"location": "Barcelona, Spain"},
        "workplaceType": "hybrid",
        "descriptionPlain": "Python y dbt en equipo de datos.",
        "createdAt": 1766188800000,
    }
    fila_l, err_l = normalizar_oferta_externa(lever_job, fuente_por_defecto="Lever EU")
    assert err_l is None
    assert fila_l is not None
    assert fila_l["titulo"] == "Data Engineer Intern"
    assert fila_l["ciudad"] == "Barcelona"
    assert fila_l["modalidad"] == "Híbrido"
    assert fila_l["fecha_publicacion"] == "2025-12-20"


def test_descarta_registros_sin_url_o_sin_titulo(tmp_path: Path) -> None:
    archivo = tmp_path / "ofertas.json"
    archivo.write_text(
        json.dumps(
            {
                "jobs": [
                    {"title": "Sin URL"},
                    {"url": "https://ejemplo.com/1"},
                    {
                        "title": "Junior Data Analyst",
                        "url": "https://ejemplo.com/2",
                        "companyName": "Delta Data",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    res = importar_archivo_json(archivo, fuente="Agensi")
    assert len(res.ofertas) == 1
    assert len(res.descartes) == 2


def test_cli_importar_ofertas_guarda_en_sqlite_aislada(tmp_path: Path) -> None:
    archivo = tmp_path / "agensi_jobs.json"
    archivo.write_text(
        json.dumps(
            {
                "results": [
                    {
                        "title": "Junior Data Analyst (SQL + Power BI)",
                        "companyName": "Solis Analytics",
                        "location": "Remote, Spain",
                        "remote": True,
                        "url": "https://solis.example.com/jobs/data-jr",
                        "description": "Buscamos analista de datos junior con SQL, Python y Power BI.",
                        "datePublished": "2026-12-21",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    ruta_db = tmp_path / "test.sqlite"

    # Dry run no crea filas
    codigo_dry = cli.main(
        ["importar-ofertas", str(archivo), "--fuente", "Agensi Google Jobs", "--sin-guardar", "--db", str(ruta_db)]
    )
    assert codigo_dry == 0
    assert not ruta_db.exists()

    # Guardado real inserta en SQLite
    codigo = cli.main(
        ["importar-ofertas", str(archivo), "--fuente", "Agensi Google Jobs", "--db", str(ruta_db)]
    )
    assert codigo == 0
    assert ruta_db.exists()

    con = db.preparar(ruta_db)
    try:
        fila = con.execute(
            "SELECT titulo, modalidad, fuente FROM ofertas WHERE url = ?",
            ("https://solis.example.com/jobs/data-jr",),
        ).fetchone()
        assert fila is not None
        assert fila["titulo"] == "Junior Data Analyst (SQL + Power BI)"
        assert fila["modalidad"] == "Remoto"
        assert fila["fuente"] == "Agensi Google Jobs"
    finally:
        con.close()
