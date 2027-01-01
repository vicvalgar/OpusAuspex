"""Distancia desde el origen configurado en `criterios.yaml` y su marca.

La distancia **no** se calcula con una API de rutas: es una tabla de tiempos
precalculados en `config/criterios.yaml`, bajo `desplazamiento.tiempos_por_zona`.
Es una decisión explícita: predecible, gratis, sin dependencias y revisable a
mano. Aquí no hay ni un minuto escrito en el código.

Reglas (knowledge/01 §5 y §5.1, knowledge/02 §4.2):

- Una localidad que no está en la tabla devuelve `None`: **no se estima**. Un
  dato inventado es peor que un dato ausente, porque no se puede distinguir.
- `Dentro` hasta el último corte de `desplazamiento.cortes_min` (40 min hoy),
  `Límite` en el tramo siguiente (41-50) y `Fuera de rango` por encima de
  `desplazamiento.fuera_de_rango_mas_de` (más de 50). Los tres números salen de
  la configuración.
- Una oferta de modalidad `Extranjero` **no mide distancia**: knowledge/02 dice
  que no aplica y que puntúa 10. Su marca es `No aplica (extranjero)`.

Además de medir, aquí se **reconoce la provincia** de una localidad
(`provincia_conocida`) y se dice si está en el ámbito del perfil
(`esta_en_ambito`). Son dos preguntas distintas de la distancia: «Almería» es
una provincia conocida y no tiene minutos en la tabla. Saber lo primero permite
descartar con motivo; lo segundo, no inventar una estimación.

Todo es puro: sin red, sin reloj y sin base de datos. La misma localidad da
siempre los mismos minutos.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from opus_auspex.config import Criterios, ZonaTiempo, clave_zona

__all__ = [
    "MARCA_DENTRO",
    "MARCA_EXTRANJERO",
    "MARCA_FUERA_DE_RANGO",
    "MARCA_LIMITE",
    "MARCA_SIN_VERIFICAR",
    "MODALIDAD_EXTRANJERO",
    "localidad_fuera_de_alcance",
    "MODALIDAD_REMOTO",
    "Medicion",
    "buscar_zona",
    "esta_en_ambito",
    "marca_distancia",
    "medir_distancia",
    "minutos_hasta_zona",
    "provincia_conocida",
]

#: Marcas de la distancia (S4). "Sin verificar" no es un tramo: es la ausencia
#: de dato, y por eso no se confunde con "Dentro".
MARCA_DENTRO = "Dentro"
MARCA_LIMITE = "Límite"
MARCA_FUERA_DE_RANGO = "Fuera de rango"
MARCA_SIN_VERIFICAR = "Sin verificar"

#: Marca propia del extranjero: no aplica distancia (knowledge/02 §4.2).
MARCA_EXTRANJERO = "No aplica (extranjero)"

#: Valor canónico de `modalidad` que no mide distancia.
MODALIDAD_EXTRANJERO = "Extranjero"

#: Modalidad en la que la ubicación **no descarta** nada: un remoto desde
#: Barcelona se queda (knowledge/02 §4.2). El filtro lo usa para no aplicar el
#: alcance geográfico, no para medir.
MODALIDAD_REMOTO = "Remoto"

#: Separadores que trocean una localidad compuesta: "Dos Hermanas, Sevilla",
#: "La Rinconada (Sevilla)", "Sevilla / remoto". Se parte por ellos porque la
#: primera parte suele ser el municipio y el resto la provincia, y así "Dos
#: Hermanas, Sevilla" no cae en los minutos de la capital.
_SEPARADORES = re.compile(r"[,;/()\[\]|]|\s+-\s+")
_SEPARADORES_SEDES = re.compile(r"[;|]")


@dataclass(frozen=True)
class Medicion:
    """Resultado de medir una oferta: minutos, marca y zona reconocida."""

    minutos: int | None
    marca: str
    zona: str | None = None

    @property
    def verificada(self) -> bool:
        """Hay distancia medida (no vale para el extranjero ni para lo ausente)."""
        return self.minutos is not None


@lru_cache(maxsize=16)
def _indice_zonas_cacheado(
    tiempos: tuple[ZonaTiempo, ...],
) -> dict[str, ZonaTiempo]:
    indice: dict[str, ZonaTiempo] = {}
    for zona in tiempos:
        indice[clave_zona(zona.zona)] = zona
        for alias in zona.alias:
            indice[clave_zona(alias)] = zona
    return indice


def _indice(criterios: Criterios) -> dict[str, ZonaTiempo]:
    """Índice clave normalizada -> zona, cacheado sobre la tupla inmutable."""
    return _indice_zonas_cacheado(criterios.desplazamiento_tiempos)


def buscar_zona(localidad: str | None, *, criterios: Criterios) -> ZonaTiempo | None:
    """Zona de la tabla que corresponde a la localidad, o `None` si no hay.

    La comparación no distingue mayúsculas ni tildes. Si la localidad viene
    compuesta ("Dos Hermanas, Sevilla") se prueban sus partes en orden y gana la
    primera que esté en la tabla: el municipio antes que la provincia. Si lista
    varias sedes separadas por `;` o `|` ("A Coruña; Sevilla"), elige la zona
    medida más cercana al origen configurado.
    """
    if not isinstance(localidad, str) or not localidad.strip():
        return None

    indice = _indice(criterios)
    sedes = [s.strip() for s in _SEPARADORES_SEDES.split(localidad) if s.strip()]
    if len(sedes) <= 1:
        for trozo in _SEPARADORES.split(localidad):
            clave = clave_zona(trozo)
            if not clave:
                continue
            zona = indice.get(clave)
            if zona is not None:
                return zona
        return None

    zonas_encontradas: list[ZonaTiempo] = []
    for sede in sedes:
        for trozo in _SEPARADORES.split(sede):
            clave = clave_zona(trozo)
            if not clave:
                continue
            zona = indice.get(clave)
            if zona is not None:
                zonas_encontradas.append(zona)
                break
    if not zonas_encontradas:
        return None
    return min(zonas_encontradas, key=lambda z: z.minutos)


@lru_cache(maxsize=16)
def _indice_textos_cacheado(entradas: tuple[str, ...]) -> dict[str, str]:
    indice: dict[str, str] = {}
    for entrada in entradas:
        clave = clave_zona(entrada)
        if clave:
            indice[clave] = entrada
    return indice


def _indice_provincias(criterios: Criterios) -> dict[str, str]:
    """Índice clave normalizada -> provincia, cacheado sobre la tupla inmutable."""
    return _indice_textos_cacheado(criterios.desplazamiento_provincias)


def provincia_conocida(localidad: str | None, *, criterios: Criterios) -> str | None:
    """Provincia española que nombra la localidad, o `None` si no es una provincia.

    Responde a «¿esto es una provincia?», no a «¿cuánto tarda?»: «Almería»
    devuelve `Almería` aunque no tenga minutos en la tabla de tiempos, y
    «Utrera» devuelve `None` porque es un municipio.

    La comparación no distingue mayúsculas ni tildes y usa la misma clave que la
    tabla de tiempos (`clave_zona`). Si la localidad viene compuesta («Roquetas
    de Mar, Almería») se prueban sus partes en orden. Si lista varias sedes
    separadas por `;` o `|` («A Coruña; Sevilla»), prioriza cualquier provincia
    que esté dentro de `desplazamiento.ambito`.
    """
    if not isinstance(localidad, str) or not localidad.strip():
        return None

    indice = _indice_provincias(criterios)
    encontradas: list[str] = []
    for trozo in _SEPARADORES.split(localidad):
        clave = clave_zona(trozo)
        if clave and clave in indice:
            encontradas.append(indice[clave])
    if not encontradas:
        return None
    for provincia in encontradas:
        if esta_en_ambito(provincia, criterios=criterios):
            return provincia
    return encontradas[0]


@lru_cache(maxsize=16)
def _ambito_claves_cacheado(ambito: tuple[str, ...]) -> frozenset[str]:
    return frozenset(clave for item in ambito if (clave := clave_zona(item)))


def esta_en_ambito(provincia: str | None, *, criterios: Criterios) -> bool:
    """`True` si la provincia está en `desplazamiento.ambito` (S5).

    El ámbito es la decisión del usuario: las provincias que el perfil considera
    a su alcance. Una provincia que no está en la lista, o una localidad que no
    es una provincia (`None`), no están en el ámbito.
    """
    if not isinstance(provincia, str) or not provincia.strip():
        return False
    return clave_zona(provincia) in _ambito_claves_cacheado(
        criterios.desplazamiento_ambito
    )


def _indice_fuera_de_alcance(criterios: Criterios) -> dict[str, str]:
    """Índice clave normalizada -> localidad extranjera, como el de provincias."""
    return _indice_textos_cacheado(criterios.desplazamiento_fuera_de_alcance)


def localidad_fuera_de_alcance(
    localidad: str | None, *, criterios: Criterios
) -> str | None:
    """País o ciudad de `desplazamiento.localidades_fuera_de_alcance`, o `None`.

    Responde a «¿esto está fuera de España?», no a «¿está lejos?»: «Budapest»
    devuelve `Budapest` y «Utrera» devuelve `None`. No reconocer una localidad
    no es motivo para descartar nada; solo descarta lo que se reconoce, y por
    eso la lista es una decisión explícita de `config/criterios.yaml`.
    """
    if not isinstance(localidad, str) or not localidad.strip():
        return None

    indice = _indice_fuera_de_alcance(criterios)
    for trozo in _SEPARADORES.split(localidad):
        clave = clave_zona(trozo)
        if clave and clave in indice:
            return indice[clave]
    return None


def minutos_hasta_zona(localidad: str | None, *, criterios: Criterios) -> int | None:
    """Minutos estimados desde el origen configurado, o `None` si no se reconoce.

    `None` significa "no verificado", no "cero": no se estima una distancia que
    la tabla no trae (knowledge/02 §4: si no hay dato, "No verificado").
    """
    zona = buscar_zona(localidad, criterios=criterios)
    return zona.minutos if zona is not None else None


def marca_distancia(minutos: int | None, *, criterios: Criterios) -> str:
    """Marca del tramo: `Dentro`, `Límite` o `Fuera de rango` (S4).

    Los cortes salen de `desplazamiento.cortes_min` y
    `desplazamiento.fuera_de_rango_mas_de`: el último corte cierra el tramo
    "Dentro" (40 min hoy) y lo que pasa de `fuera_de_rango_mas_de` queda fuera.
    Con `minutos=None` la marca es `Sin verificar`, porque no hay distancia que
    marcar.
    """
    if minutos is None:
        return MARCA_SIN_VERIFICAR
    if isinstance(minutos, bool) or not isinstance(minutos, int):
        raise TypeError(f"Los minutos tienen que ser un entero; llegó {minutos!r}")
    if minutos < 0:
        raise ValueError(f"Los minutos no pueden ser negativos; llegó {minutos}")

    if minutos > criterios.desplazamiento_fuera_de_rango:
        return MARCA_FUERA_DE_RANGO
    if criterios.desplazamiento_cortes and minutos > criterios.desplazamiento_cortes[-1]:
        return MARCA_LIMITE
    return MARCA_DENTRO


def medir_distancia(
    localidad: str | None, modalidad: str | None, *, criterios: Criterios
) -> Medicion:
    """Mide la distancia de una oferta y devuelve minutos, marca y zona.

    Es la puerta que usa el filtro, porque hay dos casos que no son "medir":
    una oferta de modalidad `Extranjero` no mide distancia (marca propia, sin
    minutos) y una localidad que no está en la tabla queda `Sin verificar`. En
    ninguno de los dos se inventa una estimación.
    """
    if isinstance(modalidad, str) and modalidad.strip() == MODALIDAD_EXTRANJERO:
        return Medicion(minutos=None, marca=MARCA_EXTRANJERO, zona=None)

    zona = buscar_zona(localidad, criterios=criterios)
    if zona is None:
        return Medicion(minutos=None, marca=MARCA_SIN_VERIFICAR, zona=None)

    return Medicion(
        minutos=zona.minutos,
        marca=marca_distancia(zona.minutos, criterios=criterios),
        zona=zona.zona,
    )
