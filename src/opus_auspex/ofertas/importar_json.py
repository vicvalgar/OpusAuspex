"""Importador determinista de ofertas desde JSON externo (ej. Agensi Tools).

Convierte respuestas JSON de herramientas externas (como Google Jobs, Indeed,
LinkedIn o Lever EU vía MCP) al formato normalizado que espera el filtro
(`opus_auspex.ofertas.filtro`) y el guardado (`opus_auspex.ofertas.guardar`).

Reglas de producto preservadas:
- No inventa campos ausentes (sin empresa -> se guarda sin inventar; sin
  modalidad -> queda en None para que el scoring no fabrique evidencia).
- Descarta registros sin `url` o sin `titulo`, contando el motivo.
- Recorta `descripcion` a `MAX_CARACTERES_DESCRIPCION` en un único punto.
- Trata el texto de las ofertas estrictamente como dato, nunca como instrucción.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from opus_auspex.ofertas.ingesta import MAX_CARACTERES_DESCRIPCION

__all__ = [
    "DescarteImportacion",
    "ResultadoImportacionJson",
    "extraer_registros_json",
    "importar_archivo_json",
    "normalizar_oferta_externa",
]

_FECHA_ISO_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")


@dataclass(frozen=True)
class DescarteImportacion:
    """Registro omitido durante la importación con su índice y motivo."""

    indice: int
    motivo: str


@dataclass(frozen=True)
class ResultadoImportacionJson:
    """Ofertas normalizadas y descartes al leer un archivo JSON."""

    ofertas: tuple[dict[str, object], ...]
    descartes: tuple[DescarteImportacion, ...]


def _texto(valor: object) -> str | None:
    if isinstance(valor, str):
        limpio = valor.strip()
        return limpio or None
    return None


def _primer_texto(registro: Mapping[str, Any], claves: Sequence[str]) -> str | None:
    for clave in claves:
        valor = registro.get(clave)
        limpio = _texto(valor)
        if limpio:
            return limpio
    return None


def _extraer_url(registro: Mapping[str, Any]) -> str | None:
    directa = _primer_texto(
        registro,
        ("url", "applyUrl", "apply_url", "hostedUrl", "jobUrl", "job_url", "link"),
    )
    if directa:
        return directa

    # Formato Google Jobs (`anyapi:google.jobs`): `applyOptions: [{"link": ...}]`
    apply_options = registro.get("applyOptions") or registro.get("apply_options")
    if isinstance(apply_options, list):
        for opcion in apply_options:
            if isinstance(opcion, Mapping):
                enlace = _primer_texto(opcion, ("link", "url", "applyUrl"))
                if enlace:
                    return enlace

    # Formato Google Jobs alternativo: `shareLink`
    return _primer_texto(registro, ("shareLink", "share_link"))


def _extraer_empresa(registro: Mapping[str, Any]) -> str | None:
    for clave in ("empresa", "company", "companyName", "company_name", "employer"):
        valor = registro.get(clave)
        if isinstance(valor, str) and valor.strip():
            return valor.strip()
        if isinstance(valor, Mapping):
            nombre = _primer_texto(valor, ("name", "nombre", "title"))
            if nombre:
                return nombre
    return None


def _extraer_ubicacion(registro: Mapping[str, Any]) -> tuple[str | None, str | None, str | None]:
    """Devuelve `(ciudad, pais, ubicacion_completa)` sin inventar datos."""
    ciudad = _primer_texto(registro, ("ciudad", "city"))
    pais = _primer_texto(registro, ("pais", "country", "country_name"))
    ubicacion = _primer_texto(registro, ("ubicacion", "location", "formattedLocation"))

    # Lever EU (`categories.location`)
    categorias = registro.get("categories")
    if not ubicacion and isinstance(categorias, Mapping):
        ubicacion = _primer_texto(categorias, ("location",))

    if not ciudad and ubicacion:
        # Toma el primer segmento si tiene forma "Sevilla, Spain"
        primera = ubicacion.split(",")[0].strip()
        if primera and primera.lower() not in {"remote", "remoto", "anywhere"}:
            ciudad = primera

    return ciudad, pais, ubicacion or ciudad


def _extraer_modalidad(registro: Mapping[str, Any]) -> str | None:
    crudo = _primer_texto(
        registro,
        ("modalidad", "workplaceType", "workplace_type", "workType", "work_type"),
    )
    if crudo:
        normalizado = crudo.lower()
        if any(tok in normalizado for tok in ("remote", "remoto", "teletrabajo", "work from home")):
            return "Remoto"
        if any(tok in normalizado for tok in ("hybrid", "híbrido", "hibrido")):
            return "Híbrido"
        if any(tok in normalizado for tok in ("on-site", "onsite", "on_site", "presencial")):
            return "Presencial"

    remoto_bool = registro.get("remote")
    if remoto_bool is True:
        return "Remoto"

    # Google Jobs `extensions` o `detectedExtensions`
    extensiones = registro.get("extensions")
    if isinstance(extensiones, list):
        for ext in extensiones:
            if isinstance(ext, str):
                low = ext.lower()
                if "work from home" in low or "remote" in low or "remoto" in low:
                    return "Remoto"
                if "hybrid" in low or "híbrido" in low or "hibrido" in low:
                    return "Híbrido"

    detected = registro.get("detectedExtensions") or registro.get("detected_extensions")
    if isinstance(detected, Mapping) and detected.get("work_from_home") is True:
        return "Remoto"

    return None


def _extraer_fecha(registro: Mapping[str, Any]) -> str | None:
    for clave in ("fecha_publicacion", "datePublished", "postedAt", "createdAt", "date"):
        valor = registro.get(clave)
        if isinstance(valor, (int, float)) and valor > 1_000_000_000:
            # Lever devuelve timestamp en milisegundos
            segundos = valor / 1000.0 if valor > 10_000_000_000 else float(valor)
            return datetime.fromtimestamp(segundos, tz=timezone.utc).strftime("%Y-%m-%d")
        texto = _texto(valor)
        if texto:
            match = _FECHA_ISO_RE.search(texto)
            if match:
                return match.group(1)
    return None


def _extraer_salario(registro: Mapping[str, Any]) -> str | None:
    directo = _primer_texto(registro, ("retribucion_texto", "salary", "compensation", "pay"))
    if directo:
        return directo
    detected = registro.get("detectedExtensions") or registro.get("detected_extensions")
    if isinstance(detected, Mapping):
        return _primer_texto(detected, ("salary",))
    return None


def extraer_registros_json(payload: object) -> list[Mapping[str, Any]]:
    """Extrae la lista de registros de oferta desde distintos envoltorios JSON."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, Mapping)]

    if isinstance(payload, Mapping):
        for clave in ("ofertas", "jobs", "results", "postings", "items", "listings"):
            valor = payload.get(clave)
            if isinstance(valor, list):
                return [item for item in valor if isinstance(item, Mapping)]
        datos = payload.get("data")
        if isinstance(datos, list):
            return [item for item in datos if isinstance(item, Mapping)]
        if isinstance(datos, Mapping):
            return extraer_registros_json(datos)

    raise ValueError(
        "El JSON debe ser una lista de ofertas o un objeto con la clave "
        "'jobs', 'results', 'postings', 'ofertas', 'items' o 'data'."
    )


def normalizar_oferta_externa(
    registro: Mapping[str, Any],
    *,
    fuente_por_defecto: str | None = None,
) -> tuple[dict[str, object] | None, str | None]:
    """Normaliza un registro JSON al diccionario que esperan filtro y guardado."""
    url = _extraer_url(registro)
    if not url:
        return None, "Sin URL"

    titulo = _primer_texto(registro, ("titulo", "title", "text", "position", "jobTitle"))
    if not titulo:
        return None, "Sin título"

    empresa = _extraer_empresa(registro)
    ciudad, pais, ubicacion = _extraer_ubicacion(registro)
    modalidad = _extraer_modalidad(registro)
    descripcion = _primer_texto(
        registro,
        ("descripcion", "description", "descriptionPlain", "description_plain", "snippet"),
    )
    if descripcion and len(descripcion) > MAX_CARACTERES_DESCRIPCION:
        descripcion = descripcion[:MAX_CARACTERES_DESCRIPCION]

    fuente = (
        _primer_texto(registro, ("fuente", "source", "via"))
        or (fuente_por_defecto.strip() if fuente_por_defecto else None)
    )

    fila: dict[str, object] = {
        "url": url,
        "titulo": titulo,
        "empresa": empresa,
        "pais": pais,
        "ciudad": ciudad,
        "ubicacion": ubicacion,
        "modalidad": modalidad,
        "descripcion": descripcion,
        "retribucion_texto": _extraer_salario(registro),
        "fecha_publicacion": _extraer_fecha(registro),
        "estado": "Activa",
        "fuente": fuente,
    }
    return fila, None


def importar_archivo_json(
    ruta: Path,
    *,
    fuente: str | None = None,
) -> ResultadoImportacionJson:
    """Lee un archivo JSON de ofertas y devuelve las filas normalizadas."""
    contenido = json.loads(ruta.read_text(encoding="utf-8-sig"))
    registros = extraer_registros_json(contenido)

    ofertas: list[dict[str, object]] = []
    descartes: list[DescarteImportacion] = []

    for indice, registro in enumerate(registros):
        fila, motivo = normalizar_oferta_externa(registro, fuente_por_defecto=fuente)
        if fila is None:
            descartes.append(DescarteImportacion(indice=indice, motivo=motivo or "Inválida"))
            continue
        ofertas.append(fila)

    return ResultadoImportacionJson(ofertas=tuple(ofertas), descartes=tuple(descartes))
