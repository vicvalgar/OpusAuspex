"""Utilidades compartidas por los adaptadores de `opus_auspex.tools.fuentes`.

El guion bajo inicial evita que `descubrir()` lo trate como un adaptador.
Centraliza allowlist, petición HTTP con `LimitadorPorDominio`, decodificación
JSON, formateo de fechas/salarios y filtrado en memoria sin tildes.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.fuentes import ErrorFuente, Oferta
from opus_auspex.tools.http import crear_cliente_http
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import dominio, dominio_permitido, es_dominio_o_subdominio


def exigir_allowlist(
    fuente_id: str,
    url: str,
    politica: Politica,
    *,
    url_portal: str | None = None,
    dominio_base: str | None = None,
) -> None:
    """Comprueba que `url` (o subdominio de `dominio_base`) está en la allowlist."""
    if dominio_base is not None and url_portal is not None:
        host = dominio(url)
        permitido = (
            dominio_permitido(
                url_portal,
                permitidos=politica.dominios_permitidos,
                prohibidos=politica.dominios_prohibidos,
            )
            and es_dominio_o_subdominio(host, dominio_base)
            and not any(
                es_dominio_o_subdominio(host, vetado)
                for vetado in politica.dominios_prohibidos
            )
        )
    else:
        permitido = dominio_permitido(
            url,
            permitidos=politica.dominios_permitidos,
            prohibidos=politica.dominios_prohibidos,
        )
    if not permitido:
        raise ErrorFuente(
            f"La fuente {fuente_id!r} no puede consultar {url}: su dominio no "
            "está en la allowlist de config/fuentes.yaml"
        )


def pedir_respuesta_fuente(
    fuente_id: str,
    url: str,
    *,
    politica: Politica,
    params: Mapping[str, Any] | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
    comprobar_allowlist: bool = True,
    url_portal: str | None = None,
    dominio_base: str | None = None,
) -> httpx.Response:
    """Hace un GET respetando allowlist y límite de tasa y exige HTTP 200."""
    if comprobar_allowlist:
        exigir_allowlist(
            fuente_id,
            url,
            politica,
            url_portal=url_portal,
            dominio_base=dominio_base,
        )

    cliente_propio = cliente is None
    cliente_http = cliente or crear_cliente_http(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
    )
    lim = limitador or limitador_desde_politica(politica, esperar=esperar)

    try:
        lim.esperar_turno(dominio(url))
        try:
            respuesta = (
                cliente_http.get(url, params=params)
                if params is not None
                else cliente_http.get(url)
            )
        except httpx.HTTPError as exc:
            raise ErrorFuente(
                f"La fuente {fuente_id!r} no respondió al pedir {url}: "
                f"{exc.__class__.__name__}: {exc}"
            ) from exc

        if respuesta.status_code != 200:
            raise ErrorFuente(
                f"La fuente {fuente_id!r} respondió HTTP {respuesta.status_code} en "
                f"{url}; se esperaba 200"
            )
        return respuesta
    finally:
        if cliente_propio:
            cliente_http.close()


def pedir_json_fuente(
    fuente_id: str,
    url: str,
    *,
    politica: Politica,
    params: Mapping[str, Any] | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
    comprobar_allowlist: bool = True,
    url_portal: str | None = None,
    dominio_base: str | None = None,
) -> Any:
    """Pide `url` y decodifica la respuesta JSON o lanza `ErrorFuente`."""
    respuesta = pedir_respuesta_fuente(
        fuente_id,
        url,
        politica=politica,
        params=params,
        cliente=cliente,
        limitador=limitador,
        esperar=esperar,
        comprobar_allowlist=comprobar_allowlist,
        url_portal=url_portal,
        dominio_base=dominio_base,
    )
    try:
        return respuesta.json()
    except ValueError as exc:
        raise ErrorFuente(
            f"La fuente {fuente_id!r} devolvió un JSON ilegible en {url}: {exc}"
        ) from exc


def extraer_lista_clave(fuente_id: str, cuerpo: object, clave: str) -> list[dict[str, Any]]:
    """Extrae `cuerpo[clave]` como lista de dicts o lanza `ErrorFuente`."""
    if isinstance(cuerpo, dict):
        valor = cuerpo.get(clave)
        if isinstance(valor, list):
            return [el for el in valor if isinstance(el, dict)]
    raise ErrorFuente(
        f"La fuente {fuente_id!r} devolvió una respuesta con forma inesperada: se "
        f"esperaba un objeto con la clave {clave!r} y una lista de ofertas"
    )


def limpiar_texto(valor: object) -> str:
    """Colapsa espacios si `valor` es `str`; si no, cadena vacía."""
    return " ".join(valor.split()) if isinstance(valor, str) else ""


def a_texto(valor: object) -> str:
    """Convierte un valor escalar o lista de la API en texto plano."""
    if valor is None or isinstance(valor, bool):
        return ""
    if isinstance(valor, str):
        return " ".join(valor.split())
    if isinstance(valor, (int, float)):
        return str(valor)
    if isinstance(valor, list):
        return ", ".join(t for t in (a_texto(v) for v in valor) if t)
    return ""


def primer_texto(bruto: Mapping[str, Any], *claves: str) -> str:
    """Primer valor no vacío de `claves` convertido con `a_texto`."""
    for clave in claves:
        texto = a_texto(bruto.get(clave))
        if texto:
            return texto
    return ""


def fecha_iso_desde_epoch(
    valor: object, *, milisegundos: bool = False, truncar_str: bool = False
) -> str:
    """Convierte un timestamp Unix (s o ms) o cadena ISO a fecha ISO legible."""
    if isinstance(valor, str) and valor.strip():
        limpio = " ".join(valor.split())
        return limpio[:10] if truncar_str else limpio
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return ""
    try:
        segundos = float(valor) / 1000.0 if milisegundos else float(valor)
        return datetime.fromtimestamp(segundos, tz=timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def formatear_rango_salario(
    s_min: object, s_max: object, moneda: str = "USD"
) -> str:
    """Formatea un rango salarial numérico con divisa."""
    moneda_limpia = moneda.strip() or "USD"
    es_min = isinstance(s_min, (int, float)) and not isinstance(s_min, bool)
    es_max = isinstance(s_max, (int, float)) and not isinstance(s_max, bool)
    if es_min and es_max and (s_min or s_max):
        if int(s_min) == int(s_max):
            return f"{int(s_min)} {moneda_limpia}"
        return f"{int(s_min)}-{int(s_max)} {moneda_limpia}"
    if es_min and s_min:
        return f"Desde {int(s_min)} {moneda_limpia}"
    if es_max and s_max:
        return f"Hasta {int(s_max)} {moneda_limpia}"
    return ""


def filtrar_ofertas(
    ofertas: list[Oferta],
    palabras: Sequence[str],
    ubicacion: str | None,
    *,
    exigir_todas: bool = False,
    incluir_adicionales: bool = False,
    aceptar_remoto: bool = False,
    solo_titulo: bool = False,
) -> list[Oferta]:
    """Filtra ofertas en memoria por `palabras` y `ubicacion`, sin tildes."""
    terminos = [sin_acentos(p).lower() for p in palabras if p.strip()]
    sitio = sin_acentos(ubicacion).lower().strip() if ubicacion else None
    if not terminos and not sitio:
        return ofertas

    resultado: list[Oferta] = []
    for oferta in ofertas:
        if sitio:
            base_ubic = (
                f"{oferta.get('ubicacion', '')} {oferta.get('ubicaciones_adicionales', '')}"
                if incluir_adicionales
                else str(oferta.get("ubicacion", ""))
            )
            lugar = sin_acentos(base_ubic).lower()
            if sitio not in lugar:
                if not (
                    aceptar_remoto
                    and (
                        "remote" in lugar
                        or "remoto" in lugar
                        or oferta.get("modalidad") == "Remoto"
                    )
                ):
                    continue
        if terminos:
            texto_busq = (
                str(oferta.get("titulo", ""))
                if solo_titulo
                else " ".join(
                    (
                        str(oferta.get("titulo", "")),
                        str(oferta.get("descripcion", "")),
                        str(oferta.get("empresa", "")),
                    )
                )
            )
            buscable = sin_acentos(texto_busq).lower()
            ok = (
                all(t in buscable for t in terminos)
                if exigir_todas
                else any(t in buscable for t in terminos)
            )
            if not ok:
                continue
        resultado.append(oferta)
    return resultado
