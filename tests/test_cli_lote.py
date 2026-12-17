"""Pruebas del comando `opus-auspex lote` (Fase 3 de `docs/04_PLAN_POR_FASES.md`).

El investigador, el verificador y el segundo pase se sustituyen por dobles: lo
que se prueba aquí es el comando, no las piezas. Se comprueba la lista (vacías,
comentarios y repetidos), el tope de empresas por pasada, que no se repita una
empresa ya evaluada hoy con la misma versión de criterios, que sí se reevalúe si
la versión cambió, que un fallo no arrastre a las demás, el coste de la pasada y
que `--sin-guardar` no escriba nada.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from opus_auspex import cli
from opus_auspex.agente.bucle import (
    RESULTADO_ERROR,
    RESULTADO_OK,
    ResultadoInvestigacion,
)
from opus_auspex.agente.contexto import Pagina
from opus_auspex.agente.modelo import ErrorModelo
from opus_auspex.agente.presupuesto import Consumo
from opus_auspex.agente.segundo_pase import ResultadoSegundoPase
from opus_auspex.agente.verificador import InformeVerificacion
from opus_auspex.config import cargar_criterios, cargar_precios
from opus_auspex.datos.db import conectar, preparar

RAIZ = Path(__file__).resolve().parents[1]
MODELO = "mistral-small-latest"
PAGINA = "https://acme.example/sobre-nosotros"
INICIO = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)
FIN = datetime(2026, 11, 6, 12, 5, tzinfo=timezone.utc)

#: Tokens de cada investigación falsa, para poder calcular el coste esperado.
TOKENS_ENTRADA = 1200
TOKENS_SALIDA = 240
#: Coste del segundo pase falso.
COSTE_SEGUNDO_PASE = 0.002


def ficha_de(nombre: str) -> dict[str, Any]:
    """Ficha ficticia del repositorio con el nombre de la empresa que toque."""
    ficha = json.loads(
        (RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8")
    )
    ficha["empresa"] = nombre
    for dato in ficha["datos"].values():
        for fuente in dato["fuentes"]:
            fuente["url"] = PAGINA
    return ficha


def web_de(nombre: str) -> str:
    """Web distinta por empresa.

    `empresas.web` es UNIQUE: si todas las fichas falsas trajeran la misma web,
    `guardar_evaluacion` reutilizaría la primera fila y las empresas se
    fundirían en una sola, que es justo lo contrario de lo que se está probando.
    """
    return f"https://{nombre.lower().replace(' ', '-')}.example"


def texto_de(ficha: dict[str, Any]) -> str:
    """Texto descargado que contiene todas las citas de la ficha.

    `guardar_ficha` valida la regla de la cita antes de escribir: sin este texto
    la ficha se rechaza y el lote no llega a evaluar nada.
    """
    citas = [
        fuente["cita"] for dato in ficha["datos"].values() for fuente in dato["fuentes"]
    ]
    return "Texto de la página de prueba. " + " ".join(citas) + " Fin del texto."


def resultado(
    empresa: str,
    *,
    ficha: dict[str, Any] | None = None,
    estado: str = RESULTADO_OK,
    motivo: str | None = None,
    errores: tuple[str, ...] = (),
) -> ResultadoInvestigacion:
    """Resultado de investigación falso con un consumo conocido."""
    paginas = (Pagina(PAGINA, texto_de(ficha)),) if ficha else ()
    return ResultadoInvestigacion(
        empresa=empresa,
        web=web_de(empresa),
        ficha=ficha,
        resultado=estado,
        motivo=motivo,
        consumo=Consumo(
            tokens_entrada=TOKENS_ENTRADA,
            tokens_salida=TOKENS_SALIDA,
            busquedas=1,
            paginas_leidas=len(paginas),
            iteraciones=2,
        ),
        paginas=paginas,
        respuesta_cruda='{"empresa": "falsa"}',
        errores=errores,
        inicio=INICIO,
        fin=FIN,
        modelo=MODELO,
        prompt_hash="hash-de-prueba",
    )


class _ClienteFalso:
    modelo = MODELO


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


@pytest.fixture()
def entorno(
    monkeypatch: pytest.MonkeyPatch, conexion: sqlite3.Connection, tmp_path: Path
) -> Path:
    """Aísla el comando de la red, del `.env` y de `data/`.

    `abrir_base` devuelve una conexión **nueva** cada vez, como el comando real:
    `lote` cierra la suya al terminar, y una pasada puede repetirse en el mismo
    test (que es justo lo que prueba la regla de "ya evaluada hoy").
    """
    monkeypatch.setattr(cli, "abrir_base", lambda: preparar(tmp_path / "test.sqlite"))
    monkeypatch.setattr(cli, "cliente_modelo", lambda: _ClienteFalso())
    monkeypatch.setattr(cli, "DIR_FICHAS", tmp_path / "fichas")
    monkeypatch.setattr(
        cli, "resolver_web_empresa", lambda nombre, **__: web_de(nombre)
    )
    monkeypatch.setattr(
        cli,
        "verificar_ficha",
        lambda ficha, **_: InformeVerificacion(ficha=ficha, campos=()),
    )
    monkeypatch.setattr(
        cli,
        "segundo_pase",
        lambda *_, **__: ResultadoSegundoPase(
            veredicto="sin_cambios", modelo=MODELO, coste_eur=COSTE_SEGUNDO_PASE
        ),
    )
    return tmp_path


@pytest.fixture()
def investigaciones(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Investigador doble que apunta a quién se llamó (la llamada al modelo)."""
    llamadas: list[str] = []

    def falso(empresa: str, **_: Any) -> ResultadoInvestigacion:
        llamadas.append(empresa)
        return resultado(empresa, ficha=ficha_de(empresa))

    monkeypatch.setattr(cli, "investigar_empresa", falso)
    return llamadas


def escribir_lista(tmp_path: Path, contenido: str) -> Path:
    """Archivo de lista temporal, fuera de `data/`."""
    ruta = tmp_path / "empresas.txt"
    ruta.write_text(contenido, encoding="utf-8")
    return ruta


def abrir(entorno: Path) -> sqlite3.Connection:
    """Abre la base del test: el comando cierra la suya al terminar."""
    return conectar(entorno / "test.sqlite")


def filas(entorno: Path, tabla: str) -> list[sqlite3.Row]:
    conexion = abrir(entorno)
    try:
        return list(conexion.execute(f"SELECT * FROM {tabla}"))
    finally:
        conexion.close()


def insertar_evaluacion_antigua(
    conexion: sqlite3.Connection, nombre: str, *, version: int
) -> None:
    """Deja una evaluación de una versión anterior de los criterios."""
    empresa_id = conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, creada_en)"
        " VALUES (?, ?, '2026-01-01')",
        (nombre, nombre.lower()),
    ).lastrowid
    conexion.execute(
        "INSERT INTO evaluaciones"
        " (empresa_id, fecha_consulta, version_criterios, ficha_json, nota_encaje,"
        "  cobertura, confianza_global, banda)"
        " VALUES (?, '2026-01-01', ?, '{}', 5.0, 0.5, 'Media', 'Reserva')",
        (empresa_id, version),
    )
    conexion.commit()


# --- Camino feliz ------------------------------------------------------------


def test_lote_evalua_las_empresas_de_la_lista(
    entorno: Path,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    ruta = escribir_lista(entorno, "ACME\nBeta\n")

    codigo = cli.main(["lote", str(ruta)])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert investigaciones == ["ACME", "Beta"]
    # Una fila por empresa, con su nota y su banda.
    assert "Empresa" in salida and "Cobertura" in salida and "Resultado" in salida
    assert "ACME" in salida and "Beta" in salida
    assert "evaluada" in salida
    assert "Coste total de la pasada:" in salida
    assert len(filas(entorno, "evaluaciones")) == 2
    assert len(filas(entorno, "empresas")) == 2


def test_lote_ignora_lineas_vacias_y_comentarios(
    entorno: Path,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    ruta = escribir_lista(entorno, "# empresas de prueba\n\n  \nACME\n# otra\n")

    codigo = cli.main(["lote", str(ruta)])

    assert codigo == 0
    assert investigaciones == ["ACME"]
    assert "Lote de 1 empresa(s)" in capsys.readouterr().out


def test_lote_no_evalua_dos_veces_el_mismo_nombre(
    entorno: Path,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Un nombre repetido se evalúa una vez: la segunda sería el mismo gasto."""
    ruta = escribir_lista(entorno, "ACME\nacme\n")

    codigo = cli.main(["lote", str(ruta)])

    assert codigo == 0
    assert investigaciones == ["ACME"]
    assert "Lote de 1 empresa(s)" in capsys.readouterr().out


def test_lote_registra_cada_ejecucion_con_su_coste(
    entorno: Path,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Cada empresa deja su fila en `ejecuciones` con el coste real, no estimado."""
    ruta = escribir_lista(entorno, "ACME\nBeta\n")

    cli.main(["lote", str(ruta)])

    ejecuciones = filas(entorno, "ejecuciones")
    assert len(ejecuciones) == 2
    assert all(fila["tipo"] == "investigacion" for fila in ejecuciones)
    assert all((fila["coste_estimado_eur"] or 0) > 0 for fila in ejecuciones)


def test_lote_suma_el_coste_de_la_pasada(
    entorno: Path,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    precios = cargar_precios()
    por_empresa = precios.coste_eur(MODELO, TOKENS_ENTRADA, TOKENS_SALIDA)
    esperado = (por_empresa + COSTE_SEGUNDO_PASE) * 2
    ruta = escribir_lista(entorno, "ACME\nBeta\n")

    cli.main(["lote", str(ruta)])

    salida = capsys.readouterr().out
    assert f"Coste total de la pasada: {esperado:.6f} EUR" in salida
    assert "2 evaluada(s), 0 al día, 0 con error" in salida


# --- No repetir lo ya evaluado ----------------------------------------------


def test_lote_salta_una_empresa_ya_evaluada_hoy(
    entorno: Path,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Segunda pasada del mismo día: no se vuelve a llamar al modelo."""
    ruta = escribir_lista(entorno, "ACME\n")
    assert cli.main(["lote", str(ruta)]) == 0
    capsys.readouterr()

    codigo = cli.main(["lote", str(ruta)])

    salida = capsys.readouterr().out
    assert codigo == 0
    # Una sola investigación en total: la segunda pasada se saltó la empresa.
    assert investigaciones == ["ACME"]
    assert "ya evaluada hoy" in salida
    assert "1 al día" in salida


def test_lote_reevalua_si_cambio_la_version_de_criterios(
    entorno: Path,
    conexion: sqlite3.Connection,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Con otra versión de criterios, la nota vieja no vale: se reevalúa."""
    version = cargar_criterios().version
    insertar_evaluacion_antigua(conexion, "ACME", version=version - 1)
    ruta = escribir_lista(entorno, "ACME\n")

    codigo = cli.main(["lote", str(ruta)])

    capturado = capsys.readouterr()
    assert codigo == 0
    assert investigaciones == ["ACME"]
    assert f"se reevalúa con criterios v{version}" in capturado.out
    assert "--reclasificar" in capturado.out
    # Y la evaluación de hoy queda guardada con la versión de ahora.
    versiones = [
        fila["version_criterios"] for fila in filas(entorno, "evaluaciones")
    ]
    assert version in versiones


# --- Tope de empresas por pasada --------------------------------------------


def test_lote_respeta_el_tope_y_avisa_de_las_que_quedan_fuera(
    entorno: Path,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    tope = cargar_precios().presupuesto.max_empresas_por_lote
    nombres = [f"Empresa {numero}" for numero in range(1, tope + 3)]
    ruta = escribir_lista(entorno, "\n".join(nombres) + "\n")

    codigo = cli.main(["lote", str(ruta)])

    capturado = capsys.readouterr()
    assert codigo == 0
    assert len(investigaciones) == tope
    assert f"el tope es {tope} empresas por pasada" in capturado.err
    assert "Quedan fuera 2" in capturado.err
    # Las que quedan fuera se nombran: sin los nombres no se sabe qué volver a pasar.
    assert nombres[tope] in capturado.err
    assert nombres[tope + 1] in capturado.err


# --- Fallos ------------------------------------------------------------------


def test_lote_sigue_con_las_demas_si_una_falla(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Una empresa caída no puede tumbar las otras de la pasada."""
    llamadas: list[str] = []

    def falso(empresa: str, **_: Any) -> ResultadoInvestigacion:
        llamadas.append(empresa)
        if empresa == "Falla":
            raise ErrorModelo("el modelo devolvió 500")
        return resultado(empresa, ficha=ficha_de(empresa))

    monkeypatch.setattr(cli, "investigar_empresa", falso)
    ruta = escribir_lista(entorno, "ACME\nFalla\nBeta\n")

    codigo = cli.main(["lote", str(ruta)])

    capturado = capsys.readouterr()
    assert codigo == 1
    assert llamadas == ["ACME", "Falla", "Beta"]
    assert "error: el modelo devolvió 500" in capturado.out
    assert "1 con error" in capturado.out
    assert len(filas(entorno, "evaluaciones")) == 2


def test_lote_con_una_ficha_que_no_llega_sigue_con_las_demas(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def falso(empresa: str, **_: Any) -> ResultadoInvestigacion:
        if empresa == "Falla":
            return resultado(
                empresa,
                ficha=None,
                estado=RESULTADO_ERROR,
                motivo="la ficha no pasó la validación",
            )
        return resultado(empresa, ficha=ficha_de(empresa))

    monkeypatch.setattr(cli, "investigar_empresa", falso)
    ruta = escribir_lista(entorno, "Falla\nACME\n")

    codigo = cli.main(["lote", str(ruta)])

    capturado = capsys.readouterr()
    assert codigo == 1
    assert "la ficha no pasó la validación" in capturado.out
    assert "1 evaluada(s), 0 al día, 1 con error" in capturado.out


def test_lote_sin_guardar_no_escribe_nada(
    entorno: Path,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    ruta = escribir_lista(entorno, "ACME\nBeta\n")

    codigo = cli.main(["lote", str(ruta), "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "evaluada" in salida
    assert "--sin-guardar" in salida
    for tabla in ("empresas", "evaluaciones", "subnotas", "fuentes", "ejecuciones"):
        assert filas(entorno, tabla) == []
    assert not (entorno / "fichas").exists()


def test_una_empresa_con_un_modelo_sin_tarifa_no_rompe_la_pasada(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """PRESERVE de `_coste`: un modelo sin precio da coste 0, no una excepción.

    `lote` reutiliza el cálculo de coste de `evaluar`. Si `config/precios.yaml`
    no tarifa el modelo, la ejecución vale 0 EUR y la nota se calcula igual:
    perder la nota por no saber cuánto costó sería peor que la nota.

    Se prueba con `--sin-guardar` porque `guardar_ficha` sí exige el precio (tiene
    que registrar el coste real): sin escribir, el único cálculo de coste que
    queda es el de `_coste`, que es el que se está preservando.
    """

    def falso(empresa: str, **_: Any) -> ResultadoInvestigacion:
        return replace(resultado(empresa, ficha=ficha_de(empresa)), modelo="sin-tarifa")

    monkeypatch.setattr(cli, "investigar_empresa", falso)
    ruta = escribir_lista(entorno, "ACME\n")

    codigo = cli.main(["lote", str(ruta), "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "evaluada" in salida
    # Solo el segundo pase falso aporta coste: la investigación quedó en 0.
    assert f"Coste total de la pasada: {COSTE_SEGUNDO_PASE:.6f} EUR" in salida


def test_lote_sin_archivo_devuelve_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["lote"]) == 2
    assert "archivo" in capsys.readouterr().err.lower()


def test_lote_con_un_archivo_que_no_existe_devuelve_2(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    codigo = cli.main(["lote", str(entorno / "no-existe.txt")])

    assert codigo == 2
    assert "no-existe.txt" in capsys.readouterr().err


def test_lote_con_opcion_desconocida_devuelve_2(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ruta = escribir_lista(entorno, "ACME\n")

    assert cli.main(["lote", str(ruta), "--inventada"]) == 2
    assert "--inventada" in capsys.readouterr().err


def test_la_ayuda_menciona_el_comando_lote(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli.main(["--help"])

    salida = capsys.readouterr().out
    assert "lote" in salida
    assert "opus-auspex lote ARCHIVO" in salida
    assert "max_empresas_por_lote" in salida
