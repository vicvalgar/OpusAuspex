"""Adaptador de Himalayas: API JSON pública y gratuita de ofertas remotas.

Endpoint: `https://himalayas.app/jobs/api/search`
No requiere clave ni tarjeta. `robots.txt` verificado el 2026-11-28: permite
`/jobs/api/search`.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timezone

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.fuentes import Atribucion, ErrorFuente, FuenteSpec, Oferta
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import dominio, dominio_permitido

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

    if not dominio_permitido(
        URL_API,
        permitidos=politica.dominios_permitidos,
        prohibidos=politica.dominios_prohibidos,
    ):
        raise ErrorFuente(
            f"La fuente {ID!r} no puede consultar {URL_API}: su dominio no "
            "está en la allowlist de config/fuentes.yaml"
        )

    # Himalayas interpreta `q` como AND estricto; `opus-auspex ofertas` pasa las 22
    # señales de `criterios.yaml`, así que consultamos `q="data"` y filtramos en
    # código por cualquiera de los términos en `_filtrar`.
    consultas = CONSULTAS_DEFECTO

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
        for params in consultas:
            limitador.esperar_turno(dominio(URL_API))
            try:
                respuesta = cliente_http.get(URL_API, params=params)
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
    """Convierte una oferta cruda de Himalayas al formato común de OpusAuspex."""
    titulo = _limpiar(bruta.get("title"))
    url = _limpiar(bruta.get("guid")) or _limpiar(bruta.get("applicationLink"))
    if not titulo or not url:
        return None

    restricciones = bruta.get("locationRestrictions")
    paises = (
        [_limpiar(x) for x in restricciones if _limpiar(x)]
        if isinstance(restricciones, list)
        else []
    )
    if not paises:
        ubicacion = "Remote"
    elif any(p.lower() in {"spain", "españa"} for p in paises):
        ubicacion = "Spain"
    else:
        ubicacion = paises[0]

    desc_html = _limpiar(bruta.get("description")) or _limpiar(bruta.get("excerpt"))
    descripcion = texto_de_html(desc_html)

    oferta: Oferta = {
        "titulo": titulo,
        "empresa": _limpiar(bruta.get("companyName")),
        "ubicacion": ubicacion,
        "modalidad": "Remoto",
        "url": url,
        "fecha_publicacion": _fecha(bruta.get("pubDate")),
        "descripcion": descripcion,
        "salario_texto": _salario(bruta),
        "fuente": ID,
    }
    if len(paises) > 1:
        otras = [p for p in paises if p != ubicacion]
        if otras:
            oferta["ubicaciones_adicionales"] = ", ".join(otras[:10])
    return oferta


def _fecha(valor: object) -> str:
    if isinstance(valor, str) and valor.strip():
        return valor.strip()[:10]
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return ""
    try:
        return datetime.fromtimestamp(float(valor), tz=timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _salario(bruta: dict) -> str:
    s_min = bruta.get("minSalary")
    s_max = bruta.get("maxSalary")
    moneda = _limpiar(bruta.get("currency")) or "USD"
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
        if sitio:
            lugar = sin_acentos(
                f"{oferta['ubicacion']} {oferta.get('ubicaciones_adicionales', '')}"
            ).lower()
            if sitio not in lugar and "remote" not in lugar:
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
