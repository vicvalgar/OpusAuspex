"""Adaptador público de Teamtailor: feed RSS de tablón por empresa (sin clave).

Endpoint: `https://<token>.teamtailor.com/jobs.rss`
Solo lectura, usa `xml.etree.ElementTree` de la biblioteca estándar, valida
el subdominio y comprueba la allowlist de `config/fuentes.yaml`.
"""

from __future__ import annotations

import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from email.utils import parsedate_to_datetime

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.fuentes import Atribucion, ErrorFuente, FuenteSpec, Oferta
from opus_auspex.tools.fuentes._comun import filtrar_ofertas, pedir_respuesta_fuente
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.limite import LimitadorPorDominio

ID = "teamtailor"
URL_TABLON = "https://{token}.teamtailor.com/jobs.rss"
URL_PORTAL = "https://www.teamtailor.com"
RE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")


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
    resp = pedir_respuesta_fuente(
        ID,
        url,
        politica=politica,
        cliente=cliente,
        limitador=limitador,
        esperar=esperar,
        url_portal=URL_PORTAL,
        dominio_base="teamtailor.com",
    )
    try:
        raiz = ET.fromstring(resp.text)
    except ET.ParseError as exc:
        raise ErrorFuente(f"Teamtailor no devolvió XML válido para {limpio}: {exc}") from exc

    salida: list[Oferta] = []
    for item in raiz.findall(".//item"):
        titulo = (item.findtext("title") or "").strip()
        job_url = (item.findtext("link") or "").strip()
        if not titulo or not job_url:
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
                "ubicacion": _ubicacion_de_item(item),
                "modalidad": modalidad,
                "fecha_publicacion": _fecha_iso(item.findtext("pubDate") or ""),
                "descripcion": texto_de_html(item.findtext("description") or ""),
                "salario_texto": "",
                "fuente": ID,
            }
        )
    return filtrar_ofertas(salida, palabras, ubicacion, solo_titulo=True)


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Teamtailor",
    modo="json",
    dominios=("teamtailor.com",),
    atribucion=Atribucion(nombre="Teamtailor", url=URL_PORTAL, obligatoria=False),
    run=run,
)
