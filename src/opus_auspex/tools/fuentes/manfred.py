"""Adaptador de Manfred: API JSON pública de ofertas (S8).

Endpoint: `https://www.getmanfred.com/api/v2/public/offers?lang=ES`
No necesita clave. El parámetro `lang=ES` es **obligatorio**: sin él la API
responde HTTP 400. Verificado el 2026-11-06: con `lang=ES` responde.

Mapeo confirmado contra la API real (2026-11-06)
-----------------------------------------------
La respuesta es una **lista** de ofertas (1687 en la comprobación, ~2,3 MB, sin
paginación visible) y cada oferta trae estos campos:

- `position`        → `titulo`
- `company.name`    → `empresa` (`company` es un objeto)
- `locations`       → `ubicacion` (ver más abajo)
- `id` + `slug`     → `url`, con el patrón
  `https://www.getmanfred.com/ofertas-empleo/<id>/<slug>` (confirmado en
  `sitemap-offers.xml`)
- `updatedAt`       → `fecha_publicacion`
- `highlights`      → `descripcion` (el listado no trae texto libre; son las
  etiquetas de la oferta, unidas con ", ")
- `salaryFrom` + `salaryTo` + `currency` → `salario_texto`
- `remotePercentage` → `modalidad` (ver más abajo)
- `status`         → `estado` (ver más abajo)

`remotePercentage`: medido el 2026-11-06 sobre las 1687 ofertas del listado, es
**siempre un entero de 0 a 100** (100 = remoto total, 0 = presencial; los valores
más frecuentes son 100, 40, 60, 80 y 0). No apareció ni un `null` en esa
comprobación, pero se cubre igual: si falta o viene `null`, la modalidad queda
**sin verificar** en vez de inventarse. El mapeo usa los valores canónicos del
CHECK de `ofertas.modalidad`: `Remoto` con 100, `Presencial` con 0, `Híbrido` en
cualquier valor intermedio.

`locations`: medido el mismo día, es **siempre una lista de cadenas** con la
forma `"Ciudad, País"` (por ejemplo `"Sevilla, España"`). 955 de las 1687
vienen vacías y 44 traen más de una. La primera va a `ubicacion` —es la que se
compara con la ubicación buscada— y las demás se anotan en
`ubicaciones_adicionales` para no perderlas. El mapeo de objetos anidados
(`{"city": ..., "country": ...}`) es **defensivo**: no se ha visto en la API,
solo evita que un cambio de forma deje la ubicación vacía en silencio.

`status`: medido el mismo día, el listado viene casi entero cerrado —**1662
`CLOSED` y solo 25 `ACTIVE`**, de las 1687—. Se mapea a los valores del CHECK de
`ofertas.estado`: `ACTIVE` → `Activa`, `CLOSED` → `Caducada` y cualquier otro
valor (o que falte) → `Posible caducada`, que es el valor que el esquema ya
tiene para «no se sabe si sigue abierta». Las cerradas **no se descartan aquí**:
se marcan. Descartarlas en el adaptador escondería el dato, y el filtro y la
persona tienen que poder ver que la oferta está cerrada para decidir con él
delante.

Aun así el mapeo deja nombres alternativos como respaldo barato: si la API
añade un `description` o un `url` directo, se usan. Si la forma no encaja, se
lanza `ErrorFuente` con lo que se esperaba, nunca se inventan datos.

Filtrado: la API devuelve el listado; `palabras` y `ubicacion` se aplican en
código (todas las palabras tienen que aparecer, sin distinguir tildes ni
mayúsculas). Así el adaptador no depende de que la API soporte búsqueda.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Sequence

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.fuentes import (
    Atribucion,
    ErrorFuente,
    FuenteSpec,
    Oferta,
)
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import dominio, dominio_permitido

ID = "manfred"
URL_OFERTAS = "https://www.getmanfred.com/api/v2/public/offers"
PARAMETROS = {"lang": "ES"}

#: URL pública de una oferta concreta (confirmada en `sitemap-offers.xml`).
URL_OFERTA = "https://www.getmanfred.com/ofertas-empleo/{id}/{slug}"

#: Claves donde la API podría envolver la lista de ofertas.
CLAVES_LISTA = ("offers", "data", "results", "items", "ofertas")

#: Nombres de campo por dato normalizado. El primero es el confirmado; los
#: demás son respaldo si la API añade un alias.
CAMPOS = {
    "titulo": ("position", "title", "titulo", "name", "puesto"),
    "empresa": ("company", "companyName", "company_name", "empresa"),
    # `locations` no está aquí: es una lista y se lee en `_ubicacion`, que se
    # queda con la primera. Estos son solo el respaldo si la API cambia.
    "ubicacion": ("city", "location", "ubicacion", "province"),
    "url": ("url", "link", "offerUrl", "offer_url", "absolute_url", "absoluteUrl"),
    "fecha_publicacion": (
        "updatedAt",
        "publishedAt",
        "published_at",
        "date",
        "fecha_publicacion",
        "createdAt",
    ),
    "descripcion": ("description", "descripcion", "body", "summary", "highlights"),
    "salario_texto": (
        "salary",
        "salaryText",
        "salary_text",
        "salario",
        "salaryRange",
        "salary_range",
    ),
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
    """Consulta Manfred y devuelve ofertas normalizadas.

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
            respuesta = cliente_http.get(URL_OFERTAS, params=PARAMETROS)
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
    """Saca la lista de ofertas del cuerpo, sea lista o esté envuelta."""
    if isinstance(cuerpo, list):
        return [elemento for elemento in cuerpo if isinstance(elemento, dict)]

    if isinstance(cuerpo, dict):
        for clave in CLAVES_LISTA:
            valor = cuerpo.get(clave)
            if isinstance(valor, list):
                return [elemento for elemento in valor if isinstance(elemento, dict)]

    raise ErrorFuente(
        f"La fuente {ID!r} devolvió una respuesta con forma inesperada: se "
        f"esperaba una lista de ofertas o un objeto con una de {list(CLAVES_LISTA)}"
    )


def _normalizar(bruta: dict) -> Oferta | None:
    """Convierte una oferta cruda en la forma normalizada, o `None` si no sirve.

    Sin `url` o sin `titulo` la oferta se descarta: son los dos datos sin los
    que no se puede ni abrir ni identificar la oferta, y no se rellenan con
    suposiciones.
    """
    titulo = _texto(bruta, *CAMPOS["titulo"])
    url = _url_oferta(bruta)
    if not titulo or not url:
        return None

    ubicacion, ubicaciones_adicionales = _ubicacion(bruta)

    return {
        "titulo": titulo,
        "empresa": _texto(bruta, *CAMPOS["empresa"]),
        "ubicacion": ubicacion,
        "ubicaciones_adicionales": ubicaciones_adicionales,
        "modalidad": _modalidad(bruta),
        "estado": _estado(bruta),
        "url": url,
        "fecha_publicacion": _texto(bruta, *CAMPOS["fecha_publicacion"]),
        "descripcion": _texto(bruta, *CAMPOS["descripcion"]),
        "salario_texto": _salario(bruta),
        "fuente": ID,
    }


def _modalidad(bruta: dict) -> str:
    """Modalidad canónica de `ofertas.modalidad` según `remotePercentage`.

    `100` es remoto total, `0` es presencial y cualquier valor intermedio es
    híbrido (la API da el porcentaje de teletrabajo, así que 40 es «dos días en
    casa»). Sin el dato la cadena va vacía: es «no se sabe», y es lo que deja
    `carga_desplazamiento` sin puntuar en vez de inventar un valor neutro.
    """
    porcentaje = _porcentaje(bruta.get("remotePercentage"))
    if porcentaje is None:
        return ""
    if porcentaje >= 100:
        return "Remoto"
    if porcentaje <= 0:
        return "Presencial"
    return "Híbrido"


#: Traducción de `status` a los valores del CHECK de `ofertas.estado`.
ESTADOS = {"ACTIVE": "Activa", "CLOSED": "Caducada"}


def _estado(bruta: dict) -> str:
    """Estado de la oferta según `status`, con los valores del CHECK.

    `ACTIVE` es `Activa` y `CLOSED` es `Caducada`. Cualquier otro valor, o que
    falte, es `Posible caducada`: es el valor que el esquema ya tiene para «no se
    sabe si sigue abierta» y es preferible a dejarlo vacío, porque vacío hace que
    la ingesta ponga `Activa` por defecto y eso sería inventar que sigue viva.
    """
    clave = _a_texto(bruta.get("status")).strip().upper()
    return ESTADOS.get(clave, "Posible caducada")


def _porcentaje(valor: object) -> int | None:
    """Entero de 0 a 100 del valor recibido, o `None` si no es un número."""
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, str):
        try:
            numero = float(valor.strip().rstrip("%"))
        except ValueError:
            return None
    elif isinstance(valor, (int, float)):
        numero = float(valor)
    else:
        return None
    return max(0, min(100, int(round(numero))))


def _ubicacion(bruta: dict) -> tuple[str, str]:
    """Primera ubicación legible y el resto anotadas, a partir de `locations`.

    La primera es la que manda: es la que se compara con la ubicación buscada en
    `_filtrar`. Las demás no se tiran, se anotan en `ubicaciones_adicionales`
    para que se sepa que la oferta tiene más de una sede.
    """
    valor = bruta.get("locations")
    if valor is None:
        return _texto(bruta, *CAMPOS["ubicacion"]), ""

    elementos = valor if isinstance(valor, list) else [valor]
    legibles = [
        texto for texto in (_ubicacion_legible(elemento) for elemento in elementos) if texto
    ]
    if not legibles:
        return "", ""
    return legibles[0], ", ".join(legibles[1:])


def _ubicacion_legible(valor: object) -> str:
    """Texto de una ubicación: la cadena tal cual o el objeto con ciudad y país."""
    if isinstance(valor, dict):
        ciudad = _texto(valor, "city", "ciudad", "name", "nombre", "label", "location")
        pais = _texto(valor, "country", "pais", "país", "countryName")
        return ", ".join(parte for parte in (ciudad, pais) if parte)
    return _a_texto(valor)


def _url_oferta(bruta: dict) -> str:
    """URL pública de la oferta: la directa si viene, o `id` + `slug`."""
    directa = _texto(bruta, *CAMPOS["url"])
    if directa:
        return directa

    identificador = _texto(bruta, "id")
    slug = _texto(bruta, "slug")
    if identificador and slug:
        return URL_OFERTA.format(id=identificador, slug=slug)
    return ""


def _salario(bruta: dict) -> str:
    """Texto de salario a partir de `salaryFrom`, `salaryTo` y `currency`."""
    texto = _texto(bruta, *CAMPOS["salario_texto"])
    if texto:
        return texto

    desde = _a_texto(bruta.get("salaryFrom"))
    hasta = _a_texto(bruta.get("salaryTo"))
    moneda = _a_texto(bruta.get("currency"))

    if desde and hasta:
        return f"{desde} - {hasta} {moneda}".strip()
    if desde:
        return f"Desde {desde} {moneda}".strip()
    if hasta:
        return f"Hasta {hasta} {moneda}".strip()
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
    if isinstance(valor, dict):
        # Objetos anidados típicos: empresa {"name": ...} o salario
        # {"min": ..., "max": ..., "currency": ...}.
        for clave in ("name", "nombre", "title", "titulo", "label", "text"):
            texto = _a_texto(valor.get(clave))
            if texto:
                return texto
        partes = [
            _a_texto(valor.get(clave))
            for clave in ("min", "max", "currency")
            if valor.get(clave) is not None
        ]
        return " - ".join(parte for parte in partes if parte)
    if isinstance(valor, list):
        return ", ".join(
            texto for texto in (_a_texto(elemento) for elemento in valor) if texto
        )
    return ""


def _filtrar(
    ofertas: list[Oferta], palabras: Sequence[str], ubicacion: str | None
) -> list[Oferta]:
    """Aplica los filtros de búsqueda en código, sin distinguir tildes."""
    terminos = [sin_acentos(p).lower() for p in palabras if p.strip()]
    sitio = sin_acentos(ubicacion).lower().strip() if ubicacion else None

    resultado: list[Oferta] = []
    for oferta in ofertas:
        if sitio and sitio not in sin_acentos(oferta["ubicacion"]).lower():
            continue
        if terminos:
            buscable = sin_acentos(
                " ".join(
                    (oferta["titulo"], oferta["descripcion"], oferta["empresa"])
                )
            ).lower()
            if not all(termino in buscable for termino in terminos):
                continue
        resultado.append(oferta)
    return resultado


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Manfred",
    modo="json",
    dominios=("getmanfred.com", "www.getmanfred.com"),
    # config/fuentes.yaml no exige atribución para Manfred (solo Remotive y
    # RemoteOK la exigen), así que aquí no es obligatoria.
    atribucion=Atribucion(
        nombre="Manfred",
        url="https://www.getmanfred.com",
        obligatoria=False,
    ),
    run=run,
)
