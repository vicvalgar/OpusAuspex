"""Pruebas del comparador lado a lado (`/comparar`)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from opus_auspex.datos.db import preparar
from opus_auspex.web import app as web_app
from opus_auspex.web import comparar as comparar_mod


def _crear_evaluada(
    base: sqlite3.Connection,
    nombre: str,
    *,
    nota: float,
    cobertura: float,
    banda: str,
    sector: str = "Consultoría",
    empleados: str = "500",
    modalidad: str = "Híbrido",
) -> int:
    cur_emp = base.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, sector, tipo_objetivo, creada_en) "
        "VALUES (?, ?, ?, 'oferta', '2026-12-01')",
        (nombre, nombre.casefold(), sector),
    )
    emp_id = int(cur_emp.lastrowid)
    ficha = {
        "datos": {
            "sector": {"valor": sector, "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
            "n_empleados": {"valor": empleados, "tipo": "estimacion", "confianza": "Media", "fuentes": []},
            "sede_local": {"valor": "Sí", "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
            "modalidad": {"valor": modalidad, "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
            "distancia_min_coche": {"valor": 25, "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
            "madurez_datos": {"valor": "Consolidado", "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
            "practicas_programa": {"valor": "No verificado", "tipo": "no_verificado", "confianza": "Baja", "fuentes": []},
            "titulo_puesto": {"valor": "Data Analyst", "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
        }
    }
    cur_ev = base.execute(
        "INSERT INTO evaluaciones "
        "(empresa_id, fecha_consulta, version_criterios, ficha_json, nota_encaje, "
        " cobertura, confianza_global, banda) "
        "VALUES (?, '2026-12-05', 6, ?, ?, ?, 'Media', ?)",
        (emp_id, json.dumps(ficha, ensure_ascii=False), nota, cobertura, banda),
    )
    ev_id = int(cur_ev.lastrowid)
    base.execute(
        "INSERT INTO subnotas (evaluacion_id, criterio, nota, peso, evidencia, no_verificado) "
        "VALUES (?, 'madurez_datos_y_stack', ?, 35, 'Usa SQL y Power BI', 0)",
        (ev_id, nota),
    )
    return emp_id


def test_parsear_ids_soporta_ambos_formatos_y_limita_a_cuatro() -> None:
    assert comparar_mod.parsear_ids({"ids": "3,1,3,abc,-2,5,7,9"}) == [3, 1, 5, 7]
    assert comparar_mod.parsear_ids(
        {"id1": "10", "id2": "", "id3": "4", "id4": "10"}
    ) == [10, 4]
    assert comparar_mod.parsear_ids({}) == []


def test_seleccion_automatica_y_filas_comparadas(tmp_path: Path) -> None:
    ruta = tmp_path / "comparar.sqlite"
    with preparar(ruta) as base:
        e1 = _crear_evaluada(base, "Alfa Datos", nota=8.4, cobertura=0.85, banda="Prioridad alta")
        e2 = _crear_evaluada(base, "Beta BI", nota=7.6, cobertura=0.80, banda="Candidatar")
        e3 = _crear_evaluada(base, "Gamma ETL", nota=6.5, cobertura=0.60, banda="Candidatar")
        e4 = _crear_evaluada(base, "Delta Cloud", nota=5.8, cobertura=0.60, banda="Reserva")
        e5 = _crear_evaluada(base, "Epsilon Lab", nota=4.2, cobertura=0.50, banda="Descartar")
        base.execute(
            "INSERT INTO ofertas (empresa_id, url, titulo, ciudad, estado, visto_primera_vez, visto_ultima_vez) "
            "VALUES (?, 'https://ejemplo.es/oferta/1', 'Becario BI', 'Sevilla', 'Activa', '2026-12-05', '2026-12-05')",
            (e1,),
        )
        base.commit()

        # Sin IDs -> selecciona las 4 mejores automáticamente.
        vista_auto = comparar_mod.leer_comparacion(base, [], margen=0.3)
        assert vista_auto.seleccion_automatica is True
        assert list(vista_auto.seleccionados) == [e1, e2, e3, e4]
        assert e5 not in vista_auto.seleccionados
        assert len(vista_auto.opciones) == 5
        assert len(vista_auto.filas_campos) == 8
        assert len(vista_auto.filas_subnotas) == 4
        assert vista_auto.empresas[0].ofertas_activas == 1
        assert vista_auto.empresas[0].mejor_oferta is not None
        assert vista_auto.empresas[0].mejor_oferta.titulo == "Becario BI"

        # IDs explícitos con un ID inexistente -> filtra el inexistente sin fallar.
        vista_manual = comparar_mod.leer_comparacion(base, [e5, 99999, e1], margen=0.3)
        assert vista_manual.seleccion_automatica is False
        assert list(vista_manual.seleccionados) == [e5, e1]
        assert [e.detalle.empresa for e in vista_manual.empresas] == [
            "Epsilon Lab",
            "Alfa Datos",
        ]


def test_ruta_web_comparar_vacia_y_con_datos(tmp_path: Path) -> None:
    ruta_vacia = tmp_path / "vacia.sqlite"
    with preparar(ruta_vacia):
        pass
    cliente_vacio = TestClient(web_app.crear_app(ruta_vacia))
    resp_vacia = cliente_vacio.get("/comparar")
    assert resp_vacia.status_code == 200
    assert "al menos dos empresas evaluadas" in resp_vacia.text

    ruta = tmp_path / "llena.sqlite"
    with preparar(ruta) as base:
        e1 = _crear_evaluada(base, "Sevilla Data", nota=8.8, cobertura=0.85, banda="Prioridad alta")
        e2 = _crear_evaluada(base, "Triana Analytics", nota=7.2, cobertura=0.75, banda="Candidatar")
        base.commit()

    cliente = TestClient(web_app.crear_app(ruta))
    resp_auto = cliente.get("/comparar")
    assert resp_auto.status_code == 200
    assert "Sevilla Data" in resp_auto.text
    assert "Triana Analytics" in resp_auto.text
    assert "Prioridad alta" in resp_auto.text

    resp_query = cliente.get(f"/comparar?id1={e2}&id2={e1}")
    assert resp_query.status_code == 200
    assert "Comparando 2 empresas: Triana Analytics, Sevilla Data." in resp_query.text
    assert "Restablecer mejores" in resp_query.text
