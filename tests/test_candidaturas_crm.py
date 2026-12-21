"""Pruebas del Mini-CRM de candidaturas (Ola 2): timeline, Kanban, embudo, preparador e ICS."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from opus_auspex.datos.db import preparar
from opus_auspex.ofertas.guardar import guardar_ofertas
from opus_auspex.web import app as web_app
from opus_auspex.web import candidaturas as cand_mod


def _crear_escenario(tmp_path: Path) -> tuple[Path, int, int]:
    ruta = tmp_path / "crm.sqlite"
    base = preparar(ruta)
    guardar_ofertas(
        [
            {
                "url": "https://ejemplo.test/crm/1",
                "titulo": "Junior Data Analyst",
                "empresa": "Datos Iberia",
                "descripcion": "SQL, Power BI y dbt para reporting comercial.",
                "tipo_titulo": "Válido",
                "modalidad": "Híbrido",
                "estado": "Activa",
                "fecha_limite": "2026-12-30",
            }
        ],
        conexion=base,
        ahora=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
    )
    empresa_id = int(
        base.execute("SELECT id FROM empresas WHERE nombre = 'Datos Iberia'").fetchone()["id"]
    )
    oferta_id = int(base.execute("SELECT id FROM ofertas LIMIT 1").fetchone()["id"])
    base.close()
    return ruta, empresa_id, oferta_id


def test_crm_eventos_embudo_sin_respuesta_e_ics(tmp_path: Path) -> None:
    ruta, empresa_id, oferta_id = _crear_escenario(tmp_path)
    base = preparar(ruta)
    try:
        res = cand_mod.crear(
            base,
            {
                "empresa_id": str(empresa_id),
                "oferta_id": str(oferta_id),
                "estado": "Enviada",
                "fecha_contacto": "2026-12-01",
                "cv_usado": "CV_v3.pdf",
                "canal": "Web corporativa",
                "enlace_portal": "https://portal.ejemplo.test/cand/42",
                "proximo_paso": "Enviar seguimiento",
                "fecha_proximo_paso": "2026-12-28",
            },
        )
        assert res.ok and res.candidatura is not None
        cand_id = res.candidatura.id
        assert res.candidatura.cv_usado == "CV_v3.pdf"
        assert res.candidatura.canal == "Web corporativa"

        # Al crear se guarda el evento `creacion`.
        eventos_ini = cand_mod.leer_eventos(base, cand_id)
        assert len(eventos_ini) == 1
        assert eventos_ini[0].tipo == "creacion"

        # Cambiar estado registra automáticamente `cambio_estado`.
        upd = cand_mod.actualizar(base, cand_id, {"estado": "Entrevista"})
        assert upd.ok
        eventos_tras_upd = cand_mod.leer_eventos(base, cand_id)
        assert any(ev.tipo == "cambio_estado" and ev.estado_nuevo == "Entrevista" for ev in eventos_tras_upd)

        # Hito manual.
        ev_manual = cand_mod.registrar_evento(
            base,
            cand_id,
            tipo="llamada_rrhh",
            nota="Llamada inicial de 20 min",
            fecha="2026-12-05",
        )
        assert ev_manual is not None
        assert ev_manual.etiqueta == "Llamada RRHH"

        # Embudo.
        embudo = cand_mod.calcular_embudo(cand_mod.leer_candidaturas(base))
        assert embudo.total == 1
        assert embudo.enviadas == 1
        assert embudo.entrevistas == 1
        assert embudo.pct_entrevista == 100.0

        # Alerta sin movimiento >= 10 días (se fuerza actualizada_en antiguo).
        with base:
            base.execute("UPDATE candidaturas SET actualizada_en = '2026-12-01' WHERE id = ?", (cand_id,))
        alertas = cand_mod.candidaturas_sin_respuesta(
            cand_mod.leer_candidaturas(base), dias_min=10, hoy=date(2026, 12, 22)
        )
        assert len(alertas) == 1
        assert alertas[0][1] == 21

        # Enlace portal inválido se rechaza.
        malo = cand_mod.actualizar(base, cand_id, {"enlace_portal": "ftp://malo"})
        assert not malo.ok
        assert any("http://" in e for e in malo.errores)

        # Exportación .ics contiene próximo paso y fecha límite de oferta.
        ics = cand_mod.generar_ics(base, hoy=date(2026, 12, 22))
        assert "BEGIN:VCALENDAR" in ics
        assert "Enviar seguimiento" in ics
        assert "Plazo: Datos Iberia" in ics
    finally:
        base.close()


def test_rutas_kanban_evento_preparar_e_ics(tmp_path: Path) -> None:
    ruta, empresa_id, oferta_id = _crear_escenario(tmp_path)
    cliente = TestClient(web_app.crear_app(ruta, hoy=date(2026, 12, 22)))

    r_crear = cliente.post(
        "/candidaturas",
        data={
            "empresa_id": str(empresa_id),
            "oferta_id": str(oferta_id),
            "estado": "Enviada",
            "fecha_contacto": "2026-12-01",
            "cv_usado": "CV_Data_v4.pdf",
            "canal": "Tecnoempleo",
            "fecha_proximo_paso": "2026-12-26",
            "proximo_paso": "Repasar SQL",
        },
        follow_redirects=False,
    )
    assert r_crear.status_code == 303

    r_kanban = cliente.get("/candidaturas?vista=kanban")
    assert r_kanban.status_code == 200
    assert "kanban-tablero" in r_kanban.text
    assert "Datos Iberia" in r_kanban.text
    assert "CV_Data_v4.pdf" in r_kanban.text

    r_ev = cliente.post(
        "/candidaturas/1/evento",
        data={"tipo": "prueba_tecnica", "fecha": "2026-12-10", "nota": "SQL en vivo"},
        follow_redirects=False,
    )
    assert r_ev.status_code == 303

    r_edit = cliente.get("/candidaturas/1")
    assert r_edit.status_code == 200
    assert "Prueba técnica" in r_edit.text
    assert "SQL en vivo" in r_edit.text

    r_prep = cliente.get("/candidaturas/1/preparar")
    assert r_prep.status_code == 200
    assert "Semáforo de keywords vs tu CV" in r_prep.text
    assert "SQL" in r_prep.text

    r_ics = cliente.get("/candidaturas/calendario.ics")
    assert r_ics.status_code == 200
    assert "text/calendar" in r_ics.headers["content-type"]
    assert "BEGIN:VEVENT" in r_ics.text
