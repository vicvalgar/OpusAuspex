"""Pruebas del guardado de una evaluación (S3).

Siempre con una base SQLite temporal (`tmp_path`): nunca la base real. Lo que se
comprueba es qué se escribe en `empresas`, `evaluaciones`, `subnotas` y
`fuentes`, que los CHECK del esquema se respetan, que reevaluar el mismo día con
la misma versión **actualiza** en vez de duplicar y que un fallo a mitad no deja
media evaluación escrita.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from opus_auspex.agente.guardar import (
    guardar_evaluacion,
    normalizar_nombre,
    registrar_fallo,
)
from opus_auspex.agente.presupuesto import Consumo
from opus_auspex.agente.puntuacion import Evaluacion, calcular_evaluacion
from opus_auspex.config import Criterios, cargar_criterios
from opus_auspex.datos.db import preparar

RAIZ = Path(__file__).resolve().parents[1]
PAGINA = "https://acme.example/sobre-nosotros"
WEB = "https://acme.example"
FECHA = "2026-11-06"
INICIO = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)
FIN = datetime(2026, 11, 8, 12, 5, tzinfo=timezone.utc)


def ficha_de_ejemplo() -> dict[str, Any]:
    """Ficha válida del repositorio, con todas las fuentes en la misma página."""
    ficha = json.loads(
        (RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8")
    )
    for dato in ficha["datos"].values():
        for fuente in dato["fuentes"]:
            fuente["url"] = PAGINA
    return ficha


def fuentes_esperadas(ficha: dict[str, Any]) -> int:
    """Fuentes que aportan los datos verificados (los degradados no aportan)."""
    return sum(
        len(dato["fuentes"])
        for dato in ficha["datos"].values()
        if dato["tipo"] in {"confirmado", "estimacion"}
    )


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


@pytest.fixture()
def criterios() -> Criterios:
    return cargar_criterios()


def filas(conexion: sqlite3.Connection, tabla: str) -> list[sqlite3.Row]:
    return list(conexion.execute(f"SELECT * FROM {tabla}"))


# --- Las cuatro tablas (S3) --------------------------------------------------


def test_escribe_las_cuatro_tablas(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    ficha = ficha_de_ejemplo()
    evaluacion = calcular_evaluacion(ficha, criterios)

    evaluacion_id = guardar_evaluacion(
        ficha,
        evaluacion,
        conexion=conexion,
        criterios=criterios,
        web=WEB,
        fecha_consulta=FECHA,
        estados_por_url={PAGINA: 200},
    )

    empresas = filas(conexion, "empresas")
    assert len(empresas) == 1
    empresa = empresas[0]
    assert empresa["nombre"] == ficha["empresa"]
    assert empresa["nombre_normalizado"] == normalizar_nombre(ficha["empresa"])
    assert empresa["web"] == WEB
    assert empresa["tipo_objetivo"] == "oferta"
    assert empresa["creada_en"]

    evaluaciones = filas(conexion, "evaluaciones")
    assert len(evaluaciones) == 1
    fila = evaluaciones[0]
    assert fila["id"] == evaluacion_id
    assert fila["empresa_id"] == empresa["id"]
    assert fila["fecha_consulta"] == FECHA
    assert fila["version_criterios"] == criterios.version
    assert fila["excluida"] == 0
    assert fila["nota_encaje"] == pytest.approx(evaluacion.nota_encaje)
    assert fila["cobertura"] == pytest.approx(evaluacion.cobertura)
    assert fila["confianza_global"] == evaluacion.confianza_global
    assert fila["banda"] == evaluacion.banda
    assert json.loads(fila["ficha_json"]) == ficha

    subnotas = filas(conexion, "subnotas")
    assert len(subnotas) == len(evaluacion.criterios)
    por_criterio = {subnota["criterio"]: subnota for subnota in subnotas}
    assert set(por_criterio) == {entrada.criterio for entrada in evaluacion.criterios}
    for entrada in evaluacion.criterios:
        subnota = por_criterio[entrada.criterio]
        assert subnota["evaluacion_id"] == evaluacion_id
        assert subnota["peso"] == pytest.approx(entrada.peso)
        assert subnota["no_verificado"] == (0 if entrada.cuenta else 1)
        if entrada.cuenta:
            assert subnota["nota"] == pytest.approx(entrada.nota)
        else:
            # `nota` es NOT NULL: el criterio que no puntúa se guarda con 0 y
            # `no_verificado = 1`. El 0 no es una nota.
            assert subnota["nota"] == 0.0
            assert subnota["evidencia"] == entrada.motivo

    fuentes = filas(conexion, "fuentes")
    assert len(fuentes) == fuentes_esperadas(ficha) > 0
    for fuente in fuentes:
        assert fuente["evaluacion_id"] == evaluacion_id
        assert fuente["url"] == PAGINA
        assert fuente["http_status"] == 200
        assert fuente["cita_encontrada"] == 1
        assert fuente["verificada"] == 1
        assert fuente["campo"]
        assert fuente["fecha"]
        assert fuente["cita"]


def test_la_evaluacion_se_guarda_en_la_fila_que_se_evaluo(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    """El nombre de la ficha no manda: manda la fila de la cola que se evaluó.

    La cola puede tener «CATEC, Centro Avanzado de Tecnologías Aeroespaciales» y
    el modelo escribir «CATEC» en la ficha. Sin `nombre_objetivo` se creaba una
    empresa nueva con el nombre de la ficha, la de la cola seguía sin nota y la
    cola no bajaba nunca: se evaluaba una y se creaba otra.
    """
    en_la_cola = "CATEC, Centro Avanzado de Tecnologías Aeroespaciales"
    conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, tipo_objetivo, creada_en)"
        " VALUES (?, ?, 'prospeccion', '2026-11-06')",
        (en_la_cola, normalizar_nombre(en_la_cola)),
    )
    conexion.commit()

    ficha = ficha_de_ejemplo()
    ficha["empresa"] = "CATEC"
    evaluacion = calcular_evaluacion(ficha, criterios)

    guardar_evaluacion(
        ficha,
        evaluacion,
        conexion=conexion,
        criterios=criterios,
        web=WEB,
        fecha_consulta=FECHA,
        nombre_objetivo=en_la_cola,
    )

    empresas = filas(conexion, "empresas")
    assert len(empresas) == 1
    assert empresas[0]["nombre"] == en_la_cola
    assert filas(conexion, "evaluaciones")[0]["empresa_id"] == empresas[0]["id"]


def test_un_dato_degradado_no_aporta_fuentes(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    ficha = ficha_de_ejemplo()
    # Así deja el verificador un dato cuya cita no aparece en el texto.
    ficha["datos"]["sector"] = {
        "valor": "No verificado",
        "tipo": "no_verificado",
        "confianza": "Baja",
        "fuentes": [],
        "nota": "la cita no aparece entera en el texto descargado",
    }

    guardar_evaluacion(
        ficha, calcular_evaluacion(ficha, criterios), conexion=conexion, criterios=criterios
    )

    campos = {fuente["campo"] for fuente in filas(conexion, "fuentes")}
    assert "sector" not in campos
    assert len(filas(conexion, "fuentes")) == fuentes_esperadas(ficha)


def test_una_empresa_excluida_se_guarda_con_nota_cero(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    ficha = ficha_de_ejemplo()
    ficha["excluida"] = True
    ficha["motivo_exclusion"] = "ERE de más del 10 % de la plantilla en 2024"

    guardar_evaluacion(
        ficha, calcular_evaluacion(ficha, criterios), conexion=conexion, criterios=criterios
    )

    fila = filas(conexion, "evaluaciones")[0]
    assert fila["excluida"] == 1
    assert fila["nota_encaje"] == 0.0
    assert fila["banda"] == criterios.banda_excluida


# --- CHECK del esquema y transacción ----------------------------------------


def test_respeta_los_check_y_no_deja_media_evaluacion(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    ficha = ficha_de_ejemplo()
    inventada = dataclasses.replace(
        calcular_evaluacion(ficha, criterios), banda="Banda que no existe"
    )

    with pytest.raises(sqlite3.IntegrityError):
        guardar_evaluacion(
            ficha, inventada, conexion=conexion, criterios=criterios, web=WEB
        )

    # La transacción se deshace entera: ni empresa, ni evaluación, ni detalle.
    assert filas(conexion, "empresas") == []
    assert filas(conexion, "evaluaciones") == []
    assert filas(conexion, "subnotas") == []
    assert filas(conexion, "fuentes") == []


def test_una_ficha_sin_empresa_no_se_guarda(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    ficha = ficha_de_ejemplo()
    ficha["empresa"] = "   "

    with pytest.raises(ValueError, match="empresa"):
        guardar_evaluacion(
            ficha, calcular_evaluacion(ficha, criterios), conexion=conexion
        )

    assert filas(conexion, "evaluaciones") == []


# --- Reevaluar el mismo día --------------------------------------------------


def test_reevaluar_el_mismo_dia_actualiza_y_no_duplica(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    ficha = ficha_de_ejemplo()
    primera = calcular_evaluacion(ficha, criterios)
    segunda = dataclasses.replace(primera, nota_encaje=3.5, banda="Descartar")

    guardar_evaluacion(
        ficha, primera, conexion=conexion, criterios=criterios, fecha_consulta=FECHA
    )
    guardar_evaluacion(
        ficha, segunda, conexion=conexion, criterios=criterios, fecha_consulta=FECHA
    )

    evaluaciones = filas(conexion, "evaluaciones")
    assert len(evaluaciones) == 1
    assert evaluaciones[0]["nota_encaje"] == pytest.approx(3.5)
    assert evaluaciones[0]["banda"] == "Descartar"
    # El detalle tampoco se duplica: se reescribe el de la evaluación.
    assert len(filas(conexion, "subnotas")) == len(primera.criterios)
    assert len(filas(conexion, "fuentes")) == fuentes_esperadas(ficha)
    assert len(filas(conexion, "empresas")) == 1


def test_otra_version_de_criterios_es_otra_fila(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    ficha = ficha_de_ejemplo()
    evaluacion = calcular_evaluacion(ficha, criterios)
    otra = dataclasses.replace(criterios, version=criterios.version + 1)

    guardar_evaluacion(
        ficha, evaluacion, conexion=conexion, criterios=criterios, fecha_consulta=FECHA
    )
    guardar_evaluacion(
        ficha, evaluacion, conexion=conexion, criterios=otra, fecha_consulta=FECHA
    )

    versiones = sorted(fila["version_criterios"] for fila in filas(conexion, "evaluaciones"))
    assert versiones == [criterios.version, criterios.version + 1]


# --- Empresas ----------------------------------------------------------------


def test_dos_empresas_con_la_misma_web_no_revientan(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    primera = ficha_de_ejemplo()
    segunda = ficha_de_ejemplo()
    segunda["empresa"] = "OTRA EMPRESA FICTICIA S.L."
    segunda["fecha_consulta"] = "2026-11-07"

    guardar_evaluacion(
        primera,
        calcular_evaluacion(primera, criterios),
        conexion=conexion,
        criterios=criterios,
        web=WEB,
        fecha_consulta=FECHA,
    )
    guardar_evaluacion(
        segunda,
        calcular_evaluacion(segunda, criterios),
        conexion=conexion,
        criterios=criterios,
        web=WEB,
        fecha_consulta="2026-11-07",
    )

    # `empresas.web` es UNIQUE: la segunda evaluación se cuelga de la misma fila.
    assert len(filas(conexion, "empresas")) == 1
    assert len(filas(conexion, "evaluaciones")) == 2
    assert {fila["empresa_id"] for fila in filas(conexion, "evaluaciones")} == {
        filas(conexion, "empresas")[0]["id"]
    }


def test_la_misma_empresa_escrita_de_otra_forma_es_la_misma_fila(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    primera = ficha_de_ejemplo()
    primera["empresa"] = "Indra Sistemas, S.A."
    segunda = ficha_de_ejemplo()
    segunda["empresa"] = "indra sistemas"

    guardar_evaluacion(
        primera,
        calcular_evaluacion(primera, criterios),
        conexion=conexion,
        criterios=criterios,
        fecha_consulta=FECHA,
    )
    guardar_evaluacion(
        segunda,
        calcular_evaluacion(segunda, criterios),
        conexion=conexion,
        criterios=criterios,
        fecha_consulta="2026-11-07",
    )

    assert len(filas(conexion, "empresas")) == 1
    assert len(filas(conexion, "evaluaciones")) == 2


def test_el_nombre_normalizado_quita_sufijos_y_tildes() -> None:
    assert normalizar_nombre("Indra Sistemas, S.A.") == "indra sistemas"
    assert normalizar_nombre("indra sistemas") == "indra sistemas"
    assert normalizar_nombre("Tecnología Andaluza S.L.U.") == "tecnologia andaluza"
    assert normalizar_nombre("ACME Sociedad Limitada") == "acme"
    # Solo se quitan los sufijos del final: el resto del nombre se respeta.
    assert normalizar_nombre("Grupo S.A. de Inversiones") == "grupo s a de inversiones"
    assert normalizar_nombre("Sacyr") == "sacyr"


# --- El sector de la ficha llega a `empresas.sector` (S12) -------------------


def test_el_sector_confirmado_se_copia_a_la_empresa(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    """El sector viaja en `ficha_json` y hasta ahora se perdía al guardar (S12)."""
    ficha = ficha_de_ejemplo()
    sector = ficha["datos"]["sector"]
    assert sector["tipo"] == "confirmado", "el fixture tiene que traer un sector real"

    guardar_evaluacion(
        ficha,
        calcular_evaluacion(ficha, criterios),
        conexion=conexion,
        criterios=criterios,
        fecha_consulta=FECHA,
    )

    empresa = filas(conexion, "empresas")[0]
    assert empresa["sector"] == sector["valor"]
    # `subsector` no se toca: la ficha no tiene ese campo, así que inventarlo
    # sería rellenar con una suposición (AGENTS.md).
    assert empresa["subsector"] is None


def test_v_resumen_devuelve_el_sector_tras_guardar(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    """La vista lee `e.sector`: sin la copia, el filtro de la web no tiene nada."""
    ficha = ficha_de_ejemplo()

    guardar_evaluacion(
        ficha,
        calcular_evaluacion(ficha, criterios),
        conexion=conexion,
        criterios=criterios,
        fecha_consulta=FECHA,
    )

    fila = conexion.execute("SELECT sector FROM v_resumen").fetchone()
    assert fila["sector"] == ficha["datos"]["sector"]["valor"]


def test_un_sector_ya_escrito_no_se_pisa(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    """Igual que `web`: se rellena el hueco, no se sobrescribe lo que hay."""
    ficha = ficha_de_ejemplo()
    conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, sector, creada_en)"
        " VALUES (?, ?, ?, ?)",
        (
            ficha["empresa"],
            normalizar_nombre(ficha["empresa"]),
            "Sector que ya estaba",
            FECHA,
        ),
    )
    conexion.commit()

    guardar_evaluacion(
        ficha,
        calcular_evaluacion(ficha, criterios),
        conexion=conexion,
        criterios=criterios,
        fecha_consulta=FECHA,
    )

    empresas = filas(conexion, "empresas")
    assert len(empresas) == 1
    assert empresas[0]["sector"] == "Sector que ya estaba"


@pytest.mark.parametrize(
    "dato",
    [
        {
            "valor": "No verificado",
            "tipo": "no_verificado",
            "confianza": "Baja",
            "fuentes": [],
        },
        {"valor": "", "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
        {
            "valor": "No verificado",
            "tipo": "confirmado",
            "confianza": "Alta",
            "fuentes": [],
        },
    ],
    ids=["tipo_no_verificado", "valor_vacio", "valor_no_verificado"],
)
def test_un_sector_sin_respuesta_deja_la_columna_vacia(
    conexion: sqlite3.Connection, criterios: Criterios, dato: dict[str, Any]
) -> None:
    """Escribir "No verificado" en la columna lo haría pasar por un sector."""
    ficha = ficha_de_ejemplo()
    ficha["datos"]["sector"] = dato

    guardar_evaluacion(
        ficha,
        calcular_evaluacion(ficha, criterios),
        conexion=conexion,
        criterios=criterios,
        fecha_consulta=FECHA,
    )

    assert filas(conexion, "empresas")[0]["sector"] is None
    # La web dice «sin verificar» cuando la columna está a NULL: es lo honesto.
    assert conexion.execute("SELECT sector FROM v_resumen").fetchone()["sector"] is None


# --- El intento fallido deja su fila en `ejecuciones` (S16) ------------------


def test_registrar_fallo_escribe_el_intento_con_su_consumo_y_coste(
    conexion: sqlite3.Connection,
) -> None:
    """S16: un fallo sin rastro no se puede diagnosticar ni costear.

    Es la misma fila que ya escribía el rechazo de validación, con las mismas
    columnas: motivo en `error`, consumo y coste reales, y `resultado = 'error'`.
    """
    conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, creada_en) VALUES (?, ?, ?)",
        ("ACME", "acme", FECHA),
    )
    conexion.commit()
    empresa_id = conexion.execute("SELECT id FROM empresas").fetchone()["id"]

    registrar_fallo(
        conexion=conexion,
        empresa="ACME",
        motivo="tope de búsquedas alcanzado: 15 de 15",
        modelo="mistral-small-latest",
        consumo=Consumo(
            tokens_entrada=900, tokens_salida=60, busquedas=15, paginas_leidas=4
        ),
        coste=0.0042,
        inicio=INICIO,
        fin=FIN,
    )

    fila = filas(conexion, "ejecuciones")[0]
    assert fila["tipo"] == "investigacion"
    assert fila["resultado"] == "error"
    assert fila["error"] == "tope de búsquedas alcanzado: 15 de 15"
    assert fila["empresa_id"] == empresa_id
    assert fila["modelo"] == "mistral-small-latest"
    assert fila["tokens_entrada"] == 900
    assert fila["tokens_salida"] == 60
    assert fila["busquedas"] == 15
    assert fila["paginas_leidas"] == 4
    assert fila["coste_estimado_eur"] == pytest.approx(0.0042)
    assert fila["inicio"].startswith("2026-11-08T12:00")
    assert fila["fin"].startswith("2026-11-08T12:05")
    # Sin respuesta del modelo no hay nada que auditar en `interacciones_modelo`.
    assert filas(conexion, "interacciones_modelo") == []


def test_registrar_fallo_sin_llamada_al_modelo_no_inventa_consumo(
    conexion: sqlite3.Connection,
) -> None:
    """Una ficha ilegible no gastó nada: NULL es la verdad, 0 sería una medición."""
    registrar_fallo(
        conexion=conexion,
        empresa="Empresa que no está en la base",
        motivo="la ficha /tmp/rota.json no se puede leer",
    )

    fila = filas(conexion, "ejecuciones")[0]
    assert fila["tipo"] == "investigacion"
    assert fila["resultado"] == "error"
    assert fila["error"] == "la ficha /tmp/rota.json no se puede leer"
    # La empresa no existe todavía: no se inventa una fila en `empresas`.
    assert fila["empresa_id"] is None
    assert filas(conexion, "empresas") == []
    assert fila["modelo"] is None
    assert fila["tokens_entrada"] is None
    assert fila["tokens_salida"] is None
    assert fila["busquedas"] is None
    assert fila["paginas_leidas"] is None
    assert fila["coste_estimado_eur"] is None
    assert fila["inicio"] and fila["fin"]


def test_una_evaluacion_sin_detalle_no_escribe_subnotas(
    conexion: sqlite3.Connection, criterios: Criterios
) -> None:
    """Sin criterios no hay subnotas, pero la evaluación se guarda igual."""
    ficha = ficha_de_ejemplo()
    sin_nota = Evaluacion(
        nota_encaje=0.0,
        cobertura=0.0,
        confianza_global="Baja",
        banda=criterios.banda_cobertura_insuficiente,
        excluida=False,
        criterios=(),
    )

    guardar_evaluacion(
        ficha, sin_nota, conexion=conexion, criterios=criterios, fecha_consulta=FECHA
    )

    fila = filas(conexion, "evaluaciones")[0]
    assert fila["nota_encaje"] == 0.0
    assert fila["banda"] == "Reserva"
    assert filas(conexion, "subnotas") == []
