"""Pruebas unitarias e integración para preferencias laborales configurables (/preferencias)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import httpx
import pytest
import respx
from starlette.testclient import TestClient

from opus_auspex import config
from opus_auspex.datos import db
from opus_auspex.tools.fuentes import monid
from opus_auspex.web import app as web_app
from opus_auspex.web import preferencias, triaje


@pytest.fixture()
def tmp_criterios(tmp_path: Path) -> Path:
    """Copia `config/criterios.yaml` a un directorio temporal para pruebas aisladas."""
    destino = tmp_path / "criterios.yaml"
    shutil.copyfile(config.DIR_CONFIG / "criterios.yaml", destino)
    return destino


def test_leer_preferencias_carga_datos_base(tmp_criterios: Path) -> None:
    """Lee la configuración inicial con las 52 provincias españolas disponibles."""
    vista = preferencias.leer_preferencias(tmp_criterios)
    assert vista.origen == "Madrid"
    assert "Madrid" in vista.ambitos
    assert len(vista.provincias_disponibles) >= 50
    assert "Data Analyst" in vista.validos_texto
    assert vista.nivel_buscado in {"practicas_y_junior", "solo_practicas"}


def test_guardar_preferencias_software_todos_y_nueva_provincia(tmp_criterios: Path) -> None:
    """Permite cambiar a desarrollo de software, nivel abierto y nuevas provincias."""
    plantilla = preferencias.PLANTILLAS_PERFIL["software"]
    nueva_ver = preferencias.guardar_preferencias(
        tmp_criterios,
        origen="Bilbao",
        ambitos=["Vizcaya", "Cantabria"],
        validos=", ".join(plantilla["validos"]),
        relacionados=", ".join(plantilla["relacionados"]),
        senales=", ".join(plantilla["senales"]),
        funciones=", ".join(plantilla["funciones"]),
        descartar=", ".join(plantilla["descartar"]),
        nivel_buscado="todos",
        salario_minimo=2000,
        corte_dentro_min=35,
        max_desplazamiento_min=60,
        extranjero_permitido=False,
    )

    assert nueva_ver == 2
    criterios = config.cargar_criterios(tmp_criterios)
    perfil = config.cargar_perfil(tmp_criterios)
    vista_guardada = preferencias.leer_preferencias(tmp_criterios)
    assert vista_guardada.origen == "Bilbao"
    assert "Cantabria" in criterios.desplazamiento_ambito
    assert any(
        config.clave_zona(z.zona) == "cantabria" for z in criterios.desplazamiento_tiempos
    )
    assert perfil.seniority_no_junior == ()
    assert "Backend Developer" in perfil.titulos_validos
    assert criterios.desplazamiento_fuera_de_rango == 60


def test_guardar_preferencias_invalida_no_corrompe_archivo(tmp_criterios: Path) -> None:
    """Si faltan datos clave o los umbrales son incoherentes, lanza ValueError sin tocar el YAML."""
    original = tmp_criterios.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="ciudad"):
        preferencias.guardar_preferencias(
            tmp_criterios,
            origen="   ",
            ambitos=["Madrid"],
            validos="Backend Developer",
            relacionados="",
            senales="python",
            funciones="Python",
            descartar="",
            nivel_buscado="practicas_y_junior",
            salario_minimo=1500,
            corte_dentro_min=40,
            max_desplazamiento_min=50,
            extranjero_permitido=True,
        )

    with pytest.raises(ValueError, match="provincia"):
        preferencias.guardar_preferencias(
            tmp_criterios,
            origen="Madrid",
            ambitos=[],
            validos="Backend Developer",
            relacionados="",
            senales="python",
            funciones="Python",
            descartar="",
            nivel_buscado="practicas_y_junior",
            salario_minimo=1500,
            corte_dentro_min=40,
            max_desplazamiento_min=50,
            extranjero_permitido=True,
        )

    with pytest.raises(ValueError, match="desplazamiento"):
        preferencias.guardar_preferencias(
            tmp_criterios,
            origen="Madrid",
            ambitos=["Madrid"],
            validos="Backend Developer",
            relacionados="",
            senales="python",
            funciones="Python",
            descartar="",
            nivel_buscado="practicas_y_junior",
            salario_minimo=1500,
            corte_dentro_min=50,
            max_desplazamiento_min=40,
            extranjero_permitido=True,
        )

    assert tmp_criterios.read_text(encoding="utf-8") == original
    assert not tmp_criterios.with_suffix(".yaml.tmp").exists()


def test_web_get_y_post_preferencias(tmp_path: Path, tmp_criterios: Path) -> None:
    """GET y POST /preferencias permiten editar preferencias laborales desde el panel."""
    ruta_db = tmp_path / "web.sqlite"
    db.preparar(ruta_db)
    app = web_app.crear_app(ruta_db, ruta_criterios=tmp_criterios)
    cliente = TestClient(app)

    resp_get = cliente.get("/preferencias")
    assert resp_get.status_code == 200
    assert "Preferencias laborales" in resp_get.text
    assert "Desarrollo de Software" in resp_get.text

    resp_post = cliente.post(
        "/preferencias",
        data={
            "origen": "Valencia",
            "ambitos": ["Valencia", "Castellón"],
            "validos": "Product Manager, Product Owner",
            "relacionados": "Business Analyst",
            "senales": "product manager, roadmap, agile",
            "funciones": "Roadmap, KPI, Agile",
            "descartar": "teleoperador",
            "nivel_buscado": "todos",
            "salario_minimo": "1900",
            "corte_dentro_min": "30",
            "max_desplazamiento_min": "55",
            "extranjero_permitido": "1",
        },
        follow_redirects=False,
    )
    assert resp_post.status_code == 303
    assert resp_post.headers["location"] == "/preferencias?guardado=1"

    resp_tras_guardar = cliente.get("/preferencias?guardado=1")
    assert resp_tras_guardar.status_code == 200
    assert "Preferencias guardadas" in resp_tras_guardar.text
    assert "Valencia" in resp_tras_guardar.text
    assert "Product Manager, Product Owner" in resp_tras_guardar.text

    perfil = config.cargar_perfil(tmp_criterios)
    assert "Product Manager" in perfil.titulos_validos
    assert perfil.seniority_no_junior == ()


def test_triaje_adapta_perfil_y_nivel_todos_desde_criterios(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Triaje (`Mi perfil` y `sin_senior`) respeta la profesión y el nivel guardados."""
    dir_cfg = tmp_path / "cfg"
    dir_cfg.mkdir()
    ruta_crit = dir_cfg / "criterios.yaml"
    shutil.copyfile(config.DIR_CONFIG / "criterios.yaml", ruta_crit)
    preferencias.guardar_preferencias(
        ruta_crit,
        origen="Madrid",
        ambitos=["Madrid"],
        validos="Backend Developer, Software Engineer",
        relacionados="Full Stack Developer",
        senales="backend, python, api",
        funciones="Python, FastAPI, Docker",
        descartar="comercial",
        nivel_buscado="todos",
        salario_minimo=2000,
        corte_dentro_min=40,
        max_desplazamiento_min=50,
        extranjero_permitido=True,
    )
    monkeypatch.setattr(config, "DIR_CONFIG", dir_cfg)

    ruta_db = tmp_path / "triaje.sqlite"
    db.preparar(ruta_db)
    conn: sqlite3.Connection = db.conectar(ruta_db)
    try:
        with conn:
            c1 = conn.execute(
                """
                INSERT INTO empresas (nombre, nombre_normalizado, sector, web, tipo_objetivo, descartada, favorita, creada_en)
                VALUES ('TechBackend', 'techbackend', 'Software', 'https://techbackend.es', 'oferta', 0, 0, '2026-12-16T00:00:00')
                """
            ).lastrowid
            c2 = conn.execute(
                """
                INSERT INTO empresas (nombre, nombre_normalizado, sector, web, tipo_objetivo, descartada, favorita, creada_en)
                VALUES ('VentasCorp', 'ventascorp', 'Comercial', 'https://ventascorp.es', 'oferta', 0, 0, '2026-12-16T00:00:00')
                """
            ).lastrowid
            conn.execute(
                """
                INSERT INTO ofertas (empresa_id, titulo, url, modalidad, ciudad, estado, descripcion, visto_primera_vez, visto_ultima_vez)
                VALUES (?, 'Senior Backend Developer', 'https://techbackend.es/jobs/1', 'Remoto', 'Madrid', 'Activa', 'Desarrollo de APIs Python con 4+ years de experiencia.', '2026-12-16', '2026-12-16')
                """,
                (c1,),
            )
            conn.execute(
                """
                INSERT INTO ofertas (empresa_id, titulo, url, modalidad, ciudad, estado, descripcion, visto_primera_vez, visto_ultima_vez)
                VALUES (?, 'Comercial Ventas B2B', 'https://ventascorp.es/jobs/1', 'Remoto', 'Madrid', 'Activa', 'Captación comercial.', '2026-12-16', '2026-12-16')
                """,
                (c2,),
            )

        tarjeta = triaje.obtener_siguiente_tarjeta(
            conn,
            filtro_datos=True,
            filtro_sin_senior=True,
        )
        assert tarjeta is not None
        assert tarjeta.empresa == "TechBackend"
        assert (
            triaje.contar_pendientes(
                conn,
                filtro_datos=True,
                filtro_sin_senior=True,
            )
            == 1
        )
    finally:
        conn.close()


def test_monid_usa_palabras_personalizadas_sin_red() -> None:
    """Cuando se pasan `palabras`, Monid consulta esa profesión en lugar de las de datos."""
    politica = config.cargar_fuentes()
    with respx.mock(assert_all_called=True) as router:
        ruta = router.post(monid.URL_RUN).mock(
            return_value=httpx.Response(
                200,
                json={
                    "output": {
                        "jobs": [
                            {
                                "job_id": "99",
                                "title": "Backend Developer",
                                "company": "ValDev SL",
                                "location": "Valencia, Spain",
                                "link": "https://www.linkedin.com/jobs/view/99/",
                                "posted_at": "2026-12-16",
                            }
                        ]
                    }
                },
            )
        )
        ofertas = monid.run(
            politica=politica,
            consultas_busqueda=["Backend Developer"],
            palabras=["Backend Developer"],
            ubicacion="Valencia, Spain",
            api_key="clave-prueba",
            esperar=lambda _s: None,
        )

    assert len(ofertas) == 1
    assert ofertas[0]["titulo"] == "Backend Developer"
    cuerpo = json.loads(ruta.calls[0].request.content.decode("utf-8"))
    assert cuerpo["input"]["queryParams"]["q"] == "Backend Developer"
    assert cuerpo["input"]["queryParams"]["location"] == "Valencia, Spain"
