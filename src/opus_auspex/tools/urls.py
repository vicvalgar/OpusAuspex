"""Extracción de dominio y allowlist de fuentes.

Esta es la pieza que convierte "solo fuentes permitidas" en un control real.
La regla por defecto es **denegar**: si el dominio no está en la allowlist ni es
el de la empresa que se está investigando, no se descarga.

Los dominios prohibidos ganan siempre, aunque aparezcan también como permitidos.
"""

from __future__ import annotations

from urllib.parse import urlsplit

ESQUEMAS_PERMITIDOS = frozenset({"http", "https"})


class UrlInvalida(ValueError):
    """La URL no se puede interpretar o usa un esquema no permitido."""


def dominio(url: str) -> str:
    """Devuelve el host en minúsculas, sin puerto y sin punto final.

    Lanza `UrlInvalida` si el esquema no es http/https o si no hay host.
    """
    try:
        partes = urlsplit(url.strip())
    except ValueError as exc:
        raise UrlInvalida(f"URL no interpretable: {url!r}") from exc

    if partes.scheme.lower() not in ESQUEMAS_PERMITIDOS:
        raise UrlInvalida(f"Esquema no permitido en {url!r}: {partes.scheme!r}")

    host = (partes.hostname or "").lower().rstrip(".")
    if not host:
        raise UrlInvalida(f"URL sin dominio: {url!r}")
    return host


def variantes_dominio(host: str) -> frozenset[str]:
    """Devuelve el host y su forma con y sin `www.`.

    Permite que la configuración declare `boe.es` y acepte `www.boe.es`, sin
    obligar a escribir las dos formas en cada fuente.
    """
    host = host.lower().rstrip(".")
    if host.startswith("www."):
        return frozenset({host, host[4:]})
    return frozenset({host, f"www.{host}"})


def es_dominio_o_subdominio(host: str, base: str) -> bool:
    """Indica si `host` es `base` o un subdominio suyo.

    La comparación es por **etiqueta completa**: el host es igual a la base o
    termina en `.` + la base. Así `careers.indragroup.com` cuenta como la web de
    Indra, pero `noindragroup.com` y `indragroup.com.evil.io` no cuelan: no
    comparten la etiqueta, aunque el texto del dominio aparezca dentro.

    Se admiten las variantes con y sin `www.` de `base`, para que declarar
    `indragroup.com` cubra también `www.indragroup.com`.
    """
    host = host.lower().rstrip(".")
    return any(
        host == candidato or host.endswith("." + candidato)
        for candidato in variantes_dominio(base)
    )


def dominio_permitido(
    url: str,
    *,
    permitidos: frozenset[str],
    prohibidos: frozenset[str],
    dominios_empresa: frozenset[str] = frozenset(),
) -> bool:
    """Decide si `url` se puede descargar.

    Orden de decisión:

    1. Si el dominio está prohibido, se deniega. Gana sobre todo lo demás,
       también sobre sus subdominios (`es.linkedin.com` cae con `linkedin.com`).
    2. Si está en la allowlist de fuentes, se permite. Esta lista es **exacta**:
       `blog.boe.es` no está declarado y no se permite.
    3. Si es el dominio de la empresa que se está investigando, o un subdominio
       suyo, se permite. Esto cubre memorias anuales y webs corporativas, que no
       pueden estar en una lista fija, y también su página de empleo, que suele
       vivir en un subdominio (`careers.indragroup.com`).
    4. En cualquier otro caso, se deniega.
    """
    host = dominio(url)
    candidatos = variantes_dominio(host)

    if any(es_dominio_o_subdominio(host, vetado) for vetado in prohibidos):
        return False
    if candidatos & permitidos:
        return True
    if any(es_dominio_o_subdominio(host, empresa) for empresa in dominios_empresa):
        return True
    return False


def dominio_empresa(url: str) -> str:
    """Normaliza el dominio de una empresa para usarlo como permiso puntual."""
    return dominio(url)
