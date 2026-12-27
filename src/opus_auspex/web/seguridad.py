"""Controles de seguridad HTTP para el panel local de OpusAuspex.

Reúne en un solo módulo:
- Protección CSRF para rutas mutadoras (`POST`/`PUT`/`PATCH`/`DELETE`) validando
  `Origin` y `Referer` frente a los hosts locales (`127.0.0.1`, `localhost`, `::1`)
  y al `Host` de la propia petición.
- Cabeceras HTTP de endurecimiento (`nosniff`, `DENY`, `Referrer-Policy`,
  `Permissions-Policy` y `Content-Security-Policy`).
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

HOSTS_LOCALES = frozenset({"127.0.0.1", "localhost", "::1"})
METODOS_MUTADORES = frozenset({"POST", "PUT", "PATCH", "DELETE"})

CABECERAS_SEGURIDAD: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
    (
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'none'",
    ),
)


def origen_local_permitido(
    cabecera_origen: str | None, host_peticion: str | None
) -> bool:
    """`True` si no hay cabecera de origen o si apunta al propio host local."""
    if not cabecera_origen:
        return True
    origen_host = (urlsplit(cabecera_origen).hostname or "").casefold()
    host_actual = (urlsplit(f"//{host_peticion or ''}").hostname or "").casefold()
    permitidos = set(HOSTS_LOCALES)
    if host_actual:
        permitidos.add(host_actual)
    return origen_host in permitidos


def registrar_middleware_seguridad(app: FastAPI) -> None:
    """Registra en `app` el middleware anti-CSRF local y cabeceras seguras."""

    @app.middleware("http")
    async def proteger_origen_local(request: Request, call_next):
        if request.method in METODOS_MUTADORES:
            cabecera = request.headers.get("origin") or request.headers.get("referer")
            if not origen_local_permitido(cabecera, request.headers.get("host")):
                return JSONResponse(
                    {"detail": "Origen no permitido para esta operación local."},
                    status_code=403,
                )
        respuesta = await call_next(request)
        for nombre, valor in CABECERAS_SEGURIDAD:
            respuesta.headers.setdefault(nombre, valor)
        return respuesta
