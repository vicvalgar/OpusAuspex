"""Pruebas de `/ejecuciones`: agregados, filtros y alerta de gasto mensual."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from opus_auspex.datos.db import preparar
from opus_auspex.web import app as web_app
from opus_auspex.web import ejecuciones as ejecuciones_mod


def _insertar_empresa(base: sqlite3.Connection, nombre: str) -> int:
    cur = base.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, tipo_objetivo, creada_en) "
        "VALUES (?, ?, 'prospeccion', '2026-12-01')",
        (nombre, nombre.casefold()),
    )
    return int(cur.lastrowid)


def _insertar_ejecucion(
    base: sqlite3.Connection,
    *,
    inicio: str,
    tipo: str,
    resultado: str,
    coste_eur: float,
    tokens_entrada: int = 1000,
    tokens_salida: int = 200,
    empresa_id: int | None = None,
    modelo: str = "mistral-small-latest",
    error: str | None = None,
) -> None:
    base.execute(
        "INSERT INTO ejecuciones "
        "(inicio, fin, tipo, empresa_id, modelo, tokens_entrada, tokens_salida, "
        " busquedas, paginas_leidas, coste_estimado_eur, resultado, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 2, 3, ?, ?, ?)",
        (
            inicio,
            inicio,
            tipo,
            empresa_id,
            modelo,
            tokens_entrada,
            tokens_salida,
            coste_eur,
            resultado,
            error,
        ),
    )


def test_agregacion_mensual_por_tipo_y_errores(tmp_path: Path) -> None:
    ruta = tmp_path / "ejecuciones.sqlite"
    with preparar(ruta) as base:
        emp_id = _insertar_empresa(base, "Datos Sur")
        _insertar_ejecucion(
            base,
            inicio="2026-11-15T10:00:00",
            tipo="investigacion",
            resultado="ok",
            coste_eur=1.50,
            tokens_entrada=5000,
            tokens_salida=600,
            empresa_id=emp_id,
        )
        _insertar_ejecucion(
            base,
            inicio="2026-12-02T09:00:00",
            tipo="investigacion",
            resultado="error",
            coste_eur=0.40,
            empresa_id=emp_id,
            error="HTTP 400 al llamar a la API",
        )
        _insertar_ejecucion(
            base,
            inicio="2026-12-03T09:00:00",
            tipo="verificacion",
            resultado="error",
            coste_eur=0.60,
            empresa_id=emp_id,
            error="HTTP 400   al llamar a la API",
        )
        _insertar_ejecucion(
            base,
            inicio="2026-12-04T09:00:00",
            tipo="sector",
            resultado="tope_alcanzado",
            coste_eur=0.25,
            error="tope de iteraciones alcanzado",
        )
        base.commit()

        vista = ejecuciones_mod.leer_ejecuciones(
            base, hoy=date(2026, 12, 10), limite_eur=10.0
        )

    assert vista.total == 4
    assert vista.ok == 1
    assert vista.errores == 2
    assert vista.topes == 1
    assert vista.aviso_gasto is None
    assert round(vista.gasto_mes_eur, 2) == 1.25
    assert round(vista.coste_total_eur, 2) == 2.75

    # Meses ordenados descendente: 2026-12 antes que 2026-11.
    assert [m.mes for m in vista.por_mes] == ["2026-12", "2026-11"]
    assert vista.por_mes[0].errores == 2
    assert vista.por_mes[0].topes == 1

    # Tipos agrupados correctamente.
    por_tipo = {t.tipo: t for t in vista.por_tipo}
    assert por_tipo["investigacion"].total == 2
    assert por_tipo["investigacion"].ok == 1
    assert por_tipo["investigacion"].errores == 1
    assert por_tipo["sector"].topes == 1

    # Errores normalizados (los espacios múltiples se colapsan y se agrupan).
    assert vista.errores_frecuentes[0].mensaje == "HTTP 400 al llamar a la API"
    assert vista.errores_frecuentes[0].cantidad == 2


def test_filtros_y_alerta_gasto_mensual(tmp_path: Path) -> None:
    ruta = tmp_path / "alerta.sqlite"
    with preparar(ruta) as base:
        _insertar_ejecucion(
            base,
            inicio="2026-12-01T10:00:00",
            tipo="investigacion",
            resultado="ok",
            coste_eur=4.50,
        )
        _insertar_ejecucion(
            base,
            inicio="2026-12-05T10:00:00",
            tipo="verificacion",
            resultado="error",
            coste_eur=6.00,
            error="timeout de red",
        )
        base.commit()

        assert (
            ejecuciones_mod.aviso_gasto_mensual(
                base, hoy=date(2026, 12, 10), limite_eur=12.0
            )
            is None
        )
        aviso = ejecuciones_mod.aviso_gasto_mensual(
            base, hoy=date(2026, 12, 10), limite_eur=10.0
        )
        assert aviso is not None
        assert "10,50 €" in aviso
        assert "10,00 €" in aviso

        filtrada = ejecuciones_mod.leer_ejecuciones(
            base,
            hoy=date(2026, 12, 10),
            limite_eur=10.0,
            tipo="verificacion",
            resultado="error",
        )
        assert len(filtrada.recientes) == 1
        assert filtrada.recientes[0].tipo == "verificacion"
        assert filtrada.recientes[0].resultado == "error"

        # Un filtro fuera de catálogo se ignora sin fallar.
        invalida = ejecuciones_mod.leer_ejecuciones(
            base,
            hoy=date(2026, 12, 10),
            limite_eur=10.0,
            tipo="inventado",
            resultado="ninguno",
        )
        assert invalida.filtro_tipo is None
        assert invalida.filtro_resultado is None
        assert len(invalida.recientes) == 2


def test_rutas_web_ejecuciones_y_aviso_en_portada(tmp_path: Path) -> None:
    ruta = tmp_path / "web_ej.sqlite"
    with preparar(ruta) as base:
        emp_id = _insertar_empresa(base, "Andalucía Analítica")
        _insertar_ejecucion(
            base,
            inicio="2026-12-10T11:30:00",
            tipo="investigacion",
            resultado="ok",
            coste_eur=11.20,
            empresa_id=emp_id,
        )
        _insertar_ejecucion(
            base,
            inicio="2026-12-11T12:00:00",
            tipo="verificacion",
            resultado="error",
            coste_eur=0.30,
            empresa_id=emp_id,
            error="Falta cita literal",
        )
        base.commit()

    app = web_app.crear_app(ruta, hoy=date(2026, 12, 14))
    cliente = TestClient(app)

    portada = cliente.get("/")
    assert portada.status_code == 200
    assert 'id="aviso-gasto"' in portada.text
    assert "/ejecuciones" in portada.text
    assert "11,50 €" in portada.text

    pagina = cliente.get("/ejecuciones")
    assert pagina.status_code == 200
    assert "Ejecuciones y coste" in pagina.text
    assert "Andalucía Analítica" in pagina.text
    assert "Falta cita literal" in pagina.text

    filtrada = cliente.get("/ejecuciones?tipo=verificacion&resultado=error")
    assert filtrada.status_code == 200
    assert "Quitar filtros" in filtrada.text
    assert "Falta cita literal" in filtrada.text
