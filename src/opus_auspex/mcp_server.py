"""Servidor MCP local de solo lectura sobre stdio (JSON-RPC 2.0, stdlib pura).

Expone 5 herramientas seguras para que agentes externos (Antigravity, Claude
Desktop, etc.) consulten OpusAuspex sin parsear HTML ni abrir SQLite a mano:

- `buscar_ranking`: consulta empresas evaluadas (filtros opcionales).
- `detalle_empresa`: ficha verificada y citas literales de una empresa.
- `candidaturas_pendientes`: candidaturas abiertas y próximos pasos vencidos.
- `match_cv_oferta`: keywords detectadas y % match con tu CV para una oferta.
- `informe_semanal`: genera el resumen semanal en Markdown (sin enviar nada).

Ejecución: `python -m opus_auspex.mcp_server` (o `python -m opus_auspex mcp`).
"""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date
from pathlib import Path
from typing import Any

from opus_auspex import config
from opus_auspex.datos import db
from opus_auspex.ofertas import keywords as keywords_mod
from opus_auspex.web import candidaturas as cand_mod
from opus_auspex.web import informe as informe_mod
from opus_auspex.web import ranking as ranking_mod

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "opus-auspex-mcp", "version": "0.1.0"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "buscar_ranking",
        "description": "Lista empresas evaluadas en OpusAuspex ordenadas por nota y cobertura.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "banda": {"type": "string", "description": "Prioridad alta, Candidatar, Reserva, Descartar, Excluida."},
                "q": {"type": "string", "description": "Texto libre para buscar por empresa o puesto."},
                "limite": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                "incluir_sin_evaluar": {"type": "boolean", "default": False},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "detalle_empresa",
        "description": "Devuelve la ficha verificada, subnotas y citas literales de una empresa.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "empresa_id": {"type": "integer", "description": "ID numérico de la empresa."},
            },
            "required": ["empresa_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "candidaturas_pendientes",
        "description": "Lista candidaturas activas, embudo y alertas de seguimiento sin respuesta.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dias_alerta": {"type": "integer", "minimum": 1, "default": 10},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "match_cv_oferta",
        "description": "Calcula el % de coincidencia entre una oferta concreta y tu CV.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "oferta_id": {"type": "integer", "description": "ID de la oferta en SQLite."},
            },
            "required": ["oferta_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "informe_semanal",
        "description": "Genera el informe semanal de seguimiento en Markdown (solo lectura).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hoy": {"type": "string", "description": "Fecha AAAA-MM-DD opcional."},
            },
            "additionalProperties": False,
        },
    },
]


def ejecutar_herramienta(
    nombre: str,
    argumentos: dict[str, Any] | None = None,
    *,
    ruta_db: Path | str | None = None,
) -> dict[str, Any]:
    """Ejecuta una herramienta MCP de solo lectura y devuelve un diccionario serializable."""
    args = argumentos or {}
    conexion = db.preparar(ruta_db)
    try:
        if nombre == "buscar_ranking":
            return _tool_buscar_ranking(conexion, args)
        if nombre == "detalle_empresa":
            return _tool_detalle_empresa(conexion, args)
        if nombre == "candidaturas_pendientes":
            return _tool_candidaturas_pendientes(conexion, args)
        if nombre == "match_cv_oferta":
            return _tool_match_cv_oferta(conexion, args)
        if nombre == "informe_semanal":
            return _tool_informe_semanal(conexion, args)
        raise ValueError(f"Herramienta desconocida: {nombre}")
    finally:
        conexion.close()


def _tool_buscar_ranking(conexion: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    limite = max(1, min(int(args.get("limite") or 20), 100))
    params: dict[str, str] = {}
    if args.get("banda"):
        params["banda"] = str(args["banda"])
    if args.get("q"):
        params["q"] = str(args["q"])
    if args.get("incluir_sin_evaluar"):
        params["sin_evaluar"] = "1"
    filtros = ranking_mod.Filtros.desde_parametros(params)
    try:
        alias = config.cargar_criterios().alias_de_ubicacion
    except Exception:
        alias = ()
    todas = ranking_mod.leer_ranking(conexion)
    filtradas = ranking_mod.filtrar(todas, filtros, alias_de_ubicacion=alias)[:limite]
    return {
        "total": len(filtradas),
        "empresas": [
            {
                "empresa_id": f.empresa_id,
                "empresa": f.empresa,
                "banda": f.banda,
                "nota_encaje": f.nota_encaje,
                "cobertura": f.cobertura,
                "sector": f.sector,
                "oferta_titulo": f.oferta_titulo,
                "oferta_id": f.oferta_id,
                "match_cv": (
                    {"porcentaje": f.match_cv.porcentaje, "tengo": f.match_cv.tengo, "total": f.match_cv.total}
                    if f.match_cv
                    else None
                ),
            }
            for f in filtradas
        ],
    }


def _tool_detalle_empresa(conexion: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    empresa_id = int(args["empresa_id"])
    emp = conexion.execute(
        "SELECT id, nombre, sector, web, tipo_objetivo, favorita, descartada FROM empresas WHERE id = ?",
        (empresa_id,),
    ).fetchone()
    if emp is None:
        return {"error": f"No existe la empresa {empresa_id}"}
    ev = conexion.execute(
        "SELECT fecha_consulta, nota_encaje, cobertura, banda, ficha_json"
        " FROM evaluaciones WHERE empresa_id = ?"
        " ORDER BY fecha_consulta DESC, id DESC LIMIT 1",
        (empresa_id,),
    ).fetchone()
    ficha = json.loads(ev["ficha_json"]) if ev and ev["ficha_json"] else None
    return {
        "empresa": dict(emp),
        "evaluacion": (
            {
                "fecha_consulta": ev["fecha_consulta"],
                "nota_encaje": ev["nota_encaje"],
                "cobertura": ev["cobertura"],
                "banda": ev["banda"],
                "ficha": ficha,
            }
            if ev
            else None
        ),
    }


def _tool_candidaturas_pendientes(
    conexion: sqlite3.Connection, args: dict[str, Any]
) -> dict[str, Any]:
    dias_alerta = int(args.get("dias_alerta") or cand_mod.DIAS_SIN_RESPUESTA_AVISO)
    filas = cand_mod.leer_candidaturas(conexion, incluir_archivadas=False)
    embudo = cand_mod.calcular_embudo(filas)
    alertas = cand_mod.candidaturas_sin_respuesta(filas, dias_min=dias_alerta)
    return {
        "embudo": {
            "total": embudo.total,
            "enviadas": embudo.enviadas,
            "respuestas": embudo.respuestas,
            "entrevistas": embudo.entrevistas,
            "ofertas": embudo.ofertas,
            "pct_respuesta": embudo.pct_respuesta,
        },
        "sin_respuesta": [
            {"id": c.id, "empresa": c.empresa, "estado": c.estado, "dias": d}
            for c, d in alertas
        ],
        "candidaturas": [
            {
                "id": c.id,
                "empresa": c.empresa,
                "oferta_titulo": c.oferta_titulo,
                "estado": c.estado,
                "canal": c.canal,
                "cv_usado": c.cv_usado,
                "proximo_paso": c.proximo_paso,
                "fecha_proximo_paso": c.fecha_proximo_paso,
            }
            for c in filas
        ],
    }


def _tool_match_cv_oferta(conexion: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    oferta_id = int(args["oferta_id"])
    kws = keywords_mod.keywords_de_ofertas(conexion, [oferta_id]).get(oferta_id, ())
    match = keywords_mod.resumen_match_cv(kws)
    return {
        "oferta_id": oferta_id,
        "match": (
            {
                "porcentaje": match.porcentaje,
                "tengo": match.tengo,
                "total": match.total,
                "faltantes": list(match.faltantes),
            }
            if match
            else None
        ),
        "keywords_tengo": [k.keyword for k in kws if k.estado_cv == "tengo"],
        "keywords_falta": [k.keyword for k in kws if k.estado_cv != "tengo"],
    }


def _tool_informe_semanal(conexion: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    dia = date.fromisoformat(args["hoy"]) if args.get("hoy") else date.today()
    texto = informe_mod.en_markdown(informe_mod.generar(conexion, hoy=dia))
    return {"hoy": dia.isoformat(), "markdown": texto}


def procesar_mensaje(
    mensaje: dict[str, Any], *, ruta_db: Path | str | None = None
) -> dict[str, Any] | None:
    """Procesa un único mensaje JSON-RPC 2.0 MCP y devuelve la respuesta o `None`."""
    metodo = mensaje.get("method")
    req_id = mensaje.get("id")
    params = mensaje.get("params") or {}

    if metodo == "notifications/initialized" or req_id is None:
        return None
    if metodo == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if metodo == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if metodo == "tools/call":
        nombre = str(params.get("name") or "")
        argumentos = params.get("arguments") or {}
        try:
            datos = ejecutar_herramienta(nombre, argumentos, ruta_db=ruta_db)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps(datos, ensure_ascii=False, indent=2)}
                    ]
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Método no soportado: {metodo}"},
    }


def servir_stdio(*, ruta_db: Path | str | None = None) -> None:
    """Bucle principal MCP sobre stdin/stdout línea a línea."""
    for linea in sys.stdin:
        cruda = linea.strip()
        if not cruda:
            continue
        try:
            mensaje = json.loads(cruda)
        except ValueError:
            continue
        respuesta = procesar_mensaje(mensaje, ruta_db=ruta_db)
        if respuesta is not None:
            sys.stdout.write(json.dumps(respuesta, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    servir_stdio()
