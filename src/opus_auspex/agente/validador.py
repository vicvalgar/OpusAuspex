"""Validación de la ficha del investigador (S7 y S8).

Dos capas, en este orden:

1. **El JSON Schema v2** de `schemas/ficha_empresa.schema.json`, con
   `jsonschema`. El schema ya cierra los enums, exige los 8 campos y rechaza
   propiedades de más.
2. **Las reglas que un schema no puede expresar**, que son las de la cita:
   - un dato `confirmado` o `estimacion` necesita al menos una fuente con `cita`
     no vacía (S8, `AGENTS.md`: sin cita no hay fuente);
   - la `cita` tiene que aparecer en el texto descargado de **esa** URL.

La comparación de la cita **normaliza espacios y puntuación**. El spike de la
Fase 0.5 lo demostró: sin normalizar se rechazan citas válidas, porque la página
trae saltos de línea y comas donde la ficha trae un espacio. Se comparan en
minúsculas, sin puntuación y con los espacios colapsados. No se quitan tildes:
"analitica" no es "analítica", y aceptarlo abriría la puerta a citas inventadas.

El resultado es siempre una **lista de errores legibles**, vacía si la ficha vale.
El llamante decide qué hace con ella: el cliente del modelo la manda de vuelta
para el reintento de reparación y `guardar_ficha` la usa para rechazar.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

_RE_NO_ALNUM_VAL = re.compile(r"[^\w\s]|_")

__all__ = [
    "RUTA_ESQUEMA",
    "TIPOS_CON_CITA_OBLIGATORIA",
    "cargar_esquema",
    "normalizar",
    "validar_ficha",
]

RAIZ = Path(__file__).resolve().parents[3]
RUTA_ESQUEMA = RAIZ / "schemas" / "ficha_empresa.schema.json"

#: Tipos de dato que solo existen si hay una cita que los respalde (S8).
TIPOS_CON_CITA_OBLIGATORIA = ("confirmado", "estimacion")

#: Caracteres de la cita que se repiten en el error. El mensaje acaba en
#: `ejecuciones.error` y en el log, así que se recorta: sin la cita no se puede
#: saber si el modelo parafraseó, citó otra página o citó de memoria.
RECORTE_DE_CITA = 120


@lru_cache(maxsize=8)
def _cargar_esquema_cacheado(
    ruta_str: str, mtime_ns: int, tamano: int
) -> dict[str, Any]:
    del mtime_ns, tamano
    return json.loads(Path(ruta_str).read_text(encoding="utf-8"))


@lru_cache(maxsize=8)
def _compilar_validador_cacheado(
    ruta_str: str, mtime_ns: int, tamano: int
) -> Any:
    from jsonschema import Draft202012Validator, FormatChecker

    esquema = _cargar_esquema_cacheado(ruta_str, mtime_ns, tamano)
    return Draft202012Validator(esquema, format_checker=FormatChecker())


def cargar_esquema(ruta: Path | None = None) -> dict[str, Any]:
    """Carga el JSON Schema de la ficha (cacheado por ruta, fecha y tamaño)."""
    archivo = (ruta or RUTA_ESQUEMA).resolve()
    stat = archivo.stat()
    return _cargar_esquema_cacheado(str(archivo), stat.st_mtime_ns, stat.st_size)


def normalizar(texto: str) -> str:
    """Deja el texto comparable: minúsculas, sin puntuación y con un espacio."""
    return " ".join(_RE_NO_ALNUM_VAL.sub(" ", texto.lower()).split())


def _recorte(cita: str) -> str:
    """La cita en una línea y recortada, para que el error quepa en el log."""
    limpia = " ".join(cita.split())
    if len(limpia) <= RECORTE_DE_CITA:
        return f"«{limpia}»"
    return f"«{limpia[:RECORTE_DE_CITA]}…»"


def _ruta(error: Any) -> str:
    """Ruta legible del error: `datos.sector.fuentes[0].cita`."""
    partes: list[str] = []
    for pieza in error.absolute_path:
        if isinstance(pieza, int):
            if partes:
                partes[-1] = f"{partes[-1]}[{pieza}]"
            else:
                partes.append(f"[{pieza}]")
        else:
            partes.append(str(pieza))
    return ".".join(partes) or "ficha"


def _errores_de_cita(
    ficha: dict[str, Any], textos_por_url: Mapping[str, str] | None
) -> list[str]:
    """Aplica S8 y la comprobación de que la cita está en el texto descargado."""
    errores: list[str] = []
    datos = ficha.get("datos")
    if not isinstance(datos, dict):
        return errores
    _textos_norm_cache: dict[str, str] = {}

    for campo, dato in datos.items():
        if not isinstance(dato, dict):
            continue
        tipo = dato.get("tipo")
        fuentes = dato.get("fuentes")
        if not isinstance(fuentes, list):
            continue

        citas = [
            fuente.get("cita")
            for fuente in fuentes
            if isinstance(fuente, dict)
        ]
        hay_cita = any(isinstance(cita, str) and cita.strip() for cita in citas)

        if tipo in TIPOS_CON_CITA_OBLIGATORIA and not hay_cita:
            errores.append(
                f"datos.{campo}: un dato {tipo!r} necesita al menos una fuente con "
                "'cita' no vacía; sin cita no hay fuente"
            )
            continue

        if textos_por_url is None:
            continue

        # Memoiza la normalización de cada página descargada (suele citarse
        # en 5-10 campos distintos dentro de la misma ficha).
        textos_norm = _textos_norm_cache
        for indice, fuente in enumerate(fuentes):
            if not isinstance(fuente, dict):
                continue
            cita = fuente.get("cita")
            if not isinstance(cita, str) or not cita.strip():
                continue
            url = fuente.get("url")
            if not isinstance(url, str) or not url:
                errores.append(f"datos.{campo}.fuentes[{indice}]: la fuente no tiene 'url'")
                continue
            texto = textos_por_url.get(url)
            if texto is None:
                errores.append(
                    f"datos.{campo}.fuentes[{indice}]: no hay texto descargado de {url}; "
                    "la cita no se puede comprobar"
                )
                continue
            norm_pag = textos_norm.get(url)
            if norm_pag is None:
                norm_pag = normalizar(texto)
                textos_norm[url] = norm_pag
            if normalizar(cita) not in norm_pag:
                errores.append(
                    f"datos.{campo}.fuentes[{indice}]: la cita no aparece en el texto "
                    f"descargado de {url}: {_recorte(cita)}"
                )

    return errores


def _errores_de_subnotas(ficha: dict[str, Any]) -> list[str]:
    """Rechaza incoherencias entre `no_verificado: true` y una nota positiva."""
    errores: list[str] = []
    subnotas = ficha.get("subnotas")
    if not isinstance(subnotas, dict):
        return errores
    for criterio, sub in subnotas.items():
        if not isinstance(sub, dict):
            continue
        nota = sub.get("nota")
        if (
            sub.get("no_verificado") is True
            and isinstance(nota, (int, float))
            and not isinstance(nota, bool)
            and float(nota) > 0
        ):
            errores.append(
                f"subnotas.{criterio}: si 'no_verificado' es true, 'nota' debe ser 0 "
                f"(o pon 'no_verificado': false si la nota {nota} está respaldada por las fuentes)"
            )
    return errores


def validar_ficha(
    ficha: Any,
    *,
    textos_por_url: Mapping[str, str] | None = None,
    esquema: dict[str, Any] | None = None,
    comprobar_coherencia_subnotas: bool = False,
) -> list[str]:
    """Valida la ficha y devuelve los errores legibles. Lista vacía = ficha válida.

    `textos_por_url` es el texto descargado de cada URL leída. Si se pasa, se
    comprueba que cada cita aparece en el texto de su propia URL; si es `None`,
    solo se comprueban el schema y la regla de cita obligatoria (útil para
    reparar un JSON antes de haber descargado nada).
    """
    if not isinstance(ficha, dict):
        return [
            "ficha: la respuesta debe ser un objeto JSON, "
            f"llegó {type(ficha).__name__}"
        ]

    if esquema is not None:
        from jsonschema import Draft202012Validator, FormatChecker

        validador = Draft202012Validator(
            esquema,
            format_checker=FormatChecker(),
        )
    else:
        archivo = RUTA_ESQUEMA.resolve()
        stat = archivo.stat()
        validador = _compilar_validador_cacheado(
            str(archivo), stat.st_mtime_ns, stat.st_size
        )
    errores = [f"{_ruta(error)}: {error.message}" for error in validador.iter_errors(ficha)]
    errores.extend(_errores_de_cita(ficha, textos_por_url))
    if comprobar_coherencia_subnotas:
        errores.extend(_errores_de_subnotas(ficha))
    return errores
