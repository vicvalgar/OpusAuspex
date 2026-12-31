"""Pruebas unitarias sin red del módulo geo_osm y migraciones 019-021."""

from __future__ import annotations

from pathlib import Path

from opus_auspex.datos.db import preparar
from opus_auspex.tools import geo_osm


def test_migraciones_019_020_021_se_aplican(tmp_path: Path) -> None:
    ruta = tmp_path / "migs.sqlite"
    with preparar(ruta) as base:
        tablas = {r[0] for r in base.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "cv_perfil" in tablas
        assert "empresa_geo" in tablas
        assert "geo_origen_cache" in tablas
        cols_emp = {r[1] for r in base.execute("PRAGMA table_info(empresas)")}
        assert "empresa_padre_id" in cols_emp
        assert "tipo_relacion" in cols_emp
        cols_geo = {r[1] for r in base.execute("PRAGMA table_info(empresa_geo)")}
        assert "precision" in cols_geo
        assert "fuente_direccion" in cols_geo


def test_normalizar_direccion_osm_y_cache(tmp_path: Path) -> None:
    assert (
        geo_osm.normalizar_direccion_osm("C/ Monte Carmelo, 71 3º C. (Sevilla), España")
        == "Calle Monte Carmelo, 71, Sevilla, España"
    )
    assert (
        geo_osm.normalizar_direccion_osm(
            "Avenida de la Aeronáutica, 10, Ed. Helios, Planta 3, Oficina 3, 41020, Sevilla"
        )
        == "Avenida de la Aeronáutica, 10, 41020, Sevilla"
    )
    assert geo_osm.es_consulta_solo_ciudad("Madrid, España") is True
    assert geo_osm.es_consulta_solo_ciudad("Calle Mayor 12, Madrid, España") is False

    ruta = tmp_path / "cache_dir.sqlite"
    with preparar(ruta) as base:
        base.execute(
            "INSERT INTO cache_paginas (url, texto, descargado_en, http_status, content_type, bytes) "
            "VALUES (?, ?, '2026-12-20T00:00:00Z', 200, 'text/html', 100)",
            (
                "https://acme-demo.es/aviso-legal",
                "Calle Mayor, 10, 28013, Madrid",
            ),
        )
        base.commit()
        dirs = geo_osm.buscar_direcciones_en_cache(
            base, empresa_nombre="Acme Demo", web="https://acme-demo.es", ciudad_pista="Madrid"
        )
        assert dirs
        assert "Calle Mayor, 10, 28013, Madrid" in dirs[0]
