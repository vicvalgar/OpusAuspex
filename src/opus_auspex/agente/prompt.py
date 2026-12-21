"""Utilidad ligera para inyectar contexto de perfil en prompts sin romper compatibilidad."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def renderizar_bloque_perfil(criterios_crudos: Mapping[str, Any]) -> str:
    """Genera un bloque breve de contexto configurable para anexar al prompt."""
    perfil = criterios_crudos.get("perfil") or {}
    ubicacion = criterios_crudos.get("ubicacion") or {}
    puesto = criterios_crudos.get("puesto") or {}

    lineas = ["## Perfil activo (desde config/criterios.yaml)"]
    if perfil.get("nivel"):
        lineas.append(f"- Nivel objetivo: {perfil['nivel']}")
    if perfil.get("stack_principal"):
        lineas.append("- Stack principal: " + ", ".join(str(x) for x in perfil["stack_principal"]))
    if ubicacion.get("origen"):
        lineas.append(f"- Ciudad de origen: {ubicacion['origen']}")
    remoto = ubicacion.get("remoto") or {}
    if isinstance(remoto, Mapping) and remoto.get("desde"):
        lineas.append(f"- Remoto permitido desde: {remoto['desde']}")
    if puesto.get("validos"):
        muestra = ", ".join(str(x) for x in puesto["validos"][:8])
        lineas.append(f"- Títulos válidos (ejemplos): {muestra}")
    return "\n".join(lineas) + "\n"


def componer_prompt_sistema(base: str, criterios_crudos: Mapping[str, Any] | None = None) -> str:
    """Adjunta el perfil activo al prompt base si se proporciona configuración."""
    if not criterios_crudos:
        return base
    return f"{base.rstrip()}\n\n{renderizar_bloque_perfil(criterios_crudos)}"
