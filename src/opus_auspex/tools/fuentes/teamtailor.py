"""Adaptador público de Teamtailor: feed RSS de tablón por empresa (sin clave).

Endpoint: `https://<token>.teamtailor.com/jobs.rss`
Solo lectura, usa `xml.etree.ElementTree` de la biblioteca estándar, valida
el subdominio y comprueba la allowlist de `config/fuentes.yaml`.
"""

from __future__ import annotations

import html
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from email.utils import parsedate_to_datetime

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.fuentes import Atribucion, ErrorFuente, FuenteSpec, Oferta
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import dominio, dominio_permitido, es_dominio_o_subdominio

ID = "teamtailor"
URL_TABLON = "https://{token}.teamtailor.com/jobs.rss"
URL_PORTAL = "https://www.teamtailor.com"
RE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
RE_TAG_HTML = re.compile(r"<[^>]+>")


def _texto_limpio(fragmento: str) -> str:
    if not fragmento:
        return ""
    return " ".join(html.unescape(RE_TAG_HTML.sub(" ", fragmento)).split())


def _fecha_iso(raw: str) -> str:
    limpio = raw.strip()
    if not limpio:
        return ""
    try:
        return parsedate_to_datetime(limpio).date().isoformat()
    except (TypeError, ValueError):
        return limpio[:10] if len(limpio) >= 10 else ""


def _ubicacion_de_item(item: ET.Element) -> str:
    """Extrae ubicación de `<tt:locations>` si Teamtailor la incluye."""
    partes: list[str] = []
    for elem in item.iter():
        nombre = elem.tag.rsplit("}", 1)[-1].lower()
        if nombre in ("city", "name", "country") and (elem.text or "").strip():
            partes.append(elem.text.strip())
    vistas: set[str] = set()
    unicas: list[str] = []
    for p in partes:
        clave = p.casefold()
        if clave not in vistas:
            vistas.add(clave)
            unicas.append(p)
    return ", ".join(unicas)


def run(
    *,
    politica: Politica,
    token: str = "",
    empresa: str = "",
    conexion: sqlite3.Connection | None = None,
    palabras: Sequence[str] = (),
    ubicacion: str | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
) -> list[Oferta]:
    """Lee el feed RSS público de Teamtailor para el subdominio `token`."""
    del conexion
    limpio = token.strip().lower()
    if not limpio:
        return []
    if not RE_TOKEN.match(limpio):
        raise ErrorFuente(f"Token de Teamtailor no válido: {limpio!r}")

    url = URL_TABLON.format(token=limpio)
    host = dominio(url)
    if (
        not dominio_permitido(
            URL_PORTAL,
            permitidos=politica.dominios_permitidos,
            prohibidos=politica.dominios_prohibidos,
        )
        or not es_dominio_o_subdominio(host, "teamtailor.com")
        or any(es_dominio_o_subdominio(host, vetado) for vetado in politica.dominios_prohibidos)
    ):
        raise ErrorFuente(
            f"La fuente {ID!r} no puede consultar {url}: dominio fuera de allowlist"
        )

    propio = cliente is None
    cliente_http = cliente or httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
    )
    lim = limitador or limitador_desde_politica(politica, esperar=esperar)
    try:
        lim.esperar_turno(dominio(url))
        resp = cliente_http.get(url)
    except httpx.HTTPError as exc:
        raise ErrorFuente(f"No se pudo leer Teamtailor ({limpio}): {exc}") from exc
    finally:
        if propio:
            cliente_http.close()

    if resp.status_code != 200:
        raise ErrorFuente(f"Teamtailor devolvió HTTP {resp.status_code} para {limpio}")
    try:
        raiz = ET.fromstring(resp.text)
    except ET.ParseError as exc:
        raise ErrorFuente(f"Teamtailor no devolvió XML válido para {limpio}: {exc}") from exc

    palabras_norm = [sin_acentos(p).lower() for p in palabras if p.strip()]
    ubic_norm = sin_acentos(ubicacion).lower() if ubicacion and ubicacion.strip() else ""
    salida: list[Oferta] = []
    for item in raiz.findall(".//item"):
        titulo = (item.findtext("title") or "").strip()
        job_url = (item.findtext("link") or "").strip()
        if not titulo or not job_url:
            continue
        loc = _ubicacion_de_item(item)
        if palabras_norm and not any(p in sin_acentos(titulo).lower() for p in palabras_norm):
            continue
        if ubic_norm and ubic_norm not in sin_acentos(loc).lower():
            continue
        modalidad = ""
        for elem in item.iter():
            if elem.tag.rsplit("}", 1)[-1].lower() == "remotestatus":
                estado_rem = (elem.text or "").strip().lower()
                if "full" in estado_rem:
                    modalidad = "Remoto"
                elif "hybrid" in estado_rem:
                    modalidad = "Híbrido"
        salida.append(
            {
                "titulo": titulo,
                "empresa": empresa.strip(),
                "url": job_url,
                "ubicacion": loc,
                "modalidad": modalidad,
                "fecha_publicacion": _fecha_iso(item.findtext("pubDate") or ""),
                "descripcion": _texto_limpio(item.findtext("description") or ""),
                "salario_texto": "",
                "fuente": ID,
            }
        )
    return salida


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Teamtailor",
    modo="json",
    dominios=("teamtailor.com",),
    atribucion=Atribucion(nombre="Teamtailor", url=URL_PORTAL, obligatoria=False),
    run=run,
)
