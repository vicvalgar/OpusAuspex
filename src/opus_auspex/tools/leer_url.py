"""`leer_url`: la única puerta por la que el agente descarga una página.

Orden obligatorio de los controles (no es negociable, es lo que hace que la
política de descarga sea real):

1. **Allowlist** (S1): si el dominio no está permitido, se rechaza *sin tocar la
   red*. Los dominios de `prohibidas` ganan siempre.
2. **Caché** (S5): si hay fila en `cache_paginas` con menos de
   `politica.cache_dias` días, se devuelve sin petición de red.
3. **`robots.txt`** (S2): si no se puede leer o prohíbe la ruta, no se descarga.
4. **Límite de tasa** (S3): una petición por segundo y dominio.
5. **GET con reintentos** (S4): solo en 429, 5xx y timeout. Un 404 no se
   reintenta.
6. **Extracción de texto** (`extraer.extraer_texto`, que también mira el JSON
   embebido de los sitios renderizados en el cliente).
7. **Página inexistente** (S6): si el texto empieza por una de las marcas de
   `politica.marcadores_pagina_inexistente`, se rechaza con `TextoNoExtraible`
   **antes** de calcular candidatas y de cachear. Un sitio puede responder HTTP
   200 con su página de error; entregarla es gastar presupuesto y tokens en una
   página que no existe.
8. **Truncado** y **guardado en `cache_paginas`**.

El User-Agent es siempre `politica.user_agent` (S7): no se rota ni se disfraza
de navegador. Ningún límite de descarga está escrito aquí: todos salen de
`Politica`, que se carga de `config/fuentes.yaml`. La única constante propia es
la ventana de `VENTANA_MARCADORES_CARACTERES`, que no es una política sino la
forma de mirar el texto: las marcas que se buscan en ella también vienen de
`config/fuentes.yaml`.
"""

from __future__ import annotations

import io
import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable
from urllib.parse import urlsplit

import httpx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.tools import robots
from opus_auspex.tools.cache import ahora_utc, marca, vigente
from opus_auspex.tools.extraer import extraer_texto
from opus_auspex.tools.http import crear_cliente_http
from opus_auspex.tools.limite import LimitadorPorDominio
from opus_auspex.tools.paginas import paginas_candidatas
from opus_auspex.tools.robots import RobotsDeniega
from opus_auspex.tools.sitemap import urls_del_sitemap
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import dominio, dominio_permitido

__all__ = [
    "DescargaFallida",
    "Lectura",
    "RobotsDeniega",
    "TextoNoExtraible",
    "UrlNoPermitida",
    "leer_url",
]


class UrlNoPermitida(Exception):
    """El dominio de la URL no está en la allowlist de `config/fuentes.yaml`."""


class DescargaFallida(Exception):
    """La página no se pudo descargar: estado inesperado o reintentos agotados."""


class TextoNoExtraible(Exception):
    """Se descargó la página pero no se pudo sacar texto legible de ella.

    También se lanza cuando el texto es, en realidad, la página de "no
    encontrada" del sitio servida con HTTP 200 (S6).
    """


#: Caracteres del comienzo del texto donde se buscan las marcas de página
#: inexistente (S6). La ventana es corta a propósito: una página de "no
#: encontrada" empieza por su marca ("404: This page could not be found"),
#: mientras que un artículo que habla de errores 404 la menciona más abajo y no
#: se puede descartar. 500 caracteres cubren el título, el aviso y la primera
#: frase de cualquier plantilla de error sin llegar al cuerpo de un artículo.
VENTANA_MARCADORES_CARACTERES = 500


@dataclass(frozen=True)
class Lectura:
    """Lo que devuelve `leer_url`: texto listo para el agente y su procedencia."""

    url: str
    texto: str
    http_status: int
    content_type: str | None
    bytes: int | None
    desde_cache: bool
    #: Páginas del mismo sitio que parecen "quiénes somos" o empleo. Solo se
    #: rellenan cuando la URL leída es la raíz del sitio: es una pista para el
    #: agente sobre qué leer después, no una descarga.
    paginas_candidatas: tuple[str, ...] = ()


def leer_url(
    url: str,
    *,
    conexion: sqlite3.Connection,
    politica: Politica | None = None,
    dominios_empresa: frozenset[str] = frozenset(),
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
    ahora: Callable[[], datetime] | None = None,
) -> Lectura:
    """Descarga `url`, extrae su texto y lo deja cacheado.

    `dominios_empresa` permite leer la web de la empresa investigada, que por
    definición no puede estar en una lista fija. Los dominios prohibidos siguen
    ganando sobre ese permiso puntual.

    `esperar` y `ahora` se inyectan para probar el espaciado y la caducidad sin
    dormir ni depender del reloj real.
    """
    politica = politica or cargar_fuentes()
    momento = (ahora or ahora_utc)()

    # 1. Allowlist, antes de cualquier otra cosa: si no está permitido ni
    #    siquiera se mira la caché ni se abre un socket.
    if not dominio_permitido(
        url,
        permitidos=politica.dominios_permitidos,
        prohibidos=politica.dominios_prohibidos,
        dominios_empresa=dominios_empresa,
    ):
        raise UrlNoPermitida(
            f"El dominio de {url} no está en la allowlist de config/fuentes.yaml; "
            "no se descarga"
        )

    # 2. Caché.
    cacheada = _leer_cache(conexion, url, momento, politica.cache_dias)
    if cacheada is not None:
        return cacheada

    cliente_propio = cliente is None
    cliente_http = cliente or _cliente_por_defecto(
        politica, dominios_empresa=dominios_empresa
    )
    try:
        # 3. robots.txt, con caché propia.
        decision = robots.decidir(
            conexion, url, politica=politica, cliente=cliente_http, ahora=ahora
        )
        if not decision.permitido:
            raise RobotsDeniega(
                f"robots.txt no permite leer {url}: {decision.motivo}"
            )

        # 4. Límite de tasa por dominio.
        limitador = limitador or LimitadorPorDominio(
            intervalo_seg=politica.rate_limit_por_dominio_seg, esperar=esperar
        )
        limitador.esperar_turno(dominio(url))

        # 5. GET con reintentos.
        respuesta = _pedir_con_reintentos(
            cliente_http, url, politica=politica, esperar=esperar
        )
        if respuesta.status_code >= 300:
            raise DescargaFallida(
                f"La página {url} respondió HTTP {respuesta.status_code}; "
                "ese estado no se reintenta"
            )

        # Redirección que acabase fuera de la allowlist: el cliente propio ya la
        # aborta en el hook de petición; esto cubre un cliente ajeno.
        if not dominio_permitido(
            str(respuesta.url),
            permitidos=politica.dominios_permitidos,
            prohibidos=politica.dominios_prohibidos,
            dominios_empresa=dominios_empresa,
        ):
            raise UrlNoPermitida(
                f"{url} acabó en {respuesta.url}, fuera de la allowlist; "
                "no se usa el contenido"
            )

        # 6. Texto, truncado y caché (soporte explícito de PDFs oficiales).
        if _es_pdf(respuesta, str(respuesta.url)):
            texto = _extraer_texto_pdf(respuesta.content, url)
        else:
            texto = extraer_texto(respuesta.text, url)
        if not texto:
            raise TextoNoExtraible(
                f"No se pudo extraer texto legible de {url} "
                f"(HTTP {respuesta.status_code}); no se cachea nada"
            )

        # 7. ¿Es la página de "no encontrada" del sitio? Se mira antes de
        #    cachear y antes de calcular candidatas: si se guardara, la
        #    siguiente pasada la serviría desde la caché como si fuera buena.
        marca = _marca_pagina_inexistente(texto, politica)
        if marca is not None:
            raise TextoNoExtraible(
                f"La página {url} parece una página de \"no encontrada\" "
                f"(su texto empieza por la marca {marca!r}); no se entrega al "
                "modelo ni se cachea"
            )

        truncado = texto[: politica.max_caracteres_por_pagina]
        # 8. Páginas candidatas. Se calculan aquí y no más tarde porque
        #    necesitan el HTML: en el texto extraído los enlaces ya no están.
        candidatas = _paginas_candidatas(
            respuesta.text, url, conexion=conexion, politica=politica
        )
        _guardar_cache(conexion, url, respuesta, truncado, momento, candidatas)

        return Lectura(
            url=url,
            texto=truncado,
            http_status=int(respuesta.status_code),
            content_type=respuesta.headers.get("content-type"),
            bytes=len(respuesta.content),
            desde_cache=False,
            paginas_candidatas=candidatas,
        )
    finally:
        if cliente_propio:
            cliente_http.close()


def _cliente_por_defecto(
    politica: Politica, *, dominios_empresa: frozenset[str]
) -> httpx.Client:
    """Crea el cliente HTTP con nuestro UA y con la allowlist vigilada.

    El hook de petición se ejecuta en cada salto, incluidas las redirecciones:
    si una página redirige a un dominio no permitido, se aborta *antes* de
    pedirlo. Así la allowlist no se puede saltar con un 302.
    """

    def vigilar_allowlist(peticion: httpx.Request) -> None:
        if not dominio_permitido(
            str(peticion.url),
            permitidos=politica.dominios_permitidos,
            prohibidos=politica.dominios_prohibidos,
            dominios_empresa=dominios_empresa,
        ):
            raise UrlNoPermitida(
                f"La descarga de {peticion.url} sale de la allowlist de "
                "config/fuentes.yaml; se aborta antes de la petición"
            )

    return crear_cliente_http(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
        event_hooks={"request": [vigilar_allowlist]},
    )


def _pedir_con_reintentos(
    cliente: httpx.Client,
    url: str,
    *,
    politica: Politica,
    esperar: Callable[[float], None],
) -> httpx.Response:
    """Hace el GET y reintenta solo en 429, 5xx y timeout (S4).

    Devuelve la respuesta cuando el estado no es reintentable (por ejemplo un
    404, que se decide arriba sin volver a pedirlo). Si se agotan los intentos,
    lanza `DescargaFallida` diciendo cuántos se hicieron y qué pasó.
    """
    intentos = politica.reintentos + 1
    ultimo_problema = "sin respuesta"

    for intento in range(intentos):
        try:
            respuesta = cliente.get(url)
        except httpx.TimeoutException:
            ultimo_problema = "tiempo de espera agotado"
        except httpx.HTTPError as exc:
            # Error de red que no es timeout: no se reintenta (S4).
            raise DescargaFallida(
                f"No se pudo descargar {url}: {exc.__class__.__name__}: {exc}"
            ) from exc
        else:
            if respuesta.status_code == 429 or 500 <= respuesta.status_code <= 599:
                ultimo_problema = f"HTTP {respuesta.status_code}"
            else:
                return respuesta

        if intento < intentos - 1:
            esperar(_backoff(politica, intento))

    raise DescargaFallida(
        f"No se pudo descargar {url} tras {intentos} intentos "
        f"({politica.reintentos} reintentos): {ultimo_problema}"
    )


def _backoff(politica: Politica, intento: int) -> float:
    """Segundos de espera antes del reintento número `intento` (0-based)."""
    if not politica.backoff_seg:
        return 0.0
    return float(politica.backoff_seg[min(intento, len(politica.backoff_seg) - 1)])


def _es_pdf(respuesta: httpx.Response, url_final: str) -> bool:
    """Detecta respuestas PDF por `Content-Type`, extensión o firma `%PDF`."""
    content_type = (respuesta.headers.get("content-type") or "").lower()
    if "application/pdf" in content_type:
        return True
    if urlsplit(url_final).path.lower().endswith(".pdf"):
        return True
    return respuesta.content[:5] == b"%PDF-"


def _extraer_texto_pdf(contenido: bytes, url: str, *, max_paginas: int = 25) -> str:
    """Extrae texto legible de un PDF oficial usando `pypdf` (ya en dependencias).

    Si el PDF está escaneado, cifrado o corrupto devuelve `""` para que
    `leer_url` lance `TextoNoExtraible` en vez de entregar binario al modelo.
    """
    try:
        from pypdf import PdfReader

        lector = PdfReader(io.BytesIO(contenido))
        if getattr(lector, "is_encrypted", False):
            return ""
        partes: list[str] = []
        for pagina in lector.pages[:max_paginas]:
            trozo = (pagina.extract_text() or "").strip()
            if trozo:
                partes.append(trozo)
        texto = "\n\n".join(partes).strip()
    except Exception:  # noqa: BLE001 - PDF roto o no legible: se trata como no extraíble
        return ""
    if len(texto) < 50:
        return ""
    return texto


def _marca_pagina_inexistente(texto: str, politica: Politica) -> str | None:
    """Devuelve la marca de "no encontrada" que abre `texto`, o `None` (S6).

    Solo se mira `VENTANA_MARCADORES_CARACTERES` al principio del texto, y la
    comparación es en minúsculas y sin tildes, igual que `clave_zona`: una
    marca escrita en el archivo sin tilde tiene que casar con el texto que sí
    la lleva. Las marcas salen de `config/fuentes.yaml`; aquí no hay ninguna
    escrita a mano, porque cada sitio escribe su "no encontrada" a su manera.
    """
    if len(texto.strip()) >= 1500:
        return None
    ventana = sin_acentos(texto[:VENTANA_MARCADORES_CARACTERES]).lower()
    for marca in politica.marcadores_pagina_inexistente:
        normalizada = sin_acentos(marca).lower()
        if normalizada and normalizada in ventana:
            return marca
    return None


def _paginas_candidatas(
    html: str, url: str, *, conexion: sqlite3.Connection, politica: Politica
) -> tuple[str, ...]:
    """Páginas de "quiénes somos" o empleo del sitio, si `url` es su raíz.

    Combina las dos vías de descubrimiento: los enlaces de la portada y las
    líneas `Sitemap:` del `robots.txt` que ya se leyó para decidir. La segunda
    es la que funciona cuando el menú se pinta con JavaScript y no hay enlaces.
    """
    if robots.ruta_con_query(url) != "/":
        return ()

    maximo = politica.max_paginas_candidatas
    if maximo <= 0:
        return ()

    encontradas = paginas_candidatas(html, url, maximo=maximo)
    cacheado = robots.contenido_cacheado(conexion, url)
    if cacheado:
        for candidata in urls_del_sitemap(cacheado, url, maximo=maximo):
            if candidata not in encontradas:
                encontradas.append(candidata)
    return tuple(encontradas[:maximo])


def _leer_cache(
    conexion: sqlite3.Connection, url: str, momento: datetime, dias: int
) -> Lectura | None:
    """Devuelve la lectura cacheada si sigue vigente, o `None`."""
    fila = conexion.execute(
        "SELECT descargado_en, http_status, content_type, texto, bytes,"
        " paginas_candidatas FROM cache_paginas WHERE url = ?",
        (url,),
    ).fetchone()

    if fila is None or fila["texto"] is None:
        return None
    if not vigente(fila["descargado_en"], momento, timedelta(days=dias)):
        return None

    return Lectura(
        url=url,
        texto=fila["texto"],
        http_status=int(fila["http_status"]),
        content_type=fila["content_type"],
        bytes=fila["bytes"],
        desde_cache=True,
        paginas_candidatas=tuple(json.loads(fila["paginas_candidatas"] or "[]")),
    )


def _guardar_cache(
    conexion: sqlite3.Connection,
    url: str,
    respuesta: httpx.Response,
    texto: str,
    momento: datetime,
    candidatas: tuple[str, ...] = (),
) -> None:
    """Guarda la página descargada en `cache_paginas`."""
    conexion.execute(
        "INSERT OR REPLACE INTO cache_paginas"
        " (url, descargado_en, http_status, content_type, texto, bytes,"
        " paginas_candidatas)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            url,
            marca(momento),
            int(respuesta.status_code),
            respuesta.headers.get("content-type"),
            texto,
            len(respuesta.content),
            json.dumps(list(candidatas)) if candidatas else None,
        ),
    )
    conexion.commit()
