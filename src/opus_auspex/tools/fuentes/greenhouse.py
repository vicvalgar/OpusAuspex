"""Adaptador de Greenhouse: API JSON pública del tablón de una empresa (S4, T4).

Endpoint: `https://boards-api.greenhouse.io/v1/boards/<token>/jobs`
No necesita clave. Es la API pública del **tablón de una empresa concreta**:
cada empresa que publica con Greenhouse tiene su `token` (el mismo que aparece
en `boards.greenhouse.io/<token>`), así que este adaptador no recorre ningún
portal: lee el tablón que se le pide. Averiguar qué `token` corresponde a qué
empresa es la otra mitad de S4 y **no vive aquí**: aquí solo se ingiere el
tablón, con la estructura que da el ATS.

Por qué una fuente por ATS y no un scraper de portales
------------------------------------------------------
La empresa publica sus ofertas en su propio ATS con una API pública y pensada
para leerse, así que se obtienen sin scrapear portales prohibidos (LinkedIn,
InfoJobs) y sin depender de que la web corporativa tenga una página de empleo
legible. Es la idea de `kalil0321/ats-scrapers` aplicada solo a las fuentes que
el proyecto ya admite.

Mapeo de la respuesta
---------------------
La respuesta es un **objeto** con `jobs` (la lista) y `meta` (el total). Cada
oferta del listado trae:

- `title`        → `titulo`
- `absolute_url` → `url` (`https://boards.greenhouse.io/<token>/jobs/<id>`)
- `location.name`→ `ubicacion`
- `updated_at`   → `fecha_publicacion` (ISO con zona; se guarda tal cual)
- `id`, `internal_job_id`, `requisition_id`, `metadata`, `departments`,
  `offices` → no se usan

`content` (la descripción en HTML) **solo viene en el endpoint de detalle**, no
en el listado, así que `descripcion` llega vacía. Leer la ficha de cada oferta
sería una petición por oferta y el límite es de una por segundo; no se hace sin
que nadie lo haya pedido. Tampoco se rellena con el título ni con la ubicación:
eso sería inventar el texto del que después sale el empleador real.

`modalidad`: el tablón **no tiene campo de modalidad**. Una `location.name` que
diga «Remote» es texto libre de la empresa, no un dato del ATS, así que la
modalidad queda vacía («no se sabe») y `carga_desplazamiento` no puntúa, en vez
de deducirla de una cadena. Lo mismo con `estado`: no hay campo de estado y no
se pone uno por defecto.

`empresa`: el nombre de la empresa **no viene en la respuesta**. Como este
adaptador es de una empresa, quien llama lo sabe y lo pasa en `empresa`; si no
lo pasa, el campo queda vacío en vez de deducirlo del token (un `token` es un
identificador, no un nombre).

Las ofertas sin `url` o sin `titulo` se descartan y se cuentan: son los dos
datos sin los que no se puede ni abrir ni identificar la oferta, y no se
rellenan con suposiciones. Una entrada que no es un objeto se salta sin lanzar,
para que una fila mala no deje sin ofertas a la empresa entera; una respuesta
cuya forma no encaja (sin `jobs` con una lista) sí es `ErrorFuente`, porque
entonces no hay nada que leer.

Peticiones: **una sola** por ejecución. El tablón llega entero en esa respuesta
y la API no pagina, así que no hay bucle que acotar; el tope de una petición por
segundo por dominio (`LimitadorPorDominio`) se respeta igual.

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
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import dominio, dominio_permitido

ID = "greenhouse"

#: Tablón de una empresa. `{token}` es un identificador, nunca un host.
URL_TABLON = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"

#: Portal de la empresa (para la atribución), no el host del API.
URL_PORTAL = "https://www.greenhouse.io"

#: Clave donde la API envuelve la lista de ofertas.
CLAVE_LISTA = "jobs"

#: Forma de un token de tablón: lo que usan los tablones reales (letras, dígitos,
#: guion y guion bajo) y nada más. Se comprueba **antes** de construir la URL,
#: porque un token con `/`, `:`, `.` o `?` dejaría de ser un identificador y
#: podría cambiar el host o la ruta de la petición.
RE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")

#: Nombres de campo por dato normalizado. El primero es el confirmado; los
#: demás son respaldo barato si la API añade un alias.
CAMPOS = {
    "titulo": ("title", "position", "titulo", "name"),
    "empresa": ("company_name", "companyName", "company", "empresa"),
    "url": ("absolute_url", "absoluteUrl", "url", "link"),
    "fecha_publicacion": ("updated_at", "updatedAt", "created_at", "createdAt"),
    "descripcion": ("content", "description", "descripcion"),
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

    if not dominio_permitido(
        url,
        permitidos=politica.dominios_permitidos,
        prohibidos=politica.dominios_prohibidos,
    ):
        raise ErrorFuente(
            f"La fuente {ID!r} no puede consultar {url}: su dominio no está en la "
            "allowlist de config/fuentes.yaml"
        )

    cliente_propio = cliente is None
    cliente_http = cliente or httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
    )
    limitador = limitador or limitador_desde_politica(politica, esperar=esperar)

    try:
        limitador.esperar_turno(dominio(url))
        try:
            respuesta = cliente_http.get(url)
        except httpx.HTTPError as exc:
            raise ErrorFuente(
                f"La fuente {ID!r} no respondió al pedir {url}: "
                f"{exc.__class__.__name__}: {exc}"
            ) from exc

        if respuesta.status_code != 200:
            raise ErrorFuente(
                f"La fuente {ID!r} respondió HTTP {respuesta.status_code} en {url}; "
                "se esperaba 200"
            )

        try:
            cuerpo = respuesta.json()
        except ValueError as exc:
            raise ErrorFuente(
                f"La fuente {ID!r} devolvió un JSON ilegible en {url}: {exc}"
            ) from exc

        ofertas = [
            normalizada
            for bruta in _lista_de_ofertas(cuerpo)
            if (normalizada := _normalizar(bruta, empresa=empresa)) is not None
        ]
        return _filtrar(ofertas, palabras, ubicacion)
    finally:
        if cliente_propio:
            cliente_http.close()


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
    """Saca la lista de ofertas de la clave `jobs`, o dice que la forma no encaja."""
    if isinstance(cuerpo, dict):
        valor = cuerpo.get(CLAVE_LISTA)
        if isinstance(valor, list):
            return [elemento for elemento in valor if isinstance(elemento, dict)]

    raise ErrorFuente(
        f"La fuente {ID!r} devolvió una respuesta con forma inesperada: se "
        f"esperaba un objeto con la clave {CLAVE_LISTA!r} y una lista de ofertas"
    )


def _normalizar(bruta: dict, *, empresa: str) -> Oferta | None:
    """Convierte una oferta cruda en la forma normalizada, o `None` si no sirve.

    Sin `url` o sin `titulo` la oferta se descarta: son los dos datos sin los
    que no se puede ni abrir ni identificar la oferta, y no se rellenan con
    suposiciones.
    """
    titulo = _texto(bruta, *CAMPOS["titulo"])
    url = _url_oferta(bruta)
    if not titulo or not url:
        return None

    return {
        "titulo": titulo,
        # El nombre de la empresa no viene en la respuesta: lo aporta quien
        # llama, que es quien ha resuelto el tablón de esa empresa.
        "empresa": _texto(bruta, *CAMPOS["empresa"]) or " ".join(empresa.split()),
        "ubicacion": _ubicacion(bruta),
        # El tablón no dice la modalidad: vacío es «no se sabe».
        "modalidad": "",
        "url": url,
        "fecha_publicacion": _texto(bruta, *CAMPOS["fecha_publicacion"]),
        "descripcion": texto_de_html(_texto(bruta, *CAMPOS["descripcion"])),
        "salario_texto": "",
        "fuente": ID,
    }


def _url_oferta(bruta: dict) -> str:
    """URL de la oferta, solo si la API la da como texto.

    Un número o un objeto en `absolute_url` no es una URL: aceptarlo dejaría en
    la base un enlace que no lleva a ninguna parte.
    """
    for clave in CAMPOS["url"]:
        valor = bruta.get(clave)
        if isinstance(valor, str) and valor.strip():
            return " ".join(valor.split())
    return ""


def _ubicacion(bruta: dict) -> str:
    """Texto de `location.name`; si algún día llega como cadena, se lee igual."""
    valor = bruta.get("location")
    if isinstance(valor, dict):
        return _texto(valor, "name", "location", "city")
    return _a_texto(valor)


def _texto(bruto: dict, *claves: str) -> str:
    """Devuelve el primer valor no vacío de `claves`, ya convertido a texto."""
    for clave in claves:
        texto = _a_texto(bruto.get(clave))
        if texto:
            return texto
    return ""


def _a_texto(valor: object) -> str:
    """Convierte un valor de la API en texto plano, sin inventar nada."""
    if valor is None or isinstance(valor, bool):
        return ""
    if isinstance(valor, str):
        return " ".join(valor.split())
    if isinstance(valor, (int, float)):
        return str(valor)
    if isinstance(valor, list):
        return ", ".join(texto for texto in (_a_texto(v) for v in valor) if texto)
    return ""


def _filtrar(
    ofertas: list[Oferta], palabras: Sequence[str], ubicacion: str | None
) -> list[Oferta]:
    """Aplica los filtros de búsqueda en código, sin distinguir tildes.

    `palabras` casa por **cualquiera** de los términos y no por todos: la lista
    con la que busca el comando son las señales de datos de
    `config/criterios.yaml`, pensadas para clasificar y no para consultar, y
    exigirlas todas dejaría el tablón de una empresa en nada. La clasificación
    fina la hace después `opus_auspex.ofertas.filtro`, que es determinista.
    """
    terminos = [sin_acentos(p).lower() for p in palabras if p.strip()]
    sitio = sin_acentos(ubicacion).lower().strip() if ubicacion else None

    resultado: list[Oferta] = []
    for oferta in ofertas:
        if sitio and sitio not in sin_acentos(oferta["ubicacion"]).lower():
            continue
        if terminos:
            buscable = sin_acentos(
                " ".join((oferta["titulo"], oferta["descripcion"], oferta["empresa"]))
            ).lower()
            if not any(termino in buscable for termino in terminos):
                continue
        resultado.append(oferta)
    return resultado


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Greenhouse",
    modo="json",
    dominios=("boards-api.greenhouse.io", "greenhouse.io", "boards.greenhouse.io"),
    # El tablón es público y su API no pide atribución: config/fuentes.yaml solo
    # la exige para Remotive y RemoteOK.
    atribucion=Atribucion(
        nombre="Greenhouse",
        url=URL_PORTAL,
        obligatoria=False,
    ),
    run=run,
)
