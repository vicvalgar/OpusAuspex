"""Conexión a SQLite y migraciones de esquema.

El esquema se versiona con `PRAGMA user_version`, que es un entero que SQLite
guarda en el propio archivo. Cada migración es un `.sql` numerado en
`migraciones/`; se aplican las que tengan número mayor que la versión actual,
en orden, dentro de una transacción.

Sin esto, el primer cambio de esquema obliga a borrar la base.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from functools import lru_cache
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
DIR_MIGRACIONES = Path(__file__).resolve().parent / "migraciones"
RUTA_POR_DEFECTO = RAIZ / "data" / "agente.sqlite"

# Nombre de archivo esperado: 001_inicial.sql, 002_v_resumen.sql, ...
PATRON_MIGRACION = re.compile(r"^(\d{3})_.+\.sql$")

# Registro ligero en proceso de bases ya puestas en WAL y migradas para evitar
# `PRAGMA journal_mode = WAL` y escaneo del directorio en cada petición HTTP.
_WAL_CONFIGURADO: set[tuple[str, int]] = set()
_MIGRADAS: dict[tuple[str, int], int] = {}
_VERSION_LOCK = threading.Lock()
_VERSION_ESCRITURA = 0


def marcar_escritura() -> int:
    """Incrementa la generación en memoria para invalidar cachés de lectura web."""
    global _VERSION_ESCRITURA
    with _VERSION_LOCK:
        _VERSION_ESCRITURA += 1
        return _VERSION_ESCRITURA


def version_escritura() -> int:
    """Generación actual de escrituras registradas en este proceso."""
    return _VERSION_ESCRITURA


def firma_db(conexion: sqlite3.Connection) -> tuple[object, ...] | None:
    """Huella ligera de la base (archivo + WAL + generación + cambios locales).

    Devuelve `None` para bases en memoria (`:memory:`), que no deben cachearse.
    Permite invalidar cachés web al instante tanto tras escrituras en el mismo
    proceso como tras comandos CLI externos.
    """
    try:
        fila = conexion.execute("PRAGMA database_list").fetchone()
    except sqlite3.Error:
        return None
    if fila is None:
        return None
    ruta_str = str(fila[2] or "").strip()
    if not ruta_str or ruta_str == ":memory:":
        return None
    try:
        st_db = Path(ruta_str).stat()
        db_sig: tuple[int, int, int] = (st_db.st_ino, st_db.st_mtime_ns, st_db.st_size)
    except OSError:
        return None
    wal = Path(f"{ruta_str}-wal")
    try:
        st_wal = wal.stat()
        wal_sig: tuple[int, int] = (st_wal.st_mtime_ns, st_wal.st_size)
    except OSError:
        wal_sig = (0, 0)
    return (
        ruta_str,
        db_sig,
        wal_sig,
        conexion.total_changes,
        _VERSION_ESCRITURA,
    )


class ErrorMigracion(Exception):
    """Una migración no se pudo aplicar."""


def conectar(ruta: Path | str | None = None) -> sqlite3.Connection:
    """Abre la base y la deja lista para usarse.

    Activa las claves foráneas (SQLite las ignora por defecto) y espera hasta
    5 segundos si otro proceso tiene la base bloqueada.
    """
    es_memoria = str(ruta) == ":memory:" if ruta is not None else False
    destino = Path(ruta) if ruta is not None else RUTA_POR_DEFECTO
    if not es_memoria:
        destino.parent.mkdir(parents=True, exist_ok=True)

    conexion = sqlite3.connect(str(destino), timeout=5.0)
    conexion.row_factory = sqlite3.Row
    conexion.execute("PRAGMA foreign_keys = ON")
    conexion.execute("PRAGMA busy_timeout = 5000")
    conexion.execute("PRAGMA temp_store = MEMORY")
    conexion.execute("PRAGMA cache_size = -16000")
    if not es_memoria:
        # WAL permite lecturas concurrentes mientras una tanda escribe, y
        # synchronous=NORMAL es el ajuste seguro recomendado para WAL.
        conexion.execute("PRAGMA synchronous = NORMAL")
        clave = _clave_archivo(destino)
        if clave is None or clave not in _WAL_CONFIGURADO:
            conexion.execute("PRAGMA journal_mode = WAL")
            clave_post = _clave_archivo(destino)
            if clave_post is not None:
                _WAL_CONFIGURADO.add(clave_post)
    return conexion


def _clave_archivo(ruta: Path) -> tuple[str, int] | None:
    """Identifica un archivo SQLite existente por ruta resuelta e inodo."""
    try:
        resuelta = ruta.resolve()
        st = resuelta.stat()
    except OSError:
        return None
    return (str(resuelta), st.st_ino)


@lru_cache(maxsize=64)
def _leer_sql_cacheado(ruta_str: str, mtime_ns: int, tamano: int) -> str:
    del mtime_ns, tamano
    return Path(ruta_str).read_text(encoding="utf-8")


@lru_cache(maxsize=4)
def _migraciones_defecto() -> tuple[tuple[int, Path], ...]:
    if not DIR_MIGRACIONES.is_dir():
        raise ErrorMigracion(f"No existe el directorio de migraciones: {DIR_MIGRACIONES}")
    encontradas: list[tuple[int, Path]] = []
    for archivo in sorted(DIR_MIGRACIONES.iterdir()):
        coincidencia = PATRON_MIGRACION.match(archivo.name)
        if coincidencia:
            encontradas.append((int(coincidencia.group(1)), archivo))
    return tuple(encontradas)


def version_actual(conexion: sqlite3.Connection) -> int:
    """Devuelve la versión de esquema guardada en el archivo."""
    return int(conexion.execute("PRAGMA user_version").fetchone()[0])


def migraciones_disponibles(directorio: Path | None = None) -> list[tuple[int, Path]]:
    """Lista las migraciones del directorio, ordenadas por número."""
    if directorio is None:
        return list(_migraciones_defecto())
    if not directorio.is_dir():
        raise ErrorMigracion(f"No existe el directorio de migraciones: {directorio}")

    encontradas: list[tuple[int, Path]] = []
    for archivo in sorted(directorio.iterdir()):
        coincidencia = PATRON_MIGRACION.match(archivo.name)
        if coincidencia:
            encontradas.append((int(coincidencia.group(1)), archivo))
    return encontradas


def aplicar_migraciones(
    conexion: sqlite3.Connection, directorio: Path | None = None
) -> int:
    """Aplica las migraciones pendientes y devuelve la versión resultante.

    Es idempotente: llamarla dos veces seguidas no hace nada la segunda vez.
    """
    actual = version_actual(conexion)
    disponibles = _migraciones_defecto() if directorio is None else migraciones_disponibles(directorio)
    if disponibles and actual >= disponibles[-1][0]:
        return actual

    aplicadas = 0
    for numero, archivo in disponibles:
        if numero <= actual:
            continue
        st = archivo.stat()
        sql = _leer_sql_cacheado(str(archivo), st.st_mtime_ns, st.st_size)
        try:
            with conexion:
                conexion.executescript(sql)
                # `executescript` hace COMMIT implícito, así que el PRAGMA va
                # después del script y dentro de su propia transacción.
                conexion.execute(f"PRAGMA user_version = {numero}")
        except sqlite3.Error as exc:
            raise ErrorMigracion(f"Falló la migración {archivo.name}: {exc}") from exc
        actual = numero
        aplicadas += 1

    return actual if aplicadas else version_actual(conexion)


def preparar(ruta: Path | str | None = None) -> sqlite3.Connection:
    """Abre la base y aplica las migraciones pendientes. Atajo para el arranque."""
    es_memoria = str(ruta) == ":memory:" if ruta is not None else False
    destino = Path(ruta) if ruta is not None else RUTA_POR_DEFECTO
    conexion = conectar(destino)
    if es_memoria:
        aplicar_migraciones(conexion)
        return conexion

    clave = _clave_archivo(destino)
    ultima = _migraciones_defecto()[-1][0] if _migraciones_defecto() else 0
    if clave is not None and _MIGRADAS.get(clave) == ultima:
        # Comprueba rápido si el archivo fue recreado vacío (user_version == 0).
        if version_actual(conexion) >= ultima:
            return conexion

    version = aplicar_migraciones(conexion)
    clave_post = _clave_archivo(destino)
    if clave_post is not None:
        _MIGRADAS[clave_post] = version
    return conexion
