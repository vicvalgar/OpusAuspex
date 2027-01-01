"""Adaptador de Lever: API JSON pública del tablón de una empresa (S4, T4).

Endpoint: `https://api.lever.co/v0/postings/<token>?mode=json`
No necesita clave. Igual que el de Greenhouse, es la API pública del **tablón de
una empresa concreta**: cada empresa que publica con Lever tiene su `token` (el
mismo de `jobs.lever.co/<token>`), así que este adaptador no recorre ningún
portal: lee el tablón que se le pide. Averiguar qué `token` corresponde a qué
empresa es la otra mitad de S4 y **no vive aquí**.

Mapeo de la respuesta
---------------------
La respuesta es una **lista** de publicaciones. Cada una trae:

- `text`                 → `titulo`
- `hostedUrl`            → `url` (`https://jobs.lever.co/<token>/<uuid>`)
- `categories.location`  → `ubicacion`
- `categories.allLocations` → las demás sedes, en `ubicaciones_adicionales`
- `createdAt`            → `fecha_publicacion` (milisegundos desde la época; se
  pasa a fecha ISO, que es lo que entiende `leer_fecha`, en vez de dejar un
  número ilegible)
- `descriptionPlain`     → `descripcion` (ya es texto; `description` es el HTML
  y solo se usa de respaldo)
- `id`, `applyUrl`, `country`, `categories.department`, `categories.team`,
  `updatedAt` → no se usan

`categories.commitment` es la **jornada** («Full-time», «Internship»), no la
modalidad: la forma normalizada de una oferta no tiene campo de jornada, así que
no se mapea a `modalidad`. El tablón tampoco dice si el puesto es presencial,
híbrido o remoto, así que `modalidad` queda vacía («no se sabe») y
`carga_desplazamiento` no puntúa, en vez de deducirla de la jornada. Lo mismo
con `estado`: no hay campo de estado y no se pone uno por defecto.

`empresa`: el nombre de la empresa **no viene en la respuesta**. Como este
adaptador es de una empresa, quien llama lo sabe y lo pasa en `empresa`; si no
lo pasa, el campo queda vacío en vez de deducirlo del token (un `token` es un
identificador, no un nombre).

Las ofertas sin `url` o sin `titulo` se descartan y se cuentan: son los dos
datos sin los que no se puede ni abrir ni identificar la oferta, y no se
rellenan con suposiciones. Una entrada que no es un objeto se salta sin lanzar,
para que una fila mala no deje sin ofertas a la empresa entera; una respuesta
cuya forma no encaja (no es una lista) sí es `ErrorFuente`, porque entonces no
hay nada que leer.

Peticiones: **una sola** por ejecución. La API devuelve el tablón entero en esa
respuesta y no pagina, así que no hay bucle que acotar; el tope de una petición
por segundo por dominio (`LimitadorPorDominio`) se respeta igual.

Filtrado: `palabras` casa por **cualquiera** de los términos y `ubicacion` por
ciudad, en código y sin distinguir tildes, igual que en los demás adaptadores
JSON: la API del tablón no acepta búsqueda.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable, Sequence

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.fuentes import Atribucion, ErrorFuente, FuenteSpec, Oferta
from opus_auspex.tools.fuentes._comun import (
    a_texto,
    fecha_iso_desde_epoch,
    filtrar_ofertas,
    pedir_json_fuente,
    primer_texto,
)
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.limite import LimitadorPorDominio

ID = "lever"

#: Tablón de una empresa. `{token}` es un identificador, nunca un host.
URL_TABLON = "https://api.lever.co/v0/postings/{token}"

#: `mode=json` es lo que hace que la API responda JSON en vez de HTML.
PARAMETROS = {"mode": "json"}

#: Portal de la empresa (para la atribución), no el host del API.
URL_PORTAL = "https://www.lever.co"

#: Forma de un token de tablón: lo que usan los tablones reales (letras, dígitos,
#: guion y guion bajo) y nada más. Se comprueba **antes** de construir la URL,
#: porque un token con `/`, `:`, `.` o `?` dejaría de ser un identificador y
#: podría cambiar el host o la ruta de la petición.
RE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")

#: Nombres de campo por dato normalizado. El primero es el confirmado; los
#: demás son respaldo barato si la API añade un alias.
CAMPOS = {
    "titulo": ("text", "title", "position", "titulo"),
    "empresa": ("company_name", "companyName", "company", "empresa"),
    "url": ("hostedUrl", "hosted_url", "url", "link"),
    "fecha_publicacion": ("createdAt", "created_at", "updatedAt"),
}


def run(
    *,
    politica: Politica,
    token: str = "",
    empresa: str = "",
    conexion: sqlite3.Connection | None = None,
    palabras: Sequence[str] = (),
    ubicacion: str | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
) -> list[Oferta]:
    """Lee el tablón de `token` y devuelve ofertas normalizadas.

    `token` es el identificador del tablón de la empresa y `empresa` su nombre,
    que la respuesta no trae. Los dos los pone quien llama: el registro
    (`buscar_en_fuente`) no conoce la empresa, así que llama sin token y este
    adaptador lo dice en vez de pedir una URL rota.

    `conexion` se acepta por uniformidad con los adaptadores HTML, pero una API
    JSON no necesita caché de página: aquí se ignora.
    """
    del conexion
    url = url_del_tablon(token)
    cuerpo = pedir_json_fuente(
        ID,
        url,
        politica=politica,
        params=PARAMETROS,
        cliente=cliente,
        limitador=limitador,
        esperar=esperar,
    )
    ofertas = [
        normalizada
        for bruta in _lista_de_ofertas(cuerpo)
        if (normalizada := _normalizar(bruta, empresa=empresa)) is not None
    ]
    return filtrar_ofertas(ofertas, palabras, ubicacion)


def url_del_tablon(token: str) -> str:
    """URL del tablón de `token`, comprobando antes que el token lo es.

    El token entra en la URL, así que se valida **antes** de construirla: es lo
    único que impide que un valor con `/`, `:`, `.` o `?` convierta el tablón de
    una empresa en una petición a otro host o a otra ruta.
    """
    limpio = (token or "").strip()
    if not limpio:
        raise ErrorFuente(
            f"La fuente {ID!r} necesita el token del tablón de la empresa: sin él "
            "no hay URL que pedir. El registro no lo conoce; lo pone quien llama, "
            "que es quien sabe en qué ATS publica la empresa"
        )
    if not RE_TOKEN.match(limpio):
        raise ErrorFuente(
            f"La fuente {ID!r} rechaza el token {limpio!r}: un token de tablón "
            "solo lleva letras, dígitos, guion y guion bajo, así que no puede "
            "cambiar el host ni la ruta de la petición"
        )
    return URL_TABLON.format(token=limpio)


def _lista_de_ofertas(cuerpo: object) -> list[dict]:
    """Ofertas del cuerpo, que la API devuelve como lista de publicaciones."""
    if not isinstance(cuerpo, list):
        raise ErrorFuente(
            f"La fuente {ID!r} devolvió una respuesta con forma inesperada: se "
            f"esperaba una lista de publicaciones y llegó {type(cuerpo).__name__}"
        )

    return [elemento for elemento in cuerpo if isinstance(elemento, dict)]


def _normalizar(bruta: dict, *, empresa: str) -> Oferta | None:
    """Convierte una publicación cruda en la forma normalizada, o `None`."""
    titulo = primer_texto(bruta, *CAMPOS["titulo"])
    url = _url_oferta(bruta)
    if not titulo or not url:
        return None

    ubicacion, adicionales = _ubicacion(bruta)

    return {
        "titulo": titulo,
        "empresa": primer_texto(bruta, *CAMPOS["empresa"]) or " ".join(empresa.split()),
        "ubicacion": ubicacion,
        "ubicaciones_adicionales": adicionales,
        "modalidad": "",
        "url": url,
        "fecha_publicacion": _fecha(bruta),
        "descripcion": _descripcion(bruta),
        "salario_texto": "",
        "fuente": ID,
    }


def _url_oferta(bruta: dict) -> str:
    """URL de la oferta, solo si la API la da como texto."""
    for clave in CAMPOS["url"]:
        valor = bruta.get(clave)
        if isinstance(valor, str) and valor.strip():
            return " ".join(valor.split())
    return ""


def _ubicacion(bruta: dict) -> tuple[str, str]:
    """Sede principal y las demás, a partir de `categories`."""
    categorias = bruta.get("categories")
    if not isinstance(categorias, dict):
        return "", ""

    principal = primer_texto(categorias, "location", "primaryLocation")
    todas = categorias.get("allLocations")
    sedes = (
        [texto for texto in (a_texto(sede) for sede in todas) if texto]
        if isinstance(todas, list)
        else []
    )
    if not principal and sedes:
        principal = sedes[0]

    adicionales = [sede for sede in sedes if sede != principal]
    return principal, ", ".join(adicionales)


def _fecha(bruta: dict) -> str:
    """Fecha de publicación: `createdAt` viene en milisegundos y se pasa a ISO."""
    for clave in CAMPOS["fecha_publicacion"]:
        fecha = fecha_iso_desde_epoch(bruta.get(clave), milisegundos=True)
        if fecha:
            return fecha
    return ""


def _descripcion(bruta: dict) -> str:
    """Descripción en texto: `descriptionPlain` ya lo es; `description` es HTML."""
    plano = a_texto(bruta.get("descriptionPlain"))
    if plano:
        return plano
    return texto_de_html(primer_texto(bruta, "description", "descripcion"))


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Lever",
    modo="json",
    dominios=("api.lever.co", "lever.co", "jobs.lever.co"),
    # El tablón es público y su API no pide atribución: config/fuentes.yaml solo
    # la exige para Remotive y RemoteOK.
    atribucion=Atribucion(
        nombre="Lever",
        url=URL_PORTAL,
        obligatoria=False,
    ),
    run=run,
)
