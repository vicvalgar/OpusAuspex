"""Pruebas del guardado de una ejecución (S2, S8 y S10).

Siempre con una base SQLite temporal (`tmp_path`) y un directorio de fichas
temporal: nunca la base real ni `data/fichas/`. Lo que se comprueba es qué se
escribe, qué **no** se escribe y con qué números.

`evaluaciones` no aparece en ninguna prueba a propósito: en esta fase no se
escribe en ella, porque `nota_encaje`, `cobertura` y `banda` las calcula el
código en la Fase 2 y todavía no existen.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from opus_auspex.agente.bucle import RESULTADO_OK, RESULTADO_TOPE, ResultadoInvestigacion
from opus_auspex.agente.contexto import Pagina
from opus_auspex.agente.guardar import FichaRechazada, guardar_ficha, nombre_archivo
from opus_auspex.agente.presupuesto import Consumo
from opus_auspex.config import cargar_precios
from opus_auspex.datos.db import preparar

RAIZ = Path(__file__).resolve().parents[1]
MODELO = "mistral-small-latest"
EMPRESA = "ACME"
PAGINA = "https://acme.example/sobre-nosotros"
INICIO = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)
FIN = datetime(2026, 11, 6, 12, 5, tzinfo=timezone.utc)


def ficha_de_ejemplo() -> dict[str, Any]:
    return json.loads(
        (RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8")
    )


def ficha_con_citas(url: str = PAGINA) -> dict[str, Any]:
    """Ficha válida del repositorio, con todas las fuentes apuntando a `url`."""
    ficha = ficha_de_ejemplo()
    for dato in ficha["datos"].values():
        for fuente in dato["fuentes"]:
            fuente["url"] = url
    return ficha


def texto_de(ficha: dict[str, Any]) -> str:
    citas = [
        fuente["cita"] for dato in ficha["datos"].values() for fuente in dato["fuentes"]
    ]
    return "Texto de la página de prueba. " + " ".join(citas) + " Fin del texto."


def resultado(
    ficha: dict[str, Any] | None,
    *,
    paginas: tuple[Pagina, ...] = (),
    estado: str = RESULTADO_OK,
    motivo: str | None = None,
    cruda: str | None = '{"empresa": "ACME"}',
    entrada: int = 1200,
    salida: int = 240,
) -> ResultadoInvestigacion:
    """Resultado de una ejecución, con los números que se van a comprobar."""
    return ResultadoInvestigacion(
        empresa=EMPRESA,
        web="https://acme.example",
        ficha=ficha,
        resultado=estado,
        motivo=motivo,
        consumo=Consumo(
            tokens_entrada=entrada,
            tokens_salida=salida,
            busquedas=2,
            paginas_leidas=len(paginas),
            iteraciones=3,
        ),
        paginas=paginas,
        respuesta_cruda=cruda,
        errores=(),
        inicio=INICIO,
        fin=FIN,
        modelo=MODELO,
        prompt_hash="hash-de-prueba",
        herramienta="leer_url",
        url=PAGINA,
        http_status=200,
    )


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


@pytest.fixture()
def directorio(tmp_path: Path) -> Path:
    return tmp_path / "fichas"


def filas(conexion: sqlite3.Connection, tabla: str) -> list[sqlite3.Row]:
    return list(conexion.execute(f"SELECT * FROM {tabla}"))


# --- S8: sin cita no hay fuente, y sin fuente no se guarda nada --------------


def test_rechaza_un_confirmado_sin_cita_y_no_escribe_nada(
    conexion: sqlite3.Connection, directorio: Path
) -> None:
    """S8: un dato `confirmado` sin fuentes no se guarda, ni la ejecución."""
    ficha = ficha_con_citas()
    ficha["datos"]["sector"] = {
        "valor": "Consultoría tecnológica",
        "tipo": "confirmado",
        "confianza": "Alta",
        "fuentes": [],
        "nota": None,
    }

    with pytest.raises(FichaRechazada) as fallo:
        guardar_ficha(
            resultado(ficha, paginas=(Pagina(PAGINA, texto_de(ficha_con_citas())),)),
            conexion=conexion,
            directorio=directorio,
        )

    assert any("sector" in error for error in fallo.value.errores)
    # La ficha no se guarda, pero el intento sí se registra: sin eso un
    # rechazo no dejaba ni coste atribuible ni el motivo del fallo.
    ejecuciones = filas(conexion, "ejecuciones")
    assert len(ejecuciones) == 1
    assert ejecuciones[0]["resultado"] == "error"
    assert "no pasó la validación" in ejecuciones[0]["error"]
    assert "sector" in ejecuciones[0]["error"]
    assert filas(conexion, "interacciones_modelo") == []
    assert not directorio.exists()


def test_rechaza_una_cita_que_no_esta_en_el_texto_descargado(
    conexion: sqlite3.Connection, directorio: Path
) -> None:
    """S8: la cita tiene que aparecer en el texto de esa URL, no solo existir."""
    ficha = ficha_con_citas()

    with pytest.raises(FichaRechazada):
        guardar_ficha(
            resultado(ficha, paginas=(Pagina(PAGINA, "Un texto que no cita nada."),)),
            conexion=conexion,
            directorio=directorio,
        )

    ejecuciones = filas(conexion, "ejecuciones")
    assert len(ejecuciones) == 1
    assert ejecuciones[0]["resultado"] == "error"


# --- S2 y S10: lo que sí se escribe ----------------------------------------


def test_escribe_ejecuciones_e_interacciones_con_tokens_y_coste(
    conexion: sqlite3.Connection, directorio: Path
) -> None:
    """S10: la respuesta cruda se registra junto al consumo real y su coste."""
    ficha = ficha_con_citas()
    precios = cargar_precios()

    guardar_ficha(
        resultado(ficha, paginas=(Pagina(PAGINA, texto_de(ficha)),)),
        conexion=conexion,
        precios=precios,
        directorio=directorio,
    )

    ejecuciones = filas(conexion, "ejecuciones")
    assert len(ejecuciones) == 1
    fila = ejecuciones[0]
    assert fila["tipo"] == "investigacion"
    assert fila["empresa_id"] is None
    assert fila["modelo"] == MODELO
    assert fila["tokens_entrada"] == 1200
    assert fila["tokens_salida"] == 240
    assert fila["busquedas"] == 2
    assert fila["paginas_leidas"] == 1
    assert fila["resultado"] == RESULTADO_OK
    assert fila["error"] is None
    assert fila["coste_estimado_eur"] == pytest.approx(
        precios.coste_eur(MODELO, 1200, 240)
    )
    assert fila["inicio"].startswith("2026-11-06T12:00")
    assert fila["fin"].startswith("2026-11-06T12:05")

    interacciones = filas(conexion, "interacciones_modelo")
    assert len(interacciones) == 1
    interaccion = interacciones[0]
    assert interaccion["ejecucion_id"] == fila["id"]
    assert interaccion["rol"] == "investigador"
    assert interaccion["modelo"] == MODELO
    assert interaccion["prompt_hash"] == "hash-de-prueba"
    assert interaccion["respuesta_cruda"] == '{"empresa": "ACME"}'
    assert interaccion["herramienta"] == "leer_url"
    assert interaccion["url"] == PAGINA
    assert interaccion["http_status"] == 200


def test_escribe_el_json_de_la_ficha_en_el_directorio(
    conexion: sqlite3.Connection, directorio: Path
) -> None:
    ficha = ficha_con_citas()

    ruta = guardar_ficha(
        resultado(ficha, paginas=(Pagina(PAGINA, texto_de(ficha)),)),
        conexion=conexion,
        directorio=directorio,
    )

    assert ruta == directorio / "acme.json"
    assert json.loads(ruta.read_text(encoding="utf-8")) == ficha


def test_la_segunda_ficha_del_mismo_dia_lleva_la_fecha_en_el_nombre(
    conexion: sqlite3.Connection, directorio: Path
) -> None:
    """No se pisa una ficha anterior: la segunda del día lleva la fecha."""
    ficha = ficha_con_citas()
    datos = resultado(ficha, paginas=(Pagina(PAGINA, texto_de(ficha)),))

    primera = guardar_ficha(datos, conexion=conexion, directorio=directorio)
    segunda = guardar_ficha(datos, conexion=conexion, directorio=directorio)
    tercera = guardar_ficha(datos, conexion=conexion, directorio=directorio)

    assert primera == directorio / "acme.json"
    assert segunda == directorio / "acme_2026-11-06.json"
    assert tercera == directorio / "acme_2026-11-06_2.json"
    assert len(filas(conexion, "ejecuciones")) == 3


def test_sin_ficha_solo_registra_la_ejecucion(
    conexion: sqlite3.Connection, directorio: Path
) -> None:
    """S2: el corte no descarta la ejecución, aunque no haya ficha que guardar."""
    motivo = "tope de iteraciones alcanzado: 8 de 8"

    ruta = guardar_ficha(
        resultado(None, estado=RESULTADO_TOPE, motivo=motivo, cruda=None),
        conexion=conexion,
        directorio=directorio,
    )

    assert ruta is None
    ejecuciones = filas(conexion, "ejecuciones")
    assert len(ejecuciones) == 1
    assert ejecuciones[0]["resultado"] == RESULTADO_TOPE
    assert ejecuciones[0]["error"] == motivo
    # Sin respuesta del modelo no hay interacción que registrar.
    assert filas(conexion, "interacciones_modelo") == []
    assert not directorio.exists()


def test_el_nombre_del_archivo_quita_tildes_y_puntuacion() -> None:
    assert nombre_archivo("Indra Sistemas, S.L.") == "indra-sistemas-s-l"
    assert nombre_archivo("Tecnología Andaluza") == "tecnologia-andaluza"
    assert nombre_archivo("   ") == "empresa"


def test_la_ejecucion_se_vincula_a_la_empresa_cuando_ya_existe(
    conexion: sqlite3.Connection, directorio: Path
) -> None:
    """Sin el vínculo no se puede saber cuánto costó cada empresa ni por qué falló.

    Antes `empresa_id` se escribía `NULL` siempre, así que el registro de
    ejecuciones guardaba coste y resultado pero no a quién pertenecían. Medido
    sobre la base real: 141 de 141 filas sin empresa.
    """
    conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, tipo_objetivo, creada_en)"
        " VALUES ('ACME', 'acme', 'prospeccion', '2026-11-06T12:00:00+00:00')"
    )
    conexion.commit()
    empresa_id = int(
        conexion.execute("SELECT id FROM empresas WHERE nombre_normalizado = 'acme'")
        .fetchone()["id"]
    )
    ficha = ficha_con_citas()

    guardar_ficha(
        resultado(ficha, paginas=(Pagina(PAGINA, texto_de(ficha)),)),
        conexion=conexion,
        precios=cargar_precios(),
        directorio=directorio,
    )

    fila = filas(conexion, "ejecuciones")[0]
    assert fila["empresa_id"] == empresa_id
