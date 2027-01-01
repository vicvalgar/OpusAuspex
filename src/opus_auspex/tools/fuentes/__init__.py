"""Registro autodescubierto de fuentes de ofertas (S8).

Un adaptador por fuente, en un archivo propio dentro de este paquete y **sin
guion bajo delante** en el nombre (`manfred.py`, no `_manfred.py`). Cada módulo
declara una constante `SPEC` con un `FuenteSpec`:

    from opus_auspex.tools.fuentes import Atribucion, FuenteSpec

    def run(...) -> list[dict[str, str]]:
        ...

    SPEC = FuenteSpec(
        id="manfred",
        etiqueta="Manfred",
        modo="json",
        dominios=("getmanfred.com", "www.getmanfred.com"),
        atribucion=Atribucion(nombre="Manfred", url="https://www.getmanfred.com"),
        run=run,
    )

`descubrir()` recorre el paquete con `pkgutil` (no hay lista que mantener a
mano) y valida cada `SPEC`: `id` único, `modo` conocido, al menos un dominio,
atribución completa y una función `run` invocable. Un módulo del paquete sin
`SPEC` es un error, no se ignora en silencio: si no, un adaptador mal escrito
desaparecería del registro sin que nadie se enterase.

Forma normalizada de una oferta (diccionario de cadenas):

    titulo, empresa, ubicacion, url, fecha_publicacion, descripcion,
    salario_texto, fuente

Y, si el adaptador los sabe, dos datos opcionales más:

    modalidad, ubicaciones_adicionales

`modalidad` es el valor canónico de `ofertas.modalidad` (`Presencial`,
`Híbrido`, `Remoto`, `Extranjero`) cuando la fuente lo dice de forma
directa —Manfred lo da como `remotePercentage`— y **cadena vacía** cuando no:
vacío es «no se sabe», y es lo que deja `carga_desplazamiento` sin puntuar en
vez de inventar un valor neutro. `ubicaciones_adicionales` son las ubicaciones
que no caben en `ubicacion` (que se queda con la primera), unidas con ", ".

`url` y `titulo` son obligatorios: una oferta sin cualquiera de los dos se
descarta en el adaptador, no se rellena con suposiciones.
"""

from __future__ import annotations

import importlib
import pkgutil
import sqlite3
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica

__all__ = [
    "Atribucion",
    "ErrorFuente",
    "ErrorRegistroFuente",
    "FuenteSpec",
    "MODOS",
    "Oferta",
    "buscar_en_fuente",
    "descubrir",
    "registrar",
]

#: Una oferta normalizada: todas las claves son cadenas (vacías si no hay dato).
Oferta = dict[str, str]

#: Modos de consulta que entiende el registro.
MODOS = frozenset({"json", "html"})

#: Firma que debe aceptar el `run` de cada adaptador.
EjecutorFuente = Callable[..., list[Oferta]]


class ErrorRegistroFuente(Exception):
    """El registro no es válido: falta `SPEC`, un id se repite o un dato no encaja."""


class ErrorFuente(Exception):
    """Una fuente no respondió, respondió un estado inesperado o algo ilegible."""


@dataclass(frozen=True)
class Atribucion:
    """Cómo hay que acreditar el origen de las ofertas de una fuente.

    `obligatoria` sale de lo que exige cada fuente en `config/fuentes.yaml`: si
    la fuente pide atribución en la web, la oferta no debe publicarse sin ella.
    """

    nombre: str
    url: str
    obligatoria: bool = True


@dataclass(frozen=True)
class FuenteSpec:
    """Metadatos y ejecutor de una fuente de ofertas."""

    id: str
    etiqueta: str
    modo: str
    dominios: tuple[str, ...]
    atribucion: Atribucion
    run: EjecutorFuente


def registrar(registro: dict[str, FuenteSpec], spec: FuenteSpec) -> None:
    """Añade `spec` al registro validándolo antes.

    El `id` es la clave pública de la fuente (la que recibe `buscar_en_fuente`),
    así que dos adaptadores con el mismo id son un error de programación, no una
    preferencia: se lanza `ErrorRegistroFuente` en vez de quedarse con el último.
    """
    if not isinstance(spec, FuenteSpec):
        raise ErrorRegistroFuente(
            f"El registro solo admite FuenteSpec; llegó {type(spec).__name__}"
        )
    if not spec.id or not spec.id.strip():
        raise ErrorRegistroFuente(f"Una fuente del registro no declara 'id': {spec!r}")
    if spec.modo not in MODOS:
        raise ErrorRegistroFuente(
            f"La fuente {spec.id!r} declara modo {spec.modo!r}; "
            f"debe ser uno de {sorted(MODOS)}"
        )
    if not spec.dominios or not all(d.strip() for d in spec.dominios):
        raise ErrorRegistroFuente(
            f"La fuente {spec.id!r} no declara ningún dominio utilizable"
        )
    if (
        not isinstance(spec.atribucion, Atribucion)
        or not spec.atribucion.nombre.strip()
        or not spec.atribucion.url.strip()
    ):
        raise ErrorRegistroFuente(
            f"La fuente {spec.id!r} no tiene una atribución completa (nombre y URL)"
        )
    if not callable(spec.run):
        raise ErrorRegistroFuente(f"La fuente {spec.id!r} no tiene una función run()")
    if spec.id in registro:
        raise ErrorRegistroFuente(
            f"Hay dos fuentes con el id {spec.id!r} en el registro; "
            "los ids tienen que ser únicos"
        )
    registro[spec.id] = spec


_REGISTRO_POR_DEFECTO: dict[str, FuenteSpec] | None = None


def descubrir(modulos: Iterable[object] | None = None) -> dict[str, FuenteSpec]:
    """Descubre las fuentes del paquete y devuelve el registro indexado por id.

    Sin argumentos recorre el paquete con `pkgutil` (cacheado tras la primera
    carga). `modulos` existe para las pruebas: permite pasar módulos falsos
    (cualquier objeto con un atributo `SPEC`) sin crear archivos de verdad.
    """
    global _REGISTRO_POR_DEFECTO
    if modulos is None and _REGISTRO_POR_DEFECTO is not None:
        return dict(_REGISTRO_POR_DEFECTO)

    registro: dict[str, FuenteSpec] = {}
    candidatos = _modulos_del_paquete() if modulos is None else modulos

    for modulo in candidatos:
        spec = getattr(modulo, "SPEC", None)
        if spec is None:
            nombre = getattr(modulo, "__name__", repr(modulo))
            raise ErrorRegistroFuente(
                f"El módulo {nombre} no declara la constante SPEC; "
                "todo archivo del paquete (sin guion bajo) es un adaptador"
            )
        registrar(registro, spec)

    if modulos is None:
        _REGISTRO_POR_DEFECTO = dict(registro)

    return registro


def buscar_en_fuente(
    fuente: str,
    palabras: Sequence[str] = (),
    ubicacion: str | None = None,
    *,
    politica: Politica,
    conexion: sqlite3.Connection | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
) -> list[Oferta]:
    """Consulta una fuente concreta del registro y devuelve ofertas normalizadas.

    El filtro por `palabras` y `ubicacion` lo aplica cada adaptador, porque cada
    API acepta unos parámetros distintos: Manfred, por ejemplo, devuelve el
    listado y se filtra en código. `conexion` se pasa a los adaptadores HTML,
    que necesitan caché; los de API JSON la ignoran.
    """
    registro = descubrir()
    spec = registro.get(fuente)
    if spec is None:
        disponibles = ", ".join(sorted(registro)) or "ninguna"
        raise ErrorFuente(
            f"No hay ninguna fuente {fuente!r} en el registro; disponibles: {disponibles}"
        )

    return spec.run(
        politica=politica,
        conexion=conexion,
        palabras=tuple(palabras),
        ubicacion=ubicacion,
        cliente=cliente,
        limitador=limitador,
        esperar=esperar,
    )


def _modulos_del_paquete() -> list[object]:
    """Importa los módulos del paquete, saltando los que empiezan por guion bajo."""
    importados: list[object] = []
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        importados.append(importlib.import_module(f"{__name__}.{info.name}"))
    return importados
