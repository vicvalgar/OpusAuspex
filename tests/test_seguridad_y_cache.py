"""Pruebas de seguridad web, purga de caché, cachés de lectura y ATS nuevos."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from opus_auspex import config
from opus_auspex.agente import validador
from opus_auspex.datos.db import preparar
from opus_auspex.ofertas.limpieza import purgar_cache_y_trazas
from opus_auspex.tools.fuentes import ErrorFuente, recruitee, teamtailor
from opus_auspex.web import app as web_app


def test_csrf_origen_bloquea_externos_y_permite_local(tmp_path: Path) -> None:
    ruta = tmp_path / "csrf.sqlite"
    with preparar(ruta):
        pass
    cliente = TestClient(web_app.crear_app(ruta))

    resp_evil = cliente.post(
        "/keywords/recalcular",
        headers={"Origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert resp_evil.status_code == 403

    resp_ref = cliente.post(
        "/keywords/recalcular",
        headers={"Referer": "https://attacker.example/pagina"},
        follow_redirects=False,
    )
    assert resp_ref.status_code == 403

    resp_local = cliente.post(
        "/keywords/recalcular",
        headers={"Origin": "http://127.0.0.1:8000"},
        follow_redirects=False,
    )
    assert resp_local.status_code == 303

    resp_sin_origen = cliente.post("/keywords/recalcular", follow_redirects=False)
    assert resp_sin_origen.status_code == 303


def test_cabeceras_http_de_seguridad(tmp_path: Path) -> None:
    ruta = tmp_path / "headers.sqlite"
    with preparar(ruta):
        pass
    cliente = TestClient(web_app.crear_app(ruta))
    resp = cliente.get("/")
    assert resp.status_code == 200
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
    assert resp.headers.get("referrer-policy") == "same-origin"
    assert "camera=()" in resp.headers.get("permissions-policy", "")
    csp = resp.headers.get("content-security-policy", "")
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "form-action 'self'" in csp


def test_pegar_oferta_prefill_y_bookmarklet(tmp_path: Path) -> None:
    ruta = tmp_path / "pegar.sqlite"
    with preparar(ruta):
        pass
    cliente = TestClient(web_app.crear_app(ruta))
    resp = cliente.get(
        "/ofertas/pegar",
        params={"url": "https://ejemplo.es/job/1", "texto": "Data Analyst"},
    )
    assert resp.status_code == 200
    assert "https://ejemplo.es/job/1" in resp.text
    assert "Data Analyst" in resp.text
    assert "Enviar a OpusAuspex" in resp.text


def test_sanear_formula_y_open_redirect_y_limite_cv(tmp_path: Path) -> None:
    from openpyxl import Workbook

    from opus_auspex.web import exportacion, formularios

    assert exportacion._sanear_formula("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert exportacion._sanear_formula("+HYPERLINK('http://evil')") == "'+HYPERLINK('http://evil')"
    assert exportacion._sanear_formula("@SUM(A1)") == "'@SUM(A1)"
    assert exportacion._sanear_formula(8.5) == 8.5
    assert exportacion._sanear_formula("Acme") == "Acme"

    wb = Workbook()
    ws = wb.active
    exportacion._marcar_enlace(ws["A1"], "javascript:alert(1)")
    assert ws["A1"].hyperlink is None
    exportacion._marcar_enlace(ws["A2"], "https://ejemplo.es")
    assert ws["A2"].hyperlink is not None

    assert formularios.destino("https://evil.example", "/") == "/"
    assert formularios.destino("//evil.example", "/") == "/"
    assert formularios.destino("/\\evil.example", "/") == "/"
    assert formularios.destino("/empresa/12?tab=ofertas", "/") == "/empresa/12?tab=ofertas"

    ruta = tmp_path / "cv_lim.sqlite"
    with preparar(ruta):
        pass
    cliente = TestClient(web_app.crear_app(ruta))
    resp = cliente.post(
        "/keywords/cv",
        files={"archivo": ("grande.txt", b"a" * (5 * 1024 * 1024 + 10), "text/plain")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "cv_error=" in resp.headers.get("location", "")


def test_purgar_cache_y_trazas_respeta_ttl(tmp_path: Path) -> None:
    ruta = tmp_path / "purga.sqlite"
    ahora = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    with preparar(ruta) as base:
        base.execute(
            "INSERT INTO cache_paginas (url, descargado_en, http_status, texto) VALUES (?, ?, 200, 'vieja')",
            ("https://vieja.example", "2026-12-01T10:00:00Z"),
        )
        base.execute(
            "INSERT INTO cache_paginas (url, descargado_en, http_status, texto) VALUES (?, ?, 200, 'nueva')",
            ("https://nueva.example", "2026-12-26T10:00:00Z"),
        )
        base.execute(
            "INSERT INTO cache_robots (dominio, descargado_en, http_status, contenido) VALUES (?, ?, 200, '')",
            ("viejo.example", "2026-12-20T10:00:00Z"),
        )
        base.execute(
            "INSERT INTO cache_robots (dominio, descargado_en, http_status, contenido) VALUES (?, ?, 200, '')",
            ("nuevo.example", "2026-12-27T10:00:00Z"),
        )
        cur_ej = base.execute(
            "INSERT INTO ejecuciones (inicio, tipo, resultado) VALUES ('2026-11-01T10:00:00Z', 'investigacion', 'ok')"
        )
        ej_id = int(cur_ej.lastrowid)
        base.execute(
            "INSERT INTO interacciones_modelo (ejecucion_id, rol, modelo, prompt_hash, creado_en) "
            "VALUES (?, 'investigador', 'demo', 'abc', '2026-11-01T10:00:00Z')",
            (ej_id,),
        )
        base.commit()

        inf1 = purgar_cache_y_trazas(
            base, dias_cache_paginas=7, horas_cache_robots=24, ahora=ahora
        )
        assert inf1.cache_paginas_borradas == 1
        assert inf1.cache_robots_borradas == 1
        assert inf1.interacciones_borradas == 0

        inf2 = purgar_cache_y_trazas(
            base,
            dias_cache_paginas=7,
            horas_cache_robots=24,
            dias_interacciones=30,
            ahora=ahora,
        )
        assert inf2.cache_paginas_borradas == 0
        assert inf2.cache_robots_borradas == 0
        assert inf2.interacciones_borradas == 1


def test_cache_esquema_y_yaml_inmutable() -> None:
    assert validador.cargar_esquema() is validador.cargar_esquema()
    y1 = config._leer_yaml(config.DIR_CONFIG / "precios.yaml")
    y1["__mutacion_test__"] = True
    assert "__mutacion_test__" not in config._leer_yaml(config.DIR_CONFIG / "precios.yaml")


def test_adaptador_recruitee_y_teamtailor() -> None:
    politica = config.cargar_fuentes()
    with pytest.raises(ErrorFuente):
        recruitee.run(politica=politica, token="malo/host")
    with pytest.raises(ErrorFuente):
        teamtailor.run(politica=politica, token="malo?query=1")

    t_rec = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "offers": [
                    {
                        "title": "Junior Data Analyst",
                        "careers_url": "https://acme.recruitee.com/o/da",
                        "city": "Madrid",
                        "country": "Spain",
                        "hybrid": True,
                        "published_at": "2026-12-20",
                        "description": "<p>SQL y <b>Power BI</b></p>",
                        "company_name": "Acme",
                    }
                ]
            },
        )
    )
    with httpx.Client(transport=t_rec) as c:
        res_r = recruitee.run(
            politica=politica, token="acme", palabras=["data"], cliente=c, esperar=lambda _: None
        )
    assert len(res_r) == 1 and res_r[0]["modalidad"] == "Híbrido"

    rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel><item>
      <title>BI Intern</title><link>https://acme.teamtailor.com/jobs/1</link>
      <pubDate>Sun, 20 Dec 2026 10:00:00 +0000</pubDate>
      <description><![CDATA[<p>Power BI</p>]]></description>
      <tt:locations><tt:location><tt:city>Madrid</tt:city><tt:country>Spain</tt:country></tt:location></tt:locations>
      <tt:remoteStatus>fully</tt:remoteStatus>
    </item></channel></rss>"""
    t_tt = httpx.MockTransport(lambda req: httpx.Response(200, text=rss))
    with httpx.Client(transport=t_tt) as c:
        res_t = teamtailor.run(
            politica=politica, token="acme", empresa="Acme", palabras=["bi"], cliente=c, esperar=lambda _: None
        )
    assert len(res_t) == 1 and res_t[0]["modalidad"] == "Remoto"
