"""Adaptador de Himalayas: API JSON pública y gratuita de ofertas remotas.

Endpoint: `https://himalayas.app/jobs/api/search`
No requiere clave ni tarjeta. `robots.txt` verificado el 2026-11-28: permite
`/jobs/api/search`.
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
    fecha_iso_desde_epoch,
    filtrar_ofertas,
    formatear_rango_salario,
    limpiar_texto,
    pedir_json_fuente,
)
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.http import crear_cliente_http
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica

ID = "himalayas"
URL_API = "https://himalayas.app/jobs/api/search"
URL_PORTAL = "https://himalayas.app"

#: Consultas por defecto para España en niveles de entrada / intermedio.
CONSULTAS_DEFECTO: tuple[dict[str, str], ...] = (
    {"q": "data", "country": "Spain", "seniority": "Entry-level"},
    {"q": "data", "country": "Spain", "seniority": "Mid-level"},
)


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
    """Consulta la API pública de Himalayas y devuelve ofertas normalizadas."""
    del conexion
    exigir_allowlist(ID, URL_API, politica)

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
        for params in CONSULTAS_DEFECTO:
            cuerpo = pedir_json_fuente(
                ID,
                URL_API,
                politica=politica,
                params=params,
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

        return filtrar_ofertas(
            ofertas,
            palabras,
            ubicacion,
            incluir_adicionales=True,
            aceptar_remoto=True,
        )
    finally:
        if cliente_propio:
            cliente_http.close()


def _normalizar(bruta: dict) -> Oferta | None:
    """Convierte una oferta cruda de Himalayas al formato común de OpusAuspex."""
    titulo = limpiar_texto(bruta.get("title"))
    url = limpiar_texto(bruta.get("guid")) or limpiar_texto(bruta.get("applicationLink"))
    if not titulo or not url:
        return None

    restricciones = bruta.get("locationRestrictions")
    paises = (
        [t for x in restricciones if (t := limpiar_texto(x))]
        if isinstance(restricciones, list)
        else []
    )
    if not paises:
        ubicacion = "Remote"
    elif any(p.lower() in {"spain", "españa"} for p in paises):
        ubicacion = "Spain"
    else:
        ubicacion = paises[0]

    desc_html = limpiar_texto(bruta.get("description")) or limpiar_texto(bruta.get("excerpt"))
    oferta: Oferta = {
        "titulo": titulo,
        "empresa": limpiar_texto(bruta.get("companyName")),
        "ubicacion": ubicacion,
        "modalidad": "Remoto",
        "url": url,
        "fecha_publicacion": fecha_iso_desde_epoch(bruta.get("pubDate"), truncar_str=True),
        "descripcion": texto_de_html(desc_html),
        "salario_texto": formatear_rango_salario(
            bruta.get("minSalary"),
            bruta.get("maxSalary"),
            limpiar_texto(bruta.get("currency")) or "USD",
        ),
        "fuente": ID,
    }
    if len(paises) > 1:
        otras = [p for p in paises if p != ubicacion]
        if otras:
            oferta["ubicaciones_adicionales"] = ", ".join(otras[:10])
    return oferta


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Himalayas",
    modo="json",
    dominios=("himalayas.app", "www.himalayas.app"),
    atribucion=Atribucion(
        nombre="Himalayas",
        url=URL_PORTAL,
        obligatoria=False,
    ),
    run=run,
)
