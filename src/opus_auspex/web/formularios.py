"""Lectura de formularios HTML y destino de las redirecciones (Fase 5c).

La web no usa JavaScript (`docs/03_WEB_LOCAL.md`): las ediciones son formularios
`POST` con redirección al terminar. Este módulo tiene las dos piezas que
necesitan todas esas rutas.

**Por qué se lee el cuerpo a mano.** `fastapi.Form` exige `python-multipart`
instalado, y el proyecto no puede añadir dependencias en esta fase. Un cuerpo
`application/x-www-form-urlencoded` se parsea con la biblioteca estándar
(`urllib.parse.parse_qs`), que es exactamente lo que hace falta para unos
cuantos campos de texto y de fecha. Si algún día se suben archivos, habrá que
instalar `python-multipart` y cambiar esto.

`parse_qs` se usa con `keep_blank_values=True` a propósito: un campo enviado
vacío significa «bórralo» y un campo que no viene en el cuerpo significa «no lo
toques». Sin esa distinción, el formulario rápido del listado de candidaturas
borraría las notas de cada fila al cambiar solo el estado.
"""

from __future__ import annotations

from urllib.parse import parse_qs

from fastapi import Request

#: Tipo de contenido que se acepta. Un cuerpo de otro tipo se lee como vacío:
#: es preferible un error de validación a interpretar como campos un JSON.
TIPO_FORMULARIO = "application/x-www-form-urlencoded"


async def leer_formulario(request: Request) -> dict[str, str]:
    """Campos de un formulario `POST`, con el último valor de cada uno.

    Un campo repetido se queda con el último valor en vez de fallar: el
    formulario que genera la web nunca repite nombres, y una URL manipulada a
    mano no debe tumbar la página.
    """
    tipo = (request.headers.get("content-type") or "").split(";")[0].strip().casefold()
    if tipo != TIPO_FORMULARIO:
        return {}
    cuerpo = (await request.body()).decode("utf-8", errors="replace")
    pares = parse_qs(cuerpo, keep_blank_values=True)
    return {clave: valores[-1] for clave, valores in pares.items()}


def destino(valor: str | None, por_defecto: str) -> str:
    """Destino de la redirección tras un `POST`, sin salir del panel.

    Los formularios llevan un campo oculto `volver` para no perder los filtros
    de la vista desde la que se enviaron. Se acepta solo una ruta del propio
    panel: una URL absoluta (`https://…`), una de protocolo relativo
    (`//otro.sitio`) o una con barra invertida (`/\otro.sitio`, que los
    navegadores normalizan a `//otro.sitio`) convertirían el formulario en un
    redirector abierto hacia cualquier sitio.
    """
    if (
        not valor
        or not valor.startswith("/")
        or valor.startswith("//")
        or "\\" in valor
    ):
        return por_defecto
    return valor
