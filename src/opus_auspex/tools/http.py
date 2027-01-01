"""Utilidades HTTP compartidas para evitar recargar certificados TLS en cada cliente.

En Windows, `httpx.Client()` invoca `ssl.SSLContext.load_verify_locations()`
en cada instanciación (~145-150 ms por cliente). Compartir un único
`SSLContext` en el proceso mantiene la verificación TLS completa y reduce el
coste de crear clientes nuevos a microsegundos.
"""

from __future__ import annotations

import ssl
from functools import lru_cache
from typing import Any

import httpx


@lru_cache(maxsize=1)
def ssl_context_compartido() -> ssl.SSLContext:
    """Devuelve un `SSLContext` verificado y compartido por todo el proceso."""
    return httpx.create_ssl_context()


def crear_cliente_http(**kwargs: Any) -> httpx.Client:
    """Crea un `httpx.Client` reutilizando el contexto TLS compartido."""
    kwargs.setdefault("verify", ssl_context_compartido())
    return httpx.Client(**kwargs)
