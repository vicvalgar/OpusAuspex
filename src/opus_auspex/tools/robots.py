"""Lectura de `robots.txt` con caché y semántica de fallo (S2).

Regla de oro: **si `robots.txt` no se puede leer, la página no se descarga**
(`AGENTS.md`, `docs/04_PLAN_POR_FASES.md`). El orden de decisión es:

1. HTTP 200 → se interpreta con `ReglasRobots` (RFC 9309) y se decide por URL
   completa, ruta y query, usando nuestro User-Agent (`politica.user_agent`), no
   un `*` genérico.
2. HTTP 404 o 410 → no hay `robots.txt`: se permite.
3. HTTP 401, 403, 5xx, cualquier otro estado raro, timeout o error de red → se
   deniega.
4. Contenido ilegible (no decodifica, vacío o el intérprete falla) → se deniega.

El intérprete es propio (`ReglasRobots`) porque `urllib.robotparser` **no aplica
los comodines**: con la clase de la biblioteca estándar, `Disallow: /api/*`
(Remotive) no denegaba nada y `decidir` aprobaba rutas que el sitio prohíbe.
Lo que implementamos de RFC 9309:

- Grupos por `User-agent`, con `*` como grupo por defecto. **Gana el grupo más
específico que case**: el grupo propio no se suma al de `*`, lo sustituye.
- `Allow` y `Disallow`, con `*` como comodín de cualquier secuencia y `$` como
fin de ruta. Sin `$`, la regla es de prefijo.
- **Gana la regla más larga** (la más específica); a igual longitud, `Allow`.
- `Crawl-delay` se ignora: el ritmo ya lo impone `politica` (1 req/s).
- Sin reglas aplicables se permite todo.

El resultado se cachea en la tabla `cache_robots` durante
`politica.robots_cache_horas`. Es una tabla propia y no `cache_paginas`: un
`robots.txt` no es una fuente citable y no debe poder acabar en `fuentes.cita`.

`politica.robots_si_falla` decide qué hacer cuando el archivo no se puede leer;
el valor `denegar` de `config/fuentes.yaml` es el que implementa S2. Los fallos
de red **no** se cachean: son transitorios y cachearlos bloquearía el dominio
todo el día por un corte momentáneo.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Callable, Iterable
from urllib.parse import urlsplit

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.cache import ahora_utc, marca, vigente
from opus_auspex.tools.urls import dominio

# Estados que significan "este sitio no publica robots.txt".
ESTADOS_SIN_ROBOTS = frozenset({404, 410})
ESTADO_OK = 200


class RobotsDeniega(Exception):
    """`robots.txt` prohíbe la ruta, o no se pudo leer y la política es denegar."""


@dataclass(frozen=True)
class DecisionRobots:
    """Resultado de consultar `robots.txt`, con el motivo en lenguaje natural."""

    permitido: bool
    motivo: str


@dataclass(frozen=True)
class _Regla:
    """Una línea `Allow` o `Disallow` ya compilada a expresión regular."""

    permitir: bool
    patron: str
    expresion: re.Pattern[str] = field(repr=False, compare=False)

    def aplica(self, destino: str) -> bool:
        """Indica si la regla cubre `destino` (ruta + query de la URL)."""
        return self.expresion.match(destino) is not None

    @property
    def longitud(self) -> int:
        """Longitud del patrón: es la medida de especificidad de RFC 9309."""
        return len(self.patron)


@dataclass(frozen=True)
class _Grupo:
    """Un bloque de `robots.txt`: sus `User-agent` y sus reglas."""

    agentes: tuple[str, ...]
    reglas: tuple[_Regla, ...]


class ReglasRobots:
    """Intérprete de `robots.txt` según RFC 9309, con comodines `*` y `$`.

    Sustituye a `urllib.robotparser.RobotFileParser`, que no aplica comodines y
    resuelve por orden de aparición en vez de por especificidad.
    """

    def __init__(self, grupos: Iterable[_Grupo] = ()) -> None:
        self._grupos: tuple[_Grupo, ...] = tuple(grupos)

    @classmethod
    def desde_texto(cls, texto: str) -> "ReglasRobots":
        """Construye las reglas a partir del contenido de un `robots.txt`."""
        return cls(_agrupar(texto))

    def permite(self, url: str, user_agent: str) -> bool:
        """Decide si `user_agent` puede pedir `url` (ruta más query)."""
        reglas = self._reglas_para(user_agent)
        if not reglas:
            return True

        destino = ruta_con_query(url)
        ganadora: _Regla | None = None
        for regla in reglas:
            if not regla.aplica(destino):
                continue
            if ganadora is None or _mas_especifica(regla, ganadora):
                ganadora = regla

        return True if ganadora is None else ganadora.permitir

    def _reglas_para(self, user_agent: str) -> tuple[_Regla, ...]:
        """Devuelve las reglas del grupo que nos aplica.

        El grupo más específico que case gana y **sustituye** al de `*`; si
        ningún grupo nos nombra, se aplican las reglas de `*`. Varios grupos con
        el mismo `User-agent` se suman, como pide el RFC.
        """
        token = _token_producto(user_agent)
        propios: list[tuple[int, tuple[_Regla, ...]]] = []
        comodin: list[_Regla] = []

        for grupo in self._grupos:
            longitudes = [
                len(agente)
                for agente in grupo.agentes
                if agente != "*" and token.startswith(agente)
            ]
            if longitudes:
                propios.append((max(longitudes), grupo.reglas))
            elif "*" in grupo.agentes:
                comodin.extend(grupo.reglas)

        if not propios:
            return tuple(comodin)

        maxima = max(longitud for longitud, _ in propios)
        elegidas: list[_Regla] = []
        for longitud, reglas in propios:
            if longitud == maxima:
                elegidas.extend(reglas)
        return tuple(elegidas)


def _mas_especifica(candidata: _Regla, actual: _Regla) -> bool:
    """Indica si `candidata` gana a `actual`.

    Gana la regla más larga; a igual longitud gana `Allow`, sin importar el
    orden en que aparezcan en el archivo.
    """
    if candidata.longitud != actual.longitud:
        return candidata.longitud > actual.longitud
    return candidata.permitir and not actual.permitir


def _agrupar(texto: str) -> list[_Grupo]:
    """Parte el `robots.txt` en grupos de `User-agent` con sus reglas.

    Un `User-agent` después de una regla abre grupo nuevo. Se ignoran los
    comentarios (`#`), las líneas sin `:` y las directivas que no son `Allow`
    ni `Disallow` (`Sitemap`, `Crawl-delay`, ...).
    """
    grupos: list[_Grupo] = []
    agentes: list[str] = []
    reglas: list[_Regla] = []
    en_reglas = False

    for linea in texto.lstrip("\ufeff").splitlines():
        linea = linea.split("#", 1)[0].strip()
        if not linea or ":" not in linea:
            continue

        campo, _, valor = linea.partition(":")
        campo = campo.strip().lower()
        valor = valor.strip()

        if campo == "user-agent":
            if en_reglas:
                grupos.append(_Grupo(tuple(agentes), tuple(reglas)))
                agentes, reglas, en_reglas = [], [], False
            if valor:
                agentes.append(valor.lower())
            continue

        if campo not in ("allow", "disallow"):
            continue

        # Una regla cierra el bloque de `User-agent` aunque su valor venga
        # vacío: `Disallow:` sin ruta no prohíbe nada.
        en_reglas = True
        if agentes and valor:
            reglas.append(_Regla(campo == "allow", valor, _compilar(valor)))

    if agentes:
        grupos.append(_Grupo(tuple(agentes), tuple(reglas)))
    return grupos


def _compilar(patron: str) -> re.Pattern[str]:
    """Traduce un patrón de `robots.txt` a expresión regular.

    `*` casa cualquier secuencia y un `$` final ancla el fin de la ruta. Sin
    `$`, la regla es de prefijo, que es la semántica de RFC 9309.
    """
    ancla_final = patron.endswith("$")
    cuerpo = patron[:-1] if ancla_final else patron
    partes = [re.escape(parte) for parte in cuerpo.split("*")]
    return re.compile(".*".join(partes) + ("$" if ancla_final else ""))


def _token_producto(user_agent: str) -> str:
    """Devuelve el token de producto del User-Agent, en minúsculas.

    `opus-auspex-personal/1.0 (uso personal; contacto en el README)` se queda en
    `opus-auspex-personal`, que es contra lo que se compara cada `User-agent`.
    """
    primero = user_agent.strip().split(" ", 1)[0]
    return primero.split("/", 1)[0].lower()


def ruta_con_query(url: str) -> str:
    """Devuelve la ruta y la query de `url`: lo que compara `robots.txt`.

    La decisión es por URL completa, no solo por ruta: `Disallow: /*search=`
    solo tiene sentido si se mira la query.
    """
    partes = urlsplit(url.strip())
    destino = partes.path or "/"
    if partes.query:
        destino = f"{destino}?{partes.query}"
    return destino


def decidir(
    conexion: sqlite3.Connection,
    url: str,
    *,
    politica: Politica,
    cliente: httpx.Client,
    ahora: Callable[[], datetime] | None = None,
) -> DecisionRobots:
    """Decide si `url` se puede descargar según el `robots.txt` de su dominio.

    Usa la caché si la entrada tiene menos de `politica.robots_cache_horas`; si
    no, descarga `robots.txt` y la refresca. Nunca lanza por un fallo de red: un
    fallo se traduce en denegación (o en permiso, si la política lo dice).
    """
    host = dominio(url)
    momento = (ahora or ahora_utc)()
    ttl = timedelta(hours=politica.robots_cache_horas)

    guardada = _leer_cache(conexion, host)
    if guardada is not None and vigente(guardada["descargado_en"], momento, ttl):
        return _decidir_con_robots(
            estado=int(guardada["http_status"]),
            contenido=guardada["contenido"],
            url=url,
            politica=politica,
        )

    estado, contenido = _descargar(cliente, url, politica)
    if estado is not None:
        _guardar_cache(conexion, host, estado, contenido, momento)

    return _decidir_con_robots(
        estado=estado, contenido=contenido, url=url, politica=politica
    )


def url_robots(url: str) -> str:
    """Devuelve la URL de `robots.txt` del mismo origen que `url`."""
    partes = urlsplit(url.strip())
    return f"{partes.scheme.lower()}://{partes.hostname}/robots.txt"


def contenido_cacheado(conexion: sqlite3.Connection, url: str) -> str | None:
    """Devuelve el `robots.txt` cacheado del dominio de `url`, o `None`.

    Permite reutilizar sus líneas `Sitemap:` sin una segunda descarga: el
    archivo ya se leyó para decidir si la página se podía pedir.
    """
    fila = _leer_cache(conexion, dominio(url))
    return None if fila is None else fila["contenido"]


def _descargar(
    cliente: httpx.Client, url: str, politica: Politica
) -> tuple[int | None, str | None]:
    """Pide `robots.txt` y devuelve `(estado, contenido)`.

    `estado` es `None` cuando no hubo respuesta (timeout o error de red).
    `contenido` es `None` cuando el cuerpo no se puede decodificar como texto.
    """
    try:
        respuesta = cliente.get(url_robots(url))
    except httpx.HTTPError:
        return None, None

    try:
        contenido: str | None = respuesta.content.decode("utf-8")
    except UnicodeDecodeError:
        contenido = None

    return respuesta.status_code, contenido


@lru_cache(maxsize=128)
def _reglas_cacheadas(contenido: str) -> ReglasRobots:
    """Parsea y compila un `robots.txt` una sola vez por contenido distinto."""
    return ReglasRobots.desde_texto(contenido)


def _decidir_con_robots(
    *, estado: int | None, contenido: str | None, url: str, politica: Politica
) -> DecisionRobots:
    """Aplica la semántica de fallo a lo que se obtuvo de `robots.txt`."""
    si_falla_permite = _permitir_si_falla(politica)

    if estado is None:
        return DecisionRobots(
            si_falla_permite,
            "no se pudo leer robots.txt (timeout o error de red)",
        )

    if estado in ESTADOS_SIN_ROBOTS:
        return DecisionRobots(True, f"el sitio no publica robots.txt (HTTP {estado})")

    if estado != ESTADO_OK:
        return DecisionRobots(
            si_falla_permite, f"robots.txt respondió HTTP {estado}"
        )

    if contenido is None or not contenido.strip():
        return DecisionRobots(
            si_falla_permite, "robots.txt ilegible o vacío"
        )

    try:
        permitido = _reglas_cacheadas(contenido).permite(
            url, politica.user_agent
        )
    except Exception:  # noqa: BLE001 - el intérprete no documenta sus errores
        # Ante cualquier fallo del intérprete se aplica la política de fallo: no
        # podemos demostrar que la ruta esté permitida.
        return DecisionRobots(si_falla_permite, "robots.txt no se pudo interpretar")

    if permitido:
        return DecisionRobots(True, "robots.txt permite la ruta")
    return DecisionRobots(
        False, f"robots.txt prohíbe la ruta para {politica.user_agent!r}"
    )


def _permitir_si_falla(politica: Politica) -> bool:
    """Traduce `politica.robots_si_falla` a un booleano.

    Solo `denegar` deniega; cualquier otro valor deja pasar. El valor lo pone
    `config/fuentes.yaml`, no el código.
    """
    return politica.robots_si_falla.strip().lower() != "denegar"


def _leer_cache(conexion: sqlite3.Connection, host: str) -> sqlite3.Row | None:
    """Devuelve la fila de `cache_robots` del dominio, si existe."""
    return conexion.execute(
        "SELECT descargado_en, http_status, contenido FROM cache_robots WHERE dominio = ?",
        (host,),
    ).fetchone()


def _guardar_cache(
    conexion: sqlite3.Connection,
    host: str,
    estado: int,
    contenido: str | None,
    momento: datetime,
) -> None:
    """Guarda o refresca la entrada de `robots.txt` del dominio."""
    conexion.execute(
        "INSERT OR REPLACE INTO cache_robots (dominio, descargado_en, http_status, contenido)"
        " VALUES (?, ?, ?, ?)",
        (host, marca(momento), estado, contenido),
    )
    conexion.commit()
