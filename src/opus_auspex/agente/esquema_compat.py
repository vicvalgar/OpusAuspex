"""Capa de compatibilidad bidireccional entre el esquema de ficha v2 y v3 genérico.

Permite usar nombres de campo neutros (`sede_objetivo`, `distancia_min_origen`)
sin romper ninguna ficha histórica v2 (`sede_sevilla`,
`distancia_min_coche_espartinas`) almacenada en SQLite.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parents[3]
RUTA_ESQUEMA_V2 = RAIZ / "schemas" / "ficha_empresa.schema.json"
RUTA_ESQUEMA_V3 = RAIZ / "schemas" / "ficha_empresa.v3.schema.json"

ALIAS_V2_A_V3: dict[str, str] = {
    "sede_sevilla": "sede_objetivo",
    "sede_local": "sede_objetivo",
    "distancia_min_coche_espartinas": "distancia_min_origen",
    "distancia_min_coche": "distancia_min_origen",
}
ALIAS_V3_A_V2: dict[str, str] = {
    "sede_objetivo": "sede_local",
    "distancia_min_origen": "distancia_min_coche",
}


def cargar_esquema_version(version: int = 2) -> dict[str, Any]:
    """Carga el JSON Schema v2 (por defecto) o v3 genérico."""
    ruta = RUTA_ESQUEMA_V3 if version == 3 else RUTA_ESQUEMA_V2
    return json.loads(ruta.read_text(encoding="utf-8"))


def convertir_datos(datos: Mapping[str, Any], mapa: Mapping[str, str]) -> dict[str, Any]:
    """Devuelve una copia de `datos` renombrando las claves según `mapa`."""
    salida: dict[str, Any] = {}
    for clave, valor in datos.items():
        destino = mapa.get(clave, clave)
        if destino not in salida:
            salida[destino] = valor
    return salida


def ficha_v2_a_v3(ficha: Mapping[str, Any]) -> dict[str, Any]:
    """Convierte una ficha v2 a nombres genéricos v3 sin mutar la original."""
    copia = dict(ficha)
    if isinstance(ficha.get("datos"), Mapping):
        copia["datos"] = convertir_datos(ficha["datos"], ALIAS_V2_A_V3)
    return copia


def ficha_v3_a_v2(ficha: Mapping[str, Any]) -> dict[str, Any]:
    """Convierte una ficha v3 a nombres v2 para persistencia retrocompatible."""
    copia = dict(ficha)
    if isinstance(ficha.get("datos"), Mapping):
        copia["datos"] = convertir_datos(ficha["datos"], ALIAS_V3_A_V2)
    return copia
