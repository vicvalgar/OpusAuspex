"""Pruebas de las mejoras de extracción, verificación y resolución web."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import respx

from opus_auspex.agente.extractor_rapido import investigar_rapido
from opus_auspex.agente.modelo import ClienteModelo, Uso
from opus_auspex.agente.presupuesto import Consumo
from opus_auspex.agente.segundo_pase import _interpretar
from opus_auspex.config import cargar_fuentes
from opus_auspex.datos import db
from opus_auspex.empresas import tanda as tanda_mod
from opus_auspex.tools.resolver_web_empresa import (
    _host_aceptado,
    buscar_urls_permitidas,
)


def test_tlds_y_subdominios_gubernamentales() -> None:
    politica = cargar_fuentes()
    assert "gov" in politica.tlds_de_otros_paises
    assert "mil" in politica.tlds_de_otros_paises
    assert _host_aceptado("https://www.census.gov/data", "CENSUS SA", politica) is None
    assert _host_aceptado("https://census.statssa.gov.za/", "CENSUS SA", politica) is None
    assert _host_aceptado("https://sede.agenciatributaria.gob.es/", "Agencia", politica) is None


@respx.mock
def test_buscar_urls_permitidas_filtra_por_allowlist_y_empresa(tmp_path: Path) -> None:
    politica = cargar_fuentes()
    html = (
        '<a href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.linkedin.com%2Fcompany%2Fdemo">LI</a>'
        '<a href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fblog-raro.example%2Fnota">Otro</a>'
        '<a href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.cnmc.es%2Fexpedientes%2Fdemo">CNMC</a>'
        '<a href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fcareers.acme-demo.es%2Fdatos">Careers</a>'
    )
    respx.get("https://html.duckduckgo.com/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
    )
    respx.get(url__startswith="https://html.duckduckgo.com/html/").mock(
        return_value=httpx.Response(200, text=html)
    )
    con = db.preparar(tmp_path / "ddg.sqlite")
    urls = buscar_urls_permitidas(
        '"Acme Demo" sancion',
        politica=politica,
        conexion=con,
        dominios_extra=frozenset({"acme-demo.es"}),
        max_resultados=4,
        esperar=lambda _: None,
    )
    con.close()
    assert urls == [
        "https://www.cnmc.es/expedientes/demo",
        "https://careers.acme-demo.es/datos",
    ]


def test_segundo_pase_admite_no_verificado_sin_valor_neutro() -> None:
    cruda = json.dumps(
        {
            "veredicto": "corregir",
            "correcciones": [],
            "subnotas_a_ajustar": [
                {
                    "criterio": "reputacion_y_conflictos",
                    "nota_nueva": 0,
                    "no_verificado": True,
                    "motivo": "Sin fuente respaldada: pasa a no_verificado.",
                }
            ],
            "pendiente": [],
            "avisos": [],
        }
    )
    res = _interpretar(cruda, modelo="local", uso=Uso(), consumo=Consumo(), coste=0.0)
    rep = res.subnotas["reputacion_y_conflictos"]
    assert rep["no_verificado"] is True
    assert rep["nota"] == 0


@respx.mock
def test_extractor_rapido_corta_gratis_si_no_hay_paginas(tmp_path: Path) -> None:
    ruta = respx.post("http://127.0.0.1:8888/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={})
    )
    cliente = ClienteModelo(
        base_url="http://127.0.0.1:8888/v1",
        modelo="local",
        prompt_sistema="Solo JSON.",
    )
    con = db.preparar(tmp_path / "vacio.sqlite")
    res = investigar_rapido(
        "SinPaginas SA",
        cliente=cliente,
        conexion=con,
        web_conocida=None,
        resolver=lambda *_, **__: None,
    )
    con.close()
    assert res.resultado == "error"
    assert res.consumo.iteraciones == 0
    assert ruta.call_count == 0


def test_tanda_ignora_placeholder_no_verificado(tmp_path: Path) -> None:
    con = db.preparar(tmp_path / "ph.sqlite")
    con.executemany(
        "INSERT INTO empresas (id, nombre, nombre_normalizado, tipo_objetivo, creada_en) VALUES (?, ?, ?, 'oferta', '2026-01-01')",
        [
            (1, "No verificado", "no verificado"),
            (2, "Empresa Real", "empresa real"),
        ],
    )
    con.commit()
    cola = tanda_mod.empresas_sin_nota(con, tope=10, max_intentos=3)
    con.close()
    assert cola.empresas == ("Empresa Real",)


def test_v7_criterios_remoto_y_selector_parrafos() -> None:
    from opus_auspex.agente.extractor_rapido import seleccionar_parrafos_relevantes
    from opus_auspex.agente.puntuacion import calcular_evaluacion, carga_desplazamiento
    from opus_auspex.agente.segundo_pase import debe_ejecutar_segundo_pase
    from opus_auspex.config import cargar_criterios

    crit = cargar_criterios()
    assert crit.min_criterios_para_nota == 3
    assert carga_desplazamiento("Remoto", None, crit) == 10

    ficha = {
        "excluida": False,
        "datos": {
            "modalidad": {"valor": "Remoto", "tipo": "confirmado", "confianza": "Alta", "fuentes": [{"url": "https://ex.test", "fecha": "2026-12-23", "cita": "Trabajo remoto"}]},
            "n_empleados": {"valor": 1500, "tipo": "confirmado", "confianza": "Alta", "fuentes": [{"url": "https://ex.test", "fecha": "2026-12-23", "cita": "1500 empleados"}]},
            "practicas_programa": {"valor": "Sí", "tipo": "confirmado", "confianza": "Alta", "fuentes": [{"url": "https://ex.test", "fecha": "2026-12-23", "cita": "Programa prácticas"}]},
        },
        "subnotas": {
            "madurez_datos_y_stack": {"nota": 8.0, "evidencia": "Equipo de datos."},
            "reputacion_y_conflictos": {"nota": 0.0, "evidencia": "NV", "no_verificado": True},
            "salud_financiera": {"nota": 0.0, "evidencia": "NV", "no_verificado": True},
        },
        "notas": [],
    }
    ev = calcular_evaluacion(ficha, crit, tipos_oferta_activa=("Válido",))
    assert ev.criterios_verificados == 4
    assert ev.nota_suficiente is True
    ej, _ = debe_ejecutar_segundo_pase(ficha, mismo_modelo=True)
    assert ej is False

    largo = ("Texto de menú genérico. " * 12) + "\nEquipo de 1500 empleados con SQL y Power BI."
    sel = seleccionar_parrafos_relevantes(largo, 120)
    assert "Equipo de 1500 empleados con SQL y Power BI." in sel
    assert sel in largo
