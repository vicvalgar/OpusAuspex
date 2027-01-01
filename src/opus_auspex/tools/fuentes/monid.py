"""Adaptador opcional de Monid: ofertas de LinkedIn vía API REST de Monid.

Endpoint: `https://api.monid.ai/v1/run` (provider `litescrape`, `/linkedin/jobs`).
Contrato verificado con `/v1/inspect`: recibe los parámetros en
`input.queryParams` (`q`, `location`, `page`, `remote`). Es estrictamente
**opt-in**: si `MONID_API_KEY` no está definida en `.env` (o llega vacía),
`run()` devuelve `[]` sin realizar ninguna petición HTTP ni romper `opus-auspex ofertas`.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

import httpx

from opus_auspex.config import Politica
from opus_auspex.entorno import leer_env
from opus_auspex.tools.fuentes import Atribucion, ErrorFuente, FuenteSpec, Oferta
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.http import crear_cliente_http
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import dominio, dominio_permitido

ID = "monid"
URL_RUN = "https://api.monid.ai/v1/run"
URL_RUNS = "https://api.monid.ai/v1/runs"
URL_PORTAL = "https://monid.ai"
PROVEEDOR = "litescrape"
ENDPOINT = "/linkedin/jobs"

UBICACION_DEFECTO = "Spain"
TIMEOUT_MINIMO_SEG = 60.0

#: Consultas por defecto `(queryParams, modalidad_defecto)` enfocadas en
#: entrada y remoto en España (cuando no se pasan `palabras` personalizadas).
CONSULTAS_DEFECTO: tuple[tuple[dict[str, Any], str], ...] = (
    ({"q": "Data Analyst Intern", "location": "Spain", "page": 1}, ""),
    ({"q": "Becario Datos", "location": "Spain", "page": 1}, ""),
    ({"q": "Junior Data Analyst", "location": "Spain", "page": 1}, ""),
    ({"q": "Junior Data Analyst", "location": "Spain", "page": 1, "remote": "remote"}, "Remoto"),
)

MAX_SONDEOS_RUN = 12
ESPERA_SONDEO_SEG = 5.0
ESTADOS_FINALES = frozenset({"COMPLETED", "FAILED", "BLOCKED", "STOPPED", "TIMED_OUT"})


def run(
    *,
    politica: Politica,
    conexion: sqlite3.Connection | None = None,
    palabras: Sequence[str] = (),
    consultas_busqueda: Sequence[str] = (),
    ubicacion: str | None = None,
    api_key: str | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
) -> list[Oferta]:
    """Consulta ofertas de LinkedIn a través de Monid si hay `MONID_API_KEY`."""
    del conexion

    clave = (
        api_key.strip()
        if api_key is not None
        else leer_env().get("MONID_API_KEY", "").strip()
    )
    if not clave:
        return []

    if not dominio_permitido(
        URL_RUN,
        permitidos=politica.dominios_permitidos,
        prohibidos=politica.dominios_prohibidos,
    ):
        raise ErrorFuente(
            f"La fuente {ID!r} no puede consultar {URL_RUN}: su dominio no "
            "está en la allowlist de config/fuentes.yaml"
        )

    ubicacion_explicita = (
        ubicacion.strip() if ubicacion and ubicacion.strip() else None
    )
    cabeceras = {
        "Authorization": f"Bearer {clave}",
        "Content-Type": "application/json",
        "User-Agent": politica.user_agent,
    }

    cliente_propio = cliente is None
    cliente_http = cliente or crear_cliente_http(
        timeout=max(float(politica.timeout_seg), TIMEOUT_MINIMO_SEG),
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
    )
    limitador = limitador or limitador_desde_politica(politica, esperar=esperar)

    try:
        consultas = CONSULTAS_DEFECTO
        terminos_consulta = [t.strip() for t in consultas_busqueda if t and t.strip()]
        if terminos_consulta:
            loc = ubicacion_explicita or UBICACION_DEFECTO
            consultas = tuple(
                ({"q": termino, "location": loc, "page": 1}, "")
                for termino in terminos_consulta[:4]
            ) + (
                (
                    {
                        "q": terminos_consulta[0],
                        "location": UBICACION_DEFECTO,
                        "page": 1,
                        "remote": "remote",
                    },
                    "Remoto",
                ),
            )

        ofertas: list[Oferta] = []
        urls_vistas: set[str] = set()
        for consulta, modalidad_defecto in consultas:
            query_params = dict(consulta)
            if ubicacion_explicita is not None:
                query_params["location"] = ubicacion_explicita
            else:
                query_params.setdefault("location", UBICACION_DEFECTO)
            cuerpo_peticion = {
                "provider": PROVEEDOR,
                "endpoint": ENDPOINT,
                "input": {"queryParams": query_params},
            }
            output = _ejecutar_run(
                cliente_http,
                limitador=limitador,
                cabeceras=cabeceras,
                cuerpo=cuerpo_peticion,
                esperar=esperar,
            )
            brutas = _extraer_lista_ofertas(output)

            for bruta in brutas:
                if not isinstance(bruta, Mapping):
                    continue
                normalizada = _normalizar(bruta, modalidad_defecto=modalidad_defecto)
                if normalizada is None or normalizada["url"] in urls_vistas:
                    continue
                urls_vistas.add(normalizada["url"])
                ofertas.append(normalizada)

        return _filtrar(ofertas, palabras, ubicacion)
    finally:
        if cliente_propio:
            cliente_http.close()


def _ejecutar_run(
    cliente_http: httpx.Client,
    *,
    limitador: LimitadorPorDominio,
    cabeceras: Mapping[str, str],
    cuerpo: Mapping[str, Any],
    esperar: Callable[[float], None],
) -> Any:
    """Llama a `POST /v1/run` y resuelve tanto respuesta síncrona como `202`."""
    limitador.esperar_turno(dominio(URL_RUN))
    try:
        respuesta = cliente_http.post(URL_RUN, headers=cabeceras, json=cuerpo)
    except httpx.HTTPError as exc:
        raise ErrorFuente(
            f"La fuente {ID!r} no respondió al pedir {URL_RUN}: "
            f"{exc.__class__.__name__}: {exc}"
        ) from exc

    if respuesta.status_code not in (200, 202):
        raise ErrorFuente(
            f"La fuente {ID!r} respondió HTTP {respuesta.status_code} en "
            f"{URL_RUN}; se esperaba 200 o 202"
        )

    datos = _leer_json(respuesta, URL_RUN)
    if respuesta.status_code == 200:
        return datos.get("output") if isinstance(datos, Mapping) else datos

    run_id = _limpiar(datos.get("runId")) if isinstance(datos, Mapping) else ""
    if not run_id:
        raise ErrorFuente(
            f"La fuente {ID!r} devolvió HTTP 202 sin 'runId' en {URL_RUN}"
        )

    url_sondeo = f"{URL_RUNS}/{run_id}"
    for _ in range(MAX_SONDEOS_RUN):
        esperar(ESPERA_SONDEO_SEG)
        limitador.esperar_turno(dominio(url_sondeo))
        try:
            sondeo = cliente_http.get(
                url_sondeo,
                headers={
                    "Authorization": cabeceras["Authorization"],
                    "User-Agent": cabeceras["User-Agent"],
                },
            )
        except httpx.HTTPError as exc:
            raise ErrorFuente(
                f"La fuente {ID!r} no respondió al consultar {url_sondeo}: "
                f"{exc.__class__.__name__}: {exc}"
            ) from exc

        if sondeo.status_code != 200:
            raise ErrorFuente(
                f"La fuente {ID!r} respondió HTTP {sondeo.status_code} en "
                f"{url_sondeo}; se esperaba 200"
            )

        estado_datos = _leer_json(sondeo, url_sondeo)
        if not isinstance(estado_datos, Mapping):
            raise ErrorFuente(
                f"La fuente {ID!r} devolvió un formato inesperado en {url_sondeo}"
            )
        estado = _limpiar(estado_datos.get("status")).upper()
        if estado == "COMPLETED":
            return estado_datos.get("output")
        if estado in ESTADOS_FINALES:
            raise ErrorFuente(
                f"La fuente {ID!r} terminó la ejecución {run_id} con estado {estado}"
            )

    raise ErrorFuente(
        f"La fuente {ID!r} agotó los {MAX_SONDEOS_RUN} sondeos esperando a {run_id}"
    )


def _leer_json(respuesta: httpx.Response, url: str) -> Any:
    """Parsea el JSON o lanza `ErrorFuente` con la URL."""
    try:
        return respuesta.json()
    except ValueError as exc:
        raise ErrorFuente(
            f"La fuente {ID!r} devolvió un JSON ilegible en {url}: {exc}"
        ) from exc


def _extraer_lista_ofertas(output: Any) -> list[Any]:
    """Acepta `list` directa o `dict` con `jobs`, `results`, `items` o `data`."""
    if isinstance(output, list):
        return output
    if isinstance(output, Mapping):
        for clave in ("jobs", "results", "items", "data"):
            valor = output.get(clave)
            if isinstance(valor, list):
                return valor
    raise ErrorFuente(
        f"La fuente {ID!r} devolvió una respuesta inesperada: falta la lista de ofertas"
    )


def _normalizar(
    bruta: Mapping[str, Any], *, modalidad_defecto: str = ""
) -> Oferta | None:
    """Convierte una oferta de Monid/Litescrape al formato común de OpusAuspex."""
    titulo = _primero(bruta, "title", "job_title", "jobTitle", "position")
    url = _primero(bruta, "url", "job_url", "jobUrl", "link", "apply_url")
    if not titulo or not url:
        return None

    empresa = _primero(bruta, "company", "company_name", "companyName", "organization")
    if not empresa and isinstance(bruta.get("company"), Mapping):
        empresa = _limpiar(bruta["company"].get("name"))

    ubicacion = _primero(bruta, "location", "job_location", "city", "place")
    desc_cruda = _primero(bruta, "description", "job_description", "snippet")
    descripcion = texto_de_html(desc_cruda) if "<" in desc_cruda else desc_cruda
    salario = _primero(bruta, "salary", "salary_text", "compensation")
    fecha = _fecha(
        bruta.get("posted_at")
        or bruta.get("postedAt")
        or bruta.get("date")
        or bruta.get("published_at")
    )

    return {
        "titulo": titulo,
        "empresa": empresa,
        "ubicacion": ubicacion,
        "modalidad": _modalidad(bruta) or modalidad_defecto,
        "url": url,
        "fecha_publicacion": fecha,
        "descripcion": descripcion,
        "salario_texto": salario,
        "fuente": ID,
    }


def _modalidad(bruta: Mapping[str, Any]) -> str:
    """Traduce `workplace_type`, `work_type` o `remote` a modalidad canónica."""
    if bruta.get("remote") is True:
        return "Remoto"
    crudo = _primero(
        bruta, "workplace_type", "workplaceType", "work_type", "workType", "modality"
    )
    norm = sin_acentos(crudo).lower()
    if not norm:
        return ""
    if "remote" in norm or "remoto" in norm or "teletrabajo" in norm:
        return "Remoto"
    if "hybrid" in norm or "hibrid" in norm:
        return "Híbrido"
    if "on-site" in norm or "onsite" in norm or "presencial" in norm:
        return "Presencial"
    return ""


def _fecha(valor: object) -> str:
    if isinstance(valor, str) and valor.strip():
        return valor.strip()[:10]
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return ""
    try:
        return datetime.fromtimestamp(float(valor), tz=timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _primero(bruta: Mapping[str, Any], *claves: str) -> str:
    for clave in claves:
        texto = _limpiar(bruta.get(clave))
        if texto:
            return texto
    return ""


def _filtrar(
    ofertas: list[Oferta], palabras: Sequence[str], ubicacion: str | None
) -> list[Oferta]:
    terminos = [sin_acentos(p).lower() for p in palabras if p.strip()]
    sitio = sin_acentos(ubicacion).lower().strip() if ubicacion else None
    resultado: list[Oferta] = []
    for oferta in ofertas:
        if sitio:
            lugar = sin_acentos(oferta["ubicacion"]).lower()
            if (
                sitio not in lugar
                and "remote" not in lugar
                and "remoto" not in lugar
                and oferta.get("modalidad") != "Remoto"
            ):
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
    etiqueta="Monid (LinkedIn)",
    modo="json",
    dominios=("api.monid.ai",),
    atribucion=Atribucion(
        nombre="Monid / LinkedIn",
        url=URL_PORTAL,
        obligatoria=False,
    ),
    run=run,
)
