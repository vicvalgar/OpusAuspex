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
from opus_auspex.tools.fuentes._comun import (
    extraer_lista_clave,
    filtrar_ofertas,
    pedir_json_fuente,
)
from opus_auspex.tools.limite import LimitadorPorDominio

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
    datos = pedir_json_fuente(
        ID,
        url,
        politica=politica,
        cliente=cliente,
        limitador=limitador,
        esperar=esperar,
        comprobar_allowlist=False,
    )
    content = extraer_lista_clave(ID, datos, "content")

    salida: list[Oferta] = []
    for item in content:
        titulo = str(item.get("name") or "").strip()
        job_id = str(item.get("id") or "").strip()
        if not titulo or not job_id:
            continue
        loc_obj = item.get("location") if isinstance(item.get("location"), dict) else {}
        ciudad = str(loc_obj.get("city") or "").strip()
        pais = str(loc_obj.get("country") or "").strip()
        loc = ", ".join(p for p in (ciudad, pais) if p)
        salida.append(
            {
                "titulo": titulo,
                "empresa": empresa.strip() or str((item.get("company") or {}).get("name") or ""),
                "url": f"https://jobs.smartrecruiters.com/{limpio}/{job_id}",
                "ubicacion": loc,
                "pais": pais,
                "modalidad": "Remoto" if loc_obj.get("remote") is True else "",
                "fecha_publicacion": str(item.get("releasedDate") or ""),
                "fuente": ID,
            }
        )
    return filtrar_ofertas(salida, palabras, ubicacion, solo_titulo=True)


SPEC = FuenteSpec(
    id=ID,
    etiqueta="SmartRecruiters",
    modo="json",
    dominios=("api.smartrecruiters.com", "jobs.smartrecruiters.com"),
    atribucion=Atribucion(nombre="SmartRecruiters", url=URL_PORTAL, obligatoria=False),
    run=run,
)
