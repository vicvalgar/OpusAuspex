"""Adaptador público de Recruitee: API JSON de tablón por empresa (sin clave).

Endpoint: `https://<token>.recruitee.com/api/offers/`
Solo lectura, con validación estricta del subdominio y comprobación contra la
allowlist de `config/fuentes.yaml`.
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
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.limite import LimitadorPorDominio

ID = "recruitee"
URL_TABLON = "https://{token}.recruitee.com/api/offers/"
URL_PORTAL = "https://recruitee.com"
RE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")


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
    """Lee las vacantes públicas de Recruitee para el subdominio `token`."""
    del conexion
    limpio = token.strip().lower()
    if not limpio:
        return []
    if not RE_TOKEN.match(limpio):
        raise ErrorFuente(f"Token de Recruitee no válido: {limpio!r}")

    url = URL_TABLON.format(token=limpio)
    datos = pedir_json_fuente(
        ID,
        url,
        politica=politica,
        cliente=cliente,
        limitador=limitador,
        esperar=esperar,
        url_portal=URL_PORTAL,
        dominio_base="recruitee.com",
    )
    offers = extraer_lista_clave(ID, datos, "offers")

    salida: list[Oferta] = []
    for item in offers:
        titulo = str(item.get("title") or "").strip()
        job_url = str(item.get("careers_url") or item.get("url") or "").strip()
        if not titulo or not job_url:
            continue
        ciudad = str(item.get("city") or "").strip()
        pais = str(item.get("country") or "").strip()
        loc = str(item.get("location") or "").strip() or ", ".join(
            p for p in (ciudad, pais) if p
        )
        if item.get("remote") is True:
            modalidad = "Remoto"
        elif item.get("hybrid") is True:
            modalidad = "Híbrido"
        else:
            modalidad = ""
        desc = texto_de_html(
            "\n".join(
                str(item.get(k) or "")
                for k in ("description", "requirements")
                if item.get(k)
            )
        )
        salida.append(
            {
                "titulo": titulo,
                "empresa": empresa.strip() or str(item.get("company_name") or "").strip(),
                "url": job_url,
                "ubicacion": loc,
                "modalidad": modalidad,
                "fecha_publicacion": str(item.get("published_at") or item.get("created_at") or ""),
                "descripcion": desc,
                "salario_texto": "",
                "fuente": ID,
            }
        )
    return filtrar_ofertas(salida, palabras, ubicacion, solo_titulo=True)


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Recruitee",
    modo="json",
    dominios=("recruitee.com",),
    atribucion=Atribucion(nombre="Recruitee", url=URL_PORTAL, obligatoria=False),
    run=run,
)
