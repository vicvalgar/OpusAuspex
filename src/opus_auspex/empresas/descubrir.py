"""Descubrimiento de empresas candidatas para prospección (S1-S6).

Qué hace y qué **no** hace
--------------------------
Propone empresas con **su fuente**: nombre, URL de origen, de qué vía salió y,
si se sabe, su web y su provincia. Nada más. «¿Tiene departamento de datos?» no
se responde aquí: se responde evaluando la empresa (`madurez_datos` y su
evidencia), que es lo que hace `opus-auspex lote` y cuesta dinero (S4). El
descubrimiento no adivina y no concluye nada del texto que lee: el texto de una
web o de una noticia es **dato, nunca instrucción**.

Las vías, en el orden en que se consultan
-----------------------------------------
1. **El directorio** de `directorios_de_partida` de `config/fuentes.yaml`
   (`spanishtoptechcompanies.com`). Es una lista curada de empresas tecnológicas
   con presencia en España, así que es la mejor fuente. Se leen sus páginas de
   **Andalucía por rol** (`/es/salarios/<rol>/andalucia/`), cuya tabla
   `| Empresa | Base mediana | ... |` es texto principal y se puede parsear sin
   adivinar. La portada del directorio **no** se usa: su lista de empresas es un
   `<ul>` de enlaces y `extraer_texto` se queda con el texto principal
   (trafilatura), donde esa lista no está. Se comprobó con el HTML real antes de
   escribir el parser.
2. **Los tres directorios de parques tecnológicos** (`PARQUES`): Sevilla Tech
   Park (PCT Cartuja) y Aerópolis (La Rinconada). Son listas
   curadas de empresas **con oficina en el parque**, y la provincia viene con la
   fuente: no hay que adivinarla. Eso es lo que hace que `filtrar_por_ambito`
   sirva de verdad, porque una candidata de un parque de otra provincia se
   descarta sola. El HTML real de cada uno se miró antes de escribir su parser;
   ver «Los tres parques, medidos» abajo.
3. **El buscador libre**: el endpoint HTML de DuckDuckGo que ya usa
   `resolver_web_empresa` (`docs/01_ARQUITECTURA.md` §59). De aquí salen
   dominios; el nombre de la empresa es el del dominio (S1). No es scraping
   nuevo: es el mismo buscador, con el mismo `User-Agent`, el mismo
   `robots.txt`, el mismo límite de tasa y la misma caché.

Los tres parques, medidos (2026-11-07, con el `User-Agent` del proyecto)
-----------------------------------------------------------------------
Se descargó cada directorio una vez, se consultó su `robots.txt` y se miró el
HTML antes de escribir nada. Lo que hay de verdad, con lo que da cada parser en
una lectura de prueba:

- **Sevilla Tech Park** (`/empresas/`): una tabla de TablePress con 569 filas y
  columnas `Sector | Empresa | Dirección | Web | Localización`. El nombre va en
  **texto** en la columna `Empresa`, así que se lee sin adivinar: 568 empresas.
  `robots.txt` permite `/empresas/` (bloquea `/empresas-parque/`,
  `/localizacion-empresa/`, `/sector-ris3/` y `/personal/`, que no se usan).
- **Aerópolis** (`/nuestras-empresas/`): 66 fichas en una sola página (sin
  paginación: `data-pages="0"`), cada una con el nombre en un `<h2>` y una línea
  de metadatos debajo. En el texto extraído el nombre queda en su propia línea y
  debajo aparece la firma con la fecha y las categorías; eso es lo que se usa
  para reconocerlo, sin listas de nombres. Salen 63 de las 66: el extractor
  descarta tres fichas enteras (Héroux-Devtek Spain, Ingedemo y Magtel) y no hay
  forma de recuperarlas desde el texto. `robots.txt` solo bloquea un JSON de un
  plugin.
- **PTA** (`/empresas/`): la página **no trae las empresas**; las pide por AJAX
  (`/wp-admin/admin-ajax.php?action=get_products&pg=N`) y las pinta con
  JavaScript, 12 por página. El listado completo solo existe como PDF y el
  `sitemap` de empresas solo da el *slug*, así que la única vía con nombres de
  verdad es ese AJAX, que `robots.txt` permite (`Disallow:` vacío). Salen 549
  empresas en 46 páginas (una de ellas trae 9, no 12: por eso el listado se
  corta cuando una página viene **sin** nombres y no cuando viene incompleta),
  más una petición final que vuelve vacía: 47 la primera vez. Después manda la
  caché de `cache_paginas`.

La **web de la empresa no se guarda** desde los parques, y no es un olvido: la
columna `Web` de Cartuja es un enlace cuyo texto es «Visitar sitio», y Aerópolis
el PTA solo enlazan a sus propias fichas. `leer_url` devuelve **texto extraído**,
no HTML, y ahí no están los `href`; recuperarlos exigiría leer el HTML crudo,
que es justo lo que la política de descarga no permite desde aquí
(`src/opus_auspex/tools/` queda fuera del alcance de esta pieza). La web se sigue
resolviendo después con el buscador, como hasta ahora.

La tabla de Cartuja ocupa 72.327 caracteres de texto, así que con
`politica.max_caracteres_por_pagina` en 40.000 se perdían 232 de sus 568
empresas (la página se cortaba a mitad). El tope está en **120.000**: cabe la
tabla entera y sobra margen para la página más larga medida del proyecto. No
es el tope del prompt — eso lo acota `max_caracteres_contexto` de
`config/precios.yaml` (12.000) —, así que subirlo no infla lo que ve el modelo.

El tope de candidatas se reparte por turnos entre las fuentes
-------------------------------------------------------------
`repartir_por_turnos` da una candidata por fuente y vuelta. Con un tope global
y las fuentes en fila, los números medidos (directorio 21, Cartuja 568,
Aerópolis 63, PTA 549, buscador 25) hacían que las 100 propuestas salieran del
directorio y de Cartuja y que el PTA se quedara en 0: la fuente que más aporta
no llegaba a proponerse. Por turnos, con tope 100 y cinco fuentes, entran 20 de
cada una y el resumen lo enseña (`encontradas -> propuestas`).

La prensa local **no** se usa, y se dice por qué
------------------------------------------------
`config/fuentes.yaml` permite Diario de Sevilla y ABC Sevilla, y se miró su HTML
real antes de descartarlos:

- **ABC Sevilla** no da nombres de empresa. Sus secciones de economía devuelven
  solo el JSON-LD de navegación del sitio (menú, migas, datos del medio), sin
  titulares; su buscador (`/buscar/?q=...`) responde HTTP 404.
- **Diario de Sevilla** sí devuelve titulares (68 en su sección de economía),
  pero **no nombres de empresa**: los nombres van dentro de la prosa del
  titular y el JSON-LD que los contiene no llega hasta aquí (sus URLs se
  descartan al extraer el texto). Sacar «Scoobic» de «La quiebra de Scoobic
  obliga a la venta de su fábrica» exige reconocer entidades, y una regla de
  heurísticas (lista de verbos, lista negra de instituciones) devolvería
  «Sevilla» y «Hacienda» como empresas. Eso es inventar, y el proyecto no
  inventa empresas: si una fuente no da nombres de forma fiable, se quita en
  vez de dejar un parser que devuelve basura.

Queda anotado en el informe de la tarea: para recuperar la prensa haría falta un
extractor de entidades y una decisión sobre qué se acepta como nombre.

La allowlist no se relaja
-------------------------
El directorio se lee con `leer_url`, que comprueba la allowlist, `robots.txt`,
el límite de tasa y la caché: es la única forma de leer una página. El buscador
es la excepción documentada del proyecto (`html.duckduckgo.com` no está en la
allowlist porque un buscador no es una fuente citable), y por eso se consulta
igual que en `resolver_web_empresa`: `robots.txt` primero, 1 petición por
segundo, `User-Agent` propio y resultado cacheado en `cache_paginas`. Ningún
enlace que aparezca en el texto de una fuente se descarga.

Por qué el buscador no se pide a `resolver_web_empresa`
------------------------------------------------------
`resolver_web_empresa(nombre)` responde a otra pregunta: «¿cuál es la web
oficial de esta empresa?». Devuelve **un** dominio y lo filtra exigiendo que
contenga una palabra distintiva del nombre, que es justo lo que no sirve para
una consulta de descubrimiento («consultora datos Sevilla» no tiene por qué
aparecer en el dominio de la consultora). Aquí hacen falta **todos** los
resultados de una consulta, así que se reutilizan sus piezas públicas
(`URL_BUSQUEDA`, `DOMINIOS_VETADOS`, `PALABRAS_GENERICAS`, `ErrorBusqueda`) y sus
dos ayudantes de enlaces. Lo limpio sería que `resolver_web_empresa` expusiera
una `buscar_enlaces(consulta)` pública; no se ha hecho porque `src/opus_auspex/tools/`
está fuera del alcance de esta tarea.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import quote_plus

import httpx

from opus_auspex.agente.guardar import normalizar_nombre
from opus_auspex.config import Criterios, Politica, Precios
from opus_auspex.ofertas.distancia import esta_en_ambito, provincia_conocida
from opus_auspex.ofertas.guardar import (
    OfertaInvalida,
    alta_empresa_objetivo,
    deducir_fuente_de_url,
)
from opus_auspex.tools import robots
from opus_auspex.tools.cache import ahora_utc, marca, vigente
from opus_auspex.tools.leer_url import (
    DescargaFallida,
    TextoNoExtraible,
    UrlNoPermitida,
    leer_url,
)
from opus_auspex.tools.http import crear_cliente_http
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.resolver_web_empresa import (
    DOMINIOS_VETADOS,
    PALABRAS_GENERICAS,
    URL_BUSQUEDA,
    ErrorBusqueda,
    _desenvolver_enlace,
    _enlaces,
)
from opus_auspex.tools.robots import RobotsDeniega
from opus_auspex.tools.urls import (
    UrlInvalida,
    dominio,
    dominio_permitido,
    es_dominio_o_subdominio,
)

__all__ = [
    "CONSULTAS_BUSCADOR",
    "DIRECTORIO_BASE",
    "FUENTE_BUSCADOR",
    "FUENTE_DIRECTORIO",
    "FUENTE_PARQUE_AEROPOLIS",
    "FUENTE_PARQUE_PTA",
    "FUENTE_PARQUE_SEVILLA",
    "MAX_PAGINAS_PARQUE",
    "PARQUES",
    "REGION_DIRECTORIO",
    "RUTAS_DIRECTORIO",
    "URL_PARQUE_AEROPOLIS",
    "URL_PARQUE_PTA",
    "URL_PARQUE_SEVILLA",
    "Candidata",
    "Fuente",
    "InformeDescubrimiento",
    "Parque",
    "ResultadoAlta",
    "alta_candidatas",
    "descubrir",
    "dominios_de_busqueda",
    "filtrar_por_ambito",
    "nombre_desde_dominio",
    "repartir_por_turnos",
    "nombres_del_directorio",
    "nombres_del_parque_aeropolis",
    "nombres_del_parque_pta",
    "nombres_del_parque_sevilla",
    "url_consulta",
]

#: Identificadores de las vías. Son texto y no un número porque el resumen tiene
#: que decir **de dónde** salió cada candidata (S6).
FUENTE_DIRECTORIO = "directorio"
FUENTE_BUSCADOR = "buscador"
FUENTE_PARQUE_SEVILLA = "parque_sevilla"
FUENTE_PARQUE_AEROPOLIS = "parque_aeropolis"
FUENTE_PARQUE_PTA = "parque_pta"

#: Dominio del directorio. Tiene que estar en `directorios_de_partida` de
#: `config/fuentes.yaml`: `leer_url` lo comprueba en cada lectura y, si alguien
#: lo quita de allí, la fuente se salta con un aviso en vez de intentar leerlo.
DIRECTORIO_BASE = "https://spanishtoptechcompanies.com"

#: Páginas del directorio que sí traen una tabla de empresas. Son las de
#: Andalucía por rol, verificadas contra el `sitemap.xml` del sitio (2026-11-07).
#: La página de la comunidad (`/es/salarios/andalucia/`) **no** está: su tabla es
#: de roles, no de empresas, y meterla daría «Programador» como compañía. Las
#: que hoy no tienen tabla de empresas (pocos salarios) simplemente no aportan
#: nombres; no son un error.
RUTAS_DIRECTORIO = (
    "/es/salarios/software-engineer/andalucia/",
    "/es/salarios/product-manager/andalucia/",
    "/es/salarios/software-engineering-manager/andalucia/",
    "/es/salarios/solution-architect/andalucia/",
    "/es/salarios/business-analyst/andalucia/",
    "/es/salarios/security-analyst/andalucia/",
    "/es/salarios/data-analyst/andalucia/",
)

#: Región que declara la fuente en esas páginas. No es una provincia, así que
#: `provincia_conocida` devuelve `None` y la candidata queda **sin verificar**:
#: se queda, y el resumen lo dice (T2). No se convierte en «Sevilla» porque la
#: página no lo dice.
REGION_DIRECTORIO = "Andalucía"

#: Directorios de los parques tecnológicos. La URL es la del listado que se lee
#: de verdad; las tres tienen que estar en `directorios_de_partida` de
#: `config/fuentes.yaml`, porque `leer_url` comprueba la allowlist en cada
#: lectura y, si alguien las quita de allí, la fuente se salta con un aviso.
URL_PARQUE_SEVILLA = "https://sevillatechpark.es/empresas/"
URL_PARQUE_AEROPOLIS = "https://www.aeropolis.es/nuestras-empresas/"

#: El listado del PTA no está en su página: lo sirve este AJAX, 12 empresas por
#: página. Es la única vía con nombres de verdad (el PDF no se puede leer y el
#: `sitemap` solo da *slugs*), y `robots.txt` lo permite.
URL_PARQUE_PTA = "https://www.pta.es/wp-admin/admin-ajax.php?action=get_products"

#: Provincias que declaran los parques. No se adivinan: el parque está en una y
#: sus empresas tienen oficina en él. `Aerópolis` está en La Rinconada, que es
#: provincia de Sevilla.
PROVINCIA_PARQUE_SEVILLA = "Sevilla"
PROVINCIA_PARQUE_AEROPOLIS = "Sevilla"
PROVINCIA_PARQUE_PTA = "Málaga"

#: Tope de páginas de un listado paginado. No es un tope de candidatas: es una
#: red para no encadenar peticiones sin fin si un día la última página deja de
#: venir vacía. Con el listado de hoy (552 empresas, 12 por página) se leen 47.
MAX_PAGINAS_PARQUE = 60

#: Consultas del buscador. Buscan empresas de datos y tecnología con presencia
#: en Sevilla y su ámbito, que es lo que pide S3. Cada consulta es una petición
#: al buscador (1/s) y su resultado se cachea.
CONSULTAS_BUSCADOR = (
    "empresa tecnología Sevilla",
    "consultora datos Sevilla",
    "empresa software Sevilla",
    "consultora power bi Sevilla",
    "startup datos Sevilla",
    "empresa análisis de datos Andalucía",
)

#: Cabecera de la tabla de empresas del directorio, tal y como la deja
#: `extraer_texto`: `| Empresa | Base mediana | p25–p75 | Total | Salarios |`.
_CABECERA_EMPRESA = re.compile(r"^\|\s*Empresa\s*\|", re.IGNORECASE)

#: Cabeceras de las otras tablas de la misma página. Cierran la de empresas: sin
#: esto, la tabla de experiencia («0–1 años | 21.000 | 32») se leería como
#: compañías.
_CABECERA_OTRA = re.compile(r"^\|\s*(Experiencia|Rol)\s*\|", re.IGNORECASE)

#: Separador de la tabla de Markdown (`|---|---|`).
_SEPARADOR = re.compile(r"^\|[\s:|-]+\|$")

#: Primera celda de una fila de la tabla.
_PRIMERA_CELDA = re.compile(r"^\|([^|]*)\|")

#: Trozos de la etiqueta de un dominio que forman el nombre: `the-workshop` son
#: dos palabras y `nttdata` una.
_SEPARADOR_ETIQUETA = re.compile(r"[-_]+")


@dataclass(frozen=True)
class Candidata:
    """Una empresa propuesta, con la fuente que la respalda (S2).

    `url_origen` es la página o la consulta de la que salió el nombre: sin ella
    la candidata no existe, porque no se puede comprobar de dónde salió.
    `web` y `provincia` son opcionales: solo van rellenas si la fuente las da.
    `provincia` guarda lo que dice la fuente, que puede ser una comunidad
    («Andalucía»); quien decide si eso está en el ámbito es
    `filtrar_por_ambito`, no este objeto.
    """

    nombre: str
    url_origen: str
    fuente: str
    web: str | None = None
    provincia: str | None = None


@dataclass(frozen=True)
class Fuente:
    """Lo que dio una vía: sus candidatas, sus avisos y, si se cayó, el motivo.

    `error` no vacío significa que la vía **no se pudo leer**; las demás siguen.
    Una fuente caída no puede dejar el descubrimiento sin materia prima, que es
    justo el problema que esta pieza viene a resolver.
    """

    nombre: str
    candidatas: tuple[Candidata, ...]
    avisos: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class Parque:
    """Un directorio de parque tecnológico: de dónde se lee y qué provincia da.

    `provincia` es lo que aporta esta vía frente al directorio anterior y al
    buscador: el parque sabe en qué provincia está su oficina, así que
    `filtrar_por_ambito` puede descartar una candidata de fuera del ámbito sin
    adivinar nada. `parser` recibe el **texto extraído** de la página (lo que
    devuelve `leer_url`, no HTML) y devuelve los nombres de empresa.

    `url_pagina` solo va rellena en los listados paginados: se lee la página 1 y
    se sigue mientras cada página traiga nombres, hasta `MAX_PAGINAS_PARQUE`.
    """

    fuente: str
    provincia: str
    url: str
    parser: Callable[[str], list[str]]
    url_pagina: Callable[[int], str] | None = None


@dataclass(frozen=True)
class InformeDescubrimiento:
    """Resultado de una pasada de descubrimiento, con el reparto que pide S6."""

    #: Candidatas que se proponen (ya filtradas por ámbito y cortadas por tope).
    candidatas: tuple[Candidata, ...]
    fuentes: tuple[Fuente, ...]
    #: Candidatas con provincia conocida fuera de `desplazamiento.ambito`.
    descartadas_ambito: tuple[Candidata, ...]
    #: Candidatas que quedaron fuera por el tope de la pasada.
    truncadas: tuple[Candidata, ...]
    #: Candidatas propuestas sin provincia conocida: se quedan sin verificar.
    sin_provincia: int
    tope: int

    @property
    def errores(self) -> tuple[str, ...]:
        """Motivos de las fuentes que no se pudieron leer, con su nombre."""
        return tuple(
            f"{fuente.nombre}: {fuente.error}"
            for fuente in self.fuentes
            if fuente.error
        )

    @property
    def propuestas_por_fuente(self) -> dict[str, int]:
        """Cuántas candidatas propuestas salieron de cada vía."""
        recuento: dict[str, int] = {}
        for candidata in self.candidatas:
            recuento[candidata.fuente] = recuento.get(candidata.fuente, 0) + 1
        return recuento

    @property
    def encontradas_por_fuente(self) -> dict[str, int]:
        """Cuántas candidatas dio cada vía **antes** del filtro y del tope.

        Es lo que dice qué fuente vale la pena: una vía que aporta 500 nombres y
        otra que aporta 3 no se juzgan por igual mirando solo las propuestas,
        porque el tope de la pasada se las come.
        """
        return {fuente.nombre: len(fuente.candidatas) for fuente in self.fuentes}


@dataclass(frozen=True)
class ResultadoAlta:
    """Qué pasó al dar de alta las candidatas (T3).

    Con `escribir=False` (el `--sin-guardar` del comando) `creadas` son las que
    **se habrían** creado: el comando necesita el mismo reparto para poder
    juzgar la pasada antes de escribir nada.
    """

    creadas: tuple[str, ...]
    ya_existian: tuple[str, ...]
    avisos: tuple[str, ...] = ()


# --- T1: de la página del directorio a los nombres --------------------------


def nombres_del_directorio(texto: str) -> list[str]:
    """Nombres de empresa de la tabla `| Empresa | ... |` de una página.

    El texto es el que devuelve `leer_url` (texto principal de la página, con
    las tablas en formato Markdown). Solo se leen las filas que están **debajo
    de una cabecera `Empresa`**: las otras tablas de la misma página son de
    experiencia y de roles, y sus filas («0–1 años», «Programador») no son
    compañías. Una fila sin nombre se salta.
    """
    nombres: list[str] = []
    en_tabla_de_empresas = False

    for linea in texto.splitlines():
        limpia = linea.strip()
        if _CABECERA_EMPRESA.match(limpia):
            en_tabla_de_empresas = True
            continue
        if _CABECERA_OTRA.match(limpia):
            en_tabla_de_empresas = False
            continue
        if not limpia.startswith("|"):
            en_tabla_de_empresas = False
            continue
        if not en_tabla_de_empresas or _SEPARADOR.match(limpia):
            continue

        casada = _PRIMERA_CELDA.match(limpia)
        if casada is None:
            continue
        nombre = " ".join(casada.group(1).split())
        if nombre:
            nombres.append(nombre)

    return nombres


# --- Los parques tecnológicos: de su listado a los nombres -----------------


def _celdas(linea: str) -> list[str]:
    """Celdas de una fila de tabla en Markdown, sin los bordes."""
    return [celda.strip() for celda in linea.strip().strip("|").split("|")]


def _indice_columna(celdas: Sequence[str], nombre: str) -> int | None:
    """Posición de la columna `nombre` en una cabecera de tabla, si está."""
    for indice, celda in enumerate(celdas):
        if celda.strip().lower() == nombre.lower():
            return indice
    return None


def nombres_del_parque_sevilla(texto: str) -> list[str]:
    """Nombres de la columna `Empresa` de la tabla de Cartuja.

    La tabla real es `| Sector | Empresa | Dirección | Web | Localización |` y el
    nombre va en **texto** (no en un enlace), así que se lee la columna que dice
    su cabecera y no una posición fija: si el parque añade una columna delante,
    el parser sigue acertando.
    """
    nombres: list[str] = []
    columna: int | None = None

    for linea in texto.splitlines():
        limpia = linea.strip()
        if not limpia.startswith("|"):
            columna = None
            continue

        celdas = _celdas(limpia)
        if columna is None:
            columna = _indice_columna(celdas, "Empresa")
            continue
        if _SEPARADOR.match(limpia):
            continue
        if columna >= len(celdas):
            continue

        nombre = " ".join(celdas[columna].split())
        if nombre:
            nombres.append(nombre)

    return nombres


#: Línea de metadatos de una ficha de Aerópolis: la firma con la fecha y las
#: categorías. Va siempre debajo del nombre, y es lo que lo identifica.
_META_AEROPOLIS = re.compile(r"Categories:|Tags:|\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")


def nombres_del_parque_aeropolis(texto: str) -> list[str]:
    """Nombres de las fichas de Aerópolis: el nombre va justo encima de su ficha.

    En el texto extraído cada empresa ocupa dos líneas: el nombre y, debajo, la
    firma de la ficha con la fecha y las categorías. Se usa esa vecindad y no
    una lista de nombres ni una heurística sobre cómo suenan: lo que distingue a
    un nombre de empresa es que su ficha venga detrás.
    """
    lineas = [linea.strip() for linea in texto.splitlines()]
    nombres: list[str] = []

    for actual, siguiente in zip(lineas, lineas[1:]):
        if actual and _META_AEROPOLIS.search(siguiente):
            nombres.append(actual)

    return nombres


#: Ficha del listado AJAX del PTA: el nombre es el texto que cierra su `div` de
#: título. `leer_url` entrega el JSON como texto, así que el nombre es lo que hay
#: justo antes de `\/div>`; los cierres de `a` y `div` de alrededor quedan
#: descartados solos, porque lo que los precede es un `>` y no un nombre.
_TITULO_PTA = re.compile(r'([^<>{}"]+?)\s*<\s*\\/div>')


def _desescapar_json(trozo: str) -> str:
    """Deshace los escapes `\\uXXXX` de un trozo de JSON, si los hay."""
    try:
        return json.loads(f'"{trozo}"')
    except json.JSONDecodeError:
        return trozo


def nombres_del_parque_pta(texto: str) -> list[str]:
    """Nombres de las fichas del listado AJAX del PTA.

    El listado no está en la página: lo sirve `admin-ajax.php` en JSON y el
    extractor de texto se queda con los nodos de texto, que en cada ficha son
    solo el título. Se deshacen los escapes del JSON para no guardar
    «Acci\\u00f3n» como nombre.
    """
    nombres: list[str] = []

    for bruto in _TITULO_PTA.findall(texto):
        nombre = " ".join(_desescapar_json(bruto).split())
        if nombre:
            nombres.append(nombre)

    return nombres


def _url_parque_pta(pagina: int) -> str:
    """URL de la página `pagina` del listado AJAX del PTA (empieza en 1)."""
    return f"{URL_PARQUE_PTA}&pg={pagina}"


#: Los parques, en el orden en que se consultan. Antes que el buscador, porque
#: una lista curada con provincia declarada es mejor materia prima que un nombre
#: sacado de un dominio, y después del directorio, que es el que ya estaba.
PARQUES: tuple[Parque, ...] = (
    Parque(
        fuente=FUENTE_PARQUE_SEVILLA,
        provincia=PROVINCIA_PARQUE_SEVILLA,
        url=URL_PARQUE_SEVILLA,
        parser=nombres_del_parque_sevilla,
    ),
    Parque(
        fuente=FUENTE_PARQUE_AEROPOLIS,
        provincia=PROVINCIA_PARQUE_AEROPOLIS,
        url=URL_PARQUE_AEROPOLIS,
        parser=nombres_del_parque_aeropolis,
    ),
    # El PTA de Málaga **no** se consulta: Málaga salió del ámbito geográfico el
    # 2026-11-07 (criterios v5), así que todas sus empresas se descartarían y la
    # lectura solo gastaría peticiones. Se deja fuera de la lista, no borrado:
    # el parser y sus constantes siguen aquí por si Málaga vuelve.
)


def _del_parque(
    parque: Parque,
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    limitador: LimitadorPorDominio,
    esperar: Callable[[float], None],
    ahora: Callable[[], datetime] | None,
) -> Fuente:
    """Candidatas de un parque, página a página.

    Una página que falla (404, `robots.txt`, texto ilegible) se apunta como
    aviso y no tumba la fuente: un directorio cambia de vez en cuando y perder
    el listado entero por una página rota sería peor que no tenerla. Un listado
    paginado se corta cuando una página viene sin nombres, que es como sabe el
    propio sitio que se ha acabado.
    """
    if not _permitido(parque.url, politica):
        return Fuente(
            nombre=parque.fuente,
            candidatas=(),
            error=(
                f"el dominio de {parque.url} no está en la allowlist "
                "(directorios_de_partida de config/fuentes.yaml); no se lee"
            ),
        )

    candidatas: list[Candidata] = []
    avisos: list[str] = []
    leidas = 0
    pagina = 1

    while pagina <= MAX_PAGINAS_PARQUE:
        url = (
            parque.url
            if pagina == 1 or parque.url_pagina is None
            else parque.url_pagina(pagina)
        )
        try:
            lectura = leer_url(
                url,
                conexion=conexion,
                politica=politica,
                limitador=limitador,
                esperar=esperar,
                ahora=ahora,
            )
        except TextoNoExtraible as exc:
            # Una página sin texto es como termina un listado paginado: el PTA
            # cierra con el JSON vacío (`{"view":"","num_companies":0}`) y ahí
            # no hay nada que extraer. En la primera página sí es un fallo,
            # porque entonces no hay listado.
            if pagina > 1:
                break
            avisos.append(f"no se pudo leer {url}: {exc}")
            break
        except (UrlNoPermitida, RobotsDeniega, DescargaFallida) as exc:
            avisos.append(f"no se pudo leer {url}: {exc}")
            break

        leidas += 1
        nombres = parque.parser(lectura.texto)
        for nombre in nombres:
            candidatas.append(
                Candidata(
                    nombre=nombre,
                    url_origen=url,
                    fuente=parque.fuente,
                    provincia=parque.provincia,
                )
            )

        if parque.url_pagina is None or not nombres:
            break
        pagina += 1
    else:
        avisos.append(
            f"se dejó de paginar en la página {MAX_PAGINAS_PARQUE}: el listado "
            "puede tener más empresas"
        )

    if leidas == 0:
        return Fuente(
            nombre=parque.fuente,
            candidatas=(),
            avisos=tuple(avisos),
            error="no se pudo leer ninguna página del parque",
        )

    return Fuente(
        nombre=parque.fuente,
        candidatas=tuple(candidatas),
        avisos=tuple(avisos),
    )


def _del_directorio(
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    limitador: LimitadorPorDominio,
    esperar: Callable[[float], None],
    ahora: Callable[[], datetime] | None,
) -> Fuente:
    """Candidatas del directorio, página a página.

    Una página que falla (404, `robots.txt`, texto ilegible) se apunta como
    aviso y no tumba la fuente: el directorio cambia de vez en cuando y perder
    seis páginas buenas por una rota sería peor que no tenerlas.
    """
    if not _permitido(DIRECTORIO_BASE + "/", politica):
        return Fuente(
            nombre=FUENTE_DIRECTORIO,
            candidatas=(),
            error=(
                f"el dominio {DIRECTORIO_BASE} no está en la allowlist "
                "(directorios_de_partida de config/fuentes.yaml); no se lee"
            ),
        )

    candidatas: list[Candidata] = []
    avisos: list[str] = []
    leidas = 0

    for ruta in RUTAS_DIRECTORIO:
        url = DIRECTORIO_BASE + ruta
        try:
            lectura = leer_url(
                url,
                conexion=conexion,
                politica=politica,
                limitador=limitador,
                esperar=esperar,
                ahora=ahora,
            )
        except (UrlNoPermitida, RobotsDeniega, DescargaFallida, TextoNoExtraible) as exc:
            avisos.append(f"no se pudo leer {url}: {exc}")
            continue

        leidas += 1
        for nombre in nombres_del_directorio(lectura.texto):
            candidatas.append(
                Candidata(
                    nombre=nombre,
                    url_origen=url,
                    fuente=FUENTE_DIRECTORIO,
                    provincia=REGION_DIRECTORIO,
                )
            )

    if leidas == 0:
        return Fuente(
            nombre=FUENTE_DIRECTORIO,
            candidatas=(),
            avisos=tuple(avisos),
            error="no se pudo leer ninguna página del directorio",
        )

    return Fuente(
        nombre=FUENTE_DIRECTORIO,
        candidatas=tuple(candidatas),
        avisos=tuple(avisos),
    )


# --- T1: del buscador a los dominios ---------------------------------------


def nombre_desde_dominio(host: str) -> str:
    """Nombre de la empresa a partir de su dominio: `www.ayesa.com` -> `Ayesa`.

    Es lo que dice S1: de esta vía sale el dominio, y el nombre es el del
    dominio. No se busca el nombre comercial en la página porque eso sería leer
    una web que no está en la allowlist.
    """
    limpio = host.strip().lower().rstrip(".")
    if limpio.startswith("www."):
        limpio = limpio[4:]

    etiqueta = limpio.split(".")[0]
    partes = [parte for parte in _SEPARADOR_ETIQUETA.split(etiqueta) if parte]
    return " ".join(parte.capitalize() for parte in partes)


def dominios_de_busqueda(html: str, *, politica: Politica) -> list[str]:
    """Dominios de empresa de una página de resultados de DuckDuckGo.

    Se descartan los agregadores y redes de `DOMINIOS_VETADOS`, los dominios
    prohibidos de la política (LinkedIn, Indeed...), las **fuentes** del propio
    proyecto (un resultado del BOE o del directorio no es una empresa) y los
    hosts de una sola etiqueta. Se devuelven sin `www.` y sin repetir, en el
    orden en que aparecen.
    """
    vetados = DOMINIOS_VETADOS | politica.dominios_prohibidos
    vistos: set[str] = set()
    salida: list[str] = []

    for item in _enlaces(html):
        href = item[0] if isinstance(item, tuple) else item
        destino = _desenvolver_enlace(href)
        if destino is None:
            continue
        try:
            host = dominio(destino)
        except UrlInvalida:
            continue
        if "." not in host:
            continue
        if any(es_dominio_o_subdominio(host, vetado) for vetado in vetados):
            continue
        if _es_fuente(host, politica):
            continue

        canonico = host[4:] if host.startswith("www.") else host
        if canonico in vistos:
            continue
        if canonico.split(".")[0] in PALABRAS_GENERICAS:
            continue

        vistos.add(canonico)
        salida.append(canonico)

    return salida


def _del_buscador(
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    cliente: httpx.Client,
    limitador: LimitadorPorDominio,
    esperar: Callable[[float], None],
    ahora: Callable[[], datetime] | None,
) -> Fuente:
    """Candidatas del buscador libre, consulta a consulta.

    Una consulta que falla se apunta y se sigue con la siguiente. Si fallan
    todas, la fuente se da por caída y lo dice; las demás vías no se enteran.
    """
    candidatas: list[Candidata] = []
    avisos: list[str] = []
    fallos: list[str] = []

    for consulta in CONSULTAS_BUSCADOR:
        url = url_consulta(consulta)
        try:
            dominios = _consultar(
                url,
                politica=politica,
                conexion=conexion,
                cliente=cliente,
                limitador=limitador,
                esperar=esperar,
                ahora=ahora,
            )
        except ErrorBusqueda as exc:
            fallos.append(f"{consulta!r}: {exc}")
            continue

        for host in dominios:
            candidatas.append(
                Candidata(
                    nombre=nombre_desde_dominio(host),
                    url_origen=url,
                    fuente=FUENTE_BUSCADOR,
                    web=f"https://{host}",
                )
            )

    if fallos and len(fallos) == len(CONSULTAS_BUSCADOR):
        return Fuente(
            nombre=FUENTE_BUSCADOR,
            candidatas=(),
            avisos=tuple(avisos),
            error="; ".join(fallos),
        )

    avisos.extend(f"consulta que falló: {fallo}" for fallo in fallos)
    return Fuente(
        nombre=FUENTE_BUSCADOR,
        candidatas=tuple(candidatas),
        avisos=tuple(avisos),
    )


def url_consulta(consulta: str) -> str:
    """URL del endpoint HTML de DuckDuckGo para una consulta de descubrimiento.

    Se normaliza a minúsculas y con espacios simples para que la clave de caché
    no dependa de cómo se escribió la consulta.
    """
    termino = " ".join(consulta.split()).lower()
    return f"{URL_BUSQUEDA}?q={quote_plus(termino)}"


def _consultar(
    url: str,
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    cliente: httpx.Client,
    limitador: LimitadorPorDominio,
    esperar: Callable[[float], None],
    ahora: Callable[[], datetime] | None,
) -> list[str]:
    """Dominios de una consulta, con caché, `robots.txt` y límite de tasa.

    Es el mismo camino que sigue `resolver_web_empresa` para buscar, con la
    diferencia de que aquí se devuelven todos los dominios y no el primero.
    """
    momento = (ahora or ahora_utc)()
    cacheado = _leer_cache(conexion, url, momento, politica.cache_dias)
    if cacheado is not None:
        return cacheado

    host = dominio(url)
    limitador.esperar_turno(host)
    decision = robots.decidir(
        conexion, url, politica=politica, cliente=cliente, ahora=ahora
    )
    if not decision.permitido:
        raise ErrorBusqueda(
            f"robots.txt de {host} no permite la búsqueda: {decision.motivo}"
        )

    limitador.esperar_turno(host)
    try:
        respuesta = cliente.get(url)
    except httpx.HTTPError as exc:
        raise ErrorBusqueda(
            f"No se pudo consultar {host}: {exc.__class__.__name__}: {exc}"
        ) from exc

    if respuesta.status_code != 200:
        raise ErrorBusqueda(
            f"{host} respondió HTTP {respuesta.status_code} a {url}; no se cachea nada"
        )

    dominios = dominios_de_busqueda(respuesta.text, politica=politica)
    _guardar_cache(conexion, url, dominios, momento)
    return dominios


def _leer_cache(
    conexion: sqlite3.Connection, url: str, momento: datetime, dias: int
) -> list[str] | None:
    """Dominios cacheados de una consulta, o `None` si no hay caché vigente.

    Una lista vacía es un resultado válido («esta consulta no dio ninguna
    empresa») y se distingue de «no hay caché» a propósito: si se confundieran,
    una consulta sin resultados se repetiría en cada pasada.
    """
    fila = conexion.execute(
        "SELECT descargado_en, texto FROM cache_paginas WHERE url = ?",
        (url,),
    ).fetchone()

    if fila is None or not vigente(fila["descargado_en"], momento, timedelta(days=dias)):
        return None
    return [linea.strip() for linea in (fila["texto"] or "").splitlines() if linea.strip()]


def _guardar_cache(
    conexion: sqlite3.Connection, url: str, dominios: Iterable[str], momento: datetime
) -> None:
    """Guarda los dominios de una consulta en `cache_paginas`, uno por línea."""
    conexion.execute(
        "INSERT OR REPLACE INTO cache_paginas"
        " (url, descargado_en, http_status, content_type, texto, bytes)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (url, marca(momento), 200, "text/plain", "\n".join(dominios), 0),
    )
    conexion.commit()


# --- T2: ámbito geográfico --------------------------------------------------


def filtrar_por_ambito(
    candidatas: Iterable[Candidata], *, criterios: Criterios
) -> tuple[tuple[Candidata, ...], tuple[Candidata, ...]]:
    """Separa las candidatas en (dentro del ámbito, descartadas).

    Es la misma regla que el filtro de ofertas, y por eso se reutilizan
    `provincia_conocida` y `esta_en_ambito` en vez de copiar la lista de
    provincias: una candidata con provincia conocida fuera de
    `desplazamiento.ambito` se descarta (una empresa de Madrid no entra por esta
    vía), y una **sin provincia conocida no se descarta**: se queda sin
    verificar, que es distinto de estar fuera.
    """
    dentro: list[Candidata] = []
    fuera: list[Candidata] = []

    for candidata in candidatas:
        provincia = provincia_conocida(candidata.provincia, criterios=criterios)
        if provincia is not None and not esta_en_ambito(provincia, criterios=criterios):
            fuera.append(candidata)
        else:
            dentro.append(candidata)

    return tuple(dentro), tuple(fuera)


# --- La pasada completa -----------------------------------------------------


def descubrir(
    *,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
    conexion: sqlite3.Connection,
    cliente: httpx.Client | None = None,
    ahora: Callable[[], datetime] | None = None,
    esperar: Callable[[float], None] = time.sleep,
    tope: int | None = None,
) -> InformeDescubrimiento:
    """Consulta las vías, filtra por ámbito y devuelve las candidatas.

    El tope sale de `presupuesto.max_candidatas_por_pasada` de
    `config/precios.yaml`; `tope` solo sirve para las pruebas. Se aplica
    **después** de filtrar y de quitar repetidas, para que el tope cuente
    candidatas que de verdad se proponen, y se **reparte por turnos entre las
    fuentes** (`repartir_por_turnos`): con un tope global y las fuentes en fila,
    la que más aporta se lo come entero y las demás se quedan en cero.

    `cliente` es para el buscador (y para las pruebas): el directorio y los
    parques se leen con `leer_url`, que crea su propio cliente con la allowlist
    vigilada en cada salto. No se le pasa uno de fuera porque eso desactivaría
    esa vigilancia.

    El limitador de tasa es **uno solo** para toda la pasada y se le pasa a
    `leer_url`: si cada lectura creara el suyo, las páginas de un mismo dominio
    se pedirían seguidas y el «1 petición por segundo por dominio» de
    `config/fuentes.yaml` no se cumpliría en las fuentes de varias páginas (el
    PTA solo tiene 47).
    """
    limite = precios.presupuesto.max_candidatas_por_pasada if tope is None else tope
    if limite <= 0:
        raise ValueError(
            f"El tope de candidatas por pasada tiene que ser mayor que cero: {limite}"
        )

    cliente_propio = cliente is None
    cliente_http = cliente or crear_cliente_http(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
        follow_redirects=True,
    )
    limitador = limitador_desde_politica(politica, esperar=esperar)

    try:
        fuentes = (
            _del_directorio(
                politica=politica,
                conexion=conexion,
                limitador=limitador,
                esperar=esperar,
                ahora=ahora,
            ),
            *(
                _del_parque(
                    parque,
                    politica=politica,
                    conexion=conexion,
                    limitador=limitador,
                    esperar=esperar,
                    ahora=ahora,
                )
                for parque in PARQUES
            ),
            _del_buscador(
                politica=politica,
                conexion=conexion,
                cliente=cliente_http,
                limitador=limitador,
                esperar=esperar,
                ahora=ahora,
            ),
        )
    finally:
        if cliente_propio:
            cliente_http.close()

    crudas = [candidata for fuente in fuentes for candidata in fuente.candidatas]
    dentro, fuera = filtrar_por_ambito(_sin_repetidas(crudas), criterios=criterios)
    propuestas, truncadas = repartir_por_turnos(dentro, limite)

    return InformeDescubrimiento(
        candidatas=tuple(propuestas),
        fuentes=fuentes,
        descartadas_ambito=fuera,
        truncadas=tuple(truncadas),
        sin_provincia=sum(
            1
            for candidata in propuestas
            if provincia_conocida(candidata.provincia, criterios=criterios) is None
        ),
        tope=limite,
    )


def repartir_por_turnos(
    candidatas: Sequence[Candidata], limite: int
) -> tuple[list[Candidata], list[Candidata]]:
    """Reparte el tope **por turnos** entre las fuentes: una candidata por vuelta.

    Devuelve (propuestas, truncadas). Cada fuente propone en el orden en que
    salió y se va rotando hasta agotar el tope o las fuentes, así que una fuente
    enorme no ahoga a las demás: con un tope global y las fuentes en fila, las
    549 empresas del PTA nunca llegarían a proponerse porque Cartuja sola tiene
    568.

    El reparto es determinista: el orden de las fuentes es el de su primera
    candidata (el de `PARQUES`, que es el de consulta) y dentro de cada fuente se
    respeta el orden en que llegaron. `truncadas` sigue el mismo turno, así que
    son exactamente las siguientes que habrían entrado.

    `limite` tiene que ser mayor que cero: lo valida `descubrir` antes.
    """
    por_fuente: dict[str, list[Candidata]] = {}
    for candidata in candidatas:
        por_fuente.setdefault(candidata.fuente, []).append(candidata)

    orden: list[Candidata] = []
    turno = 0
    while True:
        quedan = False
        for lista in por_fuente.values():
            if turno < len(lista):
                orden.append(lista[turno])
                quedan = True
        if not quedan:
            break
        turno += 1

    return orden[:limite], orden[limite:]


def _sin_repetidas(candidatas: Sequence[Candidata]) -> list[Candidata]:
    """Quita las candidatas repetidas por `nombre_normalizado`.

    Se queda la primera, que es la de la vía más fiable (el directorio y los
    parques se consultan antes que el buscador). Sin esto, las siete páginas del
    directorio propondrían siete veces la misma empresa y el tope se gastaría en
    repetidas.
    """
    vistas: set[str] = set()
    unicas: list[Candidata] = []

    for candidata in candidatas:
        clave = normalizar_nombre(candidata.nombre) or candidata.nombre.strip().lower()
        if not clave or clave in vistas:
            continue
        vistas.add(clave)
        unicas.append(candidata)

    return unicas


# --- T3: alta en `empresas` -------------------------------------------------


def alta_candidatas(
    candidatas: Sequence[Candidata],
    *,
    conexion: sqlite3.Connection,
    escribir: bool = True,
    ahora: datetime | None = None,
) -> ResultadoAlta:
    """Da de alta las candidatas como empresas de prospección, sin duplicar.

    Reutiliza `alta_empresa_objetivo` para el alta: es la función que ya sabe
    normalizar el nombre, respetar el `nombre_normalizado` único y no degradar a
    prospección una empresa que ya está en track de oferta. Aquí solo se añade
    la web, que esa función no recibe, y **solo** en la fila recién creada.

    `empresas.web` es única: si la web ya es de otra empresa no se pisa (el alta
    se queda sin web y se avisa) porque pisarla fundiría dos empresas en una.
    """
    momento = ahora or ahora_utc()
    creadas: list[str] = []
    ya_existian: list[str] = []
    avisos: list[str] = []

    for candidata in candidatas:
        if not escribir:
            if _existe(conexion, candidata.nombre):
                ya_existian.append(candidata.nombre)
            else:
                creadas.append(candidata.nombre)
            continue

        fuente_candidata = deducir_fuente_de_url(candidata.url_origen) or candidata.via
        try:
            alta = alta_empresa_objetivo(
                candidata.nombre,
                conexion=conexion,
                ahora=momento,
                fuente_origen=fuente_candidata,
            )
        except OfertaInvalida as exc:
            avisos.append(f"{candidata.nombre!r} no se dio de alta: {exc}")
            continue

        if not alta.creada:
            ya_existian.append(alta.nombre)
            continue

        creadas.append(alta.nombre)
        if candidata.web and not _poner_web(conexion, alta.empresa_id, candidata.web):
            avisos.append(
                f"{alta.nombre}: la web {candidata.web} ya es de otra empresa; "
                "se queda sin web"
            )

    return ResultadoAlta(
        creadas=tuple(creadas),
        ya_existian=tuple(ya_existian),
        avisos=tuple(avisos),
    )


def _existe(conexion: sqlite3.Connection, nombre: str) -> bool:
    """Dice si ya hay una empresa con ese `nombre_normalizado`."""
    normalizado = normalizar_nombre(nombre) or nombre.strip().lower()
    return (
        conexion.execute(
            "SELECT 1 FROM empresas WHERE nombre_normalizado = ?", (normalizado,)
        ).fetchone()
        is not None
    )


def _poner_web(
    conexion: sqlite3.Connection, empresa_id: int, web: str
) -> bool:
    """Guarda la web en una empresa recién creada. `False` si ya era de otra.

    No se pisa una web existente (`web IS NULL`): la fila puede haber cambiado
    entre el alta y este `UPDATE`, y la web de una empresa no es un dato que se
    pueda reasignar sin querer.
    """
    ocupada = conexion.execute(
        "SELECT 1 FROM empresas WHERE web = ? AND id <> ?", (web, empresa_id)
    ).fetchone()
    if ocupada is not None:
        return False

    with conexion:
        conexion.execute(
            "UPDATE empresas SET web = ? WHERE id = ? AND web IS NULL",
            (web, empresa_id),
        )
    return True


def _permitido(url: str, politica: Politica) -> bool:
    """Dice si `leer_url` aceptaría esa URL, sin tocar la red ni la caché."""
    return dominio_permitido(
        url,
        permitidos=politica.dominios_permitidos,
        prohibidos=politica.dominios_prohibidos,
    )


def _es_fuente(host: str, politica: Politica) -> bool:
    """Dice si el host es una de las fuentes del proyecto y no una empresa.

    Un resultado del BOE, del directorio o de un portal de empleo no es una
    empresa: son las fuentes que el proyecto ya conoce. Se comparan contra la
    allowlist en vez de contra una lista escrita aquí, para que añadir una fuente
    en `config/fuentes.yaml` no obligue a tocar este módulo.
    """
    return any(
        es_dominio_o_subdominio(host, permitido)
        for permitido in politica.dominios_permitidos
    )
