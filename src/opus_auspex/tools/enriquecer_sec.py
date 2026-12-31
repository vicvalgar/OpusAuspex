"""Enriquecedor financiero oficial mediante SEC EDGAR (formularios 10-K FY).

Solo consulta empresas cotizadas en EE. UU. cuyo nombre normalizado (sin
sufijos societarios) coincide exactamente con el índice oficial
`https://www.sec.gov/files/company_tickers.json`.

La SEC exige un correo de contacto en el `User-Agent`. Se lee de la variable
opcional `API_CONTACT_EMAIL` del `.env` (nunca se fija en código ni se sube al
repositorio). Si no está configurada, este módulo devuelve `(None, None, False)`
sin realizar ninguna petición de red.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx

from opus_auspex.agente.contexto import Pagina
from opus_auspex.config import Politica
from opus_auspex.entorno import leer_env
from opus_auspex.tools.cache import ahora_utc, marca, vigente
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import palabras
from opus_auspex.tools.urls import UrlInvalida, dominio_permitido

__all__ = ["enriquecer_desde_sec", "normalizar_nombre_sec"]

URL_TICKERS = "https://www.sec.gov/files/company_tickers.json"
URL_COMPANYFACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"

_SUFIJOS_SEC = frozenset(
    {
        "inc",
        "incorporated",
        "corp",
        "corporation",
        "co",
        "company",
        "ltd",
        "limited",
        "plc",
        "llc",
        "lp",
        "sa",
        "sl",
        "slu",
        "sau",
        "nv",
        "ag",
        "se",
        "ab",
        "holdings",
        "holding",
        "group",
        "com",
    }
)


def normalizar_nombre_sec(nombre: str) -> str:
    """Normaliza un nombre mercantil quitando sufijos societarios del final."""
    trozos = palabras(nombre)
    completo = " ".join(trozos)
    while trozos and trozos[-1] in _SUFIJOS_SEC:
        trozos.pop()
    return " ".join(trozos) or completo


def _leer_cache(
    conexion: sqlite3.Connection, url: str, momento: datetime, cache_dias: int
) -> str | None:
    fila = conexion.execute(
        "SELECT descargado_en, texto FROM cache_paginas WHERE url = ?",
        (url,),
    ).fetchone()
    if fila is None:
        return None
    if not vigente(str(fila["descargado_en"]), momento, timedelta(days=cache_dias)):
        return None
    texto = str(fila["texto"] or "").strip()
    return texto or None


def _guardar_cache(
    conexion: sqlite3.Connection,
    url: str,
    texto: str,
    momento: datetime,
    *,
    content_type: str = "text/plain; charset=utf-8",
) -> None:
    datos = texto.encode("utf-8")
    with conexion:
        conexion.execute(
            "INSERT INTO cache_paginas"
            " (url, descargado_en, http_status, content_type, texto, bytes, paginas_candidatas)"
            " VALUES (?, ?, 200, ?, ?, ?, '[]')"
            " ON CONFLICT(url) DO UPDATE SET"
            "  descargado_en = excluded.descargado_en,"
            "  http_status = excluded.http_status,"
            "  content_type = excluded.content_type,"
            "  texto = excluded.texto,"
            "  bytes = excluded.bytes",
            (url, marca(momento), content_type, texto, len(datos)),
        )


def _cargar_indice_tickers(
    conexion: sqlite3.Connection,
    *,
    politica: Politica,
    ua: str,
    momento: datetime,
    cliente: httpx.Client | None,
    limitador: LimitadorPorDominio,
) -> dict[str, tuple[int, str, str]]:
    """Devuelve `{nombre_normalizado: (cik, ticker, titulo_oficial)}`."""
    crudo = _leer_cache(conexion, URL_TICKERS, momento, politica.cache_dias)
    if crudo is None:
        propio = cliente is None
        sesion = cliente or httpx.Client(
            timeout=politica.timeout_seg,
            headers={"User-Agent": ua, "Accept": "application/json"},
            follow_redirects=True,
        )
        try:
            limitador.esperar_turno("www.sec.gov")
            resp = sesion.get(URL_TICKERS, headers={"User-Agent": ua, "Accept": "application/json"})
            if resp.status_code != 200:
                return {}
            crudo = resp.text
            _guardar_cache(
                conexion,
                URL_TICKERS,
                crudo,
                momento,
                content_type="application/json",
            )
        except httpx.HTTPError:
            return {}
        finally:
            if propio:
                sesion.close()

    try:
        datos = json.loads(crudo)
    except ValueError:
        return {}
    if not isinstance(datos, dict):
        return {}

    indice: dict[str, tuple[int, str, str]] = {}
    for entrada in datos.values():
        if not isinstance(entrada, dict):
            continue
        titulo = str(entrada.get("title") or "").strip()
        cik_raw = entrada.get("cik_str")
        ticker = str(entrada.get("ticker") or "").strip()
        if not titulo or cik_raw is None:
            continue
        clave = normalizar_nombre_sec(titulo)
        if not clave or clave in indice:
            continue
        try:
            indice[clave] = (int(cik_raw), ticker, titulo)
        except (TypeError, ValueError):
            continue
    return indice


def _serie_anual_10k(us_gaap: dict[str, Any], tags: tuple[str, ...]) -> list[tuple[int, float, str]]:
    """Últimos 3 ejercicios fiscales anuales `10-K FY` para los tags indicados."""
    por_fy: dict[int, tuple[float, str]] = {}
    for tag in tags:
        bloque = us_gaap.get(tag)
        if not isinstance(bloque, dict):
            continue
        unidades = (bloque.get("units") or {}).get("USD")
        if not isinstance(unidades, list):
            continue
        for item in unidades:
            if not isinstance(item, dict):
                continue
            if item.get("form") != "10-K" or item.get("fp") != "FY":
                continue
            fy = item.get("fy")
            val = item.get("val")
            end = str(item.get("end") or "")
            if isinstance(fy, int) and isinstance(val, (int, float)) and not isinstance(val, bool):
                # Preferir el dato más reciente del mismo año fiscal.
                if fy not in por_fy or end >= por_fy[fy][1]:
                    por_fy[fy] = (float(val), end)
        if len(por_fy) >= 2:
            break
    return [(fy, v, e) for fy, (v, e) in sorted(por_fy.items())[-3:]]


def _fmt_usd(valor: float) -> str:
    signo = "-" if valor < 0 else ""
    abs_v = abs(valor)
    if abs_v >= 1_000_000_000:
        return f"{signo}${abs_v / 1_000_000_000:.2f}B"
    if abs_v >= 1_000_000:
        return f"{signo}${abs_v / 1_000_000:.1f}M"
    return f"{signo}${abs_v:,.0f}"


def _formatear_companyfacts(
    titulo_oficial: str,
    ticker: str,
    cik_str: str,
    payload: dict[str, Any],
) -> tuple[str, bool]:
    """Construye un resumen textual verificable y si tiene serie multi-año."""
    us_gaap = (payload.get("facts") or {}).get("us-gaap")
    if not isinstance(us_gaap, dict):
        return "", False

    ingresos = _serie_anual_10k(
        us_gaap,
        (
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenues",
            "SalesRevenueNet",
        ),
    )
    beneficio = _serie_anual_10k(us_gaap, ("NetIncomeLoss",))
    activos = _serie_anual_10k(us_gaap, ("Assets",))
    pasivos = _serie_anual_10k(us_gaap, ("Liabilities",))

    if not ingresos and not beneficio:
        return "", False

    etiqueta = f"{titulo_oficial} ({ticker}, CIK {cik_str})" if ticker else f"{titulo_oficial} (CIK {cik_str})"
    lineas: list[str] = [
        f"SEC EDGAR estados anuales auditados 10-K de {etiqueta}."
    ]
    if ingresos:
        serie = ", ".join(f"{fy}: {_fmt_usd(v)}" for fy, v, _ in ingresos)
        lineas.append(f"Ingresos anuales (USD, 10-K FY): {serie}.")
    if beneficio:
        serie = ", ".join(f"{fy}: {_fmt_usd(v)}" for fy, v, _ in beneficio)
        lineas.append(f"Beneficio neto anual (USD, 10-K FY): {serie}.")
    if activos:
        fy_a, val_a, _ = activos[-1]
        lineas.append(f"Activos totales (USD, 10-K FY {fy_a}): {_fmt_usd(val_a)}.")
    if pasivos:
        fy_p, val_p, _ = pasivos[-1]
        lineas.append(f"Pasivos totales (USD, 10-K FY {fy_p}): {_fmt_usd(val_p)}.")

    tiene_multi_anio = len(ingresos) >= 2
    return "\n".join(lineas), tiene_multi_anio


def enriquecer_desde_sec(
    empresa: str,
    *,
    conexion: sqlite3.Connection,
    politica: Politica,
    contacto_email: str | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
    ahora: Callable[[], datetime] = ahora_utc,
) -> tuple[Pagina | None, str | None, bool]:
    """Devuelve `(Pagina | None, aviso | None, tiene_finanzas_multi_anio)`."""
    correo = (contacto_email if contacto_email is not None else leer_env().get("API_CONTACT_EMAIL", "")).strip()
    if not correo or "@" not in correo:
        return None, None, False

    try:
        if not (
            dominio_permitido(
                URL_TICKERS,
                permitidos=politica.dominios_permitidos,
                prohibidos=politica.dominios_prohibidos,
            )
            and dominio_permitido(
                URL_COMPANYFACTS.format(cik="0000000000"),
                permitidos=politica.dominios_permitidos,
                prohibidos=politica.dominios_prohibidos,
            )
        ):
            return None, None, False
    except UrlInvalida:
        return None, None, False

    clave_emp = normalizar_nombre_sec(empresa)
    if len(clave_emp) < 3:
        return None, None, False

    ua = f"OpusAuspex/1.0 ({correo})"
    momento = ahora()
    lim = limitador or limitador_desde_politica(politica, esperar=esperar)

    indice = _cargar_indice_tickers(
        conexion,
        politica=politica,
        ua=ua,
        momento=momento,
        cliente=cliente,
        limitador=lim,
    )
    match = indice.get(clave_emp)
    if match is None:
        return None, None, False

    cik_int, ticker, titulo_oficial = match
    cik_str = str(cik_int).zfill(10)
    url_facts = URL_COMPANYFACTS.format(cik=cik_str)

    cacheado = _leer_cache(conexion, url_facts, momento, politica.cache_dias)
    if cacheado is not None:
        return Pagina(url=url_facts, texto=cacheado), None, "Ingresos anuales" in cacheado

    propio = cliente is None
    sesion = cliente or httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": ua, "Accept": "application/json"},
        follow_redirects=True,
    )
    try:
        lim.esperar_turno("data.sec.gov")
        resp = sesion.get(url_facts, headers={"User-Agent": ua, "Accept": "application/json"})
        if resp.status_code != 200:
            return None, f"SEC EDGAR devolvió HTTP {resp.status_code} para CIK {cik_str}", False
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        return None, f"SEC EDGAR ({cik_str}): {exc}", False
    finally:
        if propio:
            sesion.close()

    resumen, multi_anio = _formatear_companyfacts(titulo_oficial, ticker, cik_str, payload)
    if not resumen:
        return None, None, False
    _guardar_cache(conexion, url_facts, resumen, momento)
    return Pagina(url=url_facts, texto=resumen), None, multi_anio
