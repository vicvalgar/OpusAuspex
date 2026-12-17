"""Adaptador de Arbeitnow: API JSON pública de ofertas (S8, T11).

Endpoint: `https://www.arbeitnow.com/api/job-board-api`
No necesita clave. Verificado el 2026-11-06: HTTP 200 y 300 ofertas en la
primera página. Su `robots.txt` tiene `Disallow:` vacío (permite todo), así que
no hay nada que esquivar.

Mapeo confirmado contra la API real (2026-11-06)
-----------------------------------------------
La respuesta es un **objeto** con tres claves: `data` (la lista de ofertas),
`links` (paginación) y `meta` (página actual, total y condiciones de uso). Cada
oferta trae:

- `title`        → `titulo`
- `company_name` → `empresa`
- `location`     → `ubicacion` (`Berlin, with travel across DACH`, `Homeoffice`...)
- `url`          → `url` (`https://www.arbeitnow.com/jobs/companies/<empresa>/<slug>`)
- `created_at`   → `fecha_publicacion` (entero de segundos; se convierte a fecha
  ISO, que es lo que entiende `leer_fecha`, en vez de dejar un número ilegible)
- `description`  → `descripcion`, convertida de HTML a texto
- `remote`       → `modalidad` (ver más abajo)
- `slug`, `tags`, `job_types` → no se usan

`modalidad`: Arbeitnow **no es un tablón solo de remoto**, aunque su nombre y su
categoría lo sugieran. Medido el 2026-11-06 sobre las 300 ofertas de la primera
página: 17 traían `remote: true` y 283 `remote: false`. Por eso la modalidad
sale del campo `remote` y no se da por remota:

- `remote: true`  → `Remoto`
- `remote: false` → `Presencial`. El campo es booleano y no distingue
  presencial de híbrido, así que se elige el valor canónico que la fuente sí
  afirma («no es remota»). No cambia ningún descarte: por ubicación solo
  descarta estar en una provincia fuera del ámbito, y eso pasa igual con
  `Presencial` que con `Híbrido`.
- el campo no viene → cadena vacía, que es «no se sabe». No se pone `Remoto`
  por defecto: en este tablón sería una suposición y la mayoría de sus ofertas
  no lo son.

`estado` no se rellena: la API solo publica ofertas vivas y no da un campo de
estado, así que la ingesta decide con la fecha límite, que tampoco trae.

Solo se lee la **primera página** (300 ofertas, las más recientes: la API ordena
por `created_at` y actualiza cada hora). Seguir la paginación multiplicaría las
peticiones sin cambiar lo que el perfil necesita, y el tope de peticiones por
dominio es de una por segundo.

Las ofertas sin `url` o sin `title` se descartan y se cuentan: son los dos datos
sin los que no se puede ni abrir ni identificar la oferta, y no se rellenan con
suposiciones (la URL no se reconstruye a partir del slug: el patrón real lleva
el nombre de la empresa y adivinarlo daría enlaces rotos). Si la respuesta no
trae `data` con una lista, se lanza `ErrorFuente` nombrando la fuente.

Atribución: su API pide enlazar de vuelta a la web, pero como recomendación
(«I would appreciate linking back»), no como condición de acceso, así que
`SPEC.atribucion.obligatoria` es `False`. `config/fuentes.yaml` solo la exige
para Remotive y RemoteOK.

Filtrado: la API devuelve el tablón entero y no acepta búsqueda, así que
`palabras` y `ubicacion` se aplican en código. `palabras` casa por **cualquiera**
de los términos, no por todos (ver `_filtrar`).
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

ID = "arbeitnow"
URL_OFERTAS = "https://www.arbeitnow.com/api/job-board-api"
URL_PORTAL = "https://www.arbeitnow.com"

#: Clave donde la API envuelve la lista de ofertas.
CLAVE_LISTA = "data"

#: Nombres de campo por dato normalizado. El primero es el confirmado; los
#: demás son respaldo barato si la API añade un alias.
CAMPOS = {
    "titulo": ("title", "position", "titulo", "name", "puesto"),
    "empresa": ("company_name", "company", "companyName", "empresa"),
    "ubicacion": ("location", "ubicacion", "city", "region"),
    "url": ("url", "apply_url", "link"),
    "fecha_publicacion": ("created_at", "date", "published_at", "publishedAt"),
    "descripcion": ("description", "descripcion", "body", "summary"),
}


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
    """Consulta Arbeitnow y devuelve ofertas normalizadas.

    `conexion` se acepta por uniformidad con los adaptadores HTML, pero una API
    JSON no necesita caché de página: aquí se ignora.
    """
    del conexion

    if not dominio_permitido(
        URL_OFERTAS,
        permitidos=politica.dominios_permitidos,
        prohibidos=politica.dominios_prohibidos,
    ):
        raise ErrorFuente(
            f"La fuente {ID!r} no puede consultar {URL_OFERTAS}: su dominio no "
            "está en la allowlist de config/fuentes.yaml"
        )

    cliente_propio = cliente is None
    cliente_http = cliente or httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
    )
    limitador = limitador or limitador_desde_politica(politica, esperar=esperar)

    try:
        limitador.esperar_turno(dominio(URL_OFERTAS))
        try:
            respuesta = cliente_http.get(URL_OFERTAS)
        except httpx.HTTPError as exc:
            raise ErrorFuente(
                f"La fuente {ID!r} no respondió al pedir {URL_OFERTAS}: "
                f"{exc.__class__.__name__}: {exc}"
            ) from exc

        if respuesta.status_code != 200:
            raise ErrorFuente(
                f"La fuente {ID!r} respondió HTTP {respuesta.status_code} en "
                f"{URL_OFERTAS}; se esperaba 200"
            )

        try:
            cuerpo = respuesta.json()
        except ValueError as exc:
            raise ErrorFuente(
                f"La fuente {ID!r} devolvió un JSON ilegible en {URL_OFERTAS}: {exc}"
            ) from exc

        ofertas = [
            normalizada
            for bruta in _lista_de_ofertas(cuerpo)
            if (normalizada := _normalizar(bruta)) is not None
        ]
        return _filtrar(ofertas, palabras, ubicacion)
    finally:
        if cliente_propio:
            cliente_http.close()


def _lista_de_ofertas(cuerpo: object) -> list[dict]:
    """Saca la lista de ofertas de la clave `data`, o dice que la forma no encaja."""
    if isinstance(cuerpo, dict):
        valor = cuerpo.get(CLAVE_LISTA)
        if isinstance(valor, list):
            return [elemento for elemento in valor if isinstance(elemento, dict)]

    raise ErrorFuente(
        f"La fuente {ID!r} devolvió una respuesta con forma inesperada: se "
        f"esperaba un objeto con la clave {CLAVE_LISTA!r} y una lista de ofertas"
    )


def _normalizar(bruta: dict) -> Oferta | None:
    """Convierte una oferta cruda en la forma normalizada, o `None` si no sirve.

    Sin `url` o sin `titulo` la oferta se descarta: son los dos datos sin los
    que no se puede ni abrir ni identificar la oferta, y no se rellenan con
    suposiciones.
    """
    titulo = _texto(bruta, *CAMPOS["titulo"])
    url = _texto(bruta, *CAMPOS["url"])
    if not titulo or not url:
        return None

    return {
        "titulo": titulo,
        "empresa": _texto(bruta, *CAMPOS["empresa"]),
        "ubicacion": _texto(bruta, *CAMPOS["ubicacion"]),
        "modalidad": _modalidad(bruta),
        "url": url,
        "fecha_publicacion": _fecha(bruta),
        "descripcion": texto_de_html(_texto(bruta, *CAMPOS["descripcion"])),
        "salario_texto": "",
        "fuente": ID,
    }


def _modalidad(bruta: dict) -> str:
    """Modalidad canónica de `ofertas.modalidad` según el campo `remote`.

    `True` es remoto y `False` es presencial; si el campo no viene, la cadena va
    vacía porque no se sabe. No se pone `Remoto` por defecto: este tablón es
    europeo y generalista, y en la comprobación del 2026-11-06 solo 17 de sus
    300 ofertas eran remotas.
    """
    valor = bruta.get("remote")
    if valor is True:
        return "Remoto"
    if valor is False:
        return "Presencial"
    return ""


def _fecha(bruta: dict) -> str:
    """Fecha de publicación: `created_at` viene en segundos y se pasa a ISO."""
    valor = bruta.get("created_at")
    if isinstance(valor, str) and valor.strip():
        return valor.strip()
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return ""
    try:
        return datetime.fromtimestamp(float(valor), tz=timezone.utc).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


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

    `palabras` casa por **cualquiera** de los términos y no por todos. El motivo
    es la lista con la que busca el comando: `puesto.senales_datos` de
    `config/criterios.yaml`, unas veinte señales pensadas para clasificar, no
    para consultar. Exigirlas todas en un tablón en inglés o alemán no devolvería
    nada, y estas fuentes son justo las que tienen que dar volumen. La
    clasificación fina la hace después `opus_auspex.ofertas.filtro`, que es
    determinista.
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
    etiqueta="Arbeitnow",
    modo="json",
    dominios=("arbeitnow.com", "www.arbeitnow.com"),
    # Su API pide enlazar de vuelta como recomendación, no como condición, y
    # config/fuentes.yaml solo exige atribución para Remotive y RemoteOK.
    atribucion=Atribucion(
        nombre="Arbeitnow",
        url=URL_PORTAL,
        obligatoria=False,
    ),
    run=run,
)
