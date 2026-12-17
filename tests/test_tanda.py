"""Pruebas unitarias de `opus_auspex.empresas.tanda.empresas_sin_nota`."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from opus_auspex.datos.db import preparar
from opus_auspex.empresas.tanda import empresas_sin_nota


def _crear_empresa(
    base: sqlite3.Connection,
    nombre: str,
    *,
    tipo_objetivo: str = "oferta",
    creada_en: str = "2026-11-01T00:00:00+00:00",
    descartada: int = 0,
) -> int:
    cur = base.execute(
        "INSERT INTO empresas "
        "(nombre, nombre_normalizado, tipo_objetivo, creada_en, descartada) "
        "VALUES (?, ?, ?, ?, ?)",
        (nombre, nombre.casefold(), tipo_objetivo, creada_en, descartada),
    )
    return int(cur.lastrowid)


def _crear_oferta(
    base: sqlite3.Connection,
    empresa_id: int,
    url: str,
    *,
    estado: str = "Activa",
    tipo_titulo: str | None = "Válido",
) -> None:
    base.execute(
        "INSERT INTO ofertas "
        "(empresa_id, url, titulo, estado, tipo_titulo, visto_primera_vez, visto_ultima_vez) "
        "VALUES (?, ?, 'Data Analyst', ?, ?, '2026-11-01', '2026-11-01')",
        (empresa_id, url, estado, tipo_titulo),
    )


def test_prioriza_ofertas_activas_utiles_y_mantiene_fifo(tmp_path: Path) -> None:
    ruta = tmp_path / "tanda_prio.sqlite"
    with preparar(ruta) as base:
        # Más antiguas pero sin oferta útil activa:
        _crear_empresa(base, "Prospeccion Antigua", tipo_objetivo="prospeccion", creada_en="2026-10-01")
        caducada = _crear_empresa(base, "Con Oferta Caducada", tipo_objetivo="oferta", creada_en="2026-10-02")
        _crear_oferta(base, caducada, "https://ej.es/1", estado="Caducada", tipo_titulo="Válido")

        # Más recientes pero con oferta activa Válido o Relacionado:
        rel = _crear_empresa(base, "Con Relacionada Activa", tipo_objetivo="oferta", creada_en="2026-11-05")
        _crear_oferta(base, rel, "https://ej.es/2", estado="Activa", tipo_titulo="Relacionado")

        val = _crear_empresa(base, "Con Valida Activa", tipo_objetivo="oferta", creada_en="2026-11-10")
        _crear_oferta(base, val, "https://ej.es/3", estado="Activa", tipo_titulo="Válido")

        base.commit()

        cola = empresas_sin_nota(base, tope=10, max_intentos=3)

    assert cola.empresas == (
        "Con Relacionada Activa",
        "Con Valida Activa",
        "Prospeccion Antigua",
        "Con Oferta Caducada",
    )
    assert cola.pendientes == 0


def test_excluye_track_oferta_solo_con_descartadas_y_mantiene_prospeccion(tmp_path: Path) -> None:
    ruta = tmp_path / "tanda_filtro.sqlite"
    with preparar(ruta) as base:
        solo_desc = _crear_empresa(base, "Solo Descartada", tipo_objetivo="oferta", creada_en="2026-11-01")
        _crear_oferta(base, solo_desc, "https://ej.es/d1", estado="Activa", tipo_titulo="Descartado")

        mixta = _crear_empresa(base, "Mixta", tipo_objetivo="oferta", creada_en="2026-11-02")
        _crear_oferta(base, mixta, "https://ej.es/m1", estado="Activa", tipo_titulo="Descartado")
        _crear_oferta(base, mixta, "https://ej.es/m2", estado="Activa", tipo_titulo="Válido")

        sin_clasificar = _crear_empresa(base, "Sin Clasificar", tipo_objetivo="oferta", creada_en="2026-11-03")
        _crear_oferta(base, sin_clasificar, "https://ej.es/sc", estado="Activa", tipo_titulo=None)

        prosp_sin = _crear_empresa(base, "Prospeccion Sin Oferta", tipo_objetivo="prospeccion", creada_en="2026-11-04")
        prosp_desc = _crear_empresa(base, "Prospeccion Con Descartada", tipo_objetivo="prospeccion", creada_en="2026-11-05")
        _crear_oferta(base, prosp_desc, "https://ej.es/pd", estado="Activa", tipo_titulo="Descartado")

        base.commit()

        cola = empresas_sin_nota(base, tope=10, max_intentos=3)

    assert "Solo Descartada" not in cola.empresas
    assert "Mixta" in cola.empresas
    assert "Sin Clasificar" in cola.empresas
    assert "Prospeccion Sin Oferta" in cola.empresas
    assert "Prospeccion Con Descartada" in cola.empresas
    # Mixta debe ir primero por tener oferta activa Válido.
    assert cola.empresas[0] == "Mixta"
    assert prosp_sin > 0


def test_respeta_descartada_y_cuenta_agotadas(tmp_path: Path) -> None:
    ruta = tmp_path / "tanda_agotadas.sqlite"
    with preparar(ruta) as base:
        _crear_empresa(base, "Rechazada Web", descartada=1, creada_en="2026-11-01")
        agotada = _crear_empresa(base, "Agotada", creada_en="2026-11-02")
        for i in range(3):
            base.execute(
                "INSERT INTO ejecuciones (inicio, tipo, empresa_id, resultado) "
                "VALUES (?, 'investigacion', ?, 'error')",
                (f"2026-11-0{i + 1}", agotada),
            )
        # Los intentos de tipo 'sector' no agotan la cola de evaluación.
        con_sector = _crear_empresa(base, "Con Sector", tipo_objetivo="prospeccion", creada_en="2026-11-03")
        for i in range(5):
            base.execute(
                "INSERT INTO ejecuciones (inicio, tipo, empresa_id, resultado) "
                "VALUES (?, 'sector', ?, 'error')",
                (f"2026-11-0{i + 1}", con_sector),
            )
        base.commit()

        cola = empresas_sin_nota(base, tope=10, max_intentos=3)

    assert cola.empresas == ("Con Sector",)
    assert cola.agotadas == 1
