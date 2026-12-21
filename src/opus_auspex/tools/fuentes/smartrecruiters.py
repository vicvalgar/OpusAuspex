"""Adaptador público de SmartRecruiters: API JSON por empresa (sin clave).

Endpoint: `https://api.smartrecruiters.com/v1/companies/<token>/postings`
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

ID = "smartrecruiters"
URL_TABLON = "https://api.smartrecruiters.com/v1/companies/{token}/postings"
URL_PORTAL = "https://www.smartrecruiters.com"
RE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")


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
    """Lee las vacantes públicas de SmartRecruiters para `token`."""
    del conexion
    limpio = token.strip()
    if not limpio:
        return []
    if not RE_TOKEN.match(limpio):
        raise ErrorFuente(f"Token de SmartRecruiters no válido: {limpio!r}")

    url = URL_TABLON.format(token=limpio)
    propio = cliente is None
    cliente_http = cliente or httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
    )
    lim = limitador or limitador_desde_politica(politica, esperar=esperar)
    try:
        lim.esperar_turno("api.smartrecruiters.com")
        resp = cliente_http.get(url)
    except httpx.HTTPError as exc:
        raise ErrorFuente(f"No se pudo leer SmartRecruiters ({limpio}): {exc}") from exc
    finally:
        if propio:
            cliente_http.close()

    if resp.status_code != 200:
        raise ErrorFuente(f"SmartRecruiters devolvió HTTP {resp.status_code} para {limpio}")
    try:
        datos = resp.json()
    except ValueError as exc:
        raise ErrorFuente(f"SmartRecruiters no devolvió JSON válido: {exc}") from exc

    content = datos.get("content")
    if not isinstance(content, list):
        raise ErrorFuente("Respuesta de SmartRecruiters sin lista 'content'")

    palabras_norm = [sin_acentos(p).lower() for p in palabras if p.strip()]
    ubic_norm = sin_acentos(ubicacion).lower() if ubicacion and ubicacion.strip() else ""
    salida: list[Oferta] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        titulo = str(item.get("name") or "").strip()
        job_id = str(item.get("id") or "").strip()
        if not titulo or not job_id:
            continue
        loc_obj = item.get("location") if isinstance(item.get("location"), dict) else {}
        ciudad = str(loc_obj.get("city") or "").strip()
        pais = str(loc_obj.get("country") or "").strip()
        loc = ", ".join(p for p in (ciudad, pais) if p)
        if palabras_norm and not any(p in sin_acentos(titulo).lower() for p in palabras_norm):
            continue
        if ubic_norm and ubic_norm not in sin_acentos(loc).lower():
            continue
        modalidad = "Remoto" if loc_obj.get("remote") is True else ""
        job_url = f"https://jobs.smartrecruiters.com/{limpio}/{job_id}"
        salida.append(
            {
                "titulo": titulo,
                "empresa": empresa.strip() or str((item.get("company") or {}).get("name") or ""),
                "url": job_url,
                "ubicacion": loc,
                "pais": pais,
                "modalidad": modalidad,
                "fecha_publicacion": str(item.get("releasedDate") or ""),
                "fuente": ID,
            }
        )
    return salida


SPEC = FuenteSpec(
    id=ID,
    etiqueta="SmartRecruiters",
    modo="json",
    dominios=("api.smartrecruiters.com", "jobs.smartrecruiters.com"),
    atribucion=Atribucion(nombre="SmartRecruiters", url=URL_PORTAL, obligatoria=False),
    run=run,
)
