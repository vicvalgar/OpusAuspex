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
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
DIR_MIGRACIONES = Path(__file__).resolve().parent / "migraciones"
RUTA_POR_DEFECTO = RAIZ / "data" / "agente.sqlite"

# Nombre de archivo esperado: 001_inicial.sql, 002_v_resumen.sql, ...
PATRON_MIGRACION = re.compile(r"^(\d{3})_.+\.sql$")


class ErrorMigracion(Exception):
    """Una migración no se pudo aplicar."""


def conectar(ruta: Path | str | None = None) -> sqlite3.Connection:
    """Abre la base y la deja lista para usarse.

    Activa las claves foráneas (SQLite las ignora por defecto) y espera hasta
    5 segundos si otro proceso tiene la base bloqueada.
    """
    destino = Path(ruta) if ruta is not None else RUTA_POR_DEFECTO
    if str(destino) != ":memory:":
        destino.parent.mkdir(parents=True, exist_ok=True)

    conexion = sqlite3.connect(str(destino), timeout=5.0)
    conexion.row_factory = sqlite3.Row
    conexion.execute("PRAGMA foreign_keys = ON")
    conexion.execute("PRAGMA busy_timeout = 5000")
    if str(destino) != ":memory:":
        # WAL permite lecturas concurrentes mientras una tanda escribe.
        conexion.execute("PRAGMA journal_mode = WAL")
    return conexion


def version_actual(conexion: sqlite3.Connection) -> int:
    """Devuelve la versión de esquema guardada en el archivo."""
    return int(conexion.execute("PRAGMA user_version").fetchone()[0])


def migraciones_disponibles(directorio: Path | None = None) -> list[tuple[int, Path]]:
    """Lista las migraciones del directorio, ordenadas por número."""
    carpeta = directorio or DIR_MIGRACIONES
    if not carpeta.is_dir():
        raise ErrorMigracion(f"No existe el directorio de migraciones: {carpeta}")

    encontradas: list[tuple[int, Path]] = []
    for archivo in sorted(carpeta.iterdir()):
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
    aplicadas = 0

    for numero, archivo in migraciones_disponibles(directorio):
        if numero <= actual:
            continue
        sql = archivo.read_text(encoding="utf-8")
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
    conexion = conectar(ruta)
    aplicar_migraciones(conexion)
    return conexion
