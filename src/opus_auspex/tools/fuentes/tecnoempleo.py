"""Adaptador de Tecnoempleo: el portal español de empleo tecnológico (S8, T10).

Tecnoempleo es la fuente que da volumen de ofertas junior de datos en Sevilla.
Manfred sirve para descubrir empresas, no para encontrar ofertas: de sus 1687
ofertas, 1662 estaban cerradas y solo 3 tenían título de datos (L5, L7, L8).

Contexto legal (no es opcional)
-------------------------------
El `robots.txt` de `www.tecnoempleo.com` permite `/ofertas-trabajo/` para
`User-agent: *` y **bloquea por nombre** a `AnthropicBot`, `Claude`, `ClaudeBot`,
`anthropic-ai`, `Claude-Web` y `GPTBot`. `OpusAuspex` no está en esa lista, así que
nos rige el `*`: decisión del usuario del 2026-11-06. Aquí **no se cambia el
User-Agent ni se disfraza**: sale siempre de `politica.user_agent`. Y como
`robots.txt` se consulta en cada ejecución (`robots.decidir`, con su propia
caché de 24 h), si algún día nos bloquean el código se detiene solo. No se
esquiva.

Estructura real del HTML (medida el 2026-11-06)
-----------------------------------------------
**Listado** (`/ofertas-trabajo/?te=<palabra>&pr=<provincia>&pagina=<n>`):

- Cada oferta es un `<div class="p-3 border rounded mb-3 bg-white">` con un
  `onclick="location.href='<url>'"`. Ese `div` es el corte entre tarjetas.
- Título y URL: `<h3><a href="<url>" class="font-weight-bold text-cyan-700"
  title="<título>">`.
- Empresa: `<a title="Ofertas de Empleo <empresa>" class="text-primary
  link-muted">`.
- Columna derecha (`<div class="col-12 col-lg-3 ...">`) con las líneas separadas
  por `<br>`: fecha (`04/11/2026`, a veces con la insignia `Nueva` o
  `Actualizada`), localidad y modalidad (`Sevilla (Híbrido)`,
  `Almería (Híbrido) y otras`, `100% remoto`, `Almería y otras`), función
  (`Analista`) y salario si lo hay (`27.000€ - 36.000€ b/a`).
- Paginación: enlaces `?te=...&pr=...&pagina=<n>`; 30 ofertas por página y el
  total en `1-30 de <b>130</b> Ofertas de Empleo`.
- El `<select name="pr">` de la propia página trae las 52 provincias con su
  código (`<option value="274">Sevilla</option>`). De ahí sale el código de
  provincia: **no hay tabla de provincias escrita en el código**.

**Ficha** (`/<slug>/<tecnología>/rf-<id>`):

- Un `<script type="application/ld+json">` con un `JobPosting` de schema.org:
  `title`, `description`, `datePosted`, `hiringOrganization.name`,
  `jobLocation.address.addressLocality` y `baseSalary`. Es la fuente principal
  porque es la más estable y la que trae la descripción entera en texto.
- Panel lateral: `<li><span class="float-end"><valor></span> ...
  <span class="d-inline-block px-2"><etiqueta></span></li>`. Etiquetas vistas:
  `Ubicación` (`Sevilla (Híbrido)`, `100% En remoto`, `Almeria - Almería
  (Híbrido)`), `Otras Provincias`, `Funciones`, `Jornada`, `Experiencia`,
  `Tipo contrato` y `Salario`. De aquí salen la modalidad y las sedes
  adicionales, que el JSON-LD no da.

`Fecha límite` y `Duración` **no aparecen** en las fichas medidas (ni en las de
prácticas): se leen si algún día están, y si no, se quedan vacías. No se
inventan.

Las dos fases (S8)
------------------
1. **La lista**: una petición por palabra clave (más las de paginación, con tope
   `MAX_PAGINAS`). Es barata y da título, empresa, localidad, URL, fecha,
   modalidad y salario.
2. **La ficha**: solo para las ofertas cuyo **título pasa el filtro**. Cada
   lectura cuesta una petición y el límite es de 1 por segundo, así que nunca se
   lee la lista entera: se lee lo que puede interesar. El filtro es el mismo
   `clasificar` de `opus_auspex.ofertas.filtro`, sin modelo, y solo se descartan por
   título (`REGLAS_SIN_FICHA`); las reglas de distancia y de fecha no se aplican
   aquí porque la modalidad todavía no se conoce y una oferta remota de Madrid
   no debe descartarse por distancia antes de saber que es remota.

Si una ficha falla, la oferta **no** se pierde: se devuelve con lo que traía la
lista y el motivo del fallo anotado en la clave `ficha_error`.

Por qué no se usa `leer_url`
----------------------------
`leer_url` devuelve el **texto extraído** de la página, no el HTML, y este
adaptador necesita el marcado: sin él no hay URL de oferta ni campos que leer.
Para no perder ningún control de la política, aquí se reutilizan sus mismas
piezas: `dominio_permitido` (allowlist, antes de tocar la red), `robots.decidir`
(`robots.txt` con caché y denegación si no se puede leer), `LimitadorPorDominio`
(1 petición por segundo) y los reintentos con el mismo backoff de la política.
La caché de páginas no se reutiliza a propósito: `cache_paginas.texto` guarda
texto extraído y meter HTML ahí haría que `leer_url` devolviera marcado como si
fuera prosa.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
import time
from collections.abc import Callable, Sequence
from functools import partial
from urllib.parse import urlencode

import httpx

from opus_auspex.config import (
    Criterios,
    ErrorConfiguracion,
    Perfil,
    Politica,
    cargar_criterios,
    cargar_perfil,
)
from opus_auspex.ofertas.filtro import clasificar, leer_fecha
from opus_auspex.tools import robots
from opus_auspex.tools.fuentes import Atribucion, ErrorFuente, FuenteSpec, Oferta
from opus_auspex.tools.http import crear_cliente_http
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import dominio, dominio_permitido

ID = "tecnoempleo"

#: Portal y listado de ofertas. El listado es la URL que permite `robots.txt`.
URL_PORTAL = "https://www.tecnoempleo.com"
URL_LISTA = "https://www.tecnoempleo.com/ofertas-trabajo/"

#: Tope de páginas por palabra clave (30 ofertas por página). Tres páginas son
#: 90 ofertas por búsqueda: suficiente para el perfil y lejos de recorrer el
#: portal entero. Es una constante del módulo porque `config/fuentes.yaml` no
#: tiene un campo para esto y esta tarea no puede tocarlo.
MAX_PAGINAS = 3

#: Reglas de `clasificar` que descartan una oferta **solo por su título**. Son
#: las únicas que deciden si se lee la ficha: la distancia y la fecha límite no
#: se pueden juzgar antes de leerla, porque la modalidad todavía no se conoce.
REGLAS_SIN_FICHA = frozenset(
    {"sin_titulo", "titulo_descartado", "seniority", "sin_relacion", "fuera_de_alcance"}
)

#: Palabras que deciden la modalidad, en orden. El orden importa: "Híbrido (2
#: días en remoto)" es Híbrido y no Remoto. Son el vocabulario del portal
#: ("100% remoto", "Sevilla (Híbrido)", "(Presencial)"), no un criterio del
#: perfil: aquí no hay umbrales.
MODALIDADES = (
    ("extranjero", "Extranjero"),
    ("hibrido", "Híbrido"),
    ("hybrid", "Híbrido"),
    ("mixto", "Híbrido"),
    ("remoto", "Remoto"),
    ("teletrabajo", "Remoto"),
    ("remote", "Remoto"),
    ("presencial", "Presencial"),
    ("onsite", "Presencial"),
)

#: Etiquetas del panel de la ficha que se traducen a un campo normalizado.
ETIQUETAS_FICHA = {
    "otras provincias": "ubicaciones_adicionales",
    "salario": "salario_texto",
    "fecha limite": "fecha_limite",
    "fin de plazo": "fecha_limite",
    "duracion": "duracion_texto",
}

#: Corte entre tarjetas del listado: el `div` que envuelve cada oferta.
TARJETA = '<div class="p-3 border rounded mb-3 bg-white"'

RE_TITULO = re.compile(
    r'<a href="([^"]+)"[^>]*class="font-weight-bold text-cyan-700"[^>]*>(.*?)</a>',
    re.S,
)
RE_EMPRESA_ATRIBUTO = re.compile(r'<a title="Ofertas de Empleo ([^"]*)"')
RE_EMPRESA_TEXTO = re.compile(
    r'<a[^>]*class="text-primary link-muted"[^>]*>(.*?)</a>', re.S
)
RE_COLUMNA_DERECHA = re.compile(
    r'<div class="col-12 col-lg-3[^"]*"[^>]*>(.*?)</div>', re.S
)
RE_FECHA = re.compile(r"\b(\d{2}/\d{2}/\d{4})\b")
RE_SELECT_PROVINCIAS = re.compile(r'<select[^>]*name="pr"[^>]*>(.*?)</select>', re.S)
RE_OPCION_PROVINCIA = re.compile(r'<option value="(\d+)"[^>]*>\s*([^<]+?)\s*</option>')
RE_PARES_FICHA = re.compile(
    r'<span class="float-end">\s*(.*?)\s*</span>.*?'
    r'<span class="d-inline-block px-2">\s*([^<]+?)\s*</span>',
    re.S,
)
RE_JSON_LD = re.compile(
    r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', re.S
)


def run(
    *,
    politica: Politica,
    conexion: sqlite3.Connection | None = None,
    palabras: Sequence[str] = (),
    ubicacion: str | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
    max_paginas: int = MAX_PAGINAS,
) -> list[Oferta]:
    """Consulta Tecnoempleo en dos fases y devuelve ofertas normalizadas.

    `palabras` son las búsquedas del portal (`te`): una petición por palabra, más
    las de paginación hasta `max_paginas`. Sin palabras se recorre el listado
    general. `ubicacion` se traduce al código de provincia del propio portal
    (`pr`) leyendo su `<select name="pr">`; si no casa con ninguna provincia, se
    busca sin `pr` y se filtra por localidad en código.

    `conexion` es obligatoria: sin ella no se puede comprobar `robots.txt` ni
    respetar su caché, y sin esa comprobación no se descarga nada.
    """
    if conexion is None:
        raise ErrorFuente(
            f"La fuente {ID!r} necesita conexión a la base: sin ella no puede "
            "comprobar robots.txt, y sin esa comprobación no se descarga nada"
        )

    try:
        perfil = cargar_perfil()
        criterios = cargar_criterios()
    except ErrorConfiguracion as exc:
        raise ErrorFuente(
            f"La fuente {ID!r} necesita el perfil y los criterios del filtro para "
            f"decidir qué fichas merece la pena leer: {exc}"
        ) from exc

    cliente_propio = cliente is None
    cliente_http = cliente or crear_cliente_http(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
    )
    limitador = limitador or limitador_desde_politica(politica, esperar=esperar)
    descargar = partial(
        _descargar_html,
        politica=politica,
        conexion=conexion,
        cliente=cliente_http,
        limitador=limitador,
        esperar=esperar,
    )

    try:
        consultas = _terminos(palabras)
        # La portada se pide una sola vez y sirve para dos cosas: sacar el código
        # de provincia de la localidad buscada y, si no hay palabra clave ni
        # provincia, ser la primera página del listado general.
        portada = descargar(URL_LISTA) if (ubicacion or not consultas) else None
        provincia = _codigo_provincia(portada or "", ubicacion) if ubicacion else ""
        primera = portada if (not provincia and not consultas) else None

        de_lista = _ofertas_de_lista(
            palabras,
            provincia=provincia,
            descargar=descargar,
            max_paginas=max_paginas,
            portada=primera,
        )
        if ubicacion and not provincia:
            de_lista = [
                oferta
                for oferta in de_lista
                if _casa_ubicacion(oferta["ubicacion"], ubicacion)
            ]

        return _completar_fichas(
            _sin_repetir(de_lista),
            descargar=descargar,
            perfil=perfil,
            criterios=criterios,
        )
    finally:
        if cliente_propio:
            cliente_http.close()


# --- Fase 1: la lista -------------------------------------------------------


def _terminos(palabras: Sequence[str]) -> list[str]:
    """Palabras clave limpias; si no hay ninguna, una búsqueda vacía."""
    return [palabra.strip() for palabra in palabras if palabra.strip()]


def _ofertas_de_lista(
    palabras: Sequence[str],
    *,
    provincia: str,
    descargar: Callable[[str], str],
    max_paginas: int,
    portada: str | None,
) -> list[Oferta]:
    """Recorre una búsqueda por palabra clave, con paginación acotada.

    Si una página de más falla, se deja de paginar y se conserva lo ya leído: una
    página de menos no tira la fuente. Si falla la primera página de la primera
    búsqueda, no hay nada que devolver y el error sube.
    """
    ofertas: list[Oferta] = []
    for palabra in _terminos(palabras) or [""]:
        try:
            ofertas.extend(
                _ofertas_de_consulta(
                    palabra,
                    provincia=provincia,
                    descargar=descargar,
                    max_paginas=max_paginas,
                    portada=portada,
                )
            )
        except ErrorFuente:
            if not ofertas:
                raise
            break
    return ofertas


def _ofertas_de_consulta(
    palabra: str,
    *,
    provincia: str,
    descargar: Callable[[str], str],
    max_paginas: int,
    portada: str | None,
) -> list[Oferta]:
    """Ofertas de una palabra clave, página a página, hasta el tope."""
    ofertas: list[Oferta] = []
    for pagina in range(1, max_paginas + 1):
        if pagina == 1 and portada is not None:
            html_pagina = portada
        else:
            try:
                html_pagina = descargar(_url_de_busqueda(palabra, provincia, pagina))
            except ErrorFuente:
                if pagina == 1:
                    raise
                break

        nuevas = _ofertas_de_pagina(html_pagina)
        if not nuevas:
            break
        ofertas.extend(nuevas)
    return ofertas


def _url_de_busqueda(palabra: str, provincia: str, pagina: int) -> str:
    """URL del listado con la palabra, la provincia y la página pedidas."""
    parametros: list[tuple[str, str]] = []
    if palabra:
        parametros.append(("te", palabra))
    if provincia:
        parametros.append(("pr", provincia))
    if pagina > 1:
        parametros.append(("pagina", str(pagina)))
    if not parametros:
        return URL_LISTA
    return f"{URL_LISTA}?{urlencode(parametros)}"


def _codigo_provincia(html_pagina: str, ubicacion: str) -> str:
    """Código de provincia del `<select name="pr">` para esa localidad.

    La tabla de provincias no se escribe en el código: sale del propio portal. Si
    la localidad no casa con ninguna provincia se devuelve cadena vacía y quien
    llama busca sin `pr`, filtrando por localidad.
    """
    buscada = _clave(ubicacion)
    if not buscada:
        return ""

    opciones = RE_SELECT_PROVINCIAS.search(html_pagina)
    if opciones is None:
        return ""
    provincias = [
        (codigo, _clave(nombre))
        for codigo, nombre in RE_OPCION_PROVINCIA.findall(opciones.group(1))
    ]

    for codigo, nombre in provincias:
        if nombre == buscada:
            return codigo
    for codigo, nombre in provincias:
        if nombre and (buscada in nombre or nombre in buscada):
            return codigo
    return ""


def _ofertas_de_pagina(html_pagina: str) -> list[Oferta]:
    """Ofertas de una página del listado, una por tarjeta."""
    return [
        oferta
        for bloque in html_pagina.split(TARJETA)[1:]
        if (oferta := _oferta_de_tarjeta(bloque)) is not None
    ]


def _oferta_de_tarjeta(bloque: str) -> Oferta | None:
    """Oferta de una tarjeta del listado, o `None` si no se puede identificar.

    Sin título o sin URL la tarjeta se descarta: son los dos datos sin los que no
    se puede ni abrir ni clasificar la oferta, y no se rellenan con suposiciones.
    """
    encontrado = RE_TITULO.search(bloque)
    if encontrado is None:
        return None

    url = html.unescape(encontrado.group(1)).strip()
    titulo = _limpiar(encontrado.group(2))
    if not url or not titulo:
        return None

    fecha, localidad, modalidad, salario = _columna_derecha(bloque)
    return {
        "titulo": titulo,
        "empresa": _empresa_de_tarjeta(bloque),
        "ubicacion": localidad,
        "ubicaciones_adicionales": "",
        "modalidad": modalidad,
        "url": url,
        "fecha_publicacion": _fecha_iso(fecha),
        "descripcion": "",
        "salario_texto": salario,
        "fecha_limite": "",
        "duracion_texto": "",
        "fuente": ID,
    }


def _empresa_de_tarjeta(bloque: str) -> str:
    """Empresa de la tarjeta: el nombre del atributo `title` o el del enlace."""
    atributo = RE_EMPRESA_ATRIBUTO.search(bloque)
    if atributo is not None:
        nombre = _limpiar(atributo.group(1))
        if nombre:
            return nombre

    texto = RE_EMPRESA_TEXTO.search(bloque)
    return _limpiar(texto.group(1)) if texto is not None else ""


def _columna_derecha(bloque: str) -> tuple[str, str, str, str]:
    """Fecha, localidad, modalidad y salario de la columna derecha de la tarjeta.

    Las líneas llegan separadas por `<br>` y en este orden: fecha (con la
    insignia `Nueva` o `Actualizada` pegada), localidad y modalidad, función y,
    si la hay, salario. El salario se reconoce por el euro y no por su posición,
    así que una tarjeta sin función no se lo come como si fuera una localidad.
    """
    columna = RE_COLUMNA_DERECHA.search(bloque)
    if columna is None:
        return "", "", "", ""

    lineas = [
        linea
        for linea in (_limpiar(trozo) for trozo in columna.group(1).split("<br>"))
        if linea
    ]

    fecha = ""
    salario = ""
    resto: list[str] = []
    for linea in lineas:
        encontrada = RE_FECHA.search(linea)
        if not fecha and encontrada is not None:
            fecha = encontrada.group(1)
            continue
        if not salario and "€" in linea:
            salario = linea
            continue
        resto.append(linea)

    if not resto:
        return fecha, "", "", salario
    localidad, modalidad = _localidad_y_modalidad(resto[0])
    return fecha, localidad, modalidad, salario


def _fecha_iso(texto: str) -> str:
    """Fecha del portal (`04/11/2026`) en ISO, que es como la guarda la tabla.

    La ficha da la fecha en ISO (`datePosted`) y la lista en formato español; sin
    esta conversión la misma oferta tendría dos formatos según si se leyó su
    ficha o no. Si la fecha no se entiende se devuelve tal cual: ilegible no es
    lo mismo que inventada.
    """
    fecha = leer_fecha(texto)
    return fecha.isoformat() if fecha is not None else texto


def _localidad_y_modalidad(texto: str) -> tuple[str, str]:
    """Separa la localidad de la modalidad en una línea del portal.

    `Sevilla (Híbrido)` es Sevilla e Híbrido, `Almería (Híbrido) y otras` es
    Almería e Híbrido (las otras sedes no se nombran aquí) y `100% remoto` no es
    una localidad: es una modalidad sin sede. Sin modalidad en el texto, la
    cadena va vacía: es «no se sabe», no un valor neutro.
    """
    modalidad = _modalidad(texto)
    sin_parentesis = re.sub(r"\([^)]*\)", " ", texto)
    sin_otras = re.sub(r"\by\s+otras?\b", " ", sin_parentesis)
    localidad = " ".join(sin_otras.split())
    if _modalidad(localidad):
        return "", modalidad
    return localidad, modalidad


def _sin_repetir(ofertas: Sequence[Oferta]) -> list[Oferta]:
    """Quita las ofertas repetidas por URL, que es UNIQUE en `ofertas`.

    Dos palabras clave pueden devolver la misma oferta, y una oferta puede salir
    en dos páginas si el portal la reordena. Se queda la primera.
    """
    vistas: set[str] = set()
    unicas: list[Oferta] = []
    for oferta in ofertas:
        if oferta["url"] in vistas:
            continue
        vistas.add(oferta["url"])
        unicas.append(oferta)
    return unicas


def _casa_ubicacion(ubicacion_oferta: str, buscada: str) -> bool:
    """La localidad de la oferta contiene la buscada, sin tildes ni mayúsculas."""
    if not ubicacion_oferta.strip():
        return False
    return _clave(buscada) in _clave(ubicacion_oferta)


# --- Fase 2: la ficha -------------------------------------------------------


def _completar_fichas(
    ofertas: Sequence[Oferta],
    *,
    descargar: Callable[[str], str],
    perfil: Perfil,
    criterios: Criterios,
) -> list[Oferta]:
    """Lee la ficha solo de las ofertas que pasan el filtro y las completa.

    Una ficha que falla no aborta la fuente: la oferta se devuelve con lo que
    traía la lista y el motivo del fallo anotado en `ficha_error`.
    """
    completas: list[Oferta] = []
    for oferta in ofertas:
        if not _merece_la_ficha(oferta, perfil=perfil, criterios=criterios):
            completas.append(oferta)
            continue
        try:
            datos = _datos_de_ficha(descargar(oferta["url"]))
        except ErrorFuente as exc:
            completas.append({**oferta, "ficha_error": str(exc)})
            continue
        completas.append(_combinar(oferta, datos))
    return completas


def _merece_la_ficha(
    oferta: Oferta, *, perfil: Perfil, criterios: Criterios
) -> bool:
    """¿El título de la oferta pasa el filtro determinista?

    Se usa el mismo `clasificar` que el resto del proyecto, sin modelo, y solo se
    descartan las reglas que hablan del título. Una oferta descartada por
    distancia o por fecha no se juzga aquí: la modalidad que decide la distancia
    está justamente en la ficha que todavía no se ha leído.
    """
    clasificacion = clasificar(oferta, criterios=criterios, perfil=perfil)
    return clasificacion.regla not in REGLAS_SIN_FICHA


def _datos_de_ficha(html_ficha: str) -> dict[str, str]:
    """Datos que solo están en la ficha: descripción, modalidad, salario y sedes.

    Primero el `JobPosting` de JSON-LD, que es lo más estable y trae la
    descripción entera; después el panel lateral, que manda donde tiene valor
    porque es el texto que ve la persona (y el único que dice la modalidad).
    """
    datos = {
        "empresa": "",
        "ubicacion": "",
        "ubicaciones_adicionales": "",
        "modalidad": "",
        "fecha_publicacion": "",
        "descripcion": "",
        "salario_texto": "",
        "fecha_limite": "",
        "duracion_texto": "",
    }
    _volcar_json_ld(html_ficha, datos)
    _volcar_panel(html_ficha, datos)
    return datos


def _volcar_json_ld(html_ficha: str, datos: dict[str, str]) -> None:
    """Rellena `datos` con el `JobPosting` de schema.org, si lo hay."""
    for coincidencia in RE_JSON_LD.finditer(html_ficha):
        try:
            objeto = json.loads(coincidencia.group(1))
        except ValueError:
            continue
        if not isinstance(objeto, dict) or objeto.get("@type") != "JobPosting":
            continue

        datos["descripcion"] = _limpiar(_a_texto(objeto.get("description")))
        datos["empresa"] = _a_texto(_anidado(objeto, "hiringOrganization", "name"))
        datos["fecha_publicacion"] = _a_texto(objeto.get("datePosted"))

        direccion = _anidado(objeto, "jobLocation", "address")
        if isinstance(direccion, dict):
            datos["ubicacion"] = _a_texto(direccion.get("addressLocality"))

        datos["salario_texto"] = _salario_de_json_ld(objeto.get("baseSalary"))
        return


def _salario_de_json_ld(valor: object) -> str:
    """Texto de salario a partir del `baseSalary` de schema.org.

    Es el respaldo del panel: cuando el portal muestra el salario, el panel lo
    dice con su formato ("27.000 € - 36.000 € Bruto/año") y manda él.
    """
    if not isinstance(valor, dict):
        return ""
    cantidad = valor.get("value")
    moneda = _a_texto(valor.get("currency"))
    if isinstance(cantidad, dict):
        desde = _a_texto(cantidad.get("minValue"))
        hasta = _a_texto(cantidad.get("maxValue"))
    else:
        desde = _a_texto(cantidad)
        hasta = ""

    if desde and hasta:
        return f"{desde} - {hasta} {moneda}".strip()
    if desde:
        return f"Desde {desde} {moneda}".strip()
    return ""


def _volcar_panel(html_ficha: str, datos: dict[str, str]) -> None:
    """Rellena `datos` con los pares etiqueta/valor del panel de la ficha."""
    for valor, etiqueta in RE_PARES_FICHA.findall(html_ficha):
        clave = _clave(etiqueta)
        limpio = _limpiar(valor)
        if not limpio:
            continue

        if clave == "ubicacion":
            localidad, modalidad = _localidad_y_modalidad(limpio)
            datos["ubicacion"] = datos["ubicacion"] or localidad
            datos["modalidad"] = modalidad or datos["modalidad"]
            continue

        campo = ETIQUETAS_FICHA.get(clave)
        if campo is not None:
            datos[campo] = limpio


def _combinar(lista: Oferta, datos: dict[str, str]) -> Oferta:
    """Oferta de la lista completada con la ficha; lo vacío no borra lo que había."""
    combinada = dict(lista)
    for clave, valor in datos.items():
        if valor:
            combinada[clave] = valor
    return combinada


# --- Descarga: los mismos controles que `leer_url` ---------------------------


def _descargar_html(
    url: str,
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    cliente: httpx.Client,
    limitador: LimitadorPorDominio,
    esperar: Callable[[float], None],
) -> str:
    """Descarga el HTML de `url` con los controles de la política, en orden.

    1. Allowlist, antes de tocar la red.
    2. `robots.txt` (con su caché): si no se puede leer o prohíbe la ruta, no se
       descarga. Es lo que hace que un bloqueo futuro nos detenga solos.
    3. Límite de tasa por dominio.
    4. GET con reintentos solo en 429, 5xx y timeout.
    """
    if not dominio_permitido(
        url,
        permitidos=politica.dominios_permitidos,
        prohibidos=politica.dominios_prohibidos,
    ):
        raise ErrorFuente(
            f"El dominio de {url} no está en la allowlist de config/fuentes.yaml; "
            "no se descarga"
        )

    decision = robots.decidir(conexion, url, politica=politica, cliente=cliente)
    if not decision.permitido:
        raise ErrorFuente(f"robots.txt no permite leer {url}: {decision.motivo}")

    limitador.esperar_turno(dominio(url))
    respuesta = _pedir(cliente, url, politica=politica, esperar=esperar)
    if respuesta.status_code >= 300:
        raise ErrorFuente(
            f"{url} respondió HTTP {respuesta.status_code}; ese estado no se reintenta"
        )
    return respuesta.text


def _pedir(
    cliente: httpx.Client,
    url: str,
    *,
    politica: Politica,
    esperar: Callable[[float], None],
) -> httpx.Response:
    """GET con los reintentos de la política: solo 429, 5xx y timeout."""
    intentos = politica.reintentos + 1
    ultimo_problema = "sin respuesta"

    for intento in range(intentos):
        try:
            respuesta = cliente.get(url)
        except httpx.TimeoutException:
            ultimo_problema = "tiempo de espera agotado"
        except httpx.HTTPError as exc:
            raise ErrorFuente(
                f"No se pudo descargar {url}: {exc.__class__.__name__}: {exc}"
            ) from exc
        else:
            if respuesta.status_code == 429 or 500 <= respuesta.status_code <= 599:
                ultimo_problema = f"HTTP {respuesta.status_code}"
            else:
                return respuesta

        if intento < intentos - 1:
            esperar(_backoff(politica, intento))

    raise ErrorFuente(
        f"No se pudo descargar {url} tras {intentos} intentos "
        f"({politica.reintentos} reintentos): {ultimo_problema}"
    )


def _backoff(politica: Politica, intento: int) -> float:
    """Segundos de espera antes del reintento número `intento` (0-based)."""
    if not politica.backoff_seg:
        return 0.0
    return float(politica.backoff_seg[min(intento, len(politica.backoff_seg) - 1)])


# --- Utilidades de texto ----------------------------------------------------


def _modalidad(texto: str) -> str:
    """Modalidad canónica de `ofertas.modalidad`, o cadena vacía si no la dice.

    Vacío es «no se sabe»: es lo que deja `carga_desplazamiento` sin puntuar en
    vez de inventar un valor neutro.
    """
    clave = _clave(texto)
    if not clave:
        return ""
    for palabra, modalidad in MODALIDADES:
        if palabra in clave:
            return modalidad
    return ""


def _limpiar(fragmento: str) -> str:
    """Texto plano de un fragmento HTML: sin etiquetas, sin entidades, un espacio."""
    sin_etiquetas = re.sub(r"<[^>]+>", " ", fragmento)
    return " ".join(html.unescape(sin_etiquetas).split())


def _clave(texto: str) -> str:
    """Minúsculas, sin tildes y con un espacio: la forma en que se compara todo."""
    return " ".join(sin_acentos(texto).lower().split())


def _a_texto(valor: object) -> str:
    """Texto limpio del valor, o cadena vacía si no es texto ni número."""
    if isinstance(valor, str):
        return _limpiar(valor)
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return str(valor)
    return ""


def _anidado(objeto: dict, *claves: str) -> object:
    """Valor de un camino de claves dentro del JSON-LD, o `None`."""
    actual: object = objeto
    for clave in claves:
        if not isinstance(actual, dict):
            return None
        actual = actual.get(clave)
    return actual


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Tecnoempleo",
    modo="html",
    dominios=("tecnoempleo.com", "www.tecnoempleo.com"),
    # config/fuentes.yaml no exige atribución para Tecnoempleo (solo Remotive y
    # RemoteOK la exigen), así que aquí no es obligatoria.
    atribucion=Atribucion(
        nombre="Tecnoempleo",
        url=URL_PORTAL,
        obligatoria=False,
    ),
    run=run,
)
