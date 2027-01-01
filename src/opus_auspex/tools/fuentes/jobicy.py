"""Adaptador de Jobicy: API JSON pública y gratuita de ofertas remotas.

Endpoint: `https://jobicy.com/api/v2/remote-jobs`
No requiere clave ni tarjeta. `robots.txt` verificado el 2026-11-28: permite
`/api/v2/remote-jobs`.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Sequence

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.fuentes import Atribucion, FuenteSpec, Oferta
from opus_auspex.tools.fuentes._comun import (
    exigir_allowlist,
    extraer_lista_clave,
    filtrar_ofertas,
    formatear_rango_salario,
    limpiar_texto,
    pedir_json_fuente,
)
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.http import crear_cliente_http
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica

ID = "jobicy"
URL_API = "https://jobicy.com/api/v2/remote-jobs"
URL_PORTAL = "https://jobicy.com"

GEOS_DEFECTO: tuple[str, ...] = ("spain", "europe")


def run(
    *,
    politica: Politica,
    conexion: sqlite3.Connection | None = None,
    palabras: Sequence[str] = (),
    ubicacion: str | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
) -> list[Oferta]:
    """Consulta Jobicy para España y Europa y devuelve ofertas normalizadas."""
    del conexion
    exigir_allowlist(ID, URL_API, politica)

    geos = (ubicacion.strip().lower(),) if ubicacion and ubicacion.strip() else GEOS_DEFECTO

    cliente_propio = cliente is None
    cliente_http = cliente or crear_cliente_http(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
    )
    limitador = limitador or limitador_desde_politica(politica, esperar=esperar)

    ofertas: list[Oferta] = []
    urls_vistas: set[str] = set()
    try:
        for geo in geos:
            cuerpo = pedir_json_fuente(
                ID,
                URL_API,
                politica=politica,
                params={"count": 50, "geo": geo},
                cliente=cliente_http,
                limitador=limitador,
                esperar=esperar,
                comprobar_allowlist=False,
            )
            for bruta in extraer_lista_clave(ID, cuerpo, "jobs"):
                normalizada = _normalizar(bruta)
                if normalizada is None or normalizada["url"] in urls_vistas:
                    continue
                urls_vistas.add(normalizada["url"])
                ofertas.append(normalizada)

        return filtrar_ofertas(ofertas, palabras, ubicacion)
    finally:
        if cliente_propio:
            cliente_http.close()


def _normalizar(bruta: dict) -> Oferta | None:
    """Convierte una oferta cruda de Jobicy al formato común de OpusAuspex."""
    titulo = limpiar_texto(bruta.get("jobTitle"))
    url = limpiar_texto(bruta.get("url"))
    if not titulo or not url:
        return None

    pub = limpiar_texto(bruta.get("pubDate"))
    fecha_pub = pub[:10] if len(pub) >= 10 else pub
    desc_html = limpiar_texto(bruta.get("jobDescription")) or limpiar_texto(bruta.get("jobExcerpt"))

    return {
        "titulo": titulo,
        "empresa": limpiar_texto(bruta.get("companyName")),
        "ubicacion": limpiar_texto(bruta.get("jobGeo")) or "Europe",
        "modalidad": "Remoto",
        "url": url,
        "fecha_publicacion": fecha_pub,
        "descripcion": texto_de_html(desc_html),
        "salario_texto": formatear_rango_salario(
            bruta.get("salaryMin"),
            bruta.get("salaryMax"),
            limpiar_texto(bruta.get("salaryCurrency")) or "USD",
        ),
        "fuente": ID,
    }


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Jobicy",
    modo="json",
    dominios=("jobicy.com", "www.jobicy.com"),
    atribucion=Atribucion(
        nombre="Jobicy",
        url=URL_PORTAL,
        obligatoria=False,
    ),
    run=run,
)
