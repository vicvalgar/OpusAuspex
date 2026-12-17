"""Recordatorios periódicos para revisar páginas externas desde la web local.

La persona puede registrar enlaces concretos (o nombres de portales) con una
frecuencia en días (por defecto 7, una vez a la semana). Cuando ha pasado ese
plazo desde `ultima_revision` —o nunca se han revisado—, la portada muestra un
aviso y `/recordatorios` permite abrirlos, marcarlos como revisados o añadir más.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlparse


@dataclass(frozen=True, slots=True)
class Recordatorio:
    """Una página configurada para recordar su revisión periódica."""

    id: int
    nombre: str
    url: str | None
    cada_dias: int
    ultima_revision: str | None
    creado_en: str

    def dias_desde_revision(self, hoy: date) -> int | None:
        """Días transcurridos desde la última revisión, o `None` si nunca se revisó."""
        if not self.ultima_revision:
            return None
        return (hoy - date.fromisoformat(self.ultima_revision)).days

    def esta_pendiente(self, hoy: date) -> bool:
        """True si toca revisar esta página hoy (nunca revisada o plazo vencido)."""
        dias = self.dias_desde_revision(hoy)
        return dias is None or dias >= self.cada_dias

    def texto_estado(self, hoy: date) -> str:
        """Frase legible con el estado de revisión respecto a `hoy`."""
        dias = self.dias_desde_revision(hoy)
        if dias is None:
            return "Sin revisar aún"
        if dias == 0:
            return "Revisada hoy"
        if dias == 1:
            base = "Revisada hace 1 día"
        else:
            base = f"Revisada hace {dias} días"
        if dias >= self.cada_dias:
            return f"Pendiente · {base.lower()}"
        restantes = self.cada_dias - dias
        unidad = "día" if restantes == 1 else "días"
        return f"Al día · {base} (próxima en {restantes} {unidad})"


def _fila_a_recordatorio(fila: sqlite3.Row) -> Recordatorio:
    """Convierte una fila SQLite en `Recordatorio`."""
    return Recordatorio(
        id=int(fila["id"]),
        nombre=str(fila["nombre"]),
        url=str(fila["url"]) if fila["url"] else None,
        cada_dias=int(fila["cada_dias"]),
        ultima_revision=(
            str(fila["ultima_revision"]) if fila["ultima_revision"] else None
        ),
        creado_en=str(fila["creado_en"]),
    )


def leer_todos(conexion: sqlite3.Connection) -> list[Recordatorio]:
    """Devuelve todos los recordatorios ordenados de más antiguos sin revisar a más recientes."""
    filas = conexion.execute(
        "SELECT id, nombre, url, cada_dias, ultima_revision, creado_en"
        " FROM recordatorios_revision"
        " ORDER BY CASE WHEN ultima_revision IS NULL THEN 0 ELSE 1 END,"
        "          ultima_revision ASC, id ASC"
    ).fetchall()
    return [_fila_a_recordatorio(fila) for fila in filas]


def leer_pendientes(
    conexion: sqlite3.Connection, *, hoy: date | None = None
) -> list[Recordatorio]:
    """Devuelve solo los recordatorios que toca revisar en la fecha `hoy`."""
    dia = date.today() if hoy is None else hoy
    return [item for item in leer_todos(conexion) if item.esta_pendiente(dia)]


def aviso_pendientes(pendientes: Sequence[Recordatorio]) -> str | None:
    """Frase del aviso en la cabecera del ranking, o `None` si no hay pendientes."""
    if not pendientes:
        return None
    if len(pendientes) == 1:
        return "1 página pendiente de revisar esta semana"
    return f"{len(pendientes)} páginas pendientes de revisar esta semana"


def _limpiar_url(cruda: str | None) -> str | None:
    """Normaliza una URL opcional y descarta esquemas no web."""
    texto = (cruda or "").strip()
    if not texto:
        return None
    analizada = urlparse(texto)
    if analizada.scheme not in {"http", "https"} or not analizada.netloc:
        raise ValueError("La URL debe empezar por http:// o https://")
    return texto


def crear(
    conexion: sqlite3.Connection,
    *,
    nombre: str,
    url: str | None = None,
    cada_dias: int = 7,
    hoy: date | None = None,
) -> int:
    """Crea un recordatorio nuevo y devuelve su `id`."""
    nombre_limpio = nombre.strip()
    if not nombre_limpio:
        raise ValueError("El nombre no puede estar vacío")
    if cada_dias < 1:
        raise ValueError("La frecuencia debe ser de al menos 1 día")
    url_limpia = _limpiar_url(url)
    dia = (date.today() if hoy is None else hoy).isoformat()

    with conexion:
        cursor = conexion.execute(
            "INSERT INTO recordatorios_revision (nombre, url, cada_dias, creado_en)"
            " VALUES (?, ?, ?, ?)",
            (nombre_limpio, url_limpia, cada_dias, dia),
        )
    return int(cursor.lastrowid)


def marcar_revisado(
    conexion: sqlite3.Connection,
    recordatorio_id: int,
    *,
    hoy: date | None = None,
) -> bool:
    """Actualiza `ultima_revision` a `hoy`. Devuelve False si el id no existe."""
    dia = (date.today() if hoy is None else hoy).isoformat()
    with conexion:
        cursor = conexion.execute(
            "UPDATE recordatorios_revision SET ultima_revision = ? WHERE id = ?",
            (dia, recordatorio_id),
        )
    return cursor.rowcount > 0


def actualizar_url(
    conexion: sqlite3.Connection,
    recordatorio_id: int,
    *,
    url: str | None,
) -> bool:
    """Permite añadir o corregir la URL de un recordatorio existente."""
    url_limpia = _limpiar_url(url)
    with conexion:
        cursor = conexion.execute(
            "UPDATE recordatorios_revision SET url = ? WHERE id = ?",
            (url_limpia, recordatorio_id),
        )
    return cursor.rowcount > 0


def eliminar(conexion: sqlite3.Connection, recordatorio_id: int) -> bool:
    """Elimina un recordatorio por `id`. Devuelve False si no existía."""
    with conexion:
        cursor = conexion.execute(
            "DELETE FROM recordatorios_revision WHERE id = ?",
            (recordatorio_id,),
        )
    return cursor.rowcount > 0
