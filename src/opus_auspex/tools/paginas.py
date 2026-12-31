"""Descubrimiento de páginas útiles dentro de la web de una empresa.

El spike de viabilidad sobre empresas reales midió que leer solo la portada deja
la ficha casi vacía: Ayesa dio 0 de 8 campos con la portada y 5 de 8 cuando se
leyeron también `/nosotros` y `/unete`. Las portadas de Indra, Izertis y Ayesa
pesan entre 198 y 552 KB y solo devuelven 478 a 1.974 caracteres de texto útil:
son sitios renderizados en el cliente, así que el contenido vive en páginas
internas.

Este módulo **solo propone URLs**; no descarga nada. La conexión con el bucle del
investigador es la Fase 1b y todavía no existe.

Reglas
------
- Se leen los enlaces con `html.parser` de la biblioteca estándar.
- Se puntúa cada enlace por el **host** y el **último tramo** de la ruta del
  `href`, y por el texto del ancla (ver `PESOS_PALABRAS`). Las páginas de empleo
  y de "quiénes somos" valen el doble que las genéricas: son las que aportan
  datos de la ficha. El host sí puntúa porque es señal: `careers.sitio.com` es
  la página de empleo. Los **tramos antecesores** de la ruta y la query no
  puntúan: si puntuaran, `/en/company/industries/chemical-industry` sería
  candidata por la palabra `company` del tramo antecesor, que no dice nada de
  esa página.
- Se descartan anclas (`#`), correos (`mailto:`), teléfonos (`tel:`), esquemas
  que no sean http/https, otros dominios y archivos con extensión.
- Se devuelven como mucho `maximo` URLs, sin repetir, de mayor a menor
  puntuación. Si no hay ninguna, lista vacía: **no se inventan rutas**.
"""

from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import ESQUEMAS_PERMITIDOS, UrlInvalida, dominio, es_dominio_o_subdominio

__all__ = ["PESOS_PALABRAS", "paginas_candidatas"]

#: Palabras que delatan una página de "sobre nosotros" o de empleo. El valor es
#: el peso: 2 para las que dan datos de la ficha (empleo y quiénes somos), 1
#: para las genéricas. Se cuentan una vez por campo (`href` y texto), así que un
#: enlace que dice "empleo" en la ruta y en el ancla suma 4.
PESOS_PALABRAS: dict[str, int] = {
    "nosotros": 2,
    "quienes somos": 2,
    "empleo": 2,
    "trabaja": 2,
    "unete": 2,
    "careers": 2,
    "jobs": 2,
    "talento": 2,
    "rrhh": 2,
    # La sede en Sevilla no está en la portada: está en la página de contacto u
    # oficinas. Medido en la Fase 2, `sede_local` daba 0/9 porque nunca se
    # llegaba a esa página. Peso 2: es un dato de la ficha.
    "contacto": 2,
    "contact": 2,
    "oficinas": 2,
    "sedes": 2,
    "donde estamos": 2,
    # La LSSI obliga a publicar el domicilio social en el aviso legal, así que
    # esa página lleva `sede_local` sin depender de un buscador ni de un mapa.
    "aviso legal": 2,
    "informacion legal": 2,
    "legal notice": 2,
    "practicas": 2,
    "becas": 2,
    "internships": 2,
    "graduates": 2,
    "estudiantes": 2,
    "students": 2,
    "investors": 2,
    "annual report": 2,
    "datos": 1,
    "data": 1,
    "engineering": 1,
    "sobre": 1,
    "about": 1,
    "company": 1,
    "empresa": 1,
}

#: Parámetros de query de analítica/seguimiento que generan URLs duplicadas.
_PARAMS_TRACKING = frozenset(
    {
        "_gl",
        "_ga",
        "fbclid",
        "gclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "ref",
        "source",
    }
)


def _limpiar_query_tracking(query: str) -> str:
    """Elimina parámetros de seguimiento (`utm_*`, `_gl`, `fbclid`, etc.)."""
    if not query:
        return ""
    pares = [
        (clave, valor)
        for clave, valor in parse_qsl(query, keep_blank_values=False)
        if clave.lower() not in _PARAMS_TRACKING and not clave.lower().startswith("utm_")
    ]
    return urlencode(pares, doseq=True)


class _ExtractorEnlaces(HTMLParser):
    """Recoge los pares (href, texto del ancla) de un HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.enlaces: list[tuple[str, str]] = []
        self._href: str | None = None
        self._texto: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        # Un `<a>` sin cerrar no debe tragarse el siguiente: se cierra antes.
        self._cerrar()
        href = dict(attrs).get("href")
        if href is not None:
            self._href = href
            self._texto = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._texto.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._cerrar()

    def _cerrar(self) -> None:
        if self._href is not None:
            self.enlaces.append((self._href, " ".join(self._texto).strip()))
        self._href = None
        self._texto = []


def _normalizar(fragmento: str) -> str:
    """Deja el fragmento en minúsculas, sin tildes y con separadores de espacio.

    Así `quienes-somos`, `/quienes_somos` y "Quiénes somos" se comparan igual.
    """
    limpio = sin_acentos(fragmento).lower()
    return " ".join("".join(c if c.isalnum() else " " for c in limpio).split())


def _ultimo_tramo(href: str) -> str:
    """Devuelve el último tramo de la ruta del enlace, sin esquema, host ni query.

    `/en/company/about-us` da `about-us`; `/en/company/industries/chemical-industry`
    da `chemical-industry`, que no dice nada útil de la página. La barra final no
    cambia el tramo: `/empleo/` y `/empleo` dan `empleo`.
    """
    ruta = urlsplit(href.strip()).path
    tramos = [tramo for tramo in ruta.split("/") if tramo]
    return tramos[-1] if tramos else ""


def _huella(href: str) -> str:
    """Devuelve lo que el enlace dice de sí mismo: su host y su último tramo.

    El host es señal (`careers.sitio.com` es la página de empleo, y perderla
    costaba una candidata buena), pero los tramos **antecesores** de la ruta no:
    `company` en `/en/company/industries/chemical-industry` promovía una página
    que no habla de la empresa.
    """
    partes = urlsplit(href.strip())
    return f"{partes.hostname or ''} {_ultimo_tramo(href)}".strip()


def _puntuar(href: str, texto: str) -> int:
    """Suma los pesos de las palabras útiles del host, el último tramo y el ancla."""
    campos = (_normalizar(_huella(href)), _normalizar(texto))
    return sum(
        peso
        for palabra, peso in PESOS_PALABRAS.items()
        for campo in campos
        if f" {palabra} " in f" {campo} "
    )


def _es_archivo(ruta: str) -> bool:
    """True si el último tramo de la ruta lleva extensión (`memoria.pdf`)."""
    ultimo = ruta.rsplit("/", 1)[-1]
    return "." in ultimo


def _url_candidata(href: str, url_base: str, host_base: str) -> str | None:
    """Resuelve el enlace y devuelve la URL, o `None` si no sirve.

    Descarta lo que no es una página del mismo sitio: anclas, correos,
    teléfonos, otros esquemas, otros dominios y archivos.
    """
    href = href.strip()
    if not href or href.startswith("#"):
        return None

    absoluta = urljoin(url_base, href)
    partes = urlsplit(absoluta)
    if partes.scheme.lower() not in ESQUEMAS_PERMITIDOS:
        return None

    try:
        host = dominio(absoluta)
    except UrlInvalida:
        return None

    # Se acepta el dominio de la portada y sus subdominios: la página de empleo
    # suele estar en `careers.<dominio>` y es la que más datos aporta.
    if not es_dominio_o_subdominio(host, host_base):
        return None
    if _es_archivo(partes.path):
        return None

    # Sin fragmento ni parámetros de tracking (`_gl`, `utm_*`, etc.).
    return urlunsplit(
        (
            partes.scheme.lower(),
            partes.netloc,
            partes.path or "/",
            _limpiar_query_tracking(partes.query),
            "",
        )
    )


def paginas_candidatas(html: str, url_base: str, *, maximo: int) -> list[str]:
    """Devuelve URLs del mismo sitio que parezcan "sobre nosotros" o empleo.

    `html` es el de la portada y `url_base` la URL desde la que se leyó, que se
    usa para resolver los enlaces relativos. Devuelve como mucho `maximo` URLs,
    sin repetir, las de mayor puntuación primero. Lista vacía si no hay ninguna.
    """
    if maximo <= 0:
        return []

    try:
        host_base = dominio(url_base)
    except UrlInvalida:
        return []

    extractor = _ExtractorEnlaces()
    extractor.feed(html)
    extractor.close()

    vistas: set[str] = set()
    puntuadas: list[tuple[int, int, str]] = []
    for orden, (href, texto) in enumerate(extractor.enlaces):
        url = _url_candidata(href, url_base, host_base)
        if url is None or url in vistas:
            continue
        puntos = _puntuar(href, texto)
        if puntos <= 0:
            continue
        vistas.add(url)
        # El orden de aparición desempata, y el sort es estable.
        puntuadas.append((-puntos, orden, url))

    puntuadas.sort()
    return [url for _, _, url in puntuadas[:maximo]]
