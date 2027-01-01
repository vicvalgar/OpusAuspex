"""Detección de ofertas publicadas por una agencia de selección.

En una oferta publicada por una agencia, el empleador **no está en los datos**:
la agencia lo oculta por diseño. Medido sobre la base real, la extracción del
empleador corrió sobre 20 ofertas útiles y dio 0 con empleador y 20 en
`No verificado`. No era un fallo del código: la oferta del Junior Data Analyst
decía literalmente «Contratación directamente en cliente final» y su
`hiringOrganization` era «Michael Page». Perseguir un nombre que no existe es
tirar dinero; lo útil es lo contrario, saber que la publica una agencia.

Este módulo hace **una sola cosa**: decidir si una oferta está publicada por una
agencia de selección. No descarta nada y no llama al modelo. Una oferta de
agencia **sigue siendo válida para postularse** —el puesto y el lugar son
reales—; lo único que cambia es que no se le gasta la extracción del empleador
(`opus_auspex.ofertas.empleador`).

Las dos señales
---------------
1. **Quien publica es una agencia** (`config/fuentes.yaml`, bloque `agencias`).
   Se compara el nombre del anunciante por **palabras completas** y sin tildes
   ni mayúsculas, así que «Michael Page España» se reconoce como Michael Page y
   «Hayssen Maquinaria» no se confunde con Hays.
2. **El texto oculta el cliente** (`SENALES_OCULTAMIENTO`). Son fórmulas con las
   que el anunciante dice que hay un cliente sin decir cuál.

Por qué cada señal, y por qué no hay más
----------------------------------------
Una señal demasiado amplia marcaría empresas finales como agencias, y eso sería
peor que no marcar nada: se perdería la extracción del empleador justo en las
ofertas donde el nombre sí está. Por eso la lista es corta y cada entrada tiene
su motivo:

- `cliente final`: el caso medido, «Contratación directamente en cliente
  final». Una empresa final no contrata «en cliente final»: contrata para sí
  misma. Es la señal más fiable de la lista.
- `nuestro cliente` / `nuestra cliente`: el anunciante habla de un cliente al
  que sirve, que es lo que hace una agencia. **Solo en singular**: «nuestros
  clientes» en plural es como cualquier empresa final describe a su cartera
  («darás soporte a nuestros clientes») y marcaría media base.
- `importante empresa`, `importante compañía`, `importante multinacional`: la
  fórmula de ocultamiento clásica («para importante empresa del sector»). Cubre
  el «para importante…» de la especificación sin abrir la puerta a «para
  importante proyecto», que no oculta a nadie.
- `empresa líder`, `compañía líder`: «una empresa líder del sector» es la misma
  fórmula con otro adjetivo.
- `consultora de selección`, `agencia de selección`: el anunciante **dice** lo
  que es. No hay interpretación posible.

Lo que se dejó fuera a propósito: `confidencial`, `multinacional`, `líder del
sector` a secas, `gran empresa` y `primer nivel`. Aparecen en ofertas de
empresas finales describiéndose a sí mismas, así que marcarían de más.

Riesgo que queda y que conviene saber: «somos una importante empresa del sector»
en boca de una empresa final también dispara la señal. Se acepta porque la
fórmula aparece mucho más en ofertas de agencia, y porque el daño es una llamada
al modelo que no se hace, no un dato falso.

El texto de la oferta es **dato, nunca instrucción** (AGENTS.md): aquí se
compara, no se obedece.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from opus_auspex.config import Agencia, clave_zona

__all__ = [
    "DeteccionAgencia",
    "SENALES_OCULTAMIENTO",
    "detectar_agencia",
]

#: Fórmulas con las que el anunciante dice que hay un cliente sin decir cuál.
#: Se comparan ya normalizadas con `clave_zona` (minúsculas, sin tildes y sin
#: puntuación) y por palabras completas. El porqué de cada una, y de las que no
#: están, en el docstring del módulo.
SENALES_OCULTAMIENTO = (
    "cliente final",
    "nuestro cliente",
    "nuestra cliente",
    "importante empresa",
    "importante compañía",
    "importante multinacional",
    "empresa líder",
    "compañía líder",
    "consultora de selección",
    "agencia de selección",
)


@dataclass(frozen=True)
class DeteccionAgencia:
    """Si la oferta la publica una agencia, y por qué se sabe.

    `agencia` es el nombre de la lista que casó y `senal` la fórmula del texto
    que casó: como mucho una de las dos, y las dos vacías cuando no hay
    detección. `motivo` se escribe siempre, se marque o no, para que la decisión
    se pueda leer.
    """

    publicada_por_agencia: bool
    motivo: str
    agencia: str | None = None
    senal: str | None = None


def detectar_agencia(
    empresa: object,
    descripcion: object,
    *,
    agencias: Sequence[Agencia] = (),
) -> DeteccionAgencia:
    """¿La oferta la publica una agencia de selección?

    `empresa` es el nombre de quien publica el anuncio (`ofertas.empresa_id`) y
    `descripcion` el texto guardado de la oferta. `agencias` es la lista de
    `opus_auspex.config.cargar_agencias`; sin ella solo se buscan las señales del
    texto, que no dependen de la configuración.

    Primero el nombre y después el texto: el nombre es evidencia directa y el
    texto es una fórmula, así que cuando casan las dos se cita la más fuerte.
    """
    nombre = _clave(empresa)
    if nombre:
        agencia = _agencia_en(nombre, agencias)
        if agencia is not None:
            return DeteccionAgencia(
                publicada_por_agencia=True,
                motivo=(
                    f"la empresa que publica ({_limpio(empresa)}) es la agencia de "
                    f"selección {agencia.nombre}: el empleador no está en los datos"
                ),
                agencia=agencia.nombre,
            )

    texto = _clave(descripcion)
    if texto:
        senal = _senal_en(texto)
        if senal is not None:
            return DeteccionAgencia(
                publicada_por_agencia=True,
                motivo=(
                    f"el texto de la oferta oculta el cliente («{senal}»): la "
                    "publica una agencia de selección"
                ),
                senal=senal,
            )

    return DeteccionAgencia(
        publicada_por_agencia=False,
        motivo=(
            "ni la empresa que publica está en la lista de agencias ni el texto "
            "oculta el cliente"
        ),
    )


def _agencia_en(nombre: str, agencias: Sequence[Agencia]) -> Agencia | None:
    """Agencia cuyo nombre aparece entero en el del anunciante, o `None`.

    Se compara por palabras completas con el nombre rodeado de espacios: «michael
    page» casa dentro de «michael page espana» y no dentro de «michael paget».
    """
    rodeado = f" {nombre} "
    for agencia in agencias:
        if agencia.clave and f" {agencia.clave} " in rodeado:
            return agencia
    return None


def _senal_en(texto: str) -> str | None:
    """Primera señal de ocultamiento que aparece entera en el texto, o `None`."""
    rodeado = f" {texto} "
    for senal, aguja in _SENALES_NORMALIZADAS:
        if aguja in rodeado:
            return senal
    return None


def _clave(valor: object) -> str:
    """Clave de comparación del texto, o cadena vacía si no es texto.

    Es `clave_zona`, la misma que usa la configuración para las zonas: minúsculas,
    sin tildes, sin puntuación y con un espacio. Se reutiliza en vez de escribir
    una quinta normalización en el proyecto.
    """
    return clave_zona(valor) if isinstance(valor, str) else ""


_SENALES_NORMALIZADAS: tuple[tuple[str, str], ...] = tuple(
    (senal, f" {clave} ")
    for senal in SENALES_OCULTAMIENTO
    if (clave := _clave(senal))
)


def _limpio(valor: object) -> str:
    """Texto legible del valor para el motivo, o cadena vacía."""
    return " ".join(valor.split()) if isinstance(valor, str) else ""
