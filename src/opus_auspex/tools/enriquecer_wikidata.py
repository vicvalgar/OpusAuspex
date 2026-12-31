"""Enriquecedor corporativo mediante la API pública de Wikidata.

Obtiene plantilla (`P1128`), ingresos multi-año (`P2139`) y web oficial (`P856`)
con un filtro estricto anti-homónimos y User-Agent conforme a la Wikimedia Robot
Policy. No inventa datos ni sobrescribe una web conocida distinta.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote_plus

import httpx

from opus_auspex.agente.contexto import Pagina
from opus_auspex.config import Politica
from opus_auspex.entorno import leer_env
from opus_auspex.tools.cache import ahora_utc, marca, vigente
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import palabras
from opus_auspex.tools.urls import UrlInvalida, dominio_empresa, dominio_permitido

__all__ = ["enriquecer_desde_wikidata"]

URL_SEARCH = "https://www.wikidata.org/w/api.php"
URL_ENTITY = "https://www.wikidata.org/wiki/Special:EntityData/{qid}.json"
URL_WIKI = "https://www.wikidata.org/wiki/{qid}"

_DIVISAS = {
    "Q4917": "USD",
    "Q4916": "EUR",
    "Q25224": "GBP",
    "Q25344": "CHF",
    "Q122922": "SEK",
}
#: Instancias que nunca son una empresa/empleador (persona, ciudad, país, obra).
_P31_NO_EMPRESA = frozenset({"Q5", "Q515", "Q6256", "Q486972", "Q3957", "Q1549591", "Q7889"})
_SUFIJOS_WIKI = frozenset(
    {"inc", "corp", "corporation", "ltd", "limited", "plc", "llc", "sa", "sl", "slu", "sau", "nv", "ag", "se", "group", "holding", "holdings", "technology", "technologies", "systems", "solutions", "software"}
)


def _user_agent_wiki() -> str:
    correo = leer_env().get("API_CONTACT_EMAIL", "").strip()
    if correo and "@" in correo:
        return f"OpusAuspex/1.0 (https://github.com/vicvalgar/OpusAuspex; {correo})"
    return "OpusAuspex/1.0 (https://github.com/vicvalgar/OpusAuspex)"


def _norm_nombre(texto: str) -> str:
    trozos = palabras(texto)
    completo = " ".join(trozos)
    while trozos and trozos[-1] in _SUFIJOS_WIKI:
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
    return str(fila["texto"] or "")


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


def _extraer_anio(claim: dict[str, Any]) -> str:
    for qual in (claim.get("qualifiers") or {}).get("P585", []):
        t = ((qual.get("datavalue") or {}).get("value") or {}).get("time")
        if isinstance(t, str) and len(t) >= 5 and t[1:5].isdigit():
            return t[1:5]
    return ""


def _extraer_web_oficial(claims: dict[str, Any], politica: Politica) -> str | None:
    for claim in claims.get("P856", []):
        val = (claim.get("mainsnak") or {}).get("datavalue", {}).get("value")
        if not isinstance(val, str) or not val.startswith(("http://", "https://")):
            continue
        try:
            host = dominio_empresa(val).lower()
        except UrlInvalida:
            continue
        if any(host == p or host.endswith("." + p) for p in politica.dominios_prohibidos):
            continue
        tld = host.rsplit(".", 1)[-1] if "." in host else ""
        if tld in politica.tlds_de_otros_paises:
            continue
        return val.rstrip("/")
    return None


def _es_entidad_empresa(entidad: dict[str, Any]) -> bool:
    claims = entidad.get("claims") or {}
    p31_ids: set[str] = set()
    for claim in claims.get("P31", []):
        qid = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value", {}).get("id")
        if isinstance(qid, str):
            p31_ids.add(qid)
    if p31_ids & _P31_NO_EMPRESA:
        return False
    # Exigir alguna señal empresarial propia en Wikidata.
    return bool(claims.get("P1128") or claims.get("P2139") or claims.get("P452") or claims.get("P856"))


def _coincide_identidad(
    empresa: str,
    web_conocida: str | None,
    entidad: dict[str, Any],
    web_wiki: str | None,
) -> bool:
    if web_conocida and web_wiki:
        try:
            d1 = dominio_empresa(web_conocida).lower().removeprefix("www.")
            d2 = dominio_empresa(web_wiki).lower().removeprefix("www.")
            return d1 == d2
        except UrlInvalida:
            return False

    norm_emp = _norm_nombre(empresa)
    if not norm_emp:
        return False
    etiquetas: set[str] = set()
    for bloque in ("labels", "aliases"):
        datos = entidad.get(bloque) or {}
        if bloque == "labels":
            for item in datos.values():
                if isinstance(item, dict) and item.get("value"):
                    etiquetas.add(_norm_nombre(str(item["value"])))
        else:
            for lista in datos.values():
                if isinstance(lista, list):
                    for item in lista:
                        if isinstance(item, dict) and item.get("value"):
                            etiquetas.add(_norm_nombre(str(item["value"])))
    if norm_emp in etiquetas and web_wiki:
        return True
    return False


def _formatear_entidad(
    empresa: str,
    qid: str,
    entidad: dict[str, Any],
    web_wiki: str | None,
) -> tuple[str, bool]:
    claims = entidad.get("claims") or {}
    label_en = ((entidad.get("labels") or {}).get("en") or {}).get("value")
    label_es = ((entidad.get("labels") or {}).get("es") or {}).get("value")
    nombre_mostrado = str(label_es or label_en or empresa).strip()

    empleados: list[tuple[str, int]] = []
    for c in claims.get("P1128", []):
        val = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}
        amt = val.get("amount")
        if isinstance(amt, str):
            try:
                num = int(round(float(amt.lstrip("+"))))
            except ValueError:
                continue
            if num > 0:
                empleados.append((_extraer_anio(c), num))

    ingresos: list[tuple[str, float, str]] = []
    for c in claims.get("P2139", []):
        val = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}
        amt = val.get("amount")
        unit = str(val.get("unit") or "")
        divisa_qid = unit.rsplit("/", 1)[-1] if "/" in unit else ""
        divisa = _DIVISAS.get(divisa_qid, "")
        if isinstance(amt, str):
            try:
                num = float(amt.lstrip("+"))
            except ValueError:
                continue
            if num > 0:
                ingresos.append((_extraer_anio(c), num, divisa))

    empleados.sort()
    ingresos.sort()
    empleados = empleados[-3:]
    ingresos = ingresos[-3:]

    lineas: list[str] = [f"Ficha oficial en Wikidata ({qid}) de {nombre_mostrado}."]
    if web_wiki:
        lineas.append(f"Web oficial registrada en Wikidata: {web_wiki}.")
    if empleados:
        serie_e = ", ".join(
            f"{anio}: {num:,} empleados".replace(",", ".") if anio else f"{num:,} empleados".replace(",", ".")
            for anio, num in empleados
        )
        lineas.append(f"Plantilla (empleados registrados en Wikidata): {serie_e}.")
    if ingresos:
        partes_i = []
        for anio, num, div in ingresos:
            if num >= 1_000_000_000:
                fmt = f"{num / 1_000_000_000:.2f}B"
            elif num >= 1_000_000:
                fmt = f"{num / 1_000_000:.1f}M"
            else:
                fmt = f"{num:,.0f}"
            etiqueta_i = f"{fmt} {div}".strip()
            partes_i.append(f"{anio}: {etiqueta_i}" if anio else etiqueta_i)
        lineas.append("Ingresos anuales registrados en Wikidata: " + ", ".join(partes_i) + ".")

    tiene_multi_anio = len({a for a, _, _ in ingresos if a}) >= 2
    return "\n".join(lineas), tiene_multi_anio


def enriquecer_desde_wikidata(
    empresa: str,
    *,
    web_conocida: str | None = None,
    conexion: sqlite3.Connection,
    politica: Politica,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
    ahora: Callable[[], datetime] = ahora_utc,
) -> tuple[Pagina | None, str | None, bool, str | None]:
    """Devuelve `(Pagina | None, web_oficial | None, tiene_finanzas_multi_anio, aviso | None)`."""
    try:
        if not dominio_permitido(
            URL_SEARCH,
            permitidos=politica.dominios_permitidos,
            prohibidos=politica.dominios_prohibidos,
        ):
            return None, None, False, None
    except UrlInvalida:
        return None, None, False, None

    termino = " ".join(empresa.split())
    if len(termino) < 3:
        return None, None, False, None

    ua = _user_agent_wiki()
    momento = ahora()
    lim = limitador or limitador_desde_politica(politica, esperar=esperar)
    propio = cliente is None
    sesion = cliente or httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": ua, "Accept": "application/json"},
        follow_redirects=True,
    )

    try:
        url_search_cache = f"{URL_SEARCH}?action=wbsearchentities&search={quote_plus(termino.lower())}&language=en"
        crudo_busq = _leer_cache(conexion, url_search_cache, momento, politica.cache_dias)
        if crudo_busq is None:
            lim.esperar_turno("www.wikidata.org")
            r_b = sesion.get(
                URL_SEARCH,
                params={
                    "action": "wbsearchentities",
                    "search": termino,
                    "language": "en",
                    "format": "json",
                    "limit": 3,
                },
                headers={"User-Agent": ua, "Accept": "application/json"},
            )
            if r_b.status_code != 200:
                return None, None, False, f"Wikidata respondió HTTP {r_b.status_code}"
            crudo_busq = r_b.text
            _guardar_cache(conexion, url_search_cache, crudo_busq, momento, content_type="application/json")

        try:
            hits = json.loads(crudo_busq).get("search", [])
        except ValueError:
            hits = []

        for hit in hits[:3]:
            qid = str(hit.get("id") or "").strip()
            if not qid.startswith("Q"):
                continue
            url_wiki = URL_WIKI.format(qid=qid)
            cache_ent = _leer_cache(conexion, url_wiki, momento, politica.cache_dias)
            if cache_ent is not None and cache_ent.startswith("Ficha oficial en Wikidata"):
                tiene_multi = "Ingresos anuales registrados en Wikidata:" in cache_ent and "," in cache_ent.split("Ingresos anuales registrados en Wikidata:", 1)[1]
                web_c = None
                for ln in cache_ent.splitlines():
                    if ln.startswith("Web oficial registrada en Wikidata: "):
                        web_c = ln.split(": ", 1)[1].rstrip(".")
                        break
                return Pagina(url=url_wiki, texto=cache_ent), web_c, tiene_multi, None

            lim.esperar_turno("www.wikidata.org")
            r_e = sesion.get(
                URL_ENTITY.format(qid=qid),
                headers={"User-Agent": ua, "Accept": "application/json"},
            )
            if r_e.status_code != 200:
                continue
            entidades = r_e.json().get("entities") or {}
            entidad = entidades.get(qid)
            if not isinstance(entidad, dict):
                continue
            if not _es_entidad_empresa(entidad):
                continue
            web_wiki = _extraer_web_oficial(entidad.get("claims") or {}, politica)
            if not _coincide_identidad(termino, web_conocida, entidad, web_wiki):
                continue
            resumen, multi = _formatear_entidad(termino, qid, entidad, web_wiki)
            _guardar_cache(conexion, url_wiki, resumen, momento)
            return Pagina(url=url_wiki, texto=resumen), web_wiki, multi, None
    except (httpx.HTTPError, ValueError) as exc:
        return None, None, False, f"Wikidata: {exc}"
    finally:
        if propio:
            sesion.close()

    return None, None, False, None
