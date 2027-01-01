"""Verificador en código de la ficha (S1 y S7).

El verificador decide **qué datos están respaldados** y la puntuación calcula la
nota solo sobre los que sobreviven. No llama al modelo: comprueba hechos, es
determinista y es gratis.

Por cada dato de tipo `confirmado` o `estimacion`, y por cada una de sus fuentes,
se comprueban tres cosas:

1. **El dominio está en la allowlist** (`dominio_permitido` con la política de
   `config/fuentes.yaml`). Se comprueba primero porque es la condición previa de
   todo lo demás: `leer_url` rechaza un dominio no permitido *sin tocar la red*,
   así que preguntarlo antes evita peticiones inútiles y da un motivo exacto.
2. **La URL responde.** Si el llamante ya tiene el texto descargado
   (`textos_por_url`), se usa y no se abre ningún socket. Si no, se lee con
   `leer_url`: un `404`, un `403`, un `robots.txt` que deniega o un fallo de
   descarga cuentan como "no responde".
3. **La cita aparece en el texto descargado de esa URL**, comparando con
   `normalizar` (minúsculas, sin puntuación y con espacios colapsados). Una cita
   **parcial no vale**: tiene que estar entera. La normalización no se reimplementa
   aquí: es la misma de `validador.normalizar`, la que fijó el spike de la Fase 0.5.

Regla de degradación: si **alguna** fuente de un dato falla, el dato pasa a
`tipo = "no_verificado"`, `valor = "No verificado"`, `confianza = "Baja"` y
`fuentes = []`. No se borra la ficha ni se descarta el dato: se degrada, y el
informe anota **qué comprobación falló y con qué URL**.

El resultado es una **ficha nueva** (copia profunda): la que se pasa no se muta.
Repetir la verificación sobre el mismo texto da exactamente el mismo informe.
"""

from __future__ import annotations

import copy
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from opus_auspex.agente.validador import TIPOS_CON_CITA_OBLIGATORIA, normalizar
from opus_auspex.config import Politica
from opus_auspex.tools.leer_url import (
    DescargaFallida,
    RobotsDeniega,
    TextoNoExtraible,
    UrlNoPermitida,
    _cliente_por_defecto,
    leer_url,
)
from opus_auspex.tools.limite import limitador_desde_politica
from opus_auspex.tools.urls import UrlInvalida, dominio_permitido

__all__ = [
    "COMPROBACION_CITA",
    "COMPROBACION_DOMINIO",
    "COMPROBACION_URL",
    "InformeVerificacion",
    "ResultadoCampo",
    "verificar_ficha",
]

#: La URL no respondió: 404, 403, robots que deniega o fallo de descarga.
COMPROBACION_URL = "url_responde"

#: El dominio de la fuente no está en la allowlist de `config/fuentes.yaml`.
COMPROBACION_DOMINIO = "dominio_permitido"

#: La cita no aparece entera en el texto descargado de su propia URL.
COMPROBACION_CITA = "cita_en_texto"

#: Fallos de `leer_url` que significan "esta URL no responde" y no revientan nada.
_FALLOS_DE_LECTURA = (
    DescargaFallida,
    TextoNoExtraible,
    RobotsDeniega,
    UrlNoPermitida,
    UrlInvalida,
    httpx.HTTPError,
)


@dataclass(frozen=True)
class ResultadoCampo:
    """Qué pasó con un campo de la ficha: sobrevivió o se degradó, y por qué."""

    campo: str
    sobrevive: bool
    comprobacion: str | None = None
    url: str | None = None
    motivo: str | None = None


@dataclass(frozen=True)
class InformeVerificacion:
    """Ficha verificada (copia) y el detalle de cada campo revisado."""

    ficha: dict[str, Any] = field(hash=False)
    campos: tuple[ResultadoCampo, ...] = ()

    @property
    def degradados(self) -> tuple[ResultadoCampo, ...]:
        """Campos que no pasaron la verificación, con su motivo."""
        return tuple(entrada for entrada in self.campos if not entrada.sobrevive)

    @property
    def ok(self) -> bool:
        """`True` si ningún campo se degradó."""
        return not self.degradados


def verificar_ficha(
    ficha: Mapping[str, Any],
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    textos_por_url: Mapping[str, str] | None = None,
    ahora: Callable[[], datetime] | datetime | None = None,
    dominios_empresa: frozenset[str] = frozenset(),
    esperar: Callable[[float], None] = time.sleep,
) -> InformeVerificacion:
    """Comprueba las fuentes de la ficha y devuelve una copia degradada + informe.

    `textos_por_url` es el texto ya descargado de cada URL: si una URL está ahí,
    no se toca la red. `ahora` se inyecta para probar la caducidad de la caché de
    `leer_url` sin depender del reloj real; se acepta un `datetime` o una función
    que lo devuelva.

    `dominios_empresa` permite aceptar la web corporativa de la empresa
    investigada, que por definición no puede estar en una allowlist fija. Por
    defecto está vacío, así que solo cuenta la allowlist.
    """
    verificada = copy.deepcopy(dict(ficha))
    datos = verificada.get("datos")
    if not isinstance(datos, dict):
        return InformeVerificacion(ficha=verificada, campos=())

    lector = _Lector(
        politica=politica,
        conexion=conexion,
        textos_por_url=textos_por_url or {},
        ahora=_reloj(ahora),
        dominios_empresa=dominios_empresa,
        esperar=esperar,
    )

    resultados: list[ResultadoCampo] = []
    try:
        for nombre, dato in datos.items():
            if not isinstance(dato, dict):
                continue
            if dato.get("tipo") not in TIPOS_CON_CITA_OBLIGATORIA:
                # Un dato ya `no_verificado` no tiene nada que verificar.
                continue
            fallo = _comprobar_dato(nombre, dato, lector)
            if fallo is None:
                resultados.append(ResultadoCampo(campo=nombre, sobrevive=True))
                continue
            _degradar(dato)
            resultados.append(fallo)
    finally:
        lector.close()

    return InformeVerificacion(ficha=verificada, campos=tuple(resultados))


def _reloj(
    ahora: Callable[[], datetime] | datetime | None,
) -> Callable[[], datetime] | None:
    """Adapta `ahora` a lo que espera `leer_url`: `None` o una función."""
    if ahora is None or callable(ahora):
        return ahora
    return lambda: ahora


def _degradar(dato: dict[str, Any]) -> None:
    """Deja el dato como `no_verificado` sin borrarlo de la ficha."""
    dato["valor"] = "No verificado"
    dato["tipo"] = "no_verificado"
    dato["confianza"] = "Baja"
    dato["fuentes"] = []


def _comprobar_dato(
    nombre: str, dato: dict[str, Any], lector: _Lector
) -> ResultadoCampo | None:
    """Comprueba todas las fuentes del dato. Devuelve el primer fallo o `None`."""
    fuentes = dato.get("fuentes")
    if not isinstance(fuentes, list) or not fuentes:
        return ResultadoCampo(
            campo=nombre,
            sobrevive=False,
            motivo="el dato no tiene ninguna fuente que lo respalde",
        )

    for fuente in fuentes:
        fallo = _comprobar_fuente(nombre, fuente, lector)
        if fallo is not None:
            return fallo
    return None


def _comprobar_fuente(
    nombre: str, fuente: Any, lector: _Lector
) -> ResultadoCampo | None:
    """Aplica las tres comprobaciones a una fuente. Devuelve el fallo o `None`."""
    if not isinstance(fuente, dict):
        return ResultadoCampo(
            campo=nombre, sobrevive=False, motivo="la fuente no es un objeto"
        )

    url = fuente.get("url")
    if not isinstance(url, str) or not url.strip():
        return ResultadoCampo(
            campo=nombre, sobrevive=False, motivo="la fuente no tiene 'url'"
        )

    if not lector.dominio_ok(url):
        return ResultadoCampo(
            campo=nombre,
            sobrevive=False,
            comprobacion=COMPROBACION_DOMINIO,
            url=url,
            motivo=(
                f"el dominio de {url} no está en la allowlist de "
                "config/fuentes.yaml"
            ),
        )

    texto_norm, error = lector.texto_normalizado(url)
    if texto_norm is None:
        return ResultadoCampo(
            campo=nombre,
            sobrevive=False,
            comprobacion=COMPROBACION_URL,
            url=url,
            motivo=f"la URL no responde: {error}",
        )

    cita = fuente.get("cita")
    if not isinstance(cita, str) or not cita.strip():
        return ResultadoCampo(
            campo=nombre,
            sobrevive=False,
            comprobacion=COMPROBACION_CITA,
            url=url,
            motivo=f"la fuente de {url} no tiene 'cita' que comprobar",
        )

    if normalizar(cita) not in texto_norm:
        return ResultadoCampo(
            campo=nombre,
            sobrevive=False,
            comprobacion=COMPROBACION_CITA,
            url=url,
            motivo=(
                f"la cita no aparece entera en el texto descargado de {url}"
            ),
        )
    return None


class _Lector:
    """Descarga (o reutiliza) el texto de cada URL una sola vez por verificación.

    La memoización no es un adorno: varias fuentes suelen citar la misma página y
    sin ella se pediría dos veces. También memoiza los fallos, para que el
    informe sea idéntico si se repite la verificación.
    """

    def __init__(
        self,
        *,
        politica: Politica,
        conexion: sqlite3.Connection,
        textos_por_url: Mapping[str, str],
        ahora: Callable[[], datetime] | None,
        dominios_empresa: frozenset[str],
        esperar: Callable[[float], None] = time.sleep,
    ) -> None:
        self._politica = politica
        self._conexion = conexion
        self._textos_por_url = textos_por_url
        self._ahora = ahora
        self._dominios_empresa = dominios_empresa
        # Un limitador solo para toda la verificacion: es el mismo "1 peticion
        # por segundo y dominio" que respeta el bucle. Sin el, la verificacion
        # de una misma empresa podia pedir al dominio sin pausa y chocar con
        # la tanda diaria programada.
        self._limitador = limitador_desde_politica(politica, esperar=esperar)
        self._cache: dict[str, tuple[str | None, str | None]] = {}
        self._cache_norm: dict[str, str] = {}
        self._cliente_http: httpx.Client | None = None

    def close(self) -> None:
        if self._cliente_http is not None:
            self._cliente_http.close()
            self._cliente_http = None

    def _cliente(self) -> httpx.Client:
        if self._cliente_http is None:
            self._cliente_http = _cliente_por_defecto(
                self._politica, dominios_empresa=self._dominios_empresa
            )
        return self._cliente_http

    def dominio_ok(self, url: str) -> bool:
        """Indica si la URL se puede descargar según la política."""
        try:
            return dominio_permitido(
                url,
                permitidos=self._politica.dominios_permitidos,
                prohibidos=self._politica.dominios_prohibidos,
                dominios_empresa=self._dominios_empresa,
            )
        except UrlInvalida:
            return False

    def texto(self, url: str) -> tuple[str | None, str | None]:
        """Devuelve `(texto, None)` o `(None, motivo del fallo)`."""
        if url not in self._cache:
            self._cache[url] = self._obtener(url)
        return self._cache[url]

    def texto_normalizado(self, url: str) -> tuple[str | None, str | None]:
        """Devuelve `(normalizar(texto), None)` memoizado por URL."""
        texto, error = self.texto(url)
        if texto is None:
            return None, error
        norm = self._cache_norm.get(url)
        if norm is None:
            norm = normalizar(texto)
            self._cache_norm[url] = norm
        return norm, None

    def _obtener(self, url: str) -> tuple[str | None, str | None]:
        """Usa el texto ya descargado si lo hay; si no, lee la URL."""
        if url in self._textos_por_url:
            return self._textos_por_url[url], None
        try:
            lectura = leer_url(
                url,
                conexion=self._conexion,
                politica=self._politica,
                dominios_empresa=self._dominios_empresa,
                cliente=self._cliente(),
                limitador=self._limitador,
                ahora=self._ahora,
            )
        except _FALLOS_DE_LECTURA as exc:
            return None, str(exc)
        return lectura.texto, None
