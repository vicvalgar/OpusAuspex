"""Edición de la empresa desde la web: favorita y descarte (Fase 5c).

`docs/03_WEB_LOCAL.md` pide dos botones en el detalle: **marcar favorita** y
**descartar con motivo**. Los dos escriben en `empresas` (`favorita`,
`descartada`, `motivo_descarte`), que es la tabla donde viven las decisiones de
la persona y que ninguna evaluación sobrescribe.

Reglas que aplica este módulo:

- **Marcar favorita es un interruptor.** El botón dice lo que va a pasar
  («Marcar como favorita» / «Quitar de favoritas») y esta función alterna el
  valor. Devolver `None` significa que la empresa no existe: la ruta responde
  404 y no escribe nada.
- **Descartar exige motivo.** Sin motivo no se descarta y se dice por qué. Una
  empresa descartada sin motivo no se puede revisar después, y el motivo es lo
  único que explica la decisión cuando se lee el ranking meses más tarde.
- **Nada de red.** La web no envía candidaturas ni correos (`AGENTS.md`): aquí
  solo se anota lo que la persona ya decidió.

Este módulo no sabe nada de FastAPI: recibe una conexión y devuelve el
resultado, así que se prueba sin abrir un puerto.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

#: Mensaje del descarte sin motivo. Dice qué falta y por qué importa.
MOTIVO_OBLIGATORIO = (
    "El motivo del descarte es obligatorio: sin él no se puede revisar después "
    "por qué se dejó fuera esta empresa."
)

#: Mensaje cuando el identificador de la empresa no existe en la base.
EMPRESA_INEXISTENTE = "Esa empresa no existe."

SQL_FAVORITA = "SELECT favorita FROM empresas WHERE id = ?"
SQL_ALTERNAR = "UPDATE empresas SET favorita = ? WHERE id = ?"
SQL_EXISTE = "SELECT id FROM empresas WHERE id = ?"
SQL_DESCARTAR = "UPDATE empresas SET descartada = 1, motivo_descarte = ? WHERE id = ?"


@dataclass(frozen=True)
class ResultadoDescarte:
    """Qué pasó al intentar descartar: si se escribió o por qué no."""

    escrito: bool
    error: str | None = None
    #: La empresa no existe: la ruta responde 404 en vez de repetir el formulario.
    empresa_inexistente: bool = False


def alternar_favorita(conexion: sqlite3.Connection, empresa_id: int) -> bool | None:
    """Marca o desmarca la empresa como favorita y devuelve el valor nuevo.

    Devuelve `None` si la empresa no existe, para que la ruta pueda responder
    404 sin adivinar. `favorita` tiene un `CHECK (favorita IN (0, 1))`: aquí solo
    se escriben 0 y 1.
    """
    fila = conexion.execute(SQL_FAVORITA, (empresa_id,)).fetchone()
    if fila is None:
        return None
    nuevo = 0 if fila["favorita"] else 1
    with conexion:
        conexion.execute(SQL_ALTERNAR, (nuevo, empresa_id))
    return bool(nuevo)


def descartar(
    conexion: sqlite3.Connection, empresa_id: int, motivo: str | None
) -> ResultadoDescarte:
    """Descarta la empresa con su motivo, o explica por qué no se puede.

    El motivo se comprueba **antes** de tocar la base: si viene vacío o solo con
    espacios no se escribe nada, ni `descartada` ni `motivo_descarte`.
    """
    limpio = (motivo or "").strip()
    if not limpio:
        return ResultadoDescarte(escrito=False, error=MOTIVO_OBLIGATORIO)

    if conexion.execute(SQL_EXISTE, (empresa_id,)).fetchone() is None:
        return ResultadoDescarte(
            escrito=False, error=EMPRESA_INEXISTENTE, empresa_inexistente=True
        )

    with conexion:
        conexion.execute(SQL_DESCARTAR, (limpio, empresa_id))
    return ResultadoDescarte(escrito=True)
