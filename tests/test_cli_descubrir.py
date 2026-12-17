"""Pruebas del comando `opus-auspex descubrir` (T4).

El descubrimiento en sí se prueba en `test_descubrir.py`; aquí se sustituye por
un informe fijo y se comprueba el comando: el resumen que exige S6 (cuántas
propone, de dónde salió cada una, cuántas descartó por ámbito y cuántas por ya
existir), que `--sin-guardar` no escriba nada, el tope y los argumentos.

La base es temporal (`tmp_path`) y `abrir_base` se sustituye para no tocar
`data/agente.sqlite`.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from opus_auspex import cli
from opus_auspex.config import cargar_precios
from opus_auspex.datos.db import preparar
from opus_auspex.empresas.descubrir import (
    FUENTE_BUSCADOR,
    FUENTE_DIRECTORIO,
    FUENTE_PARQUE_AEROPOLIS,
    FUENTE_PARQUE_PTA,
    FUENTE_PARQUE_SEVILLA,
    Candidata,
    Fuente,
    InformeDescubrimiento,
)

AHORA = datetime(2026, 11, 7, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def base(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Base temporal: `abrir_base` abre una conexión nueva, como la de verdad."""
    ruta = tmp_path / "test.sqlite"
    monkeypatch.setattr(cli, "abrir_base", lambda: preparar(ruta))
    return ruta


def _informe(
    *,
    candidatas: tuple[Candidata, ...] | None = None,
    descartadas: tuple[Candidata, ...] = (),
    truncadas: tuple[Candidata, ...] = (),
    sin_provincia: int = 0,
    tope: int = 25,
) -> InformeDescubrimiento:
    if candidatas is None:
        candidatas = (
            Candidata("Intellias", "https://directorio.example/pagina", FUENTE_DIRECTORIO),
            Candidata("Ayesa", "https://buscador.example/q", FUENTE_BUSCADOR, web="https://ayesa.com"),
        )
    return InformeDescubrimiento(
        candidatas=candidatas,
        fuentes=(
            Fuente(FUENTE_DIRECTORIO, tuple(c for c in candidatas if c.fuente == FUENTE_DIRECTORIO)),
            Fuente(FUENTE_BUSCADOR, tuple(c for c in candidatas if c.fuente == FUENTE_BUSCADOR)),
        ),
        descartadas_ambito=descartadas,
        truncadas=truncadas,
        sin_provincia=sin_provincia,
        tope=tope,
    )


def _filas(ruta: Path) -> list[sqlite3.Row]:
    conexion = preparar(ruta)
    try:
        return conexion.execute(
            "SELECT nombre, nombre_normalizado, web, tipo_objetivo FROM empresas"
            " ORDER BY nombre"
        ).fetchall()
    finally:
        conexion.close()


def test_el_comando_propone_empresas_y_las_da_de_alta(
    base: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_kwargs: _informe())

    assert cli.main(["descubrir"]) == 0

    salida = capsys.readouterr().out
    assert "Intellias" in salida
    assert "Ayesa" in salida
    assert "directorio" in salida
    assert "buscador" in salida

    filas = _filas(base)
    assert [fila["nombre"] for fila in filas] == ["Ayesa", "Intellias"]
    assert {fila["tipo_objetivo"] for fila in filas} == {"prospeccion"}
    assert {fila["web"] for fila in filas} == {"https://ayesa.com", None}


def test_el_resumen_dice_cuantas_propone_de_donde_y_cuantas_descarta(
    base: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """S6: sin el reparto no se puede juzgar la calidad del descubrimiento."""
    conexion = preparar(base)
    conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, tipo_objetivo, creada_en)"
        " VALUES ('Intellias', 'intellias', 'prospeccion', '2026-11-01T00:00:00+00:00')"
    )
    conexion.commit()
    conexion.close()

    informe = _informe(
        descartadas=(
            Candidata("Madrid Data", "https://a.example", FUENTE_DIRECTORIO, provincia="Madrid"),
        ),
        truncadas=(
            Candidata("Otra", "https://b.example", FUENTE_BUSCADOR),
        ),
        sin_provincia=2,
    )
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_kwargs: informe)

    assert cli.main(["descubrir"]) == 0

    salida = capsys.readouterr().out
    assert "2 propuestas" in salida or "Propuestas: 2" in salida
    assert "1 descartada" in salida
    assert "Madrid Data" in salida
    assert "1 ya existía" in salida
    assert "Intellias" in salida
    assert "quedan fuera 1" in salida


def test_sin_guardar_no_escribe_ninguna_empresa(
    base: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_kwargs: _informe())

    assert cli.main(["descubrir", "--sin-guardar"]) == 0

    salida = capsys.readouterr().out
    assert "--sin-guardar" in salida
    assert _filas(base) == []


def test_el_tope_se_anuncia_con_su_origen_en_config(
    base: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tope = cargar_precios().presupuesto.max_candidatas_por_pasada
    monkeypatch.setattr(
        cli.descubrir_mod, "descubrir", lambda **_kwargs: _informe(tope=tope)
    )

    assert cli.main(["descubrir"]) == 0

    salida = capsys.readouterr().out
    assert "max_candidatas_por_pasada" in salida
    assert str(tope) in salida


def test_el_resumen_cuenta_por_fuente_cada_parque_el_directorio_y_el_buscador(
    base: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """S6: sin el reparto por fuente no se sabe qué vía vale la pena.

    Se distinguen dos cosas: lo que **encontró** cada vía y lo que llega a la
    lista propuesta. Una vía con 552 encontradas y 1 propuesta (el tope se la
    come) no vale lo mismo que una con 4 y 4.
    """

    def encontradas(fuente: str, cuantas: int) -> Fuente:
        return Fuente(
            fuente,
            tuple(
                Candidata(f"{fuente} {numero}", "https://a.example", fuente)
                for numero in range(cuantas)
            ),
        )

    informe = InformeDescubrimiento(
        candidatas=(
            Candidata("Intellias", "https://d.example", FUENTE_DIRECTORIO),
            Candidata("Solonuba", "https://p.example", FUENTE_PARQUE_SEVILLA),
            Candidata("3JI&T", "https://p.example", FUENTE_PARQUE_AEROPOLIS),
            Candidata("ACCENTURE", "https://p.example", FUENTE_PARQUE_PTA),
            Candidata("Ayesa", "https://b.example", FUENTE_BUSCADOR),
        ),
        fuentes=(
            encontradas(FUENTE_DIRECTORIO, 3),
            encontradas(FUENTE_PARQUE_SEVILLA, 40),
            encontradas(FUENTE_PARQUE_AEROPOLIS, 4),
            encontradas(FUENTE_PARQUE_PTA, 552),
            encontradas(FUENTE_BUSCADOR, 6),
        ),
        descartadas_ambito=(),
        truncadas=(),
        sin_provincia=0,
        tope=100,
    )
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_kwargs: informe)

    assert cli.main(["descubrir", "--sin-guardar"]) == 0

    salida = capsys.readouterr().out
    assert "Por fuente (encontradas -> propuestas):" in salida
    assert f"{FUENTE_PARQUE_SEVILLA}: 40 -> 1" in salida
    assert f"{FUENTE_PARQUE_AEROPOLIS}: 4 -> 1" in salida
    assert f"{FUENTE_PARQUE_PTA}: 552 -> 1" in salida
    assert f"{FUENTE_DIRECTORIO}: 3 -> 1" in salida
    assert f"{FUENTE_BUSCADOR}: 6 -> 1" in salida


def test_el_comando_no_evalua_nada_y_lo_dice(
    base: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """S4: el descubrimiento propone; tener departamento de datos se evalúa."""
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_kwargs: _informe())

    assert cli.main(["descubrir"]) == 0

    salida = capsys.readouterr().out
    assert "no evalúa" in salida
    assert "opus-auspex lote" in salida


def test_una_fuente_caida_se_dice_sin_impedir_el_alta(
    base: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    informe = InformeDescubrimiento(
        candidatas=(
            Candidata("Intellias", "https://directorio.example/pagina", FUENTE_DIRECTORIO),
        ),
        fuentes=(
            Fuente(FUENTE_DIRECTORIO, (Candidata("Intellias", "https://d.example", FUENTE_DIRECTORIO),)),
            Fuente(FUENTE_BUSCADOR, (), error="robots.txt prohíbe la ruta"),
        ),
        descartadas_ambito=(),
        truncadas=(),
        sin_provincia=1,
        tope=25,
    )
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_kwargs: informe)

    assert cli.main(["descubrir"]) == 0

    salida = capsys.readouterr().out
    assert "robots.txt prohíbe la ruta" in salida
    assert [fila["nombre"] for fila in _filas(base)] == ["Intellias"]


@pytest.mark.parametrize(
    "argumentos",
    [["descubrir", "--desconocida"], ["descubrir", "sobra"]],
)
def test_descubrir_con_argumentos_invalidos_devuelve_2(
    base: Path, argumentos: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(argumentos) == 2
    assert "Uso: opus-auspex" in capsys.readouterr().err


def test_la_ayuda_describe_el_comando_y_su_unica_opcion() -> None:
    assert "descubrir" in cli.AYUDA
    assert "--sin-guardar" in cli.AYUDA
    assert "max_candidatas_por_pasada" in cli.AYUDA
