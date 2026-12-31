"""Pruebas de operaciones web y pre-check del motor local en OpusAuspex."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from opus_auspex.datos import db
from opus_auspex.web import app as web_app
from opus_auspex.web import operaciones


def _base_demo(tmp_path: Path) -> Path:
    ruta = tmp_path / "ops.sqlite"
    con = db.preparar(ruta)
    con.executemany(
        "INSERT INTO empresas (id, nombre, nombre_normalizado, tipo_objetivo, creada_en) VALUES (?, ?, ?, 'oferta', '2026-12-01')",
        [
            (1, "Aprobada Sin Eval", "aprobada sin eval"),
            (2, "No Votada", "no votada"),
        ],
    )
    con.execute(
        "INSERT INTO triaje_empresas (empresa_id, voto, fecha) VALUES (1, 'superlike', '2026-12-22')"
    )
    con.commit()
    con.close()
    return ruta


def test_api_operaciones_estado(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        operaciones,
        "estado_motor_local",
        lambda **_: operaciones.EstadoMotorLocal(
            activo=False,
            base_url="http://127.0.0.1:8888/v1",
            modelo="local-test",
            detalle="Apagado",
        ),
    )
    ruta = _base_demo(tmp_path)
    cliente = TestClient(web_app.crear_app(ruta_db=ruta))
    r = cliente.get("/api/operaciones/estado")
    assert r.status_code == 200
    datos = r.json()
    assert datos["motor"]["activo"] is False
    assert "tarea" in datos


def test_evaluar_aprobadas_bloquea_si_motor_apagado(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        operaciones,
        "estado_motor_local",
        lambda **_: operaciones.EstadoMotorLocal(
            activo=False,
            base_url="http://127.0.0.1:8888/v1",
            modelo="local-test",
            detalle="Apagado",
        ),
    )
    ruta = _base_demo(tmp_path)
    cliente = TestClient(web_app.crear_app(ruta_db=ruta))
    r = cliente.post(
        "/operaciones/evaluar-aprobadas",
        data={"volver": "/candidaturas"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "op_err=" in r.headers["location"]

    con = db.preparar(ruta)
    assert con.execute("SELECT COUNT(*) FROM ejecuciones").fetchone()[0] == 0
    con.close()


def test_aprobadas_respetan_max_intentos_y_helpers(tmp_path: Path) -> None:
    ruta = _base_demo(tmp_path)
    con = db.preparar(ruta)
    for i in range(3):
        con.execute(
            "INSERT INTO ejecuciones (inicio, fin, tipo, empresa_id, modelo, resultado, error)"
            " VALUES (?, ?, 'investigacion', 1, 'local-test', 'error', 'Sin páginas')",
            (f"2026-12-27T10:0{i}:00+00:00", f"2026-12-27T10:0{i}:05+00:00"),
        )
    con.commit()

    assert operaciones.leer_aprobadas_sin_evaluar(con, limite=10, max_intentos=3) == []
    assert operaciones.contar_aprobadas_agotadas(con, max_intentos=3) == 1
    assert operaciones.leer_aprobadas_sin_evaluar(con, limite=10) == ["Aprobada Sin Eval"]

    assert operaciones._persistir_web_si_falta(con, 1, "https://aprobada.example") is True
    assert operaciones._persistir_web_si_falta(con, 1, "https://otra.example") is False
    assert operaciones._persistir_web_si_falta(con, 2, "https://aprobada.example") is False

    con.execute(
        "INSERT INTO ejecuciones (inicio, fin, tipo, empresa_id, modelo, resultado, error)"
        " VALUES ('2026-12-27T11:00:00+00:00', '2026-12-27T11:00:05+00:00', 'investigacion', 1, 'local-test', 'ok', NULL)"
    )
    con.commit()
    operaciones._marcar_ultima_ejecucion_error(con, emp_id=1, motivo="cobertura 0.00")
    ultima = con.execute(
        "SELECT resultado, error FROM ejecuciones WHERE empresa_id = 1 ORDER BY id DESC LIMIT 1"
    ).fetchone()
    con.close()
    assert ultima["resultado"] == "error"
    assert "cobertura 0.00" in ultima["error"]

    assert "HTTP 403" in operaciones._formatear_motivo_con_avisos("0 páginas", ["https://x.test: HTTP 403"])
    assert operaciones._es_pausa_ddg("0 páginas", ["DuckDuckGo en pausa tras bloqueo"]) is True
    assert operaciones._es_pausa_ddg("0 páginas", ["robots.txt deniega"]) is False

    cliente = TestClient(web_app.crear_app(ruta_db=ruta))
    r = cliente.post(
        "/operaciones/evaluar-aprobadas",
        data={"volver": "/candidaturas"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "agotaron" in r.headers["location"]
