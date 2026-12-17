"""Criterio de descarte de las empresas que ya no pueden dar nota.

Una empresa sin nota cuya ficha guardada no verifica nada y que ya gastó al
menos dos de sus intentos se marca descartada con el motivo a la vista. Antes se
quedaba «sin evaluar» para siempre, la cola la seguía contando y volvía en cada
pasada gastando ~0,007 EUR por intento.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from opus_auspex.cli import _descartar_sin_datos, nombre_archivo
from opus_auspex.datos.db import preparar

CON_DATOS = {
    "valor": "Sevilla",
    "tipo": "confirmado",
    "fuentes": [{"url": "https://ejemplo.test", "fecha": "2026-11-10", "cita": "Sede en Sevilla"}],
}
SIN_DATOS = {"valor": "No verificado", "tipo": "no_verificado", "fuentes": []}


def _empresa(conexion: sqlite3.Connection, nombre: str) -> int:
    cursor = conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, tipo_objetivo, creada_en)"
        " VALUES (?, ?, 'prospeccion', '2026-11-06')",
        (nombre, nombre.casefold()),
    )
    return int(cursor.lastrowid)


def _fallo(conexion: sqlite3.Connection, empresa_id: int) -> None:
    conexion.execute(
        "INSERT INTO ejecuciones (inicio, fin, tipo, empresa_id, resultado, error)"
        " VALUES ('2026-11-10', '2026-11-10', 'investigacion', ?, 'error', ?)",
        (empresa_id, "cobertura 0: no se pudo verificar ningún criterio"),
    )


def _ficha(directorio: Path, nombre: str, *, con_datos: bool) -> None:
    directorio.mkdir(parents=True, exist_ok=True)
    dato = CON_DATOS if con_datos else SIN_DATOS
    (directorio / f"{nombre_archivo(nombre)}.json").write_text(
        json.dumps({"empresa": nombre, "datos": {"sector": dato}}, ensure_ascii=False),
        encoding="utf-8",
    )


def _descartada(conexion: sqlite3.Connection, empresa_id: int) -> tuple[int, str | None]:
    fila = conexion.execute(
        "SELECT descartada, motivo_descarte FROM empresas WHERE id = ?", (empresa_id,)
    ).fetchone()
    return int(fila[0]), fila[1]


def test_descarta_la_que_no_verifica_nada_tras_dos_intentos(tmp_path: Path) -> None:
    conexion = preparar(tmp_path / "cola.sqlite")
    fichas = tmp_path / "fichas"
    nombre = "Directorio Cualquiera"
    empresa_id = _empresa(conexion, nombre)
    _fallo(conexion, empresa_id)
    _fallo(conexion, empresa_id)
    _ficha(fichas, nombre, con_datos=False)
    conexion.commit()

    marcadas = _descartar_sin_datos(conexion, directorio=fichas, max_intentos=3)

    assert marcadas == (nombre,)
    descartada, motivo = _descartada(conexion, empresa_id)
    assert descartada == 1
    assert motivo is not None and "2 intentos" in motivo


def test_un_solo_intento_no_basta_para_descartar(tmp_path: Path) -> None:
    """Un resultado vacío puede ser mala suerte; dos es un patrón."""
    conexion = preparar(tmp_path / "cola.sqlite")
    fichas = tmp_path / "fichas"
    nombre = "Suerte Una Vez"
    empresa_id = _empresa(conexion, nombre)
    _fallo(conexion, empresa_id)
    _ficha(fichas, nombre, con_datos=False)
    conexion.commit()

    assert _descartar_sin_datos(conexion, directorio=fichas, max_intentos=3) == ()
    assert _descartada(conexion, empresa_id)[0] == 0


def test_una_ficha_con_datos_no_se_descarta(tmp_path: Path) -> None:
    """La ficha tiene un dato verificado: hay algo que evaluar, no se tira."""
    conexion = preparar(tmp_path / "cola.sqlite")
    fichas = tmp_path / "fichas"
    nombre = "Con Datos"
    empresa_id = _empresa(conexion, nombre)
    _fallo(conexion, empresa_id)
    _fallo(conexion, empresa_id)
    _ficha(fichas, nombre, con_datos=True)
    conexion.commit()

    assert _descartar_sin_datos(conexion, directorio=fichas, max_intentos=3) == ()
    assert _descartada(conexion, empresa_id)[0] == 0
