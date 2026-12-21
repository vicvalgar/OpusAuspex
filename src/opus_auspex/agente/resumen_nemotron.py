"""Generador de resúmenes locales de empresa con modelos de Ollama (Nemotron / Gemma).

Permite a la persona obtener resúmenes rápidos de qué hace una empresa, su stack
tecnológico, sedes, empleados y enlaces a LinkedIn / Glassdoor corriendo 100% en local
en su GPU sin gastar tokens de API.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote_plus
import httpx

from opus_auspex.entorno import leer_env

MODELO_NEMOTRON = "hf.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB:Q4_K_M"
OLLAMA_BASE_URL = "http://127.0.0.1:11434"
OLLAMA_API_URL = f"{OLLAMA_BASE_URL}/api/generate"
OLLAMA_TAGS_URL = f"{OLLAMA_BASE_URL}/api/tags"


def configuracion_local() -> tuple[str, str]:
    """Devuelve `(url_base, modelo)` desde `.env` con defaults retrocompatibles."""
    variables = leer_env()
    url_base = (variables.get("LOCAL_LLM_BASE_URL") or "").strip().rstrip("/") or OLLAMA_BASE_URL
    modelo = (variables.get("LOCAL_LLM_MODEL") or "").strip() or MODELO_NEMOTRON
    return url_base, modelo


class ErrorNemotron(RuntimeError):
    """El modelo local no devolvió resumen.

    Se propaga con el motivo real para que la interfaz lo pueda decir. Nunca se
    sustituye por un texto de relleno: un resumen inventado parece un dato.
    """

_THOUGHT_CHANNEL = re.compile(r"<\|channel\>thought.*?<channel\|>", re.DOTALL)
_THINK_TAGS = re.compile(r"<think>.*?</think>", re.DOTALL)
_LINKEDIN_URL_RE = re.compile(r"https?://(?:www\.)?linkedin\.com/company/[a-zA-Z0-9_\-]+", re.IGNORECASE)
_GLASSDOOR_URL_RE = re.compile(r"https?://(?:www\.)?glassdoor\.[a-z]+/(?:Overview|Reviews)/[a-zA-Z0-9_\-]+", re.IGNORECASE)
_EMPLEADOS_RE = re.compile(r"(\d{1,5}(?:\.\d{3})?)\s*(?:empleados|trabajadores|personas|profesionales)", re.IGNORECASE)


@dataclass(frozen=True)
class DatosEnriquecidosNemotron:
    """Información extraída o generada por Nemotron para la ficha de triaje."""

    resumen: str
    linkedin: str | None = None
    glassdoor: str | None = None
    empleados: int | None = None
    sedes: list[str] | None = None


def limpiar_respuesta_nemotron(texto: str) -> str:
    """Elimina tokens de razonamiento o 'thinking' de la salida del modelo."""
    sin_channel = _THOUGHT_CHANNEL.sub("", texto)
    sin_think = _THINK_TAGS.sub("", sin_channel)
    return sin_think.strip()


def ollama_disponible(timeout: float = 2.0) -> bool:
    """Comprueba si el servidor local de Ollama está levantado."""
    url_base, _ = configuracion_local()
    try:
        r = httpx.get(f"{url_base}/api/tags", timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False


def obtener_texto_empresa(conexion: sqlite3.Connection, empresa_id: int) -> tuple[str, str, str | None]:
    """Recupera el nombre de la empresa, web y el mejor texto disponible (oferta o web)."""
    fila = conexion.execute(
        """
        SELECT 
            e.nombre,
            e.sector,
            e.web,
            o.descripcion AS oferta_desc,
            cp.texto AS web_texto
        FROM empresas AS e
        LEFT JOIN ofertas AS o ON o.empresa_id = e.id AND o.descripcion IS NOT NULL
        LEFT JOIN cache_paginas AS cp ON cp.url = e.web
        WHERE e.id = ?
        LIMIT 1
        """,
        (empresa_id,),
    ).fetchone()

    if not fila:
        return ("", "", None)

    nombre = fila["nombre"] or ""
    web = fila["web"] or None
    texto = fila["oferta_desc"] or fila["web_texto"] or ""

    if not texto:
        sector = fila["sector"] or "tecnología y consultoría"
        texto = f"{nombre} es una empresa del sector {sector}."

    return (nombre, texto[:6000], web)


def extraer_sedes_de_texto(texto: str) -> list[str]:
    """Detecta ciudades españolas habituales mencionadas como sede en el texto."""
    ciudades_referencia = [
        "Sevilla", "Málaga", "Madrid", "Barcelona", "Valencia", "Bilbao",
        "Zaragoza", "Granada", "Córdoba", "Cádiz", "Huelva", "Almería", "Jaén",
        "A Coruña", "Vigo", "Santander", "Valladolid", "Alicante", "Murcia"
    ]
    encontradas: list[str] = []
    for ciudad in ciudades_referencia:
        if re.search(rf"\b{re.escape(ciudad)}\b", texto, re.IGNORECASE):
            encontradas.append(ciudad)
    return encontradas


def generar_resumen(
    conexion: sqlite3.Connection,
    empresa_id: int,
    modelo: str | None = None,
    timeout: float = 40.0,
) -> DatosEnriquecidosNemotron | None:
    """Genera y almacena en SQLite un resumen enriquecido usando Nemotron en Ollama.

    Pide 16.384 tokens de contexto: muy por encima de los ~2.200 que usa el
    prompt y muy por debajo del máximo entrenado del modelo (65.536).
    Extrae o infiere resumen, sedes, empleados, LinkedIn y Glassdoor.

    Lanza `ErrorNemotron` si el modelo no responde o devuelve vacío: sin dato no
    se guarda nada, porque rellenar con una suposición rompe la regla del proyecto.
    """
    url_base, modelo_env = configuracion_local()
    modelo = (modelo or "").strip() or modelo_env
    url_api = f"{url_base}/api/generate"

    # 1. Comprobamos si ya existe en la base de datos
    fila_cache = conexion.execute(
        """
        SELECT resumen, linkedin, glassdoor, empleados, sedes
        FROM resumenes_locales
        WHERE empresa_id = ?
        """,
        (empresa_id,),
    ).fetchone()

    if fila_cache and fila_cache["resumen"] and fila_cache["resumen"] != "spaintechradar":
        sedes_lista = None
        if fila_cache["sedes"]:
            try:
                sedes_lista = json.loads(fila_cache["sedes"])
            except Exception:
                sedes_lista = [s.strip() for s in fila_cache["sedes"].split(",") if s.strip()]

        return DatosEnriquecidosNemotron(
            resumen=str(fila_cache["resumen"]),
            linkedin=fila_cache["linkedin"],
            glassdoor=fila_cache["glassdoor"],
            empleados=fila_cache["empleados"],
            sedes=sedes_lista,
        )

    # 2. Obtenemos el texto de la empresa
    nombre, texto, web = obtener_texto_empresa(conexion, empresa_id)
    if not nombre or not texto:
        return None

    # Detectamos posibles enlaces o menciones previas en el texto
    m_li = _LINKEDIN_URL_RE.search(texto)
    linkedin_url = m_li.group(0) if m_li else f"https://www.linkedin.com/search/results/all/?keywords={quote_plus(nombre)}"

    m_gd = _GLASSDOOR_URL_RE.search(texto)
    glassdoor_url = m_gd.group(0) if m_gd else f"https://www.google.com/search?q={quote_plus(nombre)}+glassdoor+opiniones"

    m_emp = _EMPLEADOS_RE.search(texto)
    empleados_num = None
    if m_emp:
        try:
            empleados_num = int(m_emp.group(1).replace(".", ""))
        except ValueError:
            pass

    sedes_detectadas = extraer_sedes_de_texto(texto)

    # 3. Construimos el prompt directo para Nemotron
    prompt = f"""Eres un analista de datos de empleo para OpusAuspex. A partir del siguiente texto sobre la empresa '{nombre}', responde en 2 viñetas concisas en español:
- Qué servicios o productos principales ofrecen y cuál es su negocio principal.
- Tecnologías, stack de datos o perfil de proyectos que trabajan.

Texto de referencia:
{texto}

Resumen conciso en 2 viñetas:"""

    payload = {
        "model": modelo,
        "prompt": prompt,
        "stream": False,
        # Nemotron razona en inglés antes de contestar y ese bloque se comía el
        # cupo: medido, 284 tokens de salida y sólo 527 chars útiles con él,
        # frente a 97 tokens y 406 chars de contenido sin él. Para dos viñetas
        # de extracción no aporta nada.
        "think": False,
        "options": {
            "temperature": 0.2,
            # Medido: con 240 el modelo terminaba en `length` y cortaba la frase
            # a la mitad; su respuesta natural ronda los 240-300 tokens.
            "num_predict": 512,
            # El modelo entrenó 65.536 tokens y esta petición ronda los 2.200:
            # 16k da margen de sobra. Pedir 160k no daba nada, Ollama lo recortaba.
            "num_ctx": 16384,
        },
    }

    try:
        respuesta = httpx.post(url_api, json=payload, timeout=timeout)
    except httpx.HTTPError as error:
        raise ErrorNemotron(
            f"Ollama no responde en {url_api} ({type(error).__name__}). "
            f"Arranca Ollama y comprueba que el modelo {modelo} está descargado."
        ) from error

    if respuesta.status_code != 200:
        raise ErrorNemotron(
            f"Ollama devolvió {respuesta.status_code} al generar el resumen con {modelo}."
        )

    try:
        crudo = respuesta.json().get("response", "")
    except ValueError as error:
        raise ErrorNemotron(
            f"Ollama devolvió una respuesta que no es JSON usando {modelo}."
        ) from error

    resumen_limpio = limpiar_respuesta_nemotron(crudo)
    if not resumen_limpio:
        raise ErrorNemotron(f"El modelo {modelo} devolvió un resumen vacío.")

    # Si ya había sedes guardadas previamente (por ejemplo de SpainTechRadar), respetarlas
    if fila_cache and fila_cache["sedes"]:
        try:
            sedes_detectadas = json.loads(fila_cache["sedes"])
        except Exception:
            pass

    sedes_json = json.dumps(sedes_detectadas, ensure_ascii=False) if sedes_detectadas else None

    # 4. Guardamos en SQLite
    ahora = datetime.now(timezone.utc).isoformat()
    with conexion:
        conexion.execute(
            """
            INSERT INTO resumenes_locales (
                empresa_id, resumen, modelo, creado_en, linkedin, glassdoor, empleados, sedes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(empresa_id) DO UPDATE SET
                resumen = excluded.resumen,
                modelo = excluded.modelo,
                creado_en = excluded.creado_en,
                linkedin = COALESCE(excluded.linkedin, resumenes_locales.linkedin),
                glassdoor = COALESCE(excluded.glassdoor, resumenes_locales.glassdoor),
                empleados = COALESCE(excluded.empleados, resumenes_locales.empleados),
                sedes = COALESCE(excluded.sedes, resumenes_locales.sedes)
            """,
            (
                empresa_id,
                resumen_limpio,
                modelo,
                ahora,
                linkedin_url,
                glassdoor_url,
                empleados_num,
                sedes_json,
            ),
        )

    return DatosEnriquecidosNemotron(
        resumen=resumen_limpio,
        linkedin=linkedin_url,
        glassdoor=glassdoor_url,
        empleados=empleados_num,
        sedes=sedes_detectadas,
    )
