"""Pruebas del archivado automático, detección de ofertas cerradas y filtros recientes."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
import pytest
import respx
from starlette.testclient import TestClient

from opus_auspex import cli
from opus_auspex.agente.reverificacion import (
    ESTADO_CADUCADA,
    comprobar_vida_ofertas,
)
from opus_auspex.config import cargar_verificacion
from opus_auspex.datos import db
from opus_auspex.ofertas.limpieza import (
    archivar_ofertas_antiguas,
    contar_ofertas_recientes,
)
from opus_auspex.web import app as web_app
from opus_auspex.web import triaje


@pytest.fixture
def ruta_db(tmp_path: Path) -> Path:
    ruta = tmp_path / "limpieza.sqlite"
    db.preparar(ruta)
    return ruta


@pytest.fixture
def base(ruta_db: Path) -> sqlite3.Connection:
    con = db.conectar(ruta_db)
    yield con
    con.close()


def _empresa(con: sqlite3.Connection, nombre: str, *, favorita: int = 0) -> int:
    with con:
        cur = con.execute(
            "INSERT INTO empresas (nombre, nombre_normalizado, tipo_objetivo, favorita, creada_en)"
            " VALUES (?, ?, 'oferta', ?, '2026-12-01T00:00:00+00:00')",
            (nombre, nombre.lower(), favorita),
        )
        return int(cur.lastrowid)


def _oferta(
    con: sqlite3.Connection,
    empresa_id: int,
    *,
    url: str,
    titulo: str = "Junior Data Analyst",
    estado: str = "Activa",
    fecha_publicacion: str | None = None,
    fecha_limite: str | None = None,
    visto_primera_vez: str = "2026-12-10T10:00:00+00:00",
    visto_ultima_vez: str = "2026-12-17T10:00:00+00:00",
    ciudad: str = "Sevilla",
    modalidad: str = "Remoto",
) -> int:
    with con:
        cur = con.execute(
            "INSERT INTO ofertas"
            " (empresa_id, titulo, url, ciudad, modalidad, estado,"
            "  fecha_publicacion, fecha_limite, visto_primera_vez, visto_ultima_vez)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                empresa_id,
                titulo,
                url,
                ciudad,
                modalidad,
                estado,
                fecha_publicacion,
                fecha_limite,
                visto_primera_vez,
                visto_ultima_vez,
            ),
        )
        return int(cur.lastrowid)


def test_config_verificacion_incluye_umbrales_de_archivado() -> None:
    verif = cargar_verificacion()
    assert verif.archivar_ofertas_dias == 14
    assert verif.archivar_candidaturas_dias == 30


def test_archivar_ofertas_antiguas_y_caducadas_protege_recientes_y_abiertas(
    base: sqlite3.Connection,
) -> None:
    emp = _empresa(base, "Acme Datos")
    hoy = date(2026, 12, 17)
    ahora = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    # 1. Oferta reciente (<= 14d): NO se archiva.
    of_reciente = _oferta(
        base,
        emp,
        url="https://example.test/reciente",
        fecha_publicacion="2026-12-10",
    )
    # 2. Oferta antigua (> 14d) aunque vista hoy: SÍ se archiva.
    of_antigua = _oferta(
        base,
        emp,
        url="https://example.test/antigua",
        fecha_publicacion="2026-11-20",
        visto_ultima_vez="2026-12-17T10:00:00+00:00",
    )
    # 3. Oferta antigua sin fecha_publicacion pero vista por primera vez hace >14d: SÍ se archiva.
    of_antigua_sin_pub = _oferta(
        base,
        emp,
        url="https://example.test/antigua-sin-pub",
        fecha_publicacion=None,
        visto_primera_vez="2026-11-01T10:00:00+00:00",
    )
    # 4. Oferta antigua pero con fecha_limite futura: NO se archiva.
    of_plazo_futuro = _oferta(
        base,
        emp,
        url="https://example.test/plazo-futuro",
        fecha_publicacion="2026-10-01",
        fecha_limite="2027-01-15",
    )
    # 5. Oferta marcada Caducada: SÍ se archiva.
    of_caducada = _oferta(
        base,
        emp,
        url="https://example.test/caducada",
        estado="Caducada",
        fecha_publicacion="2026-12-16",
    )
    # 6. Oferta antigua pero ligada a una candidatura abierta: NO se archiva.
    of_con_cand = _oferta(
        base,
        emp,
        url="https://example.test/con-candidatura",
        fecha_publicacion="2026-10-01",
    )
    # 7. Sin oferta pública: NO se archiva.
    of_sin_oferta = _oferta(
        base,
        emp,
        url="https://example.test/careers",
        estado="Sin oferta pública",
        fecha_publicacion="2026-09-01",
    )

    with base:
        base.execute(
            "INSERT INTO candidaturas (empresa_id, oferta_id, estado, fecha_contacto)"
            " VALUES (?, ?, 'Enviada', '2026-10-15')",
            (emp, of_con_cand),
        )
        # Candidatura descartada vieja -> se archiva
        cand_vieja = int(
            base.execute(
                "INSERT INTO candidaturas (empresa_id, oferta_id, estado, fecha_contacto)"
                " VALUES (?, NULL, 'Descartada', '2026-10-01')",
                (emp,),
            ).lastrowid
        )
        # Candidatura descartada reciente -> no se archiva
        cand_rec = int(
            base.execute(
                "INSERT INTO candidaturas (empresa_id, oferta_id, estado, fecha_contacto)"
                " VALUES (?, NULL, 'Sin respuesta', '2026-12-10')",
                (emp,),
            ).lastrowid
        )

    assert contar_ofertas_recientes(base, dias=14, hoy=hoy) == 1

    # Dry-run no escribe nada
    sim = archivar_ofertas_antiguas(
        base, dias_ofertas=14, dias_candidaturas=30, hoy=hoy, ahora=ahora, escribir=False
    )
    assert sim.ofertas_archivadas_caducadas == 1
    assert sim.ofertas_archivadas_antiguas == 2
    assert sim.candidaturas_archivadas == 1
    assert base.execute("SELECT COUNT(*) FROM ofertas WHERE archivada = 1").fetchone()[0] == 0

    # Ejecución real
    inf = archivar_ofertas_antiguas(
        base, dias_ofertas=14, dias_candidaturas=30, hoy=hoy, ahora=ahora, escribir=True
    )
    assert inf.ofertas_archivadas_total == 3
    assert inf.ofertas_recientes == 1
    assert inf.candidaturas_archivadas == 1

    archivadas = {
        int(r["id"]): int(r["archivada"])
        for r in base.execute("SELECT id, archivada FROM ofertas").fetchall()
    }
    assert archivadas[of_reciente] == 0
    assert archivadas[of_antigua] == 1
    assert archivadas[of_antigua_sin_pub] == 1
    assert archivadas[of_plazo_futuro] == 0
    assert archivadas[of_caducada] == 1
    assert archivadas[of_con_cand] == 0
    assert archivadas[of_sin_oferta] == 0

    assert base.execute("SELECT archivada FROM candidaturas WHERE id = ?", (cand_vieja,)).fetchone()[0] == 1
    assert base.execute("SELECT archivada FROM candidaturas WHERE id = ?", (cand_rec,)).fetchone()[0] == 0

    # v_resumen excluye las archivadas de num_ofertas_activas y elige la no archivada
    fila_resumen = base.execute("SELECT num_ofertas_activas, oferta_url FROM v_resumen WHERE empresa_id = ?", (emp,)).fetchone()
    assert fila_resumen["num_ofertas_activas"] == 3  # reciente, plazo_futuro, con_cand
    assert fila_resumen["oferta_url"] != "https://example.test/antigua"


def test_comprobar_vida_detecta_texto_de_puesto_ocupado_y_archiva(
    base: sqlite3.Connection,
) -> None:
    emp = _empresa(base, "Empresa Cerrada", favorita=1)
    of_id = _oferta(
        base,
        emp,
        url="https://www.tecnoempleo.com/junior-data/rf-123",
        titulo="Junior Data Analyst",
        fecha_publicacion="2026-12-15",
    )

    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://www.tecnoempleo.com/robots.txt").mock(
            return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
        )
        mock.get("https://www.tecnoempleo.com/junior-data/rf-123").mock(
            return_value=httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text=(
                    "<html><body><main><article>"
                    "<h1>Junior Data Analyst en Sevilla</h1>"
                    "<p>Buscamos una persona para análisis de datos con SQL y Power BI en nuestro equipo de tecnología.</p>"
                    "<p>Aviso: este puesto ya está ocupado y no se aceptan más solicitudes en este proceso de selección.</p>"
                    "</article></main></body></html>"
                ),
            )
        )
        informe = comprobar_vida_ofertas(
            base,
            ahora=lambda: datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
            esperar=lambda _s: None,
            escribir=True,
        )

    assert len(informe.caducadas) == 1
    fila = base.execute("SELECT estado, archivada FROM ofertas WHERE id = ?", (of_id,)).fetchone()
    assert fila["estado"] == ESTADO_CADUCADA
    assert fila["archivada"] == 1


def test_triaje_muestra_recientes_14d_filtra_y_archiva_oferta_cerrada(
    ruta_db: Path, base: sqlite3.Connection
) -> None:
    hoy_real = date.today().isoformat()
    emp1 = _empresa(base, "Reciente Corp")
    _oferta(
        base,
        emp1,
        url="https://example.test/r1",
        titulo="Data Analyst Intern",
        fecha_publicacion=hoy_real,
        ciudad="Sevilla",
    )
    emp2 = _empresa(base, "Vieja Corp")
    of_vieja = _oferta(
        base,
        emp2,
        url="https://example.test/v1",
        titulo="Data Analyst",
        fecha_publicacion="2026-10-01",
        ciudad="Sevilla",
    )

    assert triaje.contar_pendientes(base) == 2
    assert triaje.contar_pendientes_recientes(base, dias_recientes=14) == 1

    cliente = TestClient(web_app.crear_app(ruta_db))
    resp = cliente.get("/triaje?recientes=1")
    assert resp.status_code == 200
    assert "Reciente Corp" in resp.text
    assert "Vieja Corp" not in resp.text
    assert "≤14d: <strong>1</strong>" in resp.text

    # Archivar la oferta vieja desde el botón "Ya cerrada"
    post = cliente.post(
        "/triaje/archivar-oferta",
        data={"oferta_id": str(of_vieja), "empresa_id": str(emp2)},
        follow_redirects=False,
    )
    assert post.status_code == 303
    assert "oferta_archivada=1" in post.headers["location"]

    fila = base.execute("SELECT estado, archivada FROM ofertas WHERE id = ?", (of_vieja,)).fetchone()
    assert fila["estado"] == "Caducada"
    assert fila["archivada"] == 1
    # La empresa no se descarta: solo la oferta quedó archivada
    assert base.execute("SELECT descartada FROM empresas WHERE id = ?", (emp2,)).fetchone()[0] == 0


def test_candidaturas_y_ranking_recientes_y_archivado(
    ruta_db: Path, base: sqlite3.Connection
) -> None:
    hoy_real = date.today().isoformat()
    emp = _empresa(base, "Evaluada Reciente")
    of_id = _oferta(
        base,
        emp,
        url="https://example.test/eval",
        titulo="Junior BI Analyst",
        fecha_publicacion=hoy_real,
        ciudad="Sevilla",
    )
    with base:
        base.execute(
            "INSERT INTO evaluaciones"
            " (empresa_id, fecha_consulta, version_criterios, ficha_json, nota_encaje, cobertura, confianza_global, banda)"
            " VALUES (?, ?, 6, '{}', 8.0, 0.8, 'Alta', 'Prioridad alta')",
            (emp, hoy_real),
        )
        cand_id = int(
            base.execute(
                "INSERT INTO candidaturas (empresa_id, oferta_id, estado, fecha_contacto)"
                " VALUES (?, ?, 'Descartada', '2026-10-01')",
                (emp, of_id),
            ).lastrowid
        )

    cliente = TestClient(web_app.crear_app(ruta_db))

    # Ranking filtro recientes=1
    r_rank = cliente.get("/?recientes=1")
    assert r_rank.status_code == 200
    assert "Evaluada Reciente" in r_rank.text

    # Archivar candidatura desde la web y luego restaurarla
    p_arch = cliente.post(
        f"/candidaturas/{cand_id}/archivar",
        data={"volver": "/candidaturas"},
        follow_redirects=False,
    )
    assert p_arch.status_code == 303
    assert base.execute("SELECT archivada FROM candidaturas WHERE id = ?", (cand_id,)).fetchone()[0] == 1

    r_cand = cliente.get("/candidaturas")
    assert "Ver archivadas (1)" in r_cand.text
    assert "Evaluada Reciente" not in r_cand.text

    r_cand_arch = cliente.get("/candidaturas?archivadas=1")
    assert "Evaluada Reciente" in r_cand_arch.text

    p_rest = cliente.post(
        f"/candidaturas/{cand_id}/archivar",
        data={"accion": "restaurar", "volver": "/candidaturas?archivadas=1"},
        follow_redirects=False,
    )
    assert p_rest.status_code == 303
    assert base.execute("SELECT archivada FROM candidaturas WHERE id = ?", (cand_id,)).fetchone()[0] == 0


def test_cli_limpiar_funciona_con_sin_guardar_y_real(
    ruta_db: Path, base: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    emp = _empresa(base, "CLI Limpiar Corp")
    of_vieja = _oferta(
        base,
        emp,
        url="https://example.test/cli-vieja",
        fecha_publicacion="2025-01-01",
    )
    monkeypatch.setattr(cli, "abrir_base", lambda: db.preparar(ruta_db))

    assert cli.main(["limpiar", "--sin-guardar"]) == 0
    salida_sim = capsys.readouterr().out
    assert "No se guardó nada (--sin-guardar)." in salida_sim
    assert base.execute("SELECT archivada FROM ofertas WHERE id = ?", (of_vieja,)).fetchone()[0] == 0

    assert cli.main(["limpiar", "--dias", "14"]) == 0
    salida_real = capsys.readouterr().out
    assert "Archivadas por antigüedad (> 14 días): 1" in salida_real
    assert base.execute("SELECT archivada FROM ofertas WHERE id = ?", (of_vieja,)).fetchone()[0] == 1
