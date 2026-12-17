"""Pruebas del guardado de ofertas y del alta de empresas de track B (S1, S5).

`ofertas.url` es UNIQUE, así que la misma oferta vista dos veces es **una fila**:
la segunda vez se actualiza `visto_ultima_vez` y los campos que hayan cambiado, y
`visto_primera_vez` no se toca. Una empresa de prospección se da de alta **sin
oferta** y no se descarta por no tenerla (knowledge/01 §2.5).

Todo con una base SQLite temporal: ninguna prueba toca `data/`.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from opus_auspex.datos.db import preparar
from opus_auspex.ofertas.guardar import (
    EMPRESA_DESCONOCIDA,
    OfertaInvalida,
    alta_empresa_objetivo,
    guardar_ofertas,
)

#: Dos instantes de referencia: el de la primera pasada y el de la segunda.
PRIMERA = datetime(2026, 11, 10, 9, 0, tzinfo=timezone.utc)
SEGUNDA = datetime(2026, 11, 17, 9, 0, tzinfo=timezone.utc)

URL = "https://www.getmanfred.com/ofertas-empleo/1/practicas-datos"


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


def oferta(**cambios: object) -> dict[str, object]:
    """Oferta normalizada, con la forma que produce `opus_auspex.ofertas.ingesta`."""
    datos: dict[str, object] = {
        "titulo": "Prácticas de datos",
        "empresa": "Acme Analítica, S.L.",
        "url": URL,
        "pais": "",
        "ciudad": "Sevilla",
        "modalidad": "Presencial",
        "retribucion_texto": "900 €/mes",
        "fecha_publicacion": "2026-11-01",
        "fecha_limite": "2026-12-31",
        "duracion_texto": "6 meses",
        "compatible_200h": "No verificado",
        "estado": "Activa",
        "ubicacion": "Sevilla",
        "descripcion": "SQL y Power BI",
        "tipo_titulo": "Válido",
        "distancia_min": 15,
    }
    datos.update(cambios)
    return datos


def filas(conexion: sqlite3.Connection, tabla: str) -> list[sqlite3.Row]:
    return list(conexion.execute(f"SELECT * FROM {tabla}"))


# --- guardar_ofertas --------------------------------------------------------


def test_una_oferta_descartada_no_crea_la_empresa(
    conexion: sqlite3.Connection,
) -> None:
    """Descartada no es un objetivo: la oferta se guarda, la empresa no se crea.

    Dar de alta la empresa de una oferta descartada la mete en la cola de
    evaluación, donde cuesta ~0,007 EUR por intento y tiene tres. Medido el
    2026-11-10: 868 ofertas descartadas dieron de alta 236 empresas, y de ahí
    salieron `elAbogado` (un directorio de abogados) y `Backmarket`.
    """
    resultado = guardar_ofertas(
        [oferta(empresa="Directorio Cualquiera", descartada=True)],
        conexion=conexion,
        ahora=PRIMERA,
    )

    # La oferta se guarda igual: así no se vuelve a clasificar en cada pasada.
    assert resultado.insertadas == (URL,)
    assert resultado.empresas_creadas == ()
    nombres = [fila["nombre"] for fila in filas(conexion, "empresas")]
    assert "Directorio Cualquiera" not in nombres


def test_guarda_la_oferta_y_crea_la_empresa(conexion: sqlite3.Connection) -> None:
    resultado = guardar_ofertas([oferta()], conexion=conexion, ahora=PRIMERA)

    assert resultado.insertadas == (URL,)
    assert resultado.actualizadas == ()
    assert resultado.empresas_creadas == ("Acme Analítica, S.L.",)
    assert resultado.total == 1

    fila = filas(conexion, "ofertas")[0]
    assert fila["titulo"] == "Prácticas de datos"
    assert fila["tipo_titulo"] == "Válido"
    assert fila["distancia_min"] == 15
    assert fila["modalidad"] == "Presencial"
    assert fila["visto_primera_vez"] == fila["visto_ultima_vez"]

    empresa = filas(conexion, "empresas")[0]
    assert empresa["nombre"] == "Acme Analítica, S.L."
    # La misma normalización que usa la evaluación: sin sufijos societarios.
    assert empresa["nombre_normalizado"] == "acme analitica"
    assert empresa["tipo_objetivo"] == "oferta"
    assert fila["empresa_id"] == empresa["id"]


def test_la_segunda_vez_actualiza_sin_duplicar_y_conserva_la_primera_vez(
    conexion: sqlite3.Connection,
) -> None:
    guardar_ofertas([oferta()], conexion=conexion, ahora=PRIMERA)

    resultado = guardar_ofertas(
        [oferta(titulo="Prácticas de datos (actualizada)", estado="Caducada")],
        conexion=conexion,
        ahora=SEGUNDA,
    )

    assert resultado.insertadas == ()
    assert resultado.actualizadas == (URL,)
    # La empresa ya existía: no se duplica.
    assert resultado.empresas_creadas == ()
    assert len(filas(conexion, "empresas")) == 1

    filas_oferta = filas(conexion, "ofertas")
    assert len(filas_oferta) == 1
    fila = filas_oferta[0]
    assert fila["titulo"] == "Prácticas de datos (actualizada)"
    assert fila["estado"] == "Caducada"
    assert fila["visto_primera_vez"] == PRIMERA.isoformat()
    assert fila["visto_ultima_vez"] == SEGUNDA.isoformat()


def test_un_campo_que_llega_vacio_no_borra_lo_que_ya_habia(
    conexion: sqlite3.Connection,
) -> None:
    """Una fuente que no trae salario no debe vaciar el que se pegó a mano."""
    guardar_ofertas([oferta()], conexion=conexion, ahora=PRIMERA)

    guardar_ofertas(
        [oferta(retribucion_texto="", duracion_texto="")],
        conexion=conexion,
        ahora=SEGUNDA,
    )

    fila = filas(conexion, "ofertas")[0]
    assert fila["retribucion_texto"] == "900 €/mes"
    assert fila["duracion_texto"] == "6 meses"


def test_una_oferta_sin_empresa_se_guarda_con_la_empresa_no_verificada(
    conexion: sqlite3.Connection,
) -> None:
    """No se descarta (tiene url y título) y no se inventa un nombre de empresa."""
    guardar_ofertas([oferta(empresa="")], conexion=conexion, ahora=PRIMERA)

    empresa = filas(conexion, "empresas")[0]
    assert empresa["nombre"] == EMPRESA_DESCONOCIDA
    assert empresa["nombre_normalizado"] == "no verificado"


def test_una_oferta_sin_url_no_se_guarda(conexion: sqlite3.Connection) -> None:
    with pytest.raises(OfertaInvalida, match="url"):
        guardar_ofertas([oferta(url="")], conexion=conexion, ahora=PRIMERA)

    assert filas(conexion, "ofertas") == []


def test_una_oferta_sin_titulo_no_se_guarda(conexion: sqlite3.Connection) -> None:
    with pytest.raises(OfertaInvalida, match="titulo"):
        guardar_ofertas([oferta(titulo="")], conexion=conexion, ahora=PRIMERA)

    assert filas(conexion, "ofertas") == []


def test_un_valor_fuera_del_enum_no_se_guarda_y_no_deja_media_tanda(
    conexion: sqlite3.Connection,
) -> None:
    """Todo va en una transacción: si una oferta es inválida, no se escribe ninguna."""
    buena = oferta()
    mala = oferta(url=f"{URL}-2", modalidad="Teletrabajo")

    with pytest.raises(OfertaInvalida, match="modalidad"):
        guardar_ofertas([buena, mala], conexion=conexion, ahora=PRIMERA)

    assert filas(conexion, "ofertas") == []
    assert filas(conexion, "empresas") == []


# --- alta de empresa de track B (S5) ----------------------------------------


def test_el_alta_crea_una_empresa_de_prospeccion_sin_oferta(
    conexion: sqlite3.Connection,
) -> None:
    alta = alta_empresa_objetivo("Grupo Ayesa", conexion=conexion, ahora=PRIMERA)

    assert alta.creada
    assert alta.tipo_objetivo == "prospeccion"

    empresa = filas(conexion, "empresas")[0]
    assert empresa["id"] == alta.empresa_id
    assert empresa["nombre"] == "Grupo Ayesa"
    assert empresa["nombre_normalizado"] == "grupo ayesa"
    assert empresa["tipo_objetivo"] == "prospeccion"
    # No se descarta por no tener oferta: es el caso de golpear la puerta.
    assert empresa["descartada"] == 0
    assert empresa["motivo_descarte"] is None
    assert filas(conexion, "ofertas") == []


def test_el_alta_no_duplica_una_empresa_que_ya_existe(
    conexion: sqlite3.Connection,
) -> None:
    primera = alta_empresa_objetivo("Grupo Ayesa", conexion=conexion, ahora=PRIMERA)
    segunda = alta_empresa_objetivo("grupo ayesa, S.A.", conexion=conexion, ahora=SEGUNDA)

    assert primera.empresa_id == segunda.empresa_id
    assert segunda.creada is False
    assert len(filas(conexion, "empresas")) == 1


def test_el_alta_no_degrada_una_empresa_que_ya_esta_en_track_oferta(
    conexion: sqlite3.Connection,
) -> None:
    """Cambiar el track cambiaría cómo se evalúa la empresa."""
    guardar_ofertas([oferta(empresa="Acme Analítica")], conexion=conexion, ahora=PRIMERA)

    alta = alta_empresa_objetivo("Acme Analítica", conexion=conexion, ahora=SEGUNDA)

    assert alta.creada is False
    assert alta.tipo_objetivo == "oferta"
    assert filas(conexion, "empresas")[0]["tipo_objetivo"] == "oferta"


def test_el_alta_sin_nombre_falla(conexion: sqlite3.Connection) -> None:
    with pytest.raises(OfertaInvalida, match="nombre"):
        alta_empresa_objetivo("   ", conexion=conexion, ahora=PRIMERA)

    assert filas(conexion, "empresas") == []


def test_guarda_el_texto_de_la_oferta(conexion: sqlite3.Connection) -> None:
    """S1: sin el texto guardado no hay de dónde sacar el empleador real."""
    guardar_ofertas([oferta()], conexion=conexion, ahora=PRIMERA)

    assert filas(conexion, "ofertas")[0]["descripcion"] == "SQL y Power BI"


def test_un_texto_que_llega_vacio_no_borra_el_que_ya_habia(
    conexion: sqlite3.Connection,
) -> None:
    """Un adaptador que no trae descripción no vacía el texto ya guardado."""
    guardar_ofertas([oferta()], conexion=conexion, ahora=PRIMERA)

    guardar_ofertas([oferta(descripcion="")], conexion=conexion, ahora=SEGUNDA)

    assert filas(conexion, "ofertas")[0]["descripcion"] == "SQL y Power BI"


def test_el_empleador_extraido_sobrevive_a_una_ingesta_nueva(
    conexion: sqlite3.Connection,
) -> None:
    """S6: el empleador va aparte y una ingesta nueva no lo borra."""
    guardar_ofertas([oferta()], conexion=conexion, ahora=PRIMERA)
    conexion.execute(
        "UPDATE ofertas SET empleador = ?, empleador_cita = ?",
        ("Acme Analítica, S.L.", "Acme Analítica, S.L. busca"),
    )
    conexion.commit()

    guardar_ofertas([oferta(titulo="Prácticas de datos (v2)")], conexion=conexion, ahora=SEGUNDA)

    fila = filas(conexion, "ofertas")[0]
    assert fila["titulo"] == "Prácticas de datos (v2)"
    assert fila["empleador"] == "Acme Analítica, S.L."
    assert fila["empleador_cita"] == "Acme Analítica, S.L. busca"


# --- Marca de oferta publicada por una agencia (migración 005) --------------


def test_guarda_la_marca_de_agencia(conexion: sqlite3.Connection) -> None:
    """La marca la calcula el comando `ofertas`; aquí solo se escribe."""
    guardar_ofertas([oferta(publicada_por_agencia=1)], conexion=conexion, ahora=PRIMERA)

    assert filas(conexion, "ofertas")[0]["publicada_por_agencia"] == 1


def test_una_oferta_sin_marca_se_guarda_en_cero(conexion: sqlite3.Connection) -> None:
    guardar_ofertas([oferta()], conexion=conexion, ahora=PRIMERA)

    assert filas(conexion, "ofertas")[0]["publicada_por_agencia"] == 0


def test_una_ingesta_nueva_recalcula_la_marca(conexion: sqlite3.Connection) -> None:
    """La marca es el resultado de mirar los datos de ahora, no un dato de la fuente."""
    guardar_ofertas([oferta()], conexion=conexion, ahora=PRIMERA)

    guardar_ofertas([oferta(publicada_por_agencia=1)], conexion=conexion, ahora=SEGUNDA)

    assert filas(conexion, "ofertas")[0]["publicada_por_agencia"] == 1


def test_una_marca_que_no_es_cero_ni_uno_no_se_guarda(
    conexion: sqlite3.Connection,
) -> None:
    with pytest.raises(OfertaInvalida, match="publicada_por_agencia"):
        guardar_ofertas([oferta(publicada_por_agencia=2)], conexion=conexion, ahora=PRIMERA)

    assert filas(conexion, "ofertas") == []


# --- Nivel de la oferta (S2) -------------------------------------------------


def test_guarda_el_nivel_de_la_oferta(conexion: sqlite3.Connection) -> None:
    """El nivel se lee del título y se guarda con la oferta."""
    guardar_ofertas([oferta(titulo="Becario de datos")], conexion=conexion, ahora=PRIMERA)

    assert filas(conexion, "ofertas")[0]["nivel"] == "becario"


def test_una_oferta_sin_nivel_se_guarda_sin_nivel(
    conexion: sqlite3.Connection,
) -> None:
    """Sin marcador en el título el nivel es NULL, no una cadena vacía."""
    guardar_ofertas([oferta(titulo="Analista de Datos")], conexion=conexion, ahora=PRIMERA)

    assert filas(conexion, "ofertas")[0]["nivel"] is None


def test_el_nivel_sobrevive_a_una_ingesta_nueva_de_la_misma_oferta(
    conexion: sqlite3.Connection,
) -> None:
    guardar_ofertas([oferta()], conexion=conexion, ahora=PRIMERA)

    resultado = guardar_ofertas([oferta()], conexion=conexion, ahora=SEGUNDA)

    assert resultado.actualizadas == (URL,)
    assert filas(conexion, "ofertas")[0]["nivel"] == "practicas"


def test_una_ingesta_nueva_recalcula_el_nivel(conexion: sqlite3.Connection) -> None:
    """El nivel sale del título: si el título cambia, el nivel cambia con él."""
    guardar_ofertas([oferta()], conexion=conexion, ahora=PRIMERA)

    guardar_ofertas(
        [oferta(titulo="Analista de Datos")], conexion=conexion, ahora=SEGUNDA
    )

    assert filas(conexion, "ofertas")[0]["nivel"] is None
