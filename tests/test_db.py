"""Pruebas del esquema SQLite y de las migraciones.

Estas pruebas ejecutan el SQL de verdad. Es la única forma de saber que las
restricciones que el diseño promete (enums, unicidad, claves foráneas) existen
en la base y no solo en el documento.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from opus_auspex.datos.db import (
    aplicar_migraciones,
    conectar,
    migraciones_disponibles,
    preparar,
    version_actual,
)

TABLAS_ESPERADAS = {
    "empresas",
    "empresa_alias",
    "evaluaciones",
    "subnotas",
    "fuentes",
    "ofertas",
    "candidaturas",
    "ejecuciones",
    "interacciones_modelo",
    "cache_paginas",
    "cache_robots",
}


def _ultima_migracion() -> int:
    """Número de la migración más alta disponible.

    Se calcula en vez de escribirlo: añadir una migración no debe romper estas
    pruebas, solo cambiar la versión esperada.
    """
    return max(numero for numero, _ in migraciones_disponibles())


@pytest.fixture()
def db(tmp_path: Path) -> sqlite3.Connection:
    """Base temporal con el esquema aplicado."""
    conexion = preparar(tmp_path / "test.sqlite")
    yield conexion
    conexion.close()


def _crear_empresa(conexion: sqlite3.Connection, nombre: str = "Empresa Ficticia") -> int:
    cursor = conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, creada_en) VALUES (?, ?, ?)",
        (nombre, nombre.lower(), "2026-11-06"),
    )
    return int(cursor.lastrowid)


def _crear_evaluacion(
    conexion: sqlite3.Connection,
    empresa_id: int,
    *,
    fecha: str = "2026-11-06",
    version: int = 2,
    banda: str = "Candidatar",
    ficha_json: str = "{}",
) -> int:
    cursor = conexion.execute(
        """
        INSERT INTO evaluaciones
          (empresa_id, fecha_consulta, version_criterios, ficha_json,
           cobertura, confianza_global, banda)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (empresa_id, fecha, version, ficha_json, 0.7, "Media", banda),
    )
    return int(cursor.lastrowid)


def test_hay_al_menos_una_migracion() -> None:
    disponibles = migraciones_disponibles()

    assert disponibles, "no se encontró ninguna migración"
    assert disponibles[0][0] == 1


def test_preparar_deja_la_version_de_esquema(db: sqlite3.Connection) -> None:
    assert version_actual(db) == _ultima_migracion()


def test_crea_todas_las_tablas(db: sqlite3.Connection) -> None:
    filas = db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    nombres = {fila["name"] for fila in filas}

    assert TABLAS_ESPERADAS <= nombres


def test_aplicar_migraciones_es_idempotente(tmp_path: Path) -> None:
    conexion = conectar(tmp_path / "test.sqlite")
    try:
        assert aplicar_migraciones(conexion) == _ultima_migracion()
        assert aplicar_migraciones(conexion) == _ultima_migracion()
    finally:
        conexion.close()


def test_nombre_normalizado_es_unico(db: sqlite3.Connection) -> None:
    _crear_empresa(db, "Empresa Ficticia")

    with pytest.raises(sqlite3.IntegrityError):
        _crear_empresa(db, "EMPRESA FICTICIA")


def test_misma_empresa_y_dia_con_distinta_version_de_criterios(db: sqlite3.Connection) -> None:
    """Reevaluar el mismo día debe funcionar si cambió la versión de criterios."""
    empresa = _crear_empresa(db)
    _crear_evaluacion(db, empresa, version=2)

    _crear_evaluacion(db, empresa, version=3)  # no debe fallar

    total = db.execute("SELECT COUNT(*) FROM evaluaciones").fetchone()[0]
    assert total == 2


def test_misma_empresa_dia_y_version_falla(db: sqlite3.Connection) -> None:
    empresa = _crear_empresa(db)
    _crear_evaluacion(db, empresa, version=2)

    with pytest.raises(sqlite3.IntegrityError):
        _crear_evaluacion(db, empresa, version=2)


def test_banda_con_mayuscula_incorrecta_es_rechazada(db: sqlite3.Connection) -> None:
    """El enum de banda está cerrado: 'Prioridad Alta' no es 'Prioridad alta'."""
    empresa = _crear_empresa(db)

    with pytest.raises(sqlite3.IntegrityError):
        _crear_evaluacion(db, empresa, banda="Prioridad Alta")


def test_modalidad_sin_tilde_es_rechazada(db: sqlite3.Connection) -> None:
    """El bug que este CHECK evita: 'Hibrido' y 'Híbrido' conviviendo."""
    empresa = _crear_empresa(db)

    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            """
            INSERT INTO ofertas (empresa_id, titulo, url, modalidad,
                                 visto_primera_vez, visto_ultima_vez)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (empresa, "Analista de Datos", "https://ejemplo.invalid/1", "Hibrido",
             "2026-11-06", "2026-11-06"),
        )


def test_claves_foraneas_activas(db: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        _crear_evaluacion(db, empresa_id=999)


def test_candidatura_de_prospeccion_sin_oferta(db: sqlite3.Connection) -> None:
    """En track prospección no hay oferta: `oferta_id` debe admitir NULL."""
    empresa = _crear_empresa(db)

    db.execute("INSERT INTO candidaturas (empresa_id) VALUES (?)", (empresa,))

    fila = db.execute("SELECT estado, oferta_id FROM candidaturas").fetchone()
    assert fila["estado"] == "Pendiente"
    assert fila["oferta_id"] is None


def test_cache_de_paginas_guarda_y_relee(db: sqlite3.Connection) -> None:
    db.execute(
        """
        INSERT INTO cache_paginas (url, descargado_en, http_status, content_type, texto, bytes)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        ("https://boe.es/x", "2026-11-06T10:00:00", 200, "text/html", "contenido", 9),
    )

    fila = db.execute("SELECT texto, http_status FROM cache_paginas").fetchone()
    assert fila["texto"] == "contenido"
    assert fila["http_status"] == 200


def test_cobertura_fuera_de_rango_es_rechazada(db: sqlite3.Connection) -> None:
    empresa = _crear_empresa(db)

    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            """
            INSERT INTO evaluaciones
              (empresa_id, fecha_consulta, version_criterios, ficha_json,
               cobertura, confianza_global, banda)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (empresa, "2026-11-06", 2, "{}", 1.5, "Alta", "Candidatar"),
        )


def test_ofertas_guarda_el_texto_y_el_empleador_real(db: sqlite3.Connection) -> None:
    """Migración 004: el texto de la oferta y el empleador extraído (S1, S2, S6).

    `empleador` es quien contrata y `empleador_cita` la cita literal que lo
    respalda. Van aparte de `empresa_id`, que sigue siendo quien publica.
    """
    columnas = {
        fila["name"]: fila for fila in db.execute("PRAGMA table_info(ofertas)")
    }

    assert "descripcion" in columnas
    assert "empleador" in columnas
    assert "empleador_cita" in columnas
    # Son opcionales: las ofertas que ya estaban en la base no tienen texto ni
    # empleador, y eso no puede impedir la migración.
    for columna in ("descripcion", "empleador", "empleador_cita"):
        assert columnas[columna]["notnull"] == 0


def test_la_migracion_del_texto_conserva_las_ofertas_que_ya_estaban(
    tmp_path: Path,
) -> None:
    """`ALTER TABLE` sobre una tabla con datos: la fila sigue ahí y sin empleador."""
    ruta = tmp_path / "vieja.sqlite"
    conexion = conectar(ruta)
    try:
        # Se aplica el esquema hasta la 003 y se inserta una oferta como las que
        # hay en la base real: sin texto, porque la columna no existía.
        for numero, archivo in migraciones_disponibles():
            if numero > 3:
                continue
            conexion.executescript(archivo.read_text(encoding="utf-8"))
            conexion.execute(f"PRAGMA user_version = {numero}")
        empresa = _crear_empresa(conexion)
        conexion.execute(
            """
            INSERT INTO ofertas (empresa_id, titulo, url, visto_primera_vez, visto_ultima_vez)
            VALUES (?, 'Prácticas de datos', 'https://ejemplo.test/1', '2026-11-06', '2026-11-06')
            """,
            (empresa,),
        )
        conexion.commit()

        assert aplicar_migraciones(conexion) == _ultima_migracion()

        fila = conexion.execute("SELECT * FROM ofertas").fetchone()
        assert fila["titulo"] == "Prácticas de datos"
        assert fila["descripcion"] is None
        assert fila["empleador"] is None
        assert fila["empleador_cita"] is None
    finally:
        conexion.close()


def test_ofertas_marca_las_que_publica_una_agencia(db: sqlite3.Connection) -> None:
    """Migración 005: `publicada_por_agencia` es 0 o 1 y por defecto 0."""
    columnas = {
        fila["name"]: fila for fila in db.execute("PRAGMA table_info(ofertas)")
    }

    assert "publicada_por_agencia" in columnas
    columna = columnas["publicada_por_agencia"]
    assert columna["notnull"] == 1
    assert columna["dflt_value"] == "0"


def test_la_marca_de_agencia_solo_admite_cero_o_uno(db: sqlite3.Connection) -> None:
    empresa = _crear_empresa(db)
    db.execute(
        """
        INSERT INTO ofertas (empresa_id, titulo, url, visto_primera_vez, visto_ultima_vez)
        VALUES (?, 'Prácticas de datos', 'https://ejemplo.test/1', '2026-11-06', '2026-11-06')
        """,
        (empresa,),
    )

    # Por defecto entra en 0: una oferta no es de agencia hasta que se marca.
    assert db.execute("SELECT publicada_por_agencia FROM ofertas").fetchone()[0] == 0

    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE ofertas SET publicada_por_agencia = 2")


def test_la_migracion_de_la_agencia_conserva_las_ofertas_que_ya_estaban(
    tmp_path: Path,
) -> None:
    """`ALTER TABLE` sobre datos reales: la fila sigue y queda en 0.

    Las ofertas ingeridas antes de la migración no se pueden marcar hacia atrás
    sin volver a mirarlas, así que se quedan en 0 y se marcan en la siguiente
    ingesta de la misma URL.
    """
    ruta = tmp_path / "vieja.sqlite"
    conexion = conectar(ruta)
    try:
        for numero, archivo in migraciones_disponibles():
            if numero > 4:
                continue
            conexion.executescript(archivo.read_text(encoding="utf-8"))
            conexion.execute(f"PRAGMA user_version = {numero}")
        empresa = _crear_empresa(conexion)
        conexion.execute(
            """
            INSERT INTO ofertas
              (empresa_id, titulo, url, descripcion, visto_primera_vez, visto_ultima_vez)
            VALUES (?, 'Prácticas de datos', 'https://ejemplo.test/1',
                    'Contratación directamente en cliente final.',
                    '2026-11-06', '2026-11-06')
            """,
            (empresa,),
        )
        conexion.commit()

        assert aplicar_migraciones(conexion) == _ultima_migracion()

        fila = conexion.execute("SELECT * FROM ofertas").fetchone()
        assert fila["titulo"] == "Prácticas de datos"
        assert fila["descripcion"] == "Contratación directamente en cliente final."
        assert fila["publicada_por_agencia"] == 0
    finally:
        conexion.close()


# --- Migración 008: el sector de la ficha llega a `empresas.sector` (S12) ----


def _aplicar_hasta(conexion: sqlite3.Connection, numero_maximo: int) -> None:
    """Deja la base en el esquema de una versión anterior a la que se prueba."""
    for numero, archivo in migraciones_disponibles():
        if numero > numero_maximo:
            continue
        conexion.executescript(archivo.read_text(encoding="utf-8"))
        conexion.execute(f"PRAGMA user_version = {numero}")
    conexion.commit()


def _ficha_con_sector(valor: str, tipo: str = "confirmado") -> str:
    """`ficha_json` mínima con el sector, como la escribe `guardar_evaluacion`."""
    return json.dumps(
        {"datos": {"sector": {"valor": valor, "tipo": tipo}}}, ensure_ascii=False
    )


def _sector_de(conexion: sqlite3.Connection, empresa_id: int) -> str | None:
    fila = conexion.execute(
        "SELECT sector FROM empresas WHERE id = ?", (empresa_id,)
    ).fetchone()
    return fila["sector"]


def test_la_migracion_del_sector_lo_rellena_desde_la_ultima_evaluacion(
    tmp_path: Path,
) -> None:
    """Las 49 fichas ya guardadas tienen que dejar de devolver el sector vacío."""
    conexion = conectar(tmp_path / "vieja.sqlite")
    try:
        _aplicar_hasta(conexion, 7)
        empresa = _crear_empresa(conexion)
        _crear_evaluacion(
            conexion,
            empresa,
            fecha="2026-10-01",
            ficha_json=_ficha_con_sector("Sector antiguo"),
        )
        _crear_evaluacion(
            conexion,
            empresa,
            fecha="2026-11-08",
            ficha_json=_ficha_con_sector("Logística"),
        )
        # Una empresa sin ninguna evaluación se queda sin sector, no se inventa.
        sin_evaluaciones = _crear_empresa(conexion, "Otra Empresa Ficticia")
        conexion.commit()

        assert aplicar_migraciones(conexion) == _ultima_migracion()

        assert _sector_de(conexion, empresa) == "Logística"
        assert _sector_de(conexion, sin_evaluaciones) is None
        # `v_resumen` lee `e.sector`, así que la vista ya lo devuelve.
        fila = conexion.execute(
            "SELECT sector FROM v_resumen WHERE empresa_id = ?", (empresa,)
        ).fetchone()
        assert fila["sector"] == "Logística"
    finally:
        conexion.close()


def test_la_migracion_del_sector_no_pisa_el_que_ya_estaba(tmp_path: Path) -> None:
    conexion = conectar(tmp_path / "vieja.sqlite")
    try:
        _aplicar_hasta(conexion, 7)
        empresa = _crear_empresa(conexion)
        conexion.execute(
            "UPDATE empresas SET sector = ? WHERE id = ?",
            ("Sector ya escrito", empresa),
        )
        _crear_evaluacion(
            conexion, empresa, fecha="2026-11-08", ficha_json=_ficha_con_sector("Logística")
        )
        conexion.commit()

        assert aplicar_migraciones(conexion) == _ultima_migracion()

        assert _sector_de(conexion, empresa) == "Sector ya escrito"
    finally:
        conexion.close()


@pytest.mark.parametrize(
    "ficha_json",
    [
        _ficha_con_sector("No verificado", "no_verificado"),
        _ficha_con_sector(""),
        _ficha_con_sector("No verificado"),
    ],
    ids=["tipo_no_verificado", "valor_vacio", "valor_no_verificado"],
)
def test_la_migracion_del_sector_ignora_las_no_respuestas(
    tmp_path: Path, ficha_json: str
) -> None:
    """Copiar "No verificado" a la columna lo haría pasar por un sector."""
    conexion = conectar(tmp_path / "vieja.sqlite")
    try:
        _aplicar_hasta(conexion, 7)
        empresa = _crear_empresa(conexion)
        _crear_evaluacion(
            conexion, empresa, fecha="2026-11-08", ficha_json=ficha_json
        )
        conexion.commit()

        assert aplicar_migraciones(conexion) == _ultima_migracion()

        assert _sector_de(conexion, empresa) is None
    finally:
        conexion.close()


def test_la_migracion_del_sector_mira_solo_la_ultima_evaluacion(tmp_path: Path) -> None:
    """Si la última pasada no verificó el sector, la columna queda NULL.

    Rescatar el sector de una evaluación anterior sería publicar un dato que la
    última investigación no pudo confirmar.
    """
    conexion = conectar(tmp_path / "vieja.sqlite")
    try:
        _aplicar_hasta(conexion, 7)
        empresa = _crear_empresa(conexion)
        _crear_evaluacion(
            conexion,
            empresa,
            fecha="2026-10-01",
            ficha_json=_ficha_con_sector("Logística"),
        )
        _crear_evaluacion(
            conexion,
            empresa,
            fecha="2026-11-08",
            ficha_json=_ficha_con_sector("No verificado", "no_verificado"),
        )
        conexion.commit()

        assert aplicar_migraciones(conexion) == _ultima_migracion()

        assert _sector_de(conexion, empresa) is None
    finally:
        conexion.close()


# --- Migración 009: `sector` entra en el CHECK de `ejecuciones.tipo` (S17) ---

#: Los `tipo` que admitía el CHECK de la migración 001. La 009 añade `sector` y
#: no puede perder ninguna de estas filas por el camino.
TIPOS_ANTES_DE_LA_009 = ("investigacion", "verificacion", "reverificacion", "ingesta")


def _crear_ejecucion(
    conexion: sqlite3.Connection,
    *,
    tipo: str,
    empresa_id: int | None = None,
    inicio: str = "2026-11-08T10:00:00+00:00",
    modelo: str = "mistral-small-latest",
    tokens_entrada: int = 100,
    tokens_salida: int = 10,
    busquedas: int = 2,
    paginas_leidas: int = 1,
    coste: float = 0.001,
    resultado: str = "ok",
    error: str | None = None,
) -> int:
    """Una fila de `ejecuciones` con todos los campos rellenos, para comparar."""
    cursor = conexion.execute(
        "INSERT INTO ejecuciones"
        " (inicio, fin, tipo, empresa_id, modelo, tokens_entrada, tokens_salida,"
        "  busquedas, paginas_leidas, coste_estimado_eur, resultado, error)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            inicio,
            "2026-11-08T10:05:00+00:00",
            tipo,
            empresa_id,
            modelo,
            tokens_entrada,
            tokens_salida,
            busquedas,
            paginas_leidas,
            coste,
            resultado,
            error,
        ),
    )
    return int(cursor.lastrowid or 0)


def _crear_interaccion(
    conexion: sqlite3.Connection, ejecucion_id: int, *, respuesta: str = '{"a": 1}'
) -> int:
    """Una interacción colgada de una ejecución: la clave foránea que hay que
    conservar al reconstruir la tabla."""
    cursor = conexion.execute(
        "INSERT INTO interacciones_modelo"
        " (ejecucion_id, rol, modelo, prompt_hash, respuesta_cruda, creado_en)"
        " VALUES (?, 'investigador', 'mistral-small-latest', 'hash', ?, ?)",
        (ejecucion_id, respuesta, "2026-11-08T10:05:00+00:00"),
    )
    return int(cursor.lastrowid or 0)


def test_la_migracion_del_tipo_sector_conserva_las_ejecuciones(
    tmp_path: Path,
) -> None:
    """Reconstruir la tabla no puede perder ni una fila ni ninguna columna.

    SQLite no sabe quitar un CHECK con `ALTER TABLE`, así que la 009 hace el
    baile de crear-copiar-borrar-renombrar. El riesgo de ese baile es perder
    filas, el índice o las claves foráneas de `interacciones_modelo`, y eso es
    lo que se comprueba aquí sobre una cadena de migraciones de verdad.
    """
    conexion = conectar(tmp_path / "vieja.sqlite")
    try:
        _aplicar_hasta(conexion, 8)
        empresa = _crear_empresa(conexion)
        identificadores: list[int] = []
        for posicion, tipo in enumerate(TIPOS_ANTES_DE_LA_009):
            identificadores.append(
                _crear_ejecucion(
                    conexion,
                    tipo=tipo,
                    empresa_id=empresa,
                    inicio=f"2026-11-08T1{posicion}:00:00+00:00",
                    tokens_entrada=100 + posicion,
                    resultado="error" if tipo == "verificacion" else "ok",
                    error="motivo de prueba" if tipo == "verificacion" else None,
                )
            )
        interaccion = _crear_interaccion(conexion, identificadores[0])
        conexion.commit()

        assert aplicar_migraciones(conexion) == _ultima_migracion()

        filas = list(conexion.execute("SELECT * FROM ejecuciones ORDER BY id"))
        assert len(filas) == len(TIPOS_ANTES_DE_LA_009)
        # Los ids se conservan: `interacciones_modelo.ejecucion_id` apunta a ellos.
        assert [fila["id"] for fila in filas] == identificadores
        assert [fila["tipo"] for fila in filas] == list(TIPOS_ANTES_DE_LA_009)
        # Y el resto de columnas tampoco se queda por el camino.
        primera = filas[0]
        assert primera["inicio"] == "2026-11-08T10:00:00+00:00"
        assert primera["fin"] == "2026-11-08T10:05:00+00:00"
        assert primera["empresa_id"] == empresa
        assert primera["modelo"] == "mistral-small-latest"
        assert primera["tokens_entrada"] == 100
        assert primera["tokens_salida"] == 10
        assert primera["busquedas"] == 2
        assert primera["paginas_leidas"] == 1
        assert primera["coste_estimado_eur"] == pytest.approx(0.001)
        assert primera["resultado"] == "ok"
        assert primera["error"] is None
        assert filas[1]["error"] == "motivo de prueba"

        # La interacción sigue colgando de su ejecución.
        fila = conexion.execute(
            "SELECT ejecucion_id FROM interacciones_modelo WHERE id = ?", (interaccion,)
        ).fetchone()
        assert fila["ejecucion_id"] == identificadores[0]

        # El índice de la 001 se recrea: sin él, ordenar por fecha es un escaneo.
        indices = {
            fila["name"]
            for fila in conexion.execute(
                "SELECT name FROM sqlite_master"
                " WHERE type = 'index' AND tbl_name = 'ejecuciones'"
            )
        }
        assert "idx_ejecuciones_inicio" in indices
    finally:
        conexion.close()


def test_tras_la_migracion_el_tipo_sector_se_acepta_y_lo_desconocido_no(
    db: sqlite3.Connection,
) -> None:
    """S17: `sector` entra en el enum cerrado; el CHECK sigue cerrado a lo demás."""
    _crear_ejecucion(db, tipo="sector")

    assert db.execute("SELECT tipo FROM ejecuciones").fetchone()["tipo"] == "sector"

    with pytest.raises(sqlite3.IntegrityError):
        _crear_ejecucion(db, tipo="prospeccion")


def test_la_migracion_del_tipo_sector_conserva_las_claves_foraneas(
    tmp_path: Path,
) -> None:
    """Las acciones de la clave foránea sobreviven: SET NULL y CASCADE.

    `ejecuciones.empresa_id` es `ON DELETE SET NULL` e `interacciones_modelo`
    cuelga con `ON DELETE CASCADE`. Si la reconstrucción perdiera cualquiera de
    las dos, borrar una empresa rompería y borrar una ejecución dejaría
    interacciones huérfanas.
    """
    conexion = conectar(tmp_path / "vieja.sqlite")
    try:
        _aplicar_hasta(conexion, 8)
        empresa = _crear_empresa(conexion)
        ejecucion = _crear_ejecucion(conexion, tipo="investigacion", empresa_id=empresa)
        _crear_interaccion(conexion, ejecucion)
        conexion.commit()

        assert aplicar_migraciones(conexion) == _ultima_migracion()

        # Las claves foráneas vuelven a estar activas al terminar la migración.
        assert conexion.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError):
            _crear_interaccion(conexion, 9999)

        conexion.execute("DELETE FROM empresas WHERE id = ?", (empresa,))
        fila = conexion.execute(
            "SELECT empresa_id FROM ejecuciones WHERE id = ?", (ejecucion,)
        ).fetchone()
        assert fila["empresa_id"] is None

        conexion.execute("DELETE FROM ejecuciones WHERE id = ?", (ejecucion,))
        assert conexion.execute("SELECT COUNT(*) FROM interacciones_modelo").fetchone()[0] == 0
        conexion.commit()
    finally:
        conexion.close()
