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
from opus_auspex.tools.fuentes._comun import (
    extraer_lista_clave,
    filtrar_ofertas,
    pedir_json_fuente,
)
from opus_auspex.tools.limite import LimitadorPorDominio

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
    datos = pedir_json_fuente(
        ID,
        url,
        politica=politica,
        cliente=cliente,
        limitador=limitador,
        esperar=esperar,
        comprobar_allowlist=False,
    )
    jobs = extraer_lista_clave(ID, datos, "jobs")

    salida: list[Oferta] = []
    for item in jobs:
        titulo = str(item.get("title") or "").strip()
        job_url = str(item.get("jobUrl") or item.get("applyUrl") or "").strip()
        if not titulo or not job_url:
            continue
        salida.append(
            {
                "titulo": titulo,
                "empresa": empresa.strip(),
                "url": job_url,
                "ubicacion": str(item.get("location") or "").strip(),
                "modalidad": "Remoto" if item.get("isRemote") is True else "",
                "fecha_publicacion": str(item.get("publishedAt") or ""),
                "descripcion": str(item.get("descriptionPlain") or ""),
                "fuente": ID,
            }
        )
    return filtrar_ofertas(salida, palabras, ubicacion, solo_titulo=True)


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Ashby",
    modo="json",
    dominios=("api.ashbyhq.com", "jobs.ashbyhq.com"),
    atribucion=Atribucion(nombre="Ashby", url=URL_PORTAL, obligatoria=False),
    run=run,
)
