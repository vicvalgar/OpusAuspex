"""Adaptador público de Ashby: API JSON de tablón por empresa (sin clave).

Endpoint: `https://api.ashbyhq.com/posting-api/job-board/<token>`
No modifica ni envía datos; solo lectura con validación estricta del token.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable, Sequence

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.fuentes import Atribucion, ErrorFuente, FuenteSpec, Oferta
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos

ID = "ashby"
URL_TABLON = "https://api.ashbyhq.com/posting-api/job-board/{token}"
URL_PORTAL = "https://www.ashbyhq.com"
RE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")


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
    """Lee el tablón público de Ashby para `token` y filtra por palabras/ubicación."""
    del conexion
    limpio = token.strip()
    if not limpio:
        return []
    if not RE_TOKEN.match(limpio):
        raise ErrorFuente(f"Token de Ashby no válido: {limpio!r}")

    url = URL_TABLON.format(token=limpio)
    propio = cliente is None
    cliente_http = cliente or httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
    )
    lim = limitador or limitador_desde_politica(politica, esperar=esperar)
    try:
        lim.esperar_turno("api.ashbyhq.com")
        resp = cliente_http.get(url)
    except httpx.HTTPError as exc:
        raise ErrorFuente(f"No se pudo leer Ashby ({limpio}): {exc}") from exc
    finally:
        if propio:
            cliente_http.close()

    if resp.status_code != 200:
        raise ErrorFuente(f"Ashby devolvió HTTP {resp.status_code} para {limpio}")
    try:
        datos = resp.json()
    except ValueError as exc:
        raise ErrorFuente(f"Ashby no devolvió JSON válido para {limpio}: {exc}") from exc

    jobs = datos.get("jobs")
    if not isinstance(jobs, list):
        raise ErrorFuente("Respuesta de Ashby sin lista 'jobs'")

    palabras_norm = [sin_acentos(p).lower() for p in palabras if p.strip()]
    ubic_norm = sin_acentos(ubicacion).lower() if ubicacion and ubicacion.strip() else ""
    salida: list[Oferta] = []
    for item in jobs:
        if not isinstance(item, dict):
            continue
        titulo = str(item.get("title") or "").strip()
        job_url = str(item.get("jobUrl") or item.get("applyUrl") or "").strip()
        if not titulo or not job_url:
            continue
        loc = str(item.get("location") or "").strip()
        if palabras_norm:
            haystack = sin_acentos(titulo).lower()
            if not any(p in haystack for p in palabras_norm):
                continue
        if ubic_norm and ubic_norm not in sin_acentos(loc).lower():
            continue
        modalidad = "Remoto" if item.get("isRemote") is True else ""
        salida.append(
            {
                "titulo": titulo,
                "empresa": empresa.strip(),
                "url": job_url,
                "ubicacion": loc,
                "modalidad": modalidad,
                "fecha_publicacion": str(item.get("publishedAt") or ""),
                "descripcion": str(item.get("descriptionPlain") or ""),
                "fuente": ID,
            }
        )
    return salida


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Ashby",
    modo="json",
    dominios=("api.ashbyhq.com", "jobs.ashbyhq.com"),
    atribucion=Atribucion(nombre="Ashby", url=URL_PORTAL, obligatoria=False),
    run=run,
)
