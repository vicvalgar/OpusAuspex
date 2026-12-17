# -*- coding: utf-8 -*-
"""Pruebas de la distancia medida a la mejor oferta.

La regla de «mejor oferta» es la de la migración `003_v_resumen.sql`, y este
módulo la comprueba sobre las ofertas reales de una empresa: la misma regla,
la misma fila. Sin ofertas, sin empresa o sin conexión, el resultado es `None`
y la evaluación queda como siempre.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from opus_auspex.agente.desplazamiento_oferta import distancia_de_la_mejor_oferta
from opus_auspex.agente.guardar import normalizar_nombre
from opus_auspex.datos.db import preparar


def insertar_empresa(conexion, nombre: str, normalizado: str) -> int:
    cursor = conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, web,"
        " tipo_objetivo, creada_en)"
        " VALUES (?, ?, ?, 'oferta', '2026-11-18T00:00:00')",
        (nombre, normalizado, None),
    )
    return int(cursor.lastrowid)


_CONTADOR_URL = iter(range(1, 1000))


def insertar_oferta(
    conexion,
    empresa_id: int,
    *,
    estado: str,
    distancia_min,
    fecha_limite=None,
    fecha_publicacion=None,
    visto_ultima_vez="2026-11-10",
    url: str | None = None,
) -> None:
    if url is None:
        url = f"https://ejemplo.invalid/oferta-{next(_CONTADOR_URL)}"
    conexion.execute(
        "INSERT INTO ofertas (empresa_id, url, titulo, estado, distancia_min,"
        " fecha_limite, fecha_publicacion, visto_primera_vez,"
        " visto_ultima_vez)"
        " VALUES (?, ?, 'Oferta', ?, ?, ?, ?, ?, ?)",
        (empresa_id, url, estado, distancia_min, fecha_limite,
         fecha_publicacion, visto_ultima_vez, visto_ultima_vez),
    )


@pytest.fixture()
def conexion(tmp_path: Path):
    con = preparar(tmp_path / "test.sqlite")
    yield con
    con.close()


# --- Regla de «mejor oferta» -------------------------------------------------


def test_devuelve_la_distancia_de_la_unica_oferta(conexion) -> None:
    empresa_id = insertar_empresa(conexion, "Alfa", "alfa")
    insertar_oferta(conexion, empresa_id, estado="Activa", distancia_min=30)

    assert distancia_de_la_mejor_oferta(conexion, "Alfa") == 30


def test_la_activa_con_fecha_limite_mas_proxima_y_futura_gana(conexion) -> None:
    empresa_id = insertar_empresa(conexion, "Beta", "beta")
    # Caducada vista ayer: pierde contra una Activa futura.
    insertar_oferta(
        conexion, empresa_id, estado="Caducada", distancia_min=5,
        visto_ultima_vez="2026-11-17",
    )
    insertar_oferta(
        conexion, empresa_id, estado="Activa", distancia_min=45,
        fecha_limite="2030-01-01",
    )
    insertar_oferta(
        conexion, empresa_id, estado="Activa", distancia_min=60,
        fecha_limite="2031-01-01",
    )

    assert distancia_de_la_mejor_oferta(conexion, "Beta") == 45


def test_la_activa_mas_reciente_gana_cuando_no_hay_fecha_limite(conexion) -> None:
    empresa_id = insertar_empresa(conexion, "Gamma", "gamma")
    insertar_oferta(
        conexion, empresa_id, estado="Activa", distancia_min=20,
        fecha_publicacion="2020-01-01",
    )
    insertar_oferta(
        conexion, empresa_id, estado="Activa", distancia_min=35,
        fecha_publicacion="2026-01-01",
    )

    assert distancia_de_la_mejor_oferta(conexion, "Gamma") == 35


def test_el_nombre_se_normaliza_como_en_guardar(conexion) -> None:
    # La clave es la misma que usa `guardar`: `normalizar_nombre` quita los
    # sufijos societarios del final («Delta S.L.» -> «delta»), y no se adivina.
    clave = normalizar_nombre("Delta S.L.")
    assert clave == "delta"
    insertar_empresa(conexion, "Delta S.L.", clave)
    for forma in ("  DELTA S.L. ", "Delta, S. L.", "delta sl ltd "):
        assert distancia_de_la_mejor_oferta(conexion, forma) is None, forma
    empresa_id = conexion.execute(
        "SELECT id FROM empresas WHERE nombre_normalizado = 'delta'"
    ).fetchone()["id"]
    insertar_oferta(conexion, empresa_id, estado="Activa", distancia_min=15)
    for forma in ("  DELTA S.L. ", "Delta, S. L."):
        assert distancia_de_la_mejor_oferta(conexion, forma) == 15, forma


# --- Casos sin distancia ------------------------------------------------------


def test_una_empresa_sin_ofertas_da_none(conexion) -> None:
    insertar_empresa(conexion, "Epsilon", "epsilon")

    assert distancia_de_la_mejor_oferta(conexion, "Epsilon") is None


def test_una_empresa_desconocida_da_none(conexion) -> None:
    assert distancia_de_la_mejor_oferta(conexion, "No existe") is None


def test_una_oferta_remota_o_sin_medida_da_none(conexion) -> None:
    empresa_id = insertar_empresa(conexion, "Zeta", "zeta")
    insertar_oferta(conexion, empresa_id, estado="Activa", distancia_min=None)

    assert distancia_de_la_mejor_oferta(conexion, "Zeta") is None


def test_sin_conexion_o_sin_nombre_da_none(conexion) -> None:
    assert distancia_de_la_mejor_oferta(None, "Alfa") is None
    assert distancia_de_la_mejor_oferta(conexion, "") is None
    assert distancia_de_la_mejor_oferta(conexion, None) is None
