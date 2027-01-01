"""Lectura del archivo `.env` sin dependencias externas.

El `.env` guarda **solo** claves y selección de proveedor. Los topes de gasto
viven en `config/precios.yaml` y los criterios en `config/criterios.yaml`
(ver AGENTS.md). Este módulo no interpreta los valores: devuelve texto.

Se escribe a mano en vez de usar `python-dotenv` porque el formato que
necesitamos es un subconjunto mínimo y así el arranque no depende de nada.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
RUTA_ENV_POR_DEFECTO = RAIZ / ".env"

# Claves sin las cuales el agente no puede hacer su trabajo.
#
# No hay clave de búsqueda: el proyecto no usa un proveedor de búsqueda pago.
# Las fuentes se consultan directamente con su propia URL de búsqueda o su API
# pública (ver `docs/01_ARQUITECTURA.md`).
CLAVES_OBLIGATORIAS = (
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "LLM_MODEL_EXTRACCION",
    "LLM_MODEL_VERIFICACION",
)


@lru_cache(maxsize=16)
def _leer_env_cacheado(
    ruta_str: str, mtime_ns: int, tamano: int
) -> tuple[tuple[str, str], ...]:
    del mtime_ns, tamano
    archivo = Path(ruta_str)
    variables: dict[str, str] = {}
    for numero, linea in enumerate(archivo.read_text(encoding="utf-8").splitlines(), start=1):
        limpia = linea.strip()
        if not limpia or limpia.startswith("#"):
            continue
        if "=" not in limpia:
            raise ValueError(f"{archivo.name}:{numero}: falta el signo '=' en {limpia!r}")
        clave, valor = limpia.split("=", 1)
        clave = clave.strip()
        valor = valor.strip()
        # Comillas opcionales, por comodidad al copiar valores con espacios.
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in {'"', "'"}:
            valor = valor[1:-1]
        variables[clave] = valor
    return tuple(variables.items())


def leer_env(ruta: Path | None = None) -> dict[str, str]:
    """Devuelve las variables del `.env` como diccionario.

    Si el archivo no existe devuelve un diccionario vacío: la ausencia de `.env`
    es un estado normal en una instalación nueva, no un error de parseo.
    """
    archivo = ruta or RUTA_ENV_POR_DEFECTO
    if not archivo.is_file():
        return {}
    resuelto = archivo.resolve()
    st = resuelto.stat()
    return dict(_leer_env_cacheado(str(resuelto), st.st_mtime_ns, st.st_size))


def claves_faltantes(variables: dict[str, str]) -> list[str]:
    """Nombra las claves obligatorias que están ausentes o vacías.

    Si `LLM_BASE_URL` apunta a un servidor local (`localhost`, `127.0.0.1`,
    `::1`) o `LLM_ALLOW_NO_KEY=1`, `LLM_API_KEY` pasa a ser opcional.
    """
    from urllib.parse import urlparse

    base_url = variables.get("LLM_BASE_URL", "").strip()
    host = (urlparse(base_url).hostname or "").strip().lower()
    es_local = host in {"localhost", "127.0.0.1", "::1"}
    sin_clave = variables.get("LLM_ALLOW_NO_KEY", "").strip().lower() in {
        "1",
        "true",
        "si",
        "yes",
    }
    faltan: list[str] = []
    for clave in CLAVES_OBLIGATORIAS:
        if clave == "LLM_API_KEY" and (es_local or sin_clave):
            continue
        if not variables.get(clave, "").strip():
            faltan.append(clave)
    return faltan
