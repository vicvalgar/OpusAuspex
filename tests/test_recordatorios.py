"""Pruebas para el módulo y las rutas de recordatorios semanales."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from opus_auspex.datos.db import preparar
from opus_auspex.web import app as web_app
from opus_auspex.web import recordatorios as recordatorios_mod


def test_recordatorio_semanal_y_marcado(tmp_path: Path) -> None:
    ruta = tmp_path / "recordatorios.sqlite"
    with preparar(ruta) as base:
        rec_id = recordatorios_mod.crear(
            base,
            nombre="Talentoteca",
            url="https://www.talentoteca.es/finder/details/56660046/practicas-analisis-sevilla",
            cada_dias=7,
            hoy=date(2026, 11, 20),
        )
        # Sin revisar aún -> pendiente.
        pendientes = recordatorios_mod.leer_pendientes(base, hoy=date(2026, 11, 20))
        assert [p.id for p in pendientes] == [rec_id]

        # Marcado hoy -> deja de estar pendiente durante 6 días.
        assert recordatorios_mod.marcar_revisado(base, rec_id, hoy=date(2026, 11, 20))
        assert recordatorios_mod.leer_pendientes(base, hoy=date(2026, 11, 26)) == []

        # Al 7.º día vuelve a tocar revisarla.
        pendientes_7 = recordatorios_mod.leer_pendientes(base, hoy=date(2026, 11, 27))
        assert [p.id for p in pendientes_7] == [rec_id]


def test_web_portada_avisa_y_permite_revisar(tmp_path: Path) -> None:
    ruta = tmp_path / "web_rec.sqlite"
    with preparar(ruta) as base:
        rec_id = recordatorios_mod.crear(
            base,
            nombre="Jobstester",
            url=None,
            cada_dias=7,
            hoy=date(2026, 11, 28),
        )

    app = web_app.crear_app(ruta, hoy=date(2026, 11, 28))
    cliente = TestClient(app)

    # En portada aparece el aviso con el nombre de la página pendiente.
    portada = cliente.get("/")
    assert portada.status_code == 200
    assert "1 página pendiente de revisar esta semana" in portada.text
    assert "Jobstester" in portada.text

    # En /recordatorios se marca como revisada y el aviso desaparece de portada.
    resp_post = cliente.post(
        f"/recordatorios/{rec_id}/revisar", follow_redirects=False
    )
    assert resp_post.status_code == 303

    portada_despues = cliente.get("/")
    assert "pendiente de revisar esta semana" not in portada_despues.text

    # Añadir una nueva página desde el formulario y eliminarla.
    resp_alta = cliente.post(
        "/recordatorios",
        data={
            "nombre": "Portal extra",
            "url": "https://ejemplo.es/practicas",
            "cada_dias": "7",
        },
        follow_redirects=False,
    )
    assert resp_alta.status_code == 303
    pagina = cliente.get("/recordatorios")
    assert "Portal extra" in pagina.text
    assert "https://ejemplo.es/practicas" in pagina.text
