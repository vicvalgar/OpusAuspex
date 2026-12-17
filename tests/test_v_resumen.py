"""Pruebas de la vista `v_resumen` (Fase 3, `docs/02_ESQUEMA_DATOS.md`).

La vista es SQL, así que se prueba ejecutando SQL de verdad sobre una base
temporal: lo que hay que comprobar es que la regla de "mejor oferta" que
documenta `docs/02` es la que aplica la base, y no una parecida.

Las fechas de las ofertas son de siglos distintos a propósito: la regla 1 habla
de una `fecha_limite` **futura**, y con fechas cercanas la prueba dependería del
día en que se ejecute.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from opus_auspex.datos.db import preparar


@pytest.fixture()
def db(tmp_path: Path) -> sqlite3.Connection:
    """Base temporal con el esquema aplicado (migraciones incluidas)."""
    conexion = preparar(tmp_path / "test.sqlite")
    yield conexion
    conexion.close()


def crear_empresa(
    conexion: sqlite3.Connection, nombre: str, *, tipo: str = "oferta"
) -> int:
    """Empresa mínima: nombre, clave normalizada y track."""
    cursor = conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, tipo_objetivo, creada_en)"
        " VALUES (?, ?, ?, '2026-11-06')",
        (nombre, nombre.lower(), tipo),
    )
    return int(cursor.lastrowid)


def crear_evaluacion(
    conexion: sqlite3.Connection,
    empresa_id: int,
    *,
    fecha: str = "2026-11-06",
    version: int = 3,
    nota: float = 6.5,
    cobertura: float = 0.75,
    confianza: str = "Media",
    banda: str = "Candidatar",
) -> int:
    """Evaluación mínima: lo que la vista necesita leer."""
    cursor = conexion.execute(
        "INSERT INTO evaluaciones"
        " (empresa_id, fecha_consulta, version_criterios, ficha_json, nota_encaje,"
        "  cobertura, confianza_global, banda)"
        " VALUES (?, ?, ?, '{}', ?, ?, ?, ?)",
        (empresa_id, fecha, version, nota, cobertura, confianza, banda),
    )
    return int(cursor.lastrowid)


def crear_oferta(
    conexion: sqlite3.Connection,
    empresa_id: int,
    *,
    url: str,
    estado: str = "Activa",
    fecha_limite: str | None = None,
    fecha_publicacion: str | None = None,
    visto_ultima_vez: str = "2026-11-06",
) -> int:
    """Oferta mínima: el título es la URL, para saber cuál eligió la vista."""
    cursor = conexion.execute(
        "INSERT INTO ofertas"
        " (empresa_id, titulo, url, estado, fecha_limite, fecha_publicacion,"
        "  visto_primera_vez, visto_ultima_vez)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            empresa_id,
            url,
            url,
            estado,
            fecha_limite,
            fecha_publicacion,
            visto_ultima_vez,
            visto_ultima_vez,
        ),
    )
    return int(cursor.lastrowid)


def fila_de(conexion: sqlite3.Connection, empresa: str) -> sqlite3.Row:
    """La fila de esa empresa en la vista. Falla si no está o si hay dos."""
    filas = list(
        conexion.execute("SELECT * FROM v_resumen WHERE empresa = ?", (empresa,))
    )
    assert len(filas) == 1, f"se esperaba una fila de {empresa!r} y hay {len(filas)}"
    return filas[0]


# --- La vista existe y da una fila por empresa -------------------------------


def test_la_vista_existe_tras_migrar(db: sqlite3.Connection) -> None:
    vistas = [
        fila["name"]
        for fila in db.execute("SELECT name FROM sqlite_master WHERE type = 'view'")
    ]

    assert "v_resumen" in vistas
    # Y se puede consultar vacía: una vista que revienta sin datos no sirve.
    assert list(db.execute("SELECT * FROM v_resumen")) == []


def test_devuelve_una_fila_por_empresa_con_la_ultima_evaluacion(
    db: sqlite3.Connection,
) -> None:
    acme = crear_empresa(db, "ACME")
    beta = crear_empresa(db, "Beta")
    crear_evaluacion(db, acme, fecha="2026-11-05", version=2, nota=4.0, banda="Reserva")
    crear_evaluacion(
        db,
        acme,
        fecha="2026-11-06",
        version=3,
        nota=7.25,
        cobertura=0.8,
        confianza="Alta",
        banda="Candidatar",
    )
    crear_evaluacion(db, beta, fecha="2026-11-06", nota=5.0, banda="Reserva")
    db.commit()

    assert db.execute("SELECT COUNT(*) FROM v_resumen").fetchone()[0] == 2

    fila = fila_de(db, "ACME")
    assert fila["nota_encaje"] == pytest.approx(7.25)
    assert fila["cobertura"] == pytest.approx(0.8)
    assert fila["confianza_global"] == "Alta"
    assert fila["banda"] == "Candidatar"
    assert fila["fecha_consulta"] == "2026-11-06"
    assert fila["version_criterios"] == 3


def test_entre_dos_evaluaciones_del_mismo_dia_gana_la_ultima(
    db: sqlite3.Connection,
) -> None:
    """Misma fecha y distinta versión: la más reciente es la de `id` mayor."""
    acme = crear_empresa(db, "ACME")
    crear_evaluacion(db, acme, fecha="2026-11-06", version=2, nota=3.0, banda="Descartar")
    crear_evaluacion(db, acme, fecha="2026-11-06", version=3, nota=8.5, banda="Prioridad alta")
    db.commit()

    fila = fila_de(db, "ACME")

    assert fila["nota_encaje"] == pytest.approx(8.5)
    assert fila["version_criterios"] == 3
    assert fila["banda"] == "Prioridad alta"


def test_una_empresa_sin_evaluacion_sale_con_la_nota_a_null(
    db: sqlite3.Connection,
) -> None:
    """Dada de alta y todavía sin pasar por el investigador: sigue siendo fila."""
    crear_empresa(db, "Recién Apuntada", tipo="prospeccion")
    db.commit()

    fila = fila_de(db, "Recién Apuntada")

    assert fila["nota_encaje"] is None
    assert fila["cobertura"] is None
    assert fila["banda"] is None
    assert fila["evaluacion_id"] is None
    assert fila["tipo_objetivo"] == "prospeccion"


# --- La regla de "mejor oferta" de docs/02 -----------------------------------


def test_mejor_oferta_elige_la_fecha_limite_futura_mas_proxima(
    db: sqlite3.Connection,
) -> None:
    """Regla 1: manda la fecha límite más próxima, no la publicada más tarde.

    Es el caso donde la elección no es obvia: la oferta con el plazo más lejano
    es la más reciente, y aun así pierde.
    """
    acme = crear_empresa(db, "ACME")
    crear_oferta(
        db,
        acme,
        url="https://example.test/lejana",
        fecha_limite="2099-06-01",
        fecha_publicacion="2098-01-01",
    )
    crear_oferta(
        db,
        acme,
        url="https://example.test/proxima",
        fecha_limite="2099-05-01",
        fecha_publicacion="2020-01-01",
    )
    db.commit()

    fila = fila_de(db, "ACME")

    assert fila["oferta_url"] == "https://example.test/proxima"
    assert fila["oferta_fecha_limite"] == "2099-05-01"
    assert fila["num_ofertas"] == 2


def test_mejor_oferta_sin_plazo_futuro_elige_la_activa_mas_reciente(
    db: sqlite3.Connection,
) -> None:
    """Regla 2: sin plazo futuro, la `Activa` publicada más recientemente.

    La oferta con fecha límite pasada sigue siendo `Activa` (nadie la ha vuelto
    a mirar), pero su plazo ya no cuenta: gana la publicada después.
    """
    acme = crear_empresa(db, "ACME")
    crear_oferta(
        db,
        acme,
        url="https://example.test/plazo-pasado",
        fecha_limite="2000-01-01",
        fecha_publicacion="2026-01-01",
    )
    crear_oferta(
        db,
        acme,
        url="https://example.test/sin-plazo",
        fecha_publicacion="2026-05-01",
    )
    db.commit()

    fila = fila_de(db, "ACME")

    assert fila["oferta_url"] == "https://example.test/sin-plazo"
    assert fila["num_ofertas_activas"] == 2


def test_mejor_oferta_sin_activas_elige_la_ultima_vista(
    db: sqlite3.Connection,
) -> None:
    """Regla 3: sin ninguna `Activa`, la que se vio por última vez más tarde."""
    acme = crear_empresa(db, "ACME")
    crear_oferta(
        db,
        acme,
        url="https://example.test/antigua",
        estado="Caducada",
        visto_ultima_vez="2026-01-01",
    )
    crear_oferta(
        db,
        acme,
        url="https://example.test/reciente",
        estado="Caducada",
        visto_ultima_vez="2026-06-01",
    )
    db.commit()

    fila = fila_de(db, "ACME")

    assert fila["oferta_url"] == "https://example.test/reciente"
    assert fila["num_ofertas_activas"] == 0


def test_una_fecha_limite_ilegible_no_cuenta_como_futura(
    db: sqlite3.Connection,
) -> None:
    """Una fecha que no se entiende no es una fecha futura.

    Comparada como texto, "15/03/2027" quedaría por delante de "2099-01-01" y la
    oferta ganaría por puro orden alfabético. La vista usa `date()`, que devuelve
    NULL con lo que no entiende.
    """
    acme = crear_empresa(db, "ACME")
    crear_oferta(
        db,
        acme,
        url="https://example.test/ilegible",
        fecha_limite="15/03/2027",
        fecha_publicacion="2020-01-01",
    )
    crear_oferta(
        db,
        acme,
        url="https://example.test/futura",
        fecha_limite="2099-01-01",
        fecha_publicacion="2021-01-01",
    )
    db.commit()

    fila = fila_de(db, "ACME")

    assert fila["oferta_url"] == "https://example.test/futura"


# --- Track B y recuentos -----------------------------------------------------


def test_una_empresa_de_prospeccion_sin_ofertas_sale_con_cero(
    db: sqlite3.Connection,
) -> None:
    """Regla 4: en prospección no hay oferta, y eso no rompe la vista."""
    beta = crear_empresa(db, "Beta", tipo="prospeccion")
    crear_evaluacion(db, beta, nota=6.0, banda="Candidatar")
    db.commit()

    fila = fila_de(db, "Beta")

    assert fila["tipo_objetivo"] == "prospeccion"
    assert fila["num_ofertas"] == 0
    assert fila["num_ofertas_activas"] == 0
    assert fila["oferta_id"] is None
    assert fila["oferta_url"] is None
    assert fila["oferta_titulo"] is None
    # La evaluación sí está: no tener oferta no es no tener nota.
    assert fila["nota_encaje"] == pytest.approx(6.0)


def test_los_recuentos_separan_las_activas_de_las_demas(
    db: sqlite3.Connection,
) -> None:
    acme = crear_empresa(db, "ACME")
    crear_oferta(db, acme, url="https://example.test/a", fecha_limite="2099-01-01")
    crear_oferta(db, acme, url="https://example.test/b", estado="Caducada")
    crear_oferta(db, acme, url="https://example.test/c", estado="Posible caducada")
    db.commit()

    fila = fila_de(db, "ACME")

    assert fila["num_ofertas"] == 3
    assert fila["num_ofertas_activas"] == 1
