"""Pruebas unitarias de Ola 3: WAL, limitador thread-safe, contexto relevante, segundo pase condicional, ATS y MCP."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

import httpx
import respx

from opus_auspex.agente.contexto import seleccionar_pasajes_relevantes
from opus_auspex.agente.segundo_pase import debe_ejecutar_segundo_pase, segundo_pase
from opus_auspex.config import cargar_fuentes
from opus_auspex.datos.db import preparar
from opus_auspex.mcp_server import procesar_mensaje
from opus_auspex.ofertas.guardar import guardar_ofertas
from opus_auspex.tools.ats import detectar_ats
from opus_auspex.tools.fuentes import ashby, smartrecruiters
from opus_auspex.tools.limite import LimitadorPorDominio


def test_sqlite_wal_en_archivo_real(tmp_path: Path) -> None:
    ruta = tmp_path / "wal.sqlite"
    con = preparar(ruta)
    try:
        modo = con.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(modo).lower() == "wal"
    finally:
        con.close()


def test_limitador_thread_safe_reserva_ventanas() -> None:
    tiempo = [0.0]
    esperas: list[float] = []
    lock = threading.Lock()

    def reloj() -> float:
        return tiempo[0]

    def esperar(seg: float) -> None:
        with lock:
            esperas.append(round(seg, 2))

    lim = LimitadorPorDominio(intervalo_seg=1.0, reloj=reloj, esperar=esperar, reservar_turno=True)

    def pedir() -> None:
        lim.esperar_turno("ejemplo.es")

    hilos = [threading.Thread(target=pedir) for _ in range(3)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()

    # Tres hilos simultáneos al mismo instante: 0, 1.0 y 2.0 s.
    assert sorted(esperas) == [1.0, 2.0]


def test_seleccionar_pasajes_relevantes_preserva_texto_literal() -> None:
    texto = "\n\n".join(
        [
            "Cabecera corporativa de Empresa Ejemplo.",
            "Relleno de marketing sin datos útiles sobre nuestra marca y valores genéricos.",
            "Otro párrafo largo de relleno sobre innovación y sinergias en el mercado actual.",
            "Contamos con una plantilla de 450 empleados y equipo propio de SQL y Power BI.",
            "Texto final de navegación y aviso legal de cookies de la página web.",
        ]
    )
    resultado = seleccionar_pasajes_relevantes(texto, 160)
    assert "Cabecera corporativa" in resultado
    assert "plantilla de 450 empleados y equipo propio de SQL y Power BI." in resultado
    # Cada fragmento literal existe intacto en el texto original.
    for trozo in resultado.split("\n[…]\n"):
        assert trozo in texto


def test_segundo_pase_condicional_omite_baja_cobertura_sin_alertas() -> None:
    ficha_baja = {
        "excluida": False,
        "notas": [],
        "subnotas": {
            "reputacion_y_conflictos": {
                "nota": 0,
                "evidencia": "Sin datos.",
                "no_verificado": True,
            }
        },
    }
    ejecutar, motivo = debe_ejecutar_segundo_pase(
        ficha_baja, cobertura_provisional=0.15, nota_provisional=5.0
    )
    assert ejecutar is False
    assert "omitido" in motivo

    res = segundo_pase(
        ficha_baja, condicional=True, cobertura_provisional=0.15, nota_provisional=5.0
    )
    assert res.ok and res.vacio and res.coste_eur == 0.0

    ficha_alerta = {**ficha_baja, "notas": ["Alerta: posible ERE en prensa"]}
    ejecutar_alerta, _ = debe_ejecutar_segundo_pase(
        ficha_alerta, cobertura_provisional=0.10, nota_provisional=3.0
    )
    assert ejecutar_alerta is True


def test_detectar_ats_varios_proveedores() -> None:
    html = """
    <a href="https://boards.greenhouse.io/acme-data/jobs/123">GH</a>
    <a href="https://jobs.lever.co/globex">Lever</a>
    <a href="https://jobs.ashbyhq.com/initech/role/1">Ashby</a>
    <a href="https://careers.smartrecruiters.com/UmbrellaCorp">SR</a>
    <a href="https://miempresa.teamtailor.com/jobs">TT</a>
    """
    encontrados = {(t.tipo, t.token) for t in detectar_ats(html)}
    assert encontrados == {
        ("greenhouse", "acme-data"),
        ("lever", "globex"),
        ("ashby", "initech"),
        ("smartrecruiters", "UmbrellaCorp"),
        ("teamtailor", "miempresa"),
    }


@respx.mock
def test_adaptadores_ashby_y_smartrecruiters() -> None:
    politica = cargar_fuentes()

    respx.get("https://api.ashbyhq.com/posting-api/job-board/acme").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "title": "Junior Data Analyst",
                        "jobUrl": "https://jobs.ashbyhq.com/acme/1",
                        "location": "Seville, Spain",
                        "isRemote": True,
                        "publishedAt": "2026-12-20",
                        "descriptionPlain": "SQL and Power BI.",
                    },
                    {
                        "title": "Account Executive",
                        "jobUrl": "https://jobs.ashbyhq.com/acme/2",
                        "location": "Madrid, Spain",
                    },
                ]
            },
        )
    )
    ofertas_ashby = ashby.run(
        politica=politica, token="acme", empresa="Acme", palabras=["data"]
    )
    assert len(ofertas_ashby) == 1
    assert ofertas_ashby[0]["modalidad"] == "Remoto"

    respx.get("https://api.smartrecruiters.com/v1/companies/umbrella/postings").mock(
        return_value=httpx.Response(
            200,
            json={
                "content": [
                    {
                        "id": "999",
                        "name": "BI Intern",
                        "releasedDate": "2026-12-19",
                        "location": {"city": "Madrid", "country": "es", "remote": False},
                        "company": {"name": "Umbrella"},
                    }
                ]
            },
        )
    )
    ofertas_sr = smartrecruiters.run(
        politica=politica, token="umbrella", palabras=["bi"]
    )
    assert len(ofertas_sr) == 1
    assert ofertas_sr[0]["empresa"] == "Umbrella"
    assert ofertas_sr[0]["url"] == "https://jobs.smartrecruiters.com/umbrella/999"


def test_mcp_server_initialize_y_tools(tmp_path: Path) -> None:
    ruta = tmp_path / "mcp.sqlite"
    base = preparar(ruta)
    guardar_ofertas(
        [
            {
                "url": "https://ejemplo.test/mcp/1",
                "titulo": "Junior Data Analyst",
                "empresa": "MCP Corp",
                "descripcion": "SQL, Power BI y dbt.",
                "tipo_titulo": "Válido",
                "modalidad": "Remoto",
                "estado": "Activa",
            }
        ],
        conexion=base,
        ahora=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
    )
    base.close()

    init = procesar_mensaje({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, ruta_db=ruta)
    assert init is not None and init["result"]["serverInfo"]["name"] == "opus-auspex-mcp"

    lista = procesar_mensaje({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, ruta_db=ruta)
    nombres = {t["name"] for t in lista["result"]["tools"]}
    assert {"buscar_ranking", "detalle_empresa", "candidaturas_pendientes", "match_cv_oferta", "informe_semanal"} == nombres

    call = procesar_mensaje(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "buscar_ranking", "arguments": {"incluir_sin_evaluar": True}},
        },
        ruta_db=ruta,
    )
    payload = json.loads(call["result"]["content"][0]["text"])
    assert payload["total"] == 1
    assert payload["empresas"][0]["empresa"] == "MCP Corp"

    call_cv = procesar_mensaje(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "match_cv_oferta", "arguments": {"oferta_id": 1}},
        },
        ruta_db=ruta,
    )
    payload_cv = json.loads(call_cv["result"]["content"][0]["text"])
    assert payload_cv["match"] is not None
