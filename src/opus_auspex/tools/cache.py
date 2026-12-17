"""Marcas de tiempo y caducidad compartidas por las dos cachés.

`cache_paginas` (S5) y `cache_robots` (S2) guardan `descargado_en` como texto
ISO 8601 en UTC. La comprobación de vigencia es la misma en las dos, así que
vive aquí una sola vez: si cambia el formato, cambia en un sitio.

Las dos tablas son distintas a propósito: un `robots.txt` no es una fuente
citable y no debe poder acabar en `fuentes.cita`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def ahora_utc() -> datetime:
    """Instante actual en UTC. Es el reloj por defecto de las cachés."""
    return datetime.now(timezone.utc)


def marca(momento: datetime) -> str:
    """Convierte un instante en el texto ISO 8601 que se guarda en la base."""
    return momento.astimezone(timezone.utc).isoformat()


def vigente(descargado_en: str, momento: datetime, ttl: timedelta) -> bool:
    """Dice si una marca guardada sigue dentro de su tiempo de vida.

    Un valor ilegible o una marca en el futuro (reloj movido) cuentan como
    caducados: se vuelve a descargar en vez de confiar en un dato raro.
    """
    try:
        descarga = datetime.fromisoformat(descargado_en)
    except (TypeError, ValueError):
        return False

    if descarga.tzinfo is None:
        # Las marcas antiguas o escritas a mano pueden venir sin zona: se
        # interpretan como UTC, que es lo que escribe `marca`.
        descarga = descarga.replace(tzinfo=timezone.utc)

    edad = momento - descarga
    return timedelta(0) <= edad < ttl
