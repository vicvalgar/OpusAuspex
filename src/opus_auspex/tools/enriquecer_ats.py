"""Enriquecedor factual desde APIs públicas de ATS (Greenhouse, Lever, Ashby, SmartRecruiters, Teamtailor).

Reutiliza `detectar_ats()` (`opus_auspex.tools.ats`) y los adaptadores de
`opus_auspex.tools.fuentes` para extraer, sin tokens LLM y sin `HTTP 403`, un resumen
textual citable del tablón real de ofertas de la empresa: total de vacantes,
posiciones en remoto o región objetivo, programas junior/prácticas/graduates y
puestos de datos/BI/AI.

El texto generado se guarda en `cache_paginas` bajo la URL pública del endpoint
JSON oficial, de modo que `validador.py` y `verificador.py` comprueban las citas
literales exactamente igual que con una página web.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

import httpx

from opus_auspex.agente.contexto import Pagina
from opus_auspex.config import Politica
from opus_auspex.tools.ats import TablonATS, detectar_ats
from opus_auspex.tools.cache import ahora_utc, marca, vigente
from opus_auspex.tools.fuentes import ErrorFuente, Oferta, descubrir
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import UrlInvalida, dominio_permitido

__all__ = ["enriquecer_desde_ats", "formatear_resumen_ats"]

_CLAVES_ES = ("spain", "espana", "madrid", "barcelona", "remote", "remoto")
_CLAVES_JUNIOR = (
    "intern",
    "internship",
    "practic",
    "beca",
    "becari",
    "junior",
    "graduate",
    "trainee",
    "entry level",
    "entry-level",
    "apprentice",
    "aprendiz",
    "primer empleo",
    "talento joven",
)
_CLAVES_DATOS = (
    "data ",
    " data",
    "datos",
    "analytics",
    "analista",
    "business intelligence",
    "power bi",
    "sql",
    "etl",
    "machine learning",
    "artificial intelligence",
    "ai ",
    "bi ",
    "reporting",
    "scientist",
)


def _url_api_tablon(tablon: TablonATS) -> str:
    """Devuelve la URL oficial JSON del tablón ATS para caché y citación."""
    if tablon.tipo == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{tablon.token}/jobs"
    if tablon.tipo == "lever":
        return f"https://api.lever.co/v0/postings/{tablon.token}?mode=json"
    if tablon.tipo == "ashby":
        return f"https://api.ashbyhq.com/posting-api/job-board/{tablon.token}"
    if tablon.tipo == "smartrecruiters":
        return f"https://api.smartrecruiters.com/v1/companies/{tablon.token}/postings"
    if tablon.tipo == "teamtailor":
        return f"https://{tablon.token}.teamtailor.com/jobs.rss"
    return tablon.url_encontrada


def _leer_cache(
    conexion: sqlite3.Connection, url: str, momento: datetime, cache_dias: int
) -> str | None:
    fila = conexion.execute(
        "SELECT descargado_en, texto FROM cache_paginas WHERE url = ?",
        (url,),
    ).fetchone()
    if fila is None:
        return None
    if not vigente(str(fila["descargado_en"]), momento, timedelta(days=cache_dias)):
        return None
    texto = str(fila["texto"] or "").strip()
    return texto or None


def _guardar_cache(
    conexion: sqlite3.Connection, url: str, texto: str, momento: datetime
) -> None:
    datos = texto.encode("utf-8")
    with conexion:
        conexion.execute(
            "INSERT INTO cache_paginas"
            " (url, descargado_en, http_status, content_type, texto, bytes, paginas_candidatas)"
            " VALUES (?, ?, 200, 'text/plain; charset=utf-8', ?, ?, '[]')"
            " ON CONFLICT(url) DO UPDATE SET"
            "  descargado_en = excluded.descargado_en,"
            "  http_status = excluded.http_status,"
            "  content_type = excluded.content_type,"
            "  texto = excluded.texto,"
            "  bytes = excluded.bytes",
            (url, marca(momento), texto, len(datos)),
        )


def formatear_resumen_ats(
    empresa: str,
    tablon: TablonATS,
    ofertas: Sequence[Oferta],
    *,
    max_muestra: int = 6,
) -> str:
    """Convierte las ofertas del ATS en frases factuales literales y verificables."""
    if not ofertas:
        return ""

    en_es_o_remoto: list[str] = []
    junior_practicas: list[str] = []
    de_datos: list[str] = []
    con_remoto: int = 0
    con_hibrido: int = 0

    for of in ofertas:
        titulo = str(of.get("titulo") or "").strip()
        ubic = str(of.get("ubicacion") or "").strip()
        modalidad = str(of.get("modalidad") or "").strip()
        if not titulo:
            continue
        tit_norm = sin_acentos(titulo).lower()
        ub_norm = sin_acentos(ubic).lower()
        mod_norm = sin_acentos(modalidad).lower()
        etiqueta = f"{titulo} ({ubic})" if ubic else titulo
        if modalidad and modalidad.lower() not in ub_norm:
            etiqueta = f"{etiqueta} [{modalidad}]"

        if mod_norm == "remoto" or "remote" in ub_norm or "remoto" in ub_norm:
            con_remoto += 1
        elif mod_norm == "hibrido" or "hybrid" in ub_norm or "hibrid" in ub_norm:
            con_hibrido += 1
        if any(k in ub_norm for k in _CLAVES_ES):
            en_es_o_remoto.append(etiqueta)
        if any(k in tit_norm for k in _CLAVES_JUNIOR):
            junior_practicas.append(etiqueta)
        if any(k in f" {tit_norm} " for k in _CLAVES_DATOS):
            de_datos.append(etiqueta)

    lineas: list[str] = [
        f"Tablón oficial ATS ({tablon.tipo}) de {empresa}: {len(ofertas)} ofertas activas publicadas.",
    ]
    if en_es_o_remoto:
        lineas.append(
            f"Ofertas en España o en remoto ({len(en_es_o_remoto)}): "
            + "; ".join(en_es_o_remoto[:max_muestra])
            + "."
        )
    if con_remoto or con_hibrido:
        lineas.append(
            f"Modalidades declaradas en el tablón ATS: {con_remoto} posiciones en remoto y {con_hibrido} en formato híbrido."
        )
    if junior_practicas:
        lineas.append(
            f"Programa de prácticas, becas o perfiles junior/graduate detectados en el tablón ATS ({len(junior_practicas)}): "
            + "; ".join(junior_practicas[:max_muestra])
            + "."
        )
    if de_datos:
        lineas.append(
            f"Ofertas de datos, analítica, BI o inteligencia artificial en el tablón ATS ({len(de_datos)}): "
            + "; ".join(de_datos[:max_muestra])
            + "."
        )
    return "\n".join(lineas)


def enriquecer_desde_ats(
    empresa: str,
    *,
    urls_y_textos: Sequence[str],
    conexion: sqlite3.Connection,
    politica: Politica,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
    ahora: Callable[[], datetime] = ahora_utc,
) -> tuple[Pagina | None, str | None]:
    """Detecta y consulta el primer tablón ATS público disponible para `empresa`.

    Devuelve `(Pagina, None)` si obtuvo un resumen citable, o `(None, aviso)`.
    """
    tablones: list[TablonATS] = []
    vistos: set[tuple[str, str]] = set()
    for fragmento in urls_y_textos:
        if not fragmento:
            continue
        for tab in detectar_ats(fragmento):
            clave = (tab.tipo, tab.token.lower())
            if clave not in vistos:
                vistos.add(clave)
                tablones.append(tab)

    if not tablones:
        return None, None

    registro = descubrir()
    momento = ahora()
    lim = limitador or limitador_desde_politica(politica, esperar=esperar)

    for tab in tablones:
        spec = registro.get(tab.tipo)
        if spec is None:
            continue
        url_api = _url_api_tablon(tab)
        try:
            if not dominio_permitido(
                url_api,
                permitidos=politica.dominios_permitidos,
                prohibidos=politica.dominios_prohibidos,
            ):
                continue
        except UrlInvalida:
            continue

        cacheado = _leer_cache(conexion, url_api, momento, politica.cache_dias)
        if cacheado is not None:
            return Pagina(url=url_api, texto=cacheado), None

        try:
            ofertas = spec.run(
                politica=politica,
                token=tab.token,
                empresa=empresa,
                conexion=conexion,
                cliente=cliente,
                limitador=lim,
                esperar=esperar,
            )
        except ErrorFuente as exc:
            return None, f"ATS {tab.tipo}/{tab.token}: {exc}"

        resumen = formatear_resumen_ats(empresa, tab, ofertas)
        if not resumen:
            continue
        _guardar_cache(conexion, url_api, resumen, momento)
        return Pagina(url=url_api, texto=resumen), None

    return None, None
