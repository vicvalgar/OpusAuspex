"""Pruebas de borradores ES/EN y modos rápidos visibles en Triaje."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from opus_auspex.datos import db
from opus_auspex.web import app as web_app
from opus_auspex.web import mensajes


def _base_demo(tmp_path: Path) -> Path:
    ruta = tmp_path / "mensajes.sqlite"
    con = db.preparar(ruta)
    con.execute(
        """
        INSERT INTO empresas (id, nombre, nombre_normalizado, sector, web, tipo_objetivo, creada_en)
        VALUES (1, 'Acme Data', 'acme data', 'Análisis de datos y modelado predictivo', 'https://acme.test', 'prospeccion', '2026-12-01')
        """
    )
    con.commit()
    con.close()
    return ruta


def test_borradores_es_y_en_sin_datos_personales() -> None:
    for idioma, saludo in (("es", "Buenos días,"), ("en", "Good morning,")):
        b = mensajes.construir_borrador(
            empresa_id=1,
            empresa="Acme Data",
            tipo_objetivo="prospeccion",
            sector="Análisis de datos y modelado predictivo",
            idioma=idioma,
        )
        assert b.correo_cuerpo.startswith(saludo)
        assert "Acme Data" in b.correo_cuerpo
        assert b.mailto_url.startswith("mailto:?subject=")
        for texto in (b.correo_cuerpo, b.form_formacion, b.form_por_que):
            assert "—" not in texto
            assert ";" not in texto
            assert "!" not in texto
            assert "Víctor" not in texto
            assert "CEU" not in texto
            assert "Sevilla" not in texto
            assert "Seville" not in texto
    b_en = mensajes.construir_borrador(
        empresa_id=1,
        empresa="Acme Data",
        tipo_objetivo="prospeccion",
        sector="Análisis de datos y modelado predictivo",
        idioma="en",
    )
    assert "data analysis and predictive modeling" in b_en.correo_cuerpo


def test_rutas_correo_y_triaje_modos_rapidos(tmp_path: Path) -> None:
    ruta = _base_demo(tmp_path)
    cliente = TestClient(web_app.crear_app(ruta_db=ruta))

    r_correo = cliente.get("/empresa/1/correo")
    assert r_correo.status_code == 200
    assert "Correo en frío" in r_correo.text
    assert 'data-lang-btn="en"' in r_correo.text
    assert "Good morning," in r_correo.text
    assert "mailto:" in r_correo.text

    r_triaje = cliente.get("/triaje")
    assert r_triaje.status_code == 200
    assert 'class="triaje-modos-rapidos"' in r_triaje.text
    assert "Prospección local" in r_triaje.text
