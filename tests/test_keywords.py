"""Pruebas de extracción determinista, CLI, guardado y panel web de keywords."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opus_auspex import cli, config
from opus_auspex.datos.db import preparar
from opus_auspex.entorno import CLAVES_OBLIGATORIAS
from opus_auspex.ofertas.guardar import guardar_ofertas
from opus_auspex.ofertas.keywords import (
    FiltrosKeywords,
    consultar_keywords,
    exportar_csv,
    extraer_keywords,
    keywords_de_ofertas,
    ofertas_de_keyword,
    recalcular_keywords,
)
from opus_auspex.web import app as web_app


def _oferta_base(
    *,
    url: str,
    titulo: str,
    descripcion: str | None = "",
    empresa: str = "Datos Sur S.L.",
    tipo_titulo: str = "Válido",
    modalidad: str = "Híbrido",
) -> dict[str, object]:
    return {
        "url": url,
        "titulo": titulo,
        "empresa": empresa,
        "descripcion": descripcion,
        "tipo_titulo": tipo_titulo,
        "modalidad": modalidad,
        "estado": "Activa",
    }


def test_cargar_keywords_real_y_validaciones(tmp_path: Path) -> None:
    catalogo = config.cargar_keywords()
    assert catalogo.version >= 1
    assert len(catalogo.keywords) > 20
    assert catalogo.estado_de("SQL") == "tengo"
    assert catalogo.estado_de("Python") == "tengo"
    assert catalogo.estado_de("dbt") == "falta"

    # Alias de 1 carácter debe rechazarse para evitar falsos positivos.
    ruta_mal_alias = tmp_path / "keywords_mal_alias.yaml"
    ruta_mal_alias.write_text(
        """
version: 1
mi_cv:
  tengo: []
categorias:
  - id: lenguajes
    nombre: Lenguajes
    keywords:
      - nombre: R
        alias: [R]
""".strip(),
        encoding="utf-8",
    )
    with pytest.raises(config.ErrorConfiguracion, match="al menos 2 caracteres"):
        config.cargar_keywords(ruta_mal_alias)

    # Keywords duplicadas (aunque cambien tildes/mayúsculas) deben rechazarse.
    ruta_duplicada = tmp_path / "keywords_duplicada.yaml"
    ruta_duplicada.write_text(
        """
version: 1
mi_cv:
  tengo: []
categorias:
  - id: cat1
    nombre: Cat 1
    keywords:
      - nombre: Estadística
        alias: [Estadística]
  - id: cat2
    nombre: Cat 2
    keywords:
      - nombre: estadistica
        alias: [Statistics]
""".strip(),
        encoding="utf-8",
    )
    with pytest.raises(config.ErrorConfiguracion, match="repetida"):
        config.cargar_keywords(ruta_duplicada)


def test_extraccion_determinista_limites_tildes_y_ubicacion() -> None:
    catalogo = config.cargar_keywords()

    detectadas = extraer_keywords(
        titulo="Junior Data Analyst (Power BI y SQL)",
        descripcion=(
            "Buscamos perfil con experiencia en MySQL, DAX, Python/R y manejo "
            "de cuadros de mando. Nivel de inglés C1. No es necesario Docker."
        ),
        catalogo=catalogo,
    )
    por_nombre = {d.keyword: d for d in detectadas}

    assert por_nombre["Power BI"].en_titulo is True
    assert por_nombre["Power BI"].en_desc is False
    assert por_nombre["SQL"].en_titulo is True
    assert por_nombre["MySQL"].en_desc is True
    assert por_nombre["DAX"].en_desc is True
    assert por_nombre["R"].en_desc is True
    assert por_nombre["Python"].en_desc is True
    assert por_nombre["KPIs y Reporting"].en_desc is True
    assert por_nombre["Inglés"].en_desc is True
    assert por_nombre["Docker"].en_desc is True

    # `SQL` NO debe casar dentro de `MySQL`, ni `R` con palabras normales.
    solo_mysql = extraer_keywords(
        titulo="Administrador de sistemas",
        descripcion="Mantenimiento de MySQL, PostgreSQL y servidores Linux para crear informes.",
        catalogo=catalogo,
    )
    nombres_mysql = {d.keyword for d in solo_mysql}
    assert "MySQL" in nombres_mysql
    assert "PostgreSQL" in nombres_mysql
    assert "Linux" in nombres_mysql
    assert "SQL" not in nombres_mysql
    assert "R" not in nombres_mysql


def test_guardar_ofertas_extrae_y_conserva_keywords_al_actualizar(tmp_path: Path) -> None:
    ruta = tmp_path / "test.sqlite"
    base = preparar(ruta)
    try:
        momento = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
        url = "https://ejemplo.test/oferta/1"

        guardar_ofertas(
            [
                _oferta_base(
                    url=url,
                    titulo="Becario Data Analyst",
                    descripcion="Uso diario de SQL, Power BI y dbt Core.",
                )
            ],
            conexion=base,
            ahora=momento,
        )

        oferta_id = int(
            base.execute("SELECT id FROM ofertas WHERE url = ?", (url,)).fetchone()["id"]
        )
        kw_iniciales = {kw.keyword for kw in keywords_de_ofertas(base, [oferta_id])[oferta_id]}
        assert {"SQL", "Power BI", "dbt"}.issubset(kw_iniciales)

        # Actualizar la misma URL SIN descripción no debe borrar las keywords previas.
        guardar_ofertas(
            [
                _oferta_base(
                    url=url,
                    titulo="Junior Data Analyst",
                    descripcion="",
                )
            ],
            conexion=base,
            ahora=momento,
        )
        kw_tras_update = {kw.keyword for kw in keywords_de_ofertas(base, [oferta_id])[oferta_id]}
        assert {"SQL", "Power BI", "dbt"}.issubset(kw_tras_update)

        # ON DELETE CASCADE limpia `oferta_keywords` si se elimina la oferta.
        with base:
            base.execute("DELETE FROM ofertas WHERE id = ?", (oferta_id,))
        assert base.execute("SELECT COUNT(*) FROM oferta_keywords").fetchone()[0] == 0
    finally:
        base.close()


def test_recalcular_consultar_filtros_y_csv(tmp_path: Path) -> None:
    ruta = tmp_path / "test.sqlite"
    base = preparar(ruta)
    try:
        momento = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
        guardar_ofertas(
            [
                _oferta_base(
                    url="https://ejemplo.test/o/1",
                    titulo="Junior Data Analyst SQL",
                    descripcion="Power BI, DAX y dbt.",
                    tipo_titulo="Válido",
                ),
                _oferta_base(
                    url="https://ejemplo.test/o/2",
                    titulo="Business Analyst",
                    descripcion="Excel, SQL y Tableau.",
                    tipo_titulo="Relacionado",
                ),
                _oferta_base(
                    url="https://ejemplo.test/o/3",
                    titulo="Comercial de ventas",
                    descripcion="Excel y Docker.",
                    tipo_titulo="Descartado",
                ),
            ],
            conexion=base,
            ahora=momento,
        )

        # Borramos oferta_keywords para probar `recalcular_keywords` desde cero.
        with base:
            base.execute("DELETE FROM oferta_keywords")
        catalogo = config.cargar_keywords()
        balance = recalcular_keywords(base, catalogo)
        assert balance.ofertas_procesadas == 3
        assert balance.ofertas_con_keywords == 3

        # Por defecto (`utiles`) cuenta las 2 ofertas válidas/relacionadas y excluye la descartada.
        resumen = consultar_keywords(base, catalogo)
        assert resumen.total_ofertas == 2
        por_kw = {f.keyword: f for f in resumen.filas}
        assert por_kw["SQL"].ofertas == 2
        assert por_kw["SQL"].porcentaje == 100.0
        assert por_kw["SQL"].en_titulo == 1
        assert "Docker" not in por_kw

        # Filtro por `estado_cv=falta` y `tipo_titulo=Válido`.
        faltantes = consultar_keywords(
            base,
            catalogo,
            FiltrosKeywords(tipo_titulo="Válido", estado_cv="falta"),
        )
        assert faltantes.total_ofertas == 1
        assert {f.keyword for f in faltantes.filas} == {"DAX", "dbt"}
        assert faltantes.conteo_cv["tengo"] == 2  # SQL y Power BI siguen contados en conteo_cv

        # Búsqueda de ofertas que contienen `dbt`.
        ofertas_dbt = ofertas_de_keyword(base, "dbt", FiltrosKeywords())
        assert len(ofertas_dbt) == 1
        assert ofertas_dbt[0].titulo == "Junior Data Analyst SQL"

        # Exportación CSV con BOM, `;` y coma decimal.
        csv_texto = exportar_csv(resumen)
        assert csv_texto.startswith("\ufeffKeyword;Categoría;Ofertas;% ofertas;En título;Tu CV\n")
        assert "SQL;Lenguajes de programación y consulta;2;100,0;1;En tu CV" in csv_texto
    finally:
        base.close()


def test_cli_keywords_y_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ruta = tmp_path / "cli.sqlite"
    base = preparar(ruta)
    guardar_ofertas(
        [
            _oferta_base(
                url="https://ejemplo.test/cli/1",
                titulo="Junior Data Analyst",
                descripcion="SQL, Power BI y Airflow.",
                tipo_titulo="Válido",
            )
        ],
        conexion=base,
        ahora=datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc),
    )
    with base:
        base.execute("DELETE FROM oferta_keywords")
    base.close()

    monkeypatch.setattr(cli, "abrir_base", lambda: preparar(ruta))
    codigo = cli.main(["keywords", "--recalcular", "--top", "10"])
    assert codigo == 0
    salida = capsys.readouterr().out
    assert "Recalculadas 1 ofertas" in salida
    assert "Airflow" in salida
    assert "Power BI" in salida

    # `doctor --sin-red` también comprueba `config/keywords.yaml`.
    monkeypatch.setattr(
        cli, "leer_env", lambda: {clave: "dummy" for clave in CLAVES_OBLIGATORIAS}
    )
    monkeypatch.setattr(cli.db, "RUTA_POR_DEFECTO", ruta)
    assert cli.main(["doctor", "--sin-red"]) == 0
    salida_doc = capsys.readouterr().out
    assert "config/keywords.yaml" in salida_doc


def test_web_keywords_rutas_y_chips_en_detalle(tmp_path: Path) -> None:
    ruta = tmp_path / "web.sqlite"
    base = preparar(ruta)
    guardar_ofertas(
        [
            _oferta_base(
                url="https://ejemplo.test/web/1",
                titulo="Junior BI Analyst",
                descripcion="Experiencia con Power BI, SQL y Azure Data Factory.",
                empresa="Analítica Sevilla",
                tipo_titulo="Válido",
            )
        ],
        conexion=base,
        ahora=datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc),
    )
    empresa_id = int(
        base.execute(
            "SELECT id FROM empresas WHERE nombre = ?", ("Analítica Sevilla",)
        ).fetchone()["id"]
    )
    with base:
        base.execute("DELETE FROM oferta_keywords")
    base.close()

    cliente = TestClient(web_app.crear_app(ruta))

    # Estado inicial antes de recalcular.
    r_vacio = cliente.get("/keywords")
    assert r_vacio.status_code == 200
    assert "Recalcular ahora" in r_vacio.text

    # POST /keywords/recalcular redirige y deja los datos listos.
    r_post = cliente.post("/keywords/recalcular", follow_redirects=False)
    assert r_post.status_code == 303
    assert r_post.headers["location"] == "/keywords"

    r_ok = cliente.get("/keywords")
    assert r_ok.status_code == 200
    assert "Azure Data Factory" in r_ok.text
    assert "Power BI" in r_ok.text

    # Seleccionar una keyword muestra las ofertas concretas.
    r_kw = cliente.get("/keywords?keyword=Azure+Data+Factory")
    assert r_kw.status_code == 200
    assert "Junior BI Analyst" in r_kw.text
    assert "Analítica Sevilla" in r_kw.text

    # Descarga CSV.
    r_csv = cliente.get("/keywords.csv?estado=falta")
    assert r_csv.status_code == 200
    assert "text/csv" in r_csv.headers["content-type"]
    assert "Azure Data Factory" in r_csv.text
    assert "Power BI;" not in r_csv.text

    # Detalle de empresa muestra los chips de keywords en la oferta.
    r_det = cliente.get(f"/empresa/{empresa_id}")
    assert r_det.status_code == 200
    assert "kw-chips" in r_det.text
    assert "Azure Data Factory" in r_det.text
