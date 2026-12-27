"""Adaptador público de Recruitee: API JSON de tablón por empresa (sin clave).

Endpoint: `https://<token>.recruitee.com/api/offers/`
Solo lectura, con validación estricta del subdominio y comprobación contra la
allowlist de `config/fuentes.yaml`.
"""

from __future__ import annotations

import html
import re
import sqlite3
import time
from collections.abc import Callable, Sequence

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.fuentes import Atribucion, ErrorFuente, FuenteSpec, Oferta
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import dominio, dominio_permitido, es_dominio_o_subdominio

ID = "recruitee"
URL_TABLON = "https://{token}.recruitee.com/api/offers/"
URL_PORTAL = "https://recruitee.com"
RE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
RE_TAG_HTML = re.compile(r"<[^>]+>")


def _texto_limpio(fragmento: str) -> str:
    if not fragmento:
        return ""
    sin_tags = RE_TAG_HTML.sub(" ", fragmento)
    return " ".join(html.unescape(sin_tags).split())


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
    host = dominio(url)
    if (
        not dominio_permitido(
            URL_PORTAL,
            permitidos=politica.dominios_permitidos,
            prohibidos=politica.dominios_prohibidos,
        )
        or not es_dominio_o_subdominio(host, "recruitee.com")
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
        raise ErrorFuente(f"No se pudo leer Recruitee ({limpio}): {exc}") from exc
    finally:
        if propio:
            cliente_http.close()

    if resp.status_code != 200:
        raise ErrorFuente(f"Recruitee devolvió HTTP {resp.status_code} para {limpio}")
    try:
        datos = resp.json()
    except ValueError as exc:
        raise ErrorFuente(f"Recruitee no devolvió JSON válido para {limpio}: {exc}") from exc

    offers = datos.get("offers")
    if not isinstance(offers, list):
        raise ErrorFuente("Respuesta de Recruitee sin lista 'offers'")

    palabras_norm = [sin_acentos(p).lower() for p in palabras if p.strip()]
    ubic_norm = sin_acentos(ubicacion).lower() if ubicacion and ubicacion.strip() else ""
    salida: list[Oferta] = []
    for item in offers:
        if not isinstance(item, dict):
            continue
        titulo = str(item.get("title") or "").strip()
        job_url = str(item.get("careers_url") or item.get("url") or "").strip()
        if not titulo or not job_url:
            continue
        ciudad = str(item.get("city") or "").strip()
        pais = str(item.get("country") or "").strip()
        loc = str(item.get("location") or "").strip() or ", ".join(
            p for p in (ciudad, pais) if p
        )
        if palabras_norm and not any(p in sin_acentos(titulo).lower() for p in palabras_norm):
            continue
        if ubic_norm and ubic_norm not in sin_acentos(loc).lower():
            continue
        if item.get("remote") is True:
            modalidad = "Remoto"
        elif item.get("hybrid") is True:
            modalidad = "Híbrido"
        else:
            modalidad = ""
        desc = _texto_limpio(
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
    return salida


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Recruitee",
    modo="json",
    dominios=("recruitee.com",),
    atribucion=Atribucion(nombre="Recruitee", url=URL_PORTAL, obligatoria=False),
    run=run,
)
