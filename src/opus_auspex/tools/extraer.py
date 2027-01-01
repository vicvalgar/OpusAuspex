"""Extracción de texto de una página, también si se renderiza en el cliente.

El problema, medido en el spike de la Fase 0.5: las portadas de Indra (552 KB),
Izertis (198 KB) y Ayesa (216 KB) devolvían entre 478 y 1.974 caracteres de
texto. Son sitios renderizados en el cliente: el contenido viaja dentro de JSON
embebido (`__NEXT_DATA__`, `window.__NUXT__`, JSON-LD) o se pide después con
JavaScript, así que `trafilatura` solo ve el menú y el aviso de cookies.

Este módulo combina seis fuentes y **elige una**, nunca las concatena: mezclar
el menú con el JSON-LD produce un texto peor para el modelo que cualquiera de
los dos por separado.

Fuentes, en orden de preferencia para el desempate:

1. `trafilatura` sobre el HTML completo (lo que ya se usaba).
2. JSON-LD: `<script type="application/ld+json">`, aplanado a líneas
   `clave: valor`.
3. Estado embebido de la aplicación: `<script id="__NEXT_DATA__">`,
   `window.__NUXT__`, `window.__INITIAL_STATE__`, `window.__APOLLO_STATE__`,
   aplanado igual.
4. *Flight* del App Router de Next.js: las llamadas
   `self.__next_f.push([1,"<cadena escapada>"])` que llevan el árbol de datos
   de la página. De ahí solo se quedan los fragmentos que parecen prosa.
5. Metadatos: `<meta name="description">`, `og:description`, `og:site_name` y
   `<title>`.
6. Respaldo con `html.parser`: el texto visible completo.

El *flight* va detrás de `trafilatura`, del JSON-LD y del estado embebido a
propósito: como gana la fuente más larga, solo se impone cuando aporta más
texto que las tres, que es justo lo que pasa en las portadas que no renderizan
nada en el servidor (Indra: 1.965 caracteres de `trafilatura` frente a más de
5.000 del *flight*). En una página normal `trafilatura` ya es más largo y el
*flight* ni se mira. El JSON-LD y el estado embebido van delante porque, con
tamaño parecido, son más densos y más fiables que la prosa del *flight*.

Regla de elección
-----------------
Se calculan todas las fuentes, se descartan las que no llegan a
`MINIMO_CARACTERES` (un fragmento suelto no es contenido de página) y se
devuelve **la más larga**; en caso de empate gana la que está antes en la lista
de arriba. Si ninguna llega al mínimo se devuelve la cadena vacía, para que el
llamante decida (en `leer_url` eso es un `TextoNoExtraible`).

El respaldo con `html.parser` es la **excepción** a "gana la más larga": solo
entra cuando ninguna otra fuente llega al mínimo. Si compitiera por longitud
ganaría casi siempre, porque incluye navegación, migas de pan y pies de página,
y volveríamos al texto malo que este módulo existe para evitar.
"""

from __future__ import annotations

import html as html_mod
import json
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

_RE_ESQUEMA_URL = re.compile(r"^[a-z][a-z0-9+.\-]*:", re.IGNORECASE)

__all__ = ["CLAVES_TECNICAS", "MINIMO_CARACTERES", "extraer_texto"]

#: Por debajo de esto no hay contenido de página, sino un fragmento: una
#: descripción de `meta` útil ronda los 120-160 caracteres y un párrafo de
#: "quiénes somos" pasa de 300. Con menos, es preferible devolver vacío antes
#: que mandar al modelo un menú disfrazado de contenido.
MINIMO_CARACTERES = 100

#: Claves que no aportan texto: identificadores, enlaces y andamiaje del propio
#: esquema. `@context` y `@id` son boilerplate de schema.org; `@type` se
#: conserva porque dice qué entidad es (Organization, JobPosting...).
CLAVES_TECNICAS = frozenset(
    {
        "id",
        "type",
        "href",
        "src",
        "classname",
        "slug",
        "key",
        "@context",
        "@id",
        # Andamiaje típico de Next.js / Nuxt / Apollo / configuración SPA
        "buildid",
        "runtimeconfig",
        "publicruntimeconfig",
        "serverruntimeconfig",
        "serverrendered",
        "pinia",
        "translations",
        "assetprefix",
        "nextexport",
        "autoexport",
        "scriptloader",
        "dynamicids",
        "appgip",
        "gssp",
        "gsp",
        "isr",
        "once",
        "path",
        "query",
        "algoliaappid",
        "algoliacustomhost",
        "algoliaapikey",
        "recaptcha",
        "sentry",
        "gtm",
    }
)

#: Patrones de claves o valores de configuración técnica que no deben colarse
#: desde `__NEXT_DATA__` / `__NUXT_DATA__`.
_PATRON_CLAVE_TECNICA = re.compile(
    r"(?:^[$_/]|/api/|runtimeconfig|buildid|serverrendered|pinia|webpack|sentry|recaptcha|algolia|csrf|azureedge|cloudfront|googletagmanager)",
    re.IGNORECASE,
)

#: Porcentaje mínimo de líneas con prosa real para aceptar un estado embebido.
_MIN_PROPORCION_PROSA_ESTADO = 0.25

#: `id` de los `<script>` que llevan el estado de la aplicación en JSON.
IDS_ESTADO = frozenset(
    {"__NEXT_DATA__", "__NUXT_DATA__", "__INITIAL_STATE__", "__APOLLO_STATE__"}
)

#: Marcas de estado embebido en JavaScript (`window.__NUXT__ = ...`).
MARCAS_ESTADO = (
    "window.__NUXT__",
    "window.__INITIAL_STATE__",
    "window.__APOLLO_STATE__",
)

#: Niveles de anidamiento que se aplanan. Dos bastan: `props.pageProps` de Next
#: y `address.addressLocality` de JSON-LD caben; lo más profundo suele ser
#: ruido de configuración.
MAX_PROFUNDIDAD = 2

#: Llamada con la que el App Router de Next.js empuja una parte del *flight*:
#: `self.__next_f.push([1,"<cadena escapada>"])`. El segundo argumento es un
#: literal JSON, así que se desescapa con `json.loads`.
PATRON_LLAMADA_FLIGHT = re.compile(
    r"(?:self\.)?__next_f\.push\(\s*\[\s*\d+\s*,\s*(\"(?:[^\"\\]|\\.)*\")",
    re.DOTALL,
)

#: Cabecera de cada fila del *flight*: el identificador hexadecimal y `:`.
PATRON_FILA_FLIGHT = re.compile(r"^[0-9a-fA-F]+:")

#: Trozo de texto largo del *flight*: `T<longitud en bytes>,`. La longitud es la
#: única forma fiable de saber dónde acaba el trozo, porque el resto de la fila
#: puede traer más datos pegados y dentro del trozo hay etiquetas HTML.
PATRON_TROZO_FLIGHT = re.compile(r"^T([0-9a-fA-F]+),")

#: Bloques que no son texto: su contenido tampoco lo es.
PATRON_BLOQUE_OCULTO = re.compile(
    r"<(script|style)\b[^>]*>.*?</\1\s*>", re.DOTALL | re.IGNORECASE
)

#: Etiqueta HTML suelta: los trozos de marcado del *flight* son HTML de verdad.
PATRON_ETIQUETA = re.compile(r"<[^>]*>")

#: Marca de que un trozo es marcado y no un árbol de datos.
PATRON_MARCADO = re.compile(r"<[a-zA-Z!/][^>]*>")

#: Pares `"clave":"valor"` del árbol de React que viaja en el *flight*. Con
#: ellos se descarta el andamiaje por el nombre de la clave, que es más fiable
#: que adivinarlo por el contenido.
PATRON_PAR_FLIGHT = re.compile(r'"([A-Za-z_$][\w$-]*)"\s*:\s*"((?:[^"\\]|\\.)*)"')

#: Fin de frase: separa los fragmentos de un trozo de marcado sin partir
#: números como `5.457` (no llevan espacio detrás) ni fechas como `04 . 11 .
#: 2026` (el trozo siguiente empieza por dígito).
PATRON_FIN_FRASE = re.compile(r"(?<=[.!?])\s+(?=[^\d\s])")

#: Señales de andamiaje: rutas y URLs (`/`, `\`), clases CSS (BEM usa `--` y
#: `__`), nombres de ficheros, código (`{}`, `;`, `=`, `@`) y hashes. Las
#: comillas no cuentan: una frase entrecomillada es prosa perfectamente buena.
PATRON_NO_PROSA = re.compile(r"--|__|\.js\b|\.css\b|/|\\|\{|\}|;|=|@|\||[0-9a-f]{16,}")

#: Un fragmento más corto que esto no es contenido, es una etiqueta de menú o
#: un dato suelto: no compensa el ruido que mete en el prompt.
MINIMO_FRAGMENTO = 20

#: Proporción mínima de letras y espacios sobre el total del fragmento. Por
#: debajo, lo que hay son números, signos o un identificador disfrazado.
PROPORCION_LETRAS = 0.80

#: Claves del árbol de React que no aportan texto. `CLAVES_TECNICAS` cubre las
#: del esquema; aquí se añaden las de la interfaz (`className`, `href`, las de
#: accesibilidad), que en el *flight* son la mayor parte del ruido.
CLAVES_TECNICAS_FLIGHT = CLAVES_TECNICAS | frozenset(
    {
        "class",
        "role",
        "rel",
        "target",
        "alt",
        "style",
        "nonce",
        "itemprop",
        "itemtype",
        "iconname",
        "strclass",
        "media",
        "fontfamily",
    }
)


class _Rastreador(HTMLParser):
    """Recoge scripts, metas y título del HTML sin interpretarlos.

    Un solo recorrido para las tres fuentes que no son `trafilatura`: el HTML
    de estas páginas pesa cientos de KB y no conviene parsearlo tres veces.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[tuple[dict[str, str], str]] = []
        self.metas: list[dict[str, str]] = []
        self.titulo: list[str] = []
        self._atributos: dict[str, str] | None = None
        self._datos: list[str] = []
        self._en_titulo = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        atributos = {clave.lower(): (valor or "") for clave, valor in attrs}
        if tag == "script":
            self._atributos = atributos
            self._datos = []
        elif tag == "meta":
            self.metas.append(atributos)
        elif tag == "title":
            self._en_titulo = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._atributos is not None:
            self.scripts.append((self._atributos, "".join(self._datos)))
            self._atributos = None
            self._datos = []
        elif tag == "title":
            self._en_titulo = False

    def handle_data(self, data: str) -> None:
        if self._atributos is not None:
            self._datos.append(data)
        elif self._en_titulo:
            self.titulo.append(data)


class _RecolectorTexto(HTMLParser):
    """Respaldo: junta el texto visible y descarta script/style."""

    ETIQUETAS_IGNORADAS = frozenset({"script", "style", "noscript", "template", "head"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignorando = 0
        self.partes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.ETIQUETAS_IGNORADAS:
            self._ignorando += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self.ETIQUETAS_IGNORADAS and self._ignorando > 0:
            self._ignorando -= 1

    def handle_data(self, data: str) -> None:
        if self._ignorando:
            return
        limpio = " ".join(data.split())
        if limpio:
            self.partes.append(limpio)


def extraer_texto(html: str, url: str) -> str:
    """Devuelve el mejor texto que se pueda sacar de `html`, leído desde `url`.

    Calcula las seis fuentes descritas en el docstring del módulo, descarta las
    que no llegan a `MINIMO_CARACTERES` y devuelve la más larga (en empate, la
    primera de la lista). Si ninguna llega, devuelve `""`.

    `url` es la dirección desde la que se descargó la página: se usa para
    resolver las rutas relativas que aparecen en el JSON embebido y descartarlas
    como enlaces en vez de colarlas como texto.
    """
    rastreador = _rastrear(html)
    candidatos = [
        _con_trafilatura(html),
        _texto_json_ld(rastreador, url),
        _texto_estado_embebido(rastreador, url),
        _texto_flight(rastreador),
        _texto_metadatos(rastreador),
    ]
    validos = [texto for texto in candidatos if len(texto) >= MINIMO_CARACTERES]
    if validos:
        # `max` es estable: con la misma longitud devuelve el primero, que es el
        # de mayor preferencia en la lista.
        return max(validos, key=len)

    respaldo = _texto_basico(html)
    return respaldo if len(respaldo) >= MINIMO_CARACTERES else ""


def _rastrear(html: str) -> _Rastreador:
    """Parsea el HTML con `html.parser` y devuelve lo recogido.

    Un HTML roto no debe tumbar la lectura: nos quedamos con lo ya recogido.
    """
    rastreador = _Rastreador()
    try:
        rastreador.feed(html)
        rastreador.close()
    except Exception:  # noqa: BLE001 - HTML roto: nos quedamos con lo leído
        pass
    return rastreador


def _con_trafilatura(html: str) -> str:
    """Texto principal según `trafilatura`, o `""` si no devuelve nada."""
    try:
        import trafilatura

        texto = trafilatura.extract(html)
    except Exception:  # noqa: BLE001 - trafilatura puede fallar con HTML raro
        return ""
    return (texto or "").strip()


def _texto_json_ld(rastreador: _Rastreador, url: str) -> str:
    """Aplana los bloques `<script type="application/ld+json">`."""
    lineas: list[str] = []
    for atributos, contenido in rastreador.scripts:
        if "ld+json" not in atributos.get("type", "").lower():
            continue
        for objeto in _objetos_json(contenido):
            lineas.extend(_aplanar(objeto, url))
    return _juntar(lineas)


def _texto_estado_embebido(rastreador: _Rastreador, url: str) -> str:
    """Aplana el estado JSON que la aplicación embebe en la página.

    Si el resultado parece un volcado técnico (p. ej. refs de Nuxt 3 `data: 2`,
    `serverRendered: 106`, `buildId: ...`, `runtimeConfig.*`) sin prosa real,
    devuelve `""` para no contaminar la caché ni el contexto del LLM.
    """
    lineas: list[str] = []
    for atributos, contenido in rastreador.scripts:
        if atributos.get("id", "") in IDS_ESTADO:
            datos = _json_de(contenido)
        else:
            datos = _json_de_ventana(contenido)
        if datos is None:
            continue
        lineas.extend(_aplanar(datos, url))
    texto = _juntar(lineas)
    if not texto or _parece_estado_tecnico(texto):
        return ""
    return texto


def _parece_estado_tecnico(texto: str) -> bool:
    """True si el texto aplanado de un estado embebido es ruido de configuración."""
    lineas = [ln.strip() for ln in texto.splitlines() if ln.strip()]
    if not lineas:
        return True
    if len(lineas) >= 3:
        tech_hits = sum(1 for ln in lineas if _PATRON_CLAVE_TECNICA.search(ln.split(":", 1)[0]))
        if tech_hits >= 2:
            return True
    prosa = 0
    for ln in lineas:
        valor = ln.split(":", 1)[1].strip() if ":" in ln else ln
        if " " in valor and len(valor) >= 20 and _proporcion_letras(valor) >= 0.70:
            prosa += 1
    return (prosa / len(lineas)) < _MIN_PROPORCION_PROSA_ESTADO


def _texto_flight(rastreador: _Rastreador) -> str:
    """Prosa del *flight* del App Router de Next.js, o `""` si no hay.

    El *flight* es el árbol de datos de la página serializado en llamadas
    `self.__next_f.push([1,"..."])`. No es JSON ni JSON-LD: es un formato propio
    en el que cada llamada trae una cadena JSON-escapada y, al desescaparlas y
    concatenarlas, se obtiene una lista de filas `id:contenido`. De ahí solo
    interesa la prosa: los trozos de marcado ya convertidos a texto y los
    valores de texto del árbol de React.
    """
    fragmentos: list[str] = []
    for atributos, contenido in rastreador.scripts:
        if atributos.get("src") or "__next_f" not in contenido:
            continue
        fragmentos.extend(_fragmentos_flight(contenido))
    return _juntar(_solo_prosa(fragmentos))


def _fragmentos_flight(contenido: str) -> list[str]:
    """Desescapa las llamadas de un `<script>` y devuelve sus fragmentos."""
    texto = "".join(_desescapar_llamadas(contenido))
    fragmentos: list[str] = []
    for fila in texto.split("\n"):
        fragmentos.extend(_fragmentos_de_fila(fila))
    return fragmentos


def _desescapar_llamadas(contenido: str) -> list[str]:
    """Devuelve el texto de cada llamada `__next_f.push`, ya desescapado.

    Las cadenas llevan comillas escapadas, `\\n` y `\\u00f1`, así que se
    desescapan con `json.loads`. Una llamada rota se salta: perder una parte
    del *flight* es mejor que quedarse sin ninguna.
    """
    partes: list[str] = []
    for coincidencia in PATRON_LLAMADA_FLIGHT.finditer(contenido):
        try:
            partes.append(json.loads(coincidencia.group(1)))
        except (json.JSONDecodeError, TypeError):
            continue
    return partes


def _fragmentos_de_fila(fila: str) -> list[str]:
    """Fragmentos de una fila del *flight*.

    Una fila es `id:contenido`. El contenido puede ser un trozo de marcado
    (`T<bytes>,<html>`), un trozo del árbol de React (`[["$","a",...]]`) o
    andamiaje (`I[39756,["...js"],"default"]`). Tras un trozo de marcado puede
    venir otra fila pegada sin salto de línea, así que se sigue recorriendo el
    resto en vez de darlo por terminado.
    """
    resto = PATRON_FILA_FLIGHT.sub("", fila, count=1)
    fragmentos: list[str] = []
    while resto:
        trozo = PATRON_TROZO_FLIGHT.match(resto)
        if trozo is not None:
            cuerpo = resto[trozo.end() :]
            marcado = _cortar_bytes(cuerpo, int(trozo.group(1), 16))
            if PATRON_MARCADO.search(marcado):
                fragmentos.extend(_texto_de_marcado(marcado))
            siguiente = PATRON_FILA_FLIGHT.sub("", cuerpo[len(marcado) :], count=1)
            if len(siguiente) >= len(resto):
                # Sin avance no hay nada más que leer: mejor parar que dar
                # vueltas sobre la misma fila.
                break
            resto = siguiente
            continue
        if PATRON_MARCADO.search(resto):
            fragmentos.extend(_texto_de_marcado(resto))
        else:
            fragmentos.extend(_valores_flight(resto))
        break
    return fragmentos


def _cortar_bytes(texto: str, longitud: int) -> str:
    """Corta `texto` a `longitud` bytes UTF-8, como marca el protocolo."""
    return texto.encode("utf-8")[:longitud].decode("utf-8", errors="ignore")


def _texto_de_marcado(marcado: str) -> list[str]:
    """Convierte un trozo de marcado en fragmentos de texto visible.

    Se quitan los bloques que no son texto y las etiquetas, y se separa por fin
    de frase para que un fragmento con basura no arrastre a los demás. Los
    nodos cortos no se pierden: al no cortar por etiqueta, `Profesionales`,
    `2025` y `>62.000` quedan en la misma frase que su contexto.
    """
    sin_bloques = PATRON_BLOQUE_OCULTO.sub(" ", marcado)
    texto = PATRON_ETIQUETA.sub(" ", sin_bloques)
    texto = " ".join(html_mod.unescape(texto).split())
    if not texto:
        return []
    return PATRON_FIN_FRASE.split(texto)


def _valores_flight(fragmento: str) -> list[str]:
    """Valores de texto del árbol de React, sin las claves de andamiaje."""
    valores: list[str] = []
    for coincidencia in PATRON_PAR_FLIGHT.finditer(fragmento):
        if _es_clave_tecnica_flight(coincidencia.group(1)):
            continue
        try:
            valores.append(json.loads(f'"{coincidencia.group(2)}"'))
        except json.JSONDecodeError:
            continue
    return valores


def _es_clave_tecnica_flight(clave: str) -> bool:
    """True si la clave del árbol de React es andamiaje y no contenido."""
    minuscula = clave.lower()
    return minuscula in CLAVES_TECNICAS_FLIGHT or minuscula.startswith(
        ("data-", "aria-", "_")
    )


def _solo_prosa(fragmentos: list[str]) -> list[str]:
    """Deja los fragmentos que se leen como prosa y descarta el andamiaje.

    Un fragmento vale si tiene un tamaño mínimo, lleva al menos un espacio (una
    palabra suelta no es contenido), la proporción de letras es alta y no tiene
    señales de ruta, hash, clase CSS, nombre de módulo o URL.
    """
    salida: list[str] = []
    for fragmento in fragmentos:
        limpio = " ".join(fragmento.split())
        if len(limpio) < MINIMO_FRAGMENTO or " " not in limpio:
            continue
        if _proporcion_letras(limpio) < PROPORCION_LETRAS:
            continue
        if PATRON_NO_PROSA.search(limpio):
            continue
        salida.append(limpio)
    return salida


def _proporcion_letras(texto: str) -> float:
    """Proporción de letras y espacios sobre el total del texto."""
    if not texto:
        return 0.0
    letras = sum(1 for caracter in texto if caracter.isalpha() or caracter.isspace())
    return letras / len(texto)


def _texto_metadatos(rastreador: _Rastreador) -> str:
    """Junta descripción, `og:description`, `og:site_name` y título."""
    lineas: list[str] = []
    for atributos in rastreador.metas:
        nombre = (atributos.get("name") or atributos.get("property") or "").lower()
        contenido = " ".join((atributos.get("content") or "").split())
        if not contenido:
            continue
        if nombre == "description":
            lineas.append(f"descripcion: {contenido}")
        elif nombre == "og:description":
            lineas.append(f"descripcion_og: {contenido}")
        elif nombre == "og:site_name":
            lineas.append(f"sitio: {contenido}")

    titulo = " ".join("".join(rastreador.titulo).split())
    if titulo:
        lineas.append(f"titulo: {titulo}")
    return _juntar(lineas)


def _objetos_json(contenido: str) -> list[Any]:
    """Parsea un bloque JSON y devuelve los objetos de primer nivel.

    Un bloque JSON-LD puede ser un objeto o una lista de objetos; `@graph` se
    despliega aparte para no aplanar el contenedor como si fuera una entidad.
    """
    datos = _json_de(contenido)
    if datos is None:
        return []
    return _desplegar(datos)


def _desplegar(datos: Any) -> list[Any]:
    """Convierte un bloque JSON-LD en la lista de entidades que contiene."""
    if isinstance(datos, list):
        return [elemento for hijo in datos for elemento in _desplegar(hijo)]
    if isinstance(datos, dict) and isinstance(datos.get("@graph"), list):
        resto = {clave: valor for clave, valor in datos.items() if clave != "@graph"}
        return _desplegar(resto) + _desplegar(datos["@graph"])
    return [datos]


def _json_de(contenido: str) -> Any | None:
    """Parsea un texto como JSON; `None` si no lo es."""
    try:
        return json.loads(contenido)
    except (json.JSONDecodeError, TypeError):
        return None


def _json_de_ventana(contenido: str) -> Any | None:
    """Saca el JSON de un script del tipo `window.__NUXT__ = {...}`.

    Nuxt 2 envuelve el estado en una función autoejecutable, que no es JSON: en
    ese caso se devuelve `None` en vez de inventar texto con expresiones
    regulares, porque un texto inventado acabaría citado como fuente.
    """
    if not any(marca in contenido for marca in MARCAS_ESTADO):
        return None

    posiciones = [pos for pos in (contenido.find("{"), contenido.find("[")) if pos >= 0]
    if not posiciones:
        return None
    try:
        datos, _ = json.JSONDecoder().raw_decode(contenido[min(posiciones) :])
    except json.JSONDecodeError:
        return None
    return datos


def _aplanar(
    valor: Any, url: str, *, profundidad: int = 0, prefijo: str = ""
) -> list[str]:
    """Convierte una estructura JSON en líneas `clave: valor`.

    Las claves técnicas se descartan, los valores que son enlaces también, y las
    estructuras más profundas que `MAX_PROFUNDIDAD` se tiran enteras: son
    configuración del sitio, no contenido.
    """
    if profundidad > MAX_PROFUNDIDAD:
        return []

    if isinstance(valor, dict):
        lineas: list[str] = []
        for clave, hijo in valor.items():
            nombre = str(clave)
            if _es_clave_tecnica(nombre):
                continue
            ruta = f"{prefijo}.{nombre}" if prefijo else nombre
            if isinstance(hijo, (dict, list)):
                lineas.extend(
                    _aplanar(hijo, url, profundidad=profundidad + 1, prefijo=ruta)
                )
            else:
                # Las referencias numéricas de hidratación de Nuxt 3 (`data: 2`,
                # `state: 1127`) no son contenido legible.
                if nombre.lower() in {"data", "state", "translations"} and isinstance(hijo, (int, float)):
                    continue
                texto = _valor_legible(hijo, url)
                if texto:
                    lineas.append(f"{ruta}: {texto}")
        return lineas

    if isinstance(valor, list):
        lineas = []
        for elemento in valor:
            lineas.extend(
                _aplanar(elemento, url, profundidad=profundidad + 1, prefijo=prefijo)
            )
        return lineas

    texto = _valor_legible(valor, url)
    return [f"{prefijo}: {texto}"] if texto and prefijo else []


def _es_clave_tecnica(clave: str) -> bool:
    """True si la clave es andamiaje y no contenido."""
    return (
        clave.startswith(("_", "$", "/"))
        or clave.lower() in CLAVES_TECNICAS
        or bool(_PATRON_CLAVE_TECNICA.search(clave))
    )


def _valor_legible(valor: Any, url: str) -> str:
    """Devuelve el valor como texto útil, o `""` si es ruido.

    Se descartan booleanos (no dicen nada en una ficha), cadenas de menos de dos
    caracteres y enlaces: en el prompt, una URL suelta solo ocupa contexto.
    """
    if isinstance(valor, bool):
        return ""
    if isinstance(valor, (int, float)):
        return str(valor)
    if not isinstance(valor, str):
        return ""

    limpio = " ".join(valor.split())
    if len(limpio) < 2 or _es_url(limpio, url):
        return ""
    return limpio


def _es_url(valor: str, url: str) -> bool:
    """Dice si el valor es un enlace y no texto.

    Las rutas relativas se resuelven contra `url` (la página de la que salieron)
    para distinguir un enlace de una palabra: `/es/contacto` es un enlace,
    "Sevilla" no.
    """
    if _RE_ESQUEMA_URL.match(valor):
        return True
    if not valor.startswith(("/", "./", "../")):
        return False
    return bool(urlsplit(urljoin(url, valor)).netloc)


def _juntar(lineas: list[str]) -> str:
    """Une las líneas sin repetir y en orden de aparición."""
    vistas: set[str] = set()
    salida: list[str] = []
    for linea in lineas:
        limpia = linea.strip()
        if limpia and limpia not in vistas:
            vistas.add(limpia)
            salida.append(limpia)
    return "\n".join(salida)


def _texto_basico(html: str) -> str:
    """Texto visible con `html.parser`, sin dependencias externas."""
    recolector = _RecolectorTexto()
    try:
        recolector.feed(html)
        recolector.close()
    except Exception:  # noqa: BLE001 - HTML roto: nos quedamos con lo leído
        pass
    return " ".join(recolector.partes).strip()
