"""`resolver_web_empresa`: descubre el dominio oficial de una empresa (S9).

Usa el endpoint HTML de DuckDuckGo (`https://html.duckduckgo.com/html/`), el
único buscador general que el proyecto se permite (`docs/01_ARQUITECTURA.md`).

Por qué no se usa `leer_url`
----------------------------
`leer_url` solo descarga dominios de la allowlist de `config/fuentes.yaml`, y
`html.duckduckgo.com` no está en ella (ni debe estarlo: un buscador no es una
fuente citable). Meterlo obligaría a tocar `config/`, que esta tarea tiene
prohibido. Así que este módulo hace su propia petición con `httpx`, con el mismo
`politica.user_agent`, el mismo `politica.timeout_seg` y el mismo limitador de
tasa por dominio. Lo demás sí se reutiliza:

- `robots.decidir` se consulta antes de buscar (y se cachea en `cache_robots`).
  DuckDuckGo HTML permite el acceso según `docs/01`, pero se comprueba en cada
  ejecución para no depender de una nota escrita a mano.
- La vigencia de la caché es la de `cache_paginas` (`politica.cache_dias`).

Reglas del resultado
--------------------
- Los enlaces de DuckDuckGo vienen envueltos en
  `//duckduckgo.com/l/?uddg=<url-codificada>`; se desenvuelven con
  `urllib.parse`.
- Se descartan los agregadores y redes de `DOMINIOS_VETADOS` y todos los
  dominios de `politica.dominios_prohibidos`.
- **Filtro de sensatez**: si el nombre tiene alguna palabra de 4 letras o más
  que no sea genérica (`sl`, `grupo`, `consulting`, `sistemas`, `spain`...),
  al menos una de esas palabras tiene que aparecer en el dominio. Si el nombre
  solo tiene siglas o palabras cortas/genéricas, se acepta sin filtro. Es un
  filtro de admisión laxo a propósito: `soprasteria.com` contiene `sopra` solo
  como subcadena y sí es la web de Sopra Steria. Lo que separa a la web buena
  de una que solo se parece es la **preferencia por el título** de más abajo.
- **Preferencia por el título (S9b)**: entre los candidatos que pasan los
  filtros, gana el que su título contenga **todas** las palabras del nombre
  (`Drop Consulting` sobre `dropbox.com`, que contiene `drop` solo como
  subcadena). Después gana el de etiqueta exacta y, si nadie coincide, el
  primero aceptable. Lo medido el 2026-11-10 para la etiqueta exacta vale
  aquí: un dominio que solo roza el nombre por subcadena y llega primero se
  cacheaba como la web de la empresa.
- **País (S1)**: un host cuyo TLD esté en `politica.tlds_de_otros_paises` se
  descarta igual que uno que no pasa el filtro de sensatez. El proyecto solo
  mira Andalucía, y medido: `Sanfire` resolvía `sanfire.in` (India) y `Norus`
  resolvía `norus.cl` (Chile), las dos con cobertura 0. La lista es
  configuración, no código: aquí no hay ningún TLD escrito a mano, y los
  genéricos (`com`, `net`, `org`, `eu`, `io`) y `es` se aceptan porque no están
  en ella.
- El resultado se cachea en `cache_paginas`, incluido el "no encontrado": la
  segunda resolución de la misma empresa no hace ninguna petición de red.
  **Pero solo cuando la búsqueda trajo resultados y ninguno sirvió.** Una
  respuesta sin un solo enlace es una página de bloqueo del buscador y lanza
  `ErrorBusqueda`, para no dejar la empresa sin web por un bloqueo pasajero.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import quote_plus, unquote, urlsplit

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools import robots
from opus_auspex.tools.cache import ahora_utc, marca, vigente
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import palabras, sin_acentos
from opus_auspex.tools.urls import UrlInvalida, dominio, dominio_permitido

__all__ = [
    "DOMINIOS_VETADOS",
    "ErrorBusqueda",
    "PALABRAS_GENERICAS",
    "URL_BUSQUEDA",
    "buscar_urls_permitidas",
    "palabras_distintivas",
    "resolver_web_empresa",
    "url_busqueda",
]

URL_BUSQUEDA = "https://html.duckduckgo.com/html/"
SUFIJO_CONSULTA = "sitio oficial"

#: Serializa las peticiones reales a DuckDuckGo HTML entre hilos para evitar
#: bloqueos suaves (HTTP 200 sin resultados) cuando el prefetch corre en paralelo.
_LOCK_DDG = threading.Lock()
_ULTIMO_DDG = 0.0
_INTERVALO_DDG_SEG = 2.5
#: Pausa temporal (circuit-breaker) tras recibir HTTP 202/429 (reto anti-bot).
_PAUSA_DDG_HASTA = 0.0
_COOLDOWN_DDG_SEG = 120.0


def _esperar_turno_ddg(esperar: Callable[[float], None]) -> None:
    """Espacia peticiones reales a `html.duckduckgo.com` y respeta pausas anti-bot."""
    global _ULTIMO_DDG
    if esperar is not time.sleep:
        return
    with _LOCK_DDG:
        ahora = time.monotonic()
        if ahora < _PAUSA_DDG_HASTA:
            restante_pausa = int(_PAUSA_DDG_HASTA - ahora) + 1
            raise ErrorBusqueda(
                f"DuckDuckGo en pausa tras bloqueo/reto anti-bot (reintento en ~{restante_pausa}s)"
            )
        restante = _INTERVALO_DDG_SEG - (ahora - _ULTIMO_DDG)
        if _ULTIMO_DDG > 0 and restante > 0:
            esperar(restante)
        _ULTIMO_DDG = time.monotonic()


def _marcar_pausa_ddg(status_code: int, esperar: Callable[[float], None]) -> None:
    """Activa un cooldown corto cuando DuckDuckGo devuelve reto anti-bot (202/429)."""
    global _PAUSA_DDG_HASTA
    if esperar is not time.sleep or status_code not in (202, 429):
        return
    with _LOCK_DDG:
        _PAUSA_DDG_HASTA = time.monotonic() + _COOLDOWN_DDG_SEG

#: Agregadores, redes sociales y buscadores que nunca son la web de una empresa.
#: Se suman los de `politica.dominios_prohibidos` (LinkedIn, Indeed, InfoJobs...).
DOMINIOS_VETADOS = frozenset(
    {
        "linkedin.com",
        "indeed.com",
        "infojobs.net",
        "tecnoempleo.com",
        "getmanfred.com",
        "glassdoor.es",
        "glassdoor.com",
        "facebook.com",
        "instagram.com",
        "twitter.com",
        "x.com",
        "wikipedia.org",
        "youtube.com",
        "duckduckgo.com",
        "google.com",
    }
)

#: Palabras que no identifican a una empresa: formas societarias, sectores y
#: muletillas. No sirven para decidir si un dominio es suyo.
PALABRAS_GENERICAS = frozenset(
    {
        "sl",
        "sa",
        "sau",
        "sll",
        "sc",
        "sociedad",
        "limitada",
        "anonima",
        "grupo",
        "group",
        "holding",
        "consulting",
        "consultoria",
        "consultores",
        "consultants",
        "servicios",
        "services",
        "service",
        "solutions",
        "soluciones",
        "solution",
        "sistemas",
        "systems",
        "system",
        "tecnologia",
        "technologies",
        "technology",
        "tech",
        "spain",
        "espana",
        "iberia",
        "iberica",
        "europe",
        "europa",
        "international",
        "internacional",
        "global",
        "the",
        "and",
        "of",
        "for",
        "del",
        "los",
        "las",
        "una",
        "por",
        "con",
        "company",
        "compania",
        "corporation",
        "corp",
        "digital",
        "data",
        "datos",
        "analytics",
        "software",
        "labs",
        "lab",
        "empleo",
        "empleos",
        "ofertas",
        "trabajo",
        "jobs",
        "careers",
    }
)

#: Centinela para distinguir "no hay caché" de "caché con resultado vacío".
_SIN_CACHE = object()


class ErrorBusqueda(Exception):
    """La búsqueda no se pudo completar: robots, red o estado HTTP inesperado."""


def resolver_web_empresa(
    nombre: str,
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
    ahora: Callable[[], datetime] | None = None,
) -> str | None:
    """Devuelve `https://dominio` de la web oficial de `nombre`, o `None`.

    `None` significa "no se encontró un dominio que pase los filtros", no "hubo
    un error": un fallo de red, de `robots.txt` o un estado HTTP distinto de 200
    lanza `ErrorBusqueda` y no se cachea, para no dejar la empresa sin web por un
    corte momentáneo.
    """
    consulta = " ".join(nombre.split())
    if not consulta:
        return None

    url = url_busqueda(consulta)
    momento = (ahora or ahora_utc)()
    cacheado = _leer_cache(conexion, url, momento, politica.cache_dias)
    if cacheado is not _SIN_CACHE:
        return cacheado

    cliente_propio = cliente is None
    cliente_http = cliente or httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
    )
    limitador = limitador or limitador_desde_politica(politica, esperar=esperar)
    host = dominio(url)

    try:
        # robots.txt primero, con la caché propia de `robots.decidir`.
        limitador.esperar_turno(host)
        decision = robots.decidir(
            conexion, url, politica=politica, cliente=cliente_http, ahora=ahora
        )
        if not decision.permitido:
            raise ErrorBusqueda(
                f"robots.txt de {host} no permite la búsqueda: {decision.motivo}"
            )

        _esperar_turno_ddg(esperar)
        limitador.esperar_turno(host)
        try:
            respuesta = cliente_http.get(url)
        except httpx.HTTPError as exc:
            raise ErrorBusqueda(
                f"No se pudo consultar {host}: {exc.__class__.__name__}: {exc}"
            ) from exc

        if respuesta.status_code != 200:
            _marcar_pausa_ddg(respuesta.status_code, esperar)
            raise ErrorBusqueda(
                f"{host} respondió HTTP {respuesta.status_code} a la búsqueda de "
                f"{consulta!r}; no se cachea nada"
            )

        # HTTP 200 no significa que la búsqueda haya funcionado: cuando el
        # buscador bloquea por tasa devuelve 200 con una página sin resultados.
        # Eso no es «esta empresa no tiene web», es «no se pudo preguntar», y
        # cachearlo dejaba a la empresa sin web para siempre. Medido el
        # 2026-11-10: 43 búsquedas guardadas así, con el texto vacío.
        if not any(True for _ in _enlaces(respuesta.text)):
            raise ErrorBusqueda(
                f"{host} respondió HTTP 200 sin un solo resultado para "
                f"{consulta!r}: parece una página de bloqueo del buscador, no "
                "una búsqueda sin resultados. No se cachea nada"
            )

        encontrado = _primer_dominio(respuesta.text, consulta, politica)
        _guardar_cache(conexion, url, encontrado, momento)
        return encontrado
    finally:
        if cliente_propio:
            cliente_http.close()


def buscar_urls_permitidas(
    consulta: str,
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    dominios_extra: frozenset[str] = frozenset(),
    max_resultados: int = 4,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
    ahora: Callable[[], datetime] | None = None,
) -> list[str]:
    """Busca en DuckDuckGo HTML y devuelve solo URLs permitidas por allowlist.

    Reutiliza `robots.decidir`, `LimitadorPorDominio` y `cache_paginas` (0 tokens).
    No devuelve dominios vetados ni prohibidos aunque aparezcan en resultados.
    """
    termino = " ".join(consulta.split())
    if not termino or max_resultados <= 0:
        return []

    url = f"{URL_BUSQUEDA}?q={quote_plus(termino.lower())}"
    momento = (ahora or ahora_utc)()
    cacheado = _leer_cache(conexion, url, momento, politica.cache_dias)
    if cacheado is not _SIN_CACHE:
        if not isinstance(cacheado, str) or not cacheado:
            return []
        return [u for u in cacheado.splitlines() if u.strip()][:max_resultados]

    cliente_propio = cliente is None
    cliente_http = cliente or httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
    )
    limitador = limitador or limitador_desde_politica(politica, esperar=esperar)
    host = dominio(url)

    try:
        limitador.esperar_turno(host)
        decision = robots.decidir(
            conexion, url, politica=politica, cliente=cliente_http, ahora=ahora
        )
        if not decision.permitido:
            raise ErrorBusqueda(
                f"robots.txt de {host} no permite la búsqueda: {decision.motivo}"
            )

        _esperar_turno_ddg(esperar)
        limitador.esperar_turno(host)
        try:
            respuesta = cliente_http.get(url)
        except httpx.HTTPError as exc:
            raise ErrorBusqueda(
                f"No se pudo consultar {host}: {exc.__class__.__name__}: {exc}"
            ) from exc

        if respuesta.status_code != 200:
            _marcar_pausa_ddg(respuesta.status_code, esperar)
            raise ErrorBusqueda(
                f"{host} respondió HTTP {respuesta.status_code} a {termino!r}"
            )

        enlaces = _enlaces(respuesta.text)
        if not enlaces:
            raise ErrorBusqueda(
                f"{host} respondió HTTP 200 sin resultados para {termino!r}"
            )

        elegidas: list[str] = []
        vistas: set[str] = set()
        for enlace, _titulo in enlaces:
            destino = _desenvolver_enlace(enlace)
            if not destino or destino in vistas:
                continue
            try:
                h = dominio(destino)
            except UrlInvalida:
                continue
            if _vetado(h, politica):
                continue
            if not dominio_permitido(
                destino,
                permitidos=politica.dominios_permitidos,
                prohibidos=politica.dominios_prohibidos,
                dominios_empresa=dominios_extra,
            ):
                continue
            vistas.add(destino)
            elegidas.append(destino)
            if len(elegidas) >= max_resultados:
                break

        # No cachear listas vacías: suelen deberse a bloqueos suaves o resultados
        # filtrados temporalmente en DuckDuckGo.
        if elegidas:
            _guardar_cache(conexion, url, "\n".join(elegidas), momento)
        return elegidas
    finally:
        if cliente_propio:
            cliente_http.close()


def url_busqueda(consulta: str) -> str:
    """URL del endpoint HTML de DuckDuckGo para `consulta`.

    Se normaliza a minúsculas para que la clave de caché no dependa de cómo se
    escribió el nombre ("Acme" y "acme" son la misma búsqueda).
    """
    termino = " ".join(consulta.split()).lower()
    return f"{URL_BUSQUEDA}?q={quote_plus(f'{termino} {SUFIJO_CONSULTA}')}"


def palabras_distintivas(nombre: str) -> list[str]:
    """Palabras del nombre que sirven para reconocer su dominio.

    Son las de 4 letras o más que no están en `PALABRAS_GENERICAS`. Si no queda
    ninguna (siglas, nombres cortos o solo genéricos), la lista vuelve vacía y
    el filtro de sensatez no se aplica.
    """
    return [
        palabra
        for palabra in palabras(nombre)
        if len(palabra) >= 4 and palabra not in PALABRAS_GENERICAS
    ]


def _etiqueta(host: str) -> str:
    """La etiqueta del host que identifica a la empresa: `durcal` en `durcal.com`."""
    partes = host.rstrip(".").split(".")
    return partes[-2] if len(partes) >= 2 else host


def _nombre_pegado(nombre: str) -> str:
    """El nombre de la empresa sin espacios: "Bending Spoons" -> "bendingspoons".

    Se arma con las palabras distintivas, así que "Durcal S.A." también queda
    como "durcal" y no como "durcalsa".
    """
    return "".join(palabras_distintivas(nombre))


def _primer_dominio(html: str, consulta: str, politica: Politica) -> str | None:
    """Devuelve el dominio aceptable que mejor identifica a la empresa.

    Orden de preferencia, de mejor a peor:

    1. Etiqueta exacta: `durcal` para Durcal (`durcal.com` antes que
       `shailadurcal.net`).
    2. El título del resultado contiene todas las palabras del nombre:
       `Drop Consulting — Consultoría` antes que `dropbox.com`, que contiene
       `drop` solo como subcadena.
    3. El primero aceptable, que es lo que hacía el filtro a secas: la
       preferencia no descarta candidatos, solo reordena.
    """
    pegado = _nombre_pegado(consulta)
    palabras_del_nombre = set(palabras(consulta))
    primero: str | None = None
    con_titulo: str | None = None
    for enlace, titulo in _enlaces(html):
        destino = _desenvolver_enlace(enlace)
        if destino is None:
            continue
        host = _host_aceptado(destino, consulta, politica)
        if host is None:
            continue
        if pegado and _etiqueta(host) == pegado:
            return f"https://{host}"
        if con_titulo is None and titulo and _el_titulo_dice_el_nombre(titulo, palabras_del_nombre):
            con_titulo = host
        if primero is None:
            primero = host
    elegido = con_titulo or primero
    return f"https://{elegido}" if elegido is not None else None


def _el_titulo_dice_el_nombre(titulo: str, palabras_del_nombre: set[str]) -> bool:
    """Todas las palabras del nombre están en el título, como palabras enteras.

    Se compara por lista de palabras y no por subcadena: el título «Dropbox»
    contiene «drop» como subcadena pero no como palabra, así que no se confunde
    con la web de una empresa que se llama `Drop`.
    """
    if not palabras_del_nombre:
        return False
    del_titulo = set(palabras(titulo))
    return palabras_del_nombre.issubset(del_titulo)


def _host_aceptado(url: str, consulta: str, politica: Politica) -> str | None:
    """Devuelve el host si pasa lista negra, sensatez y país; si no, `None`."""
    try:
        host = dominio(url)
    except UrlInvalida:
        return None

    if _vetado(host, politica):
        return None
    if not _pasa_filtro_sensatez(consulta, host):
        return None
    if _es_de_otro_pais(host, politica):
        return None

    # Se devuelve sin `www.`: el dominio oficial canónico no lo lleva.
    return host[4:] if host.startswith("www.") else host


def _vetado(host: str, politica: Politica) -> bool:
    """Dice si el host es un agregador, una red social o un dominio prohibido."""
    sin_www = host[4:] if host.startswith("www.") else host
    vetados = DOMINIOS_VETADOS | politica.dominios_prohibidos

    for vetado in vetados:
        vetado = vetado.strip().lower().rstrip(".")
        if not vetado:
            continue
        if sin_www == vetado or sin_www.endswith("." + vetado):
            return True
    return False


def _pasa_filtro_sensatez(nombre: str, host: str) -> bool:
    """Exige que el dominio contenga al menos una palabra distintiva del nombre."""
    distintivas = palabras_distintivas(nombre)
    if not distintivas:
        return True

    host_plano = sin_acentos(host).lower()
    return any(palabra in host_plano for palabra in distintivas)


_ETIQUETAS_INSTITUCIONALES = frozenset({"gov", "gob", "mil", "gouv"})


def _tld(host: str) -> str:
    """Última etiqueta del host: el TLD (`es`, `com`, `in`)."""
    return host.rstrip(".").rsplit(".", 1)[-1].lower()


def _es_de_otro_pais(host: str, politica: Politica) -> bool:
    """Dice si el TLD del host está en `politica.tlds_de_otros_paises` (S1)
    o si es un subdominio gubernamental/militar de segundo nivel (`.gov.za`,
    `.gob.es`, `.gov.uk`, `.gouv.fr`...).

    Se comparan etiquetas del host, no subcadenas: así `acme.in` y
    `census.statssa.gov.za` caen y `acme.com` no.
    """
    etiquetas = [e.lower() for e in host.rstrip(".").split(".") if e]
    if not etiquetas:
        return False
    if etiquetas[-1] in politica.tlds_de_otros_paises:
        return True
    return len(etiquetas) >= 3 and etiquetas[-2] in _ETIQUETAS_INSTITUCIONALES


def _desenvolver_enlace(enlace: str) -> str | None:
    """Devuelve la URL real de un resultado de DuckDuckGo.

    Los resultados vienen como `//duckduckgo.com/l/?uddg=<url-codificada>`; el
    destino viaja en el parámetro `uddg`. Se usa `unquote` (no
    `parse_qs`/`unquote_plus`) para no convertir en espacio un `+` literal de la
    URL de destino.
    """
    enlace = enlace.strip()
    if not enlace:
        return None
    if enlace.startswith("//"):
        enlace = "https:" + enlace
    elif enlace.startswith("/"):
        enlace = "https://duckduckgo.com" + enlace

    partes = urlsplit(enlace)
    if partes.scheme.lower() not in {"http", "https"}:
        return None

    host = (partes.hostname or "").lower()
    if host == "duckduckgo.com" or host.endswith(".duckduckgo.com"):
        for parametro in partes.query.split("&"):
            clave, _, valor = parametro.partition("=")
            if clave == "uddg" and valor:
                return unquote(valor)
        return None

    return enlace


class _RecolectorEnlaces(HTMLParser):
    """Junta los `href` y el texto de los enlaces de la página de resultados.

    El texto del enlace es el título que DuckDuckGo muestra para el resultado
    («Drop Consulting — Consultoría»), y es lo que permite preferir el dominio
    cuyo título dice el nombre entero antes que uno que solo lo roza.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.enlaces: list[tuple[str, str]] = []
        self._texto: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag != "a":
            return
        self._texto = []
        for clave, valor in attrs:
            if clave == "href" and valor:
                self.enlaces.append((valor, ""))
                break

    def handle_data(self, dato: str) -> None:
        if self.enlaces:
            self._texto.append(dato)

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or not self.enlaces:
            return
        href, _ = self.enlaces[-1]
        self.enlaces[-1] = (href, " ".join("".join(self._texto).split()))
        self._texto = []


def _enlaces(html: str) -> list[tuple[str, str]]:
    """Pares `(href, texto)` del HTML con `html.parser`, sin dependencias extra."""
    recolector = _RecolectorEnlaces()
    try:
        recolector.feed(html)
        recolector.close()
    except Exception:  # noqa: BLE001 - HTML roto: nos quedamos con lo leído
        pass
    return recolector.enlaces


def _leer_cache(
    conexion: sqlite3.Connection, url: str, momento: datetime, dias: int
) -> str | None | object:
    """Devuelve el dominio cacheado, `None` si se cacheó "no encontrado", o el centinela."""
    fila = conexion.execute(
        "SELECT descargado_en, texto FROM cache_paginas WHERE url = ?",
        (url,),
    ).fetchone()

    if fila is None:
        return _SIN_CACHE
    if not vigente(fila["descargado_en"], momento, timedelta(days=dias)):
        return _SIN_CACHE

    texto = (fila["texto"] or "").strip()
    return texto or None


def _guardar_cache(
    conexion: sqlite3.Connection, url: str, resultado: str | None, momento: datetime
) -> None:
    """Guarda el resultado en `cache_paginas`; "no encontrado" se guarda vacío."""
    conexion.execute(
        "INSERT OR REPLACE INTO cache_paginas"
        " (url, descargado_en, http_status, content_type, texto, bytes)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (url, marca(momento), 200, "text/plain", resultado or "", 0),
    )
    conexion.commit()
