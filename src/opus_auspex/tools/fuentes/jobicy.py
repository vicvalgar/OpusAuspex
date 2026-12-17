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
from opus_auspex.tools.fuentes import Atribucion, ErrorFuente, FuenteSpec, Oferta
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import dominio, dominio_permitido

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

    if not dominio_permitido(
        URL_API,
        permitidos=politica.dominios_permitidos,
        prohibidos=politica.dominios_prohibidos,
    ):
        raise ErrorFuente(
            f"La fuente {ID!r} no puede consultar {URL_API}: su dominio no "
            "está en la allowlist de config/fuentes.yaml"
        )

    geos = (ubicacion.strip().lower(),) if ubicacion and ubicacion.strip() else GEOS_DEFECTO

    cliente_propio = cliente is None
    cliente_http = cliente or httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
    )
    limitador = limitador or limitador_desde_politica(politica, esperar=esperar)

    ofertas: list[Oferta] = []
    urls_vistas: set[str] = set()
    try:
        for geo in geos:
            limitador.esperar_turno(dominio(URL_API))
            try:
                respuesta = cliente_http.get(URL_API, params={"count": 50, "geo": geo})
            except httpx.HTTPError as exc:
                raise ErrorFuente(
                    f"La fuente {ID!r} no respondió al pedir {URL_API}: "
                    f"{exc.__class__.__name__}: {exc}"
                ) from exc

            if respuesta.status_code != 200:
                raise ErrorFuente(
                    f"La fuente {ID!r} respondió HTTP {respuesta.status_code} en "
                    f"{URL_API}; se esperaba 200"
                )

            try:
                cuerpo = respuesta.json()
            except ValueError as exc:
                raise ErrorFuente(
                    f"La fuente {ID!r} devolvió un JSON ilegible en {URL_API}: {exc}"
                ) from exc

            lista = cuerpo.get("jobs") if isinstance(cuerpo, dict) else None
            if not isinstance(lista, list):
                raise ErrorFuente(
                    f"La fuente {ID!r} devolvió una respuesta inesperada: falta la lista 'jobs'"
                )

            for bruta in lista:
                if not isinstance(bruta, dict):
                    continue
                normalizada = _normalizar(bruta)
                if normalizada is None or normalizada["url"] in urls_vistas:
                    continue
                urls_vistas.add(normalizada["url"])
                ofertas.append(normalizada)

        return _filtrar(ofertas, palabras, ubicacion)
    finally:
        if cliente_propio:
            cliente_http.close()


def _normalizar(bruta: dict) -> Oferta | None:
    """Convierte una oferta cruda de Jobicy al formato común de OpusAuspex."""
    titulo = _limpiar(bruta.get("jobTitle"))
    url = _limpiar(bruta.get("url"))
    if not titulo or not url:
        return None

    pub = _limpiar(bruta.get("pubDate"))
    fecha_pub = pub[:10] if len(pub) >= 10 else pub

    desc_html = _limpiar(bruta.get("jobDescription")) or _limpiar(bruta.get("jobExcerpt"))

    return {
        "titulo": titulo,
        "empresa": _limpiar(bruta.get("companyName")),
        "ubicacion": _limpiar(bruta.get("jobGeo")) or "Europe",
        "modalidad": "Remoto",
        "url": url,
        "fecha_publicacion": fecha_pub,
        "descripcion": texto_de_html(desc_html),
        "salario_texto": _salario(bruta),
        "fuente": ID,
    }


def _salario(bruta: dict) -> str:
    s_min = bruta.get("salaryMin")
    s_max = bruta.get("salaryMax")
    moneda = _limpiar(bruta.get("salaryCurrency")) or "USD"
    if isinstance(s_min, (int, float)) and isinstance(s_max, (int, float)) and (s_min or s_max):
        if int(s_min) == int(s_max):
            return f"{int(s_min)} {moneda}"
        return f"{int(s_min)}-{int(s_max)} {moneda}"
    if isinstance(s_min, (int, float)) and s_min:
        return f"Desde {int(s_min)} {moneda}"
    if isinstance(s_max, (int, float)) and s_max:
        return f"Hasta {int(s_max)} {moneda}"
    return ""


def _filtrar(
    ofertas: list[Oferta], palabras: Sequence[str], ubicacion: str | None
) -> list[Oferta]:
    terminos = [sin_acentos(p).lower() for p in palabras if p.strip()]
    sitio = sin_acentos(ubicacion).lower().strip() if ubicacion else None
    resultado: list[Oferta] = []
    for oferta in ofertas:
        if sitio and sitio not in sin_acentos(oferta["ubicacion"]).lower():
            continue
        if terminos:
            buscable = sin_acentos(
                " ".join((oferta["titulo"], oferta["descripcion"], oferta["empresa"]))
            ).lower()
            if not any(t in buscable for t in terminos):
                continue
        resultado.append(oferta)
    return resultado


def _limpiar(valor: object) -> str:
    return " ".join(valor.split()) if isinstance(valor, str) else ""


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
