"""Carga y aplicación de Role Packs (`profiles/*/pack.yaml`).

Permite a terceros adaptar títulos objetivo, señales de filtrado y catálogo de
keywords a cualquier puesto o ciudad sin editar código Python.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

RAIZ = Path(__file__).resolve().parents[2]
DIR_PROFILES = RAIZ / "profiles"


@dataclass(frozen=True)
class RolePack:
    """Definición cargada de un pack de puesto."""

    id: str
    nombre: str
    descripcion: str
    puesto: dict[str, Any]
    keywords: list[dict[str, Any]]
    ruta: Path


def listar_packs(directorio: Path | None = None) -> list[RolePack]:
    """Lista todos los Role Packs válidos disponibles ordenados por id."""
    base = directorio or DIR_PROFILES
    if not base.is_dir():
        return []
    packs: list[RolePack] = []
    for archivo in sorted(base.glob("*/pack.yaml")):
        packs.append(cargar_pack(archivo.parent.name, directorio=base))
    return packs


def cargar_pack(pack_id: str, *, directorio: Path | None = None) -> RolePack:
    """Carga un Role Pack por su nombre de carpeta."""
    base = directorio or DIR_PROFILES
    ruta = base / pack_id / "pack.yaml"
    if not ruta.is_file():
        disponibles = ", ".join(p.name for p in sorted(base.glob("*")) if (p / "pack.yaml").is_file())
        raise FileNotFoundError(
            f"No existe el Role Pack {pack_id!r}. Disponibles: {disponibles or 'ninguno'}"
        )
    datos = yaml.safe_load(ruta.read_text(encoding="utf-8")) or {}
    return RolePack(
        id=str(datos.get("id") or pack_id),
        nombre=str(datos.get("nombre") or pack_id),
        descripcion=str(datos.get("descripcion") or ""),
        puesto=dict(datos.get("puesto") or {}),
        keywords=list(datos.get("keywords") or []),
        ruta=ruta,
    )


def generar_keywords_yaml(pack: RolePack, *, tengo: list[str] | None = None) -> dict[str, Any]:
    """Convierte las keywords de un Role Pack al formato de `config/keywords.yaml`."""
    categorias: list[dict[str, Any]] = []
    for cat in pack.keywords:
        categorias.append(
            {
                "id": str(cat["id"]),
                "nombre": str(cat["nombre"]),
                "keywords": [
                    {"nombre": str(item["nombre"]), "alias": list(item.get("alias") or [item["nombre"]])}
                    for item in cat.get("items") or []
                ],
            }
        )
    return {
        "version": 1,
        "mi_cv": {"tengo": list(tengo or [])},
        "categorias": categorias,
    }


def aplicar_pack(
    pack: RolePack,
    *,
    ruta_criterios: Path,
    ruta_keywords: Path,
    origen: str | None = None,
    pais: str | None = None,
    nivel: str | None = None,
    skills_cv: list[str] | None = None,
) -> None:
    """Escribe una configuración adaptada a partir del pack sin borrar pesos existentes."""
    criterios: dict[str, Any] = {}
    if ruta_criterios.is_file():
        criterios = yaml.safe_load(ruta_criterios.read_text(encoding="utf-8")) or {}

    if nivel:
        criterios.setdefault("perfil", {})["nivel"] = nivel
    if origen:
        criterios.setdefault("ubicacion", {})["origen"] = origen
    if pais:
        criterios.setdefault("ubicacion", {}).setdefault("remoto", {})["desde"] = pais

    puesto = criterios.setdefault("puesto", {})
    for clave in (
        "validos",
        "relacionados_menos_peso",
        "descartar",
        "senales_datos",
        "marcadores_practicas",
        "seniority_no_junior",
    ):
        if clave in pack.puesto:
            puesto[clave] = list(pack.puesto[clave])

    ruta_criterios.parent.mkdir(parents=True, exist_ok=True)
    ruta_criterios.write_text(
        yaml.safe_dump(criterios, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    keywords_data = generar_keywords_yaml(pack, tengo=skills_cv)
    ruta_keywords.parent.mkdir(parents=True, exist_ok=True)
    ruta_keywords.write_text(
        yaml.safe_dump(keywords_data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
