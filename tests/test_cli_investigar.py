"""Pruebas del comando `opus-auspex investigar` (S9 de `odd/tasks/fase-1b-bucle-investigador.md`).

El bucle y el guardado se sustituyen por dobles: lo que se prueba aquí es el
comando, no la investigación. Se comprueba el resumen que se imprime, dónde dice
que guardó, que `--sin-guardar` no escribe nada y que el código de salida sigue
al resultado (`0` solo con `ok`).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from opus_auspex import cli
from opus_auspex.agente.bucle import RESULTADO_ERROR, RESULTADO_OK, RESULTADO_TOPE
from opus_auspex.agente.bucle import ResultadoInvestigacion
from opus_auspex.agente.contexto import Pagina
from opus_auspex.agente.presupuesto import Consumo
from opus_auspex.datos.db import conectar, preparar
from opus_auspex.ofertas.guardar import guardar_ofertas

RAIZ = Path(__file__).resolve().parents[1]
MODELO = "mistral-small-latest"
PAGINA = "https://acme.example/sobre-nosotros"
INICIO = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)
FIN = datetime(2026, 11, 6, 12, 5, tzinfo=timezone.utc)


def ficha_con_citas() -> dict[str, Any]:
    ficha = json.loads(
        (RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8")
    )
    for dato in ficha["datos"].values():
        for fuente in dato["fuentes"]:
            fuente["url"] = PAGINA
    return ficha


def texto_de(ficha: dict[str, Any]) -> str:
    citas = [
        fuente["cita"] for dato in ficha["datos"].values() for fuente in dato["fuentes"]
    ]
    return "Texto de la página de prueba. " + " ".join(citas) + " Fin del texto."


def resultado(
    *,
    estado: str = RESULTADO_OK,
    ficha: dict[str, Any] | None = None,
    motivo: str | None = None,
    errores: tuple[str, ...] = (),
    llamadas_evitadas: int = 0,
) -> ResultadoInvestigacion:
    paginas = (Pagina(PAGINA, texto_de(ficha)),) if ficha else ()
    return ResultadoInvestigacion(
        empresa="ACME",
        web="https://acme.example",
        ficha=ficha,
        resultado=estado,
        motivo=motivo,
        consumo=Consumo(
            tokens_entrada=1200,
            tokens_salida=240,
            busquedas=2,
            paginas_leidas=len(paginas),
            iteraciones=3,
        ),
        paginas=paginas,
        respuesta_cruda='{"empresa": "ACME"}',
        errores=errores,
        inicio=INICIO,
        fin=FIN,
        modelo=MODELO,
        prompt_hash="hash-de-prueba",
        llamadas_evitadas=llamadas_evitadas,
    )


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


@pytest.fixture()
def entorno(monkeypatch: pytest.MonkeyPatch, conexion: sqlite3.Connection, tmp_path: Path):
    """Aísla el comando de la red, del `.env` y de la base real."""
    monkeypatch.setattr(cli, "abrir_base", lambda: conexion)
    monkeypatch.setattr(cli, "cliente_modelo", lambda: _ClienteFalso())
    monkeypatch.setattr(cli, "DIR_FICHAS", tmp_path / "fichas")
    return tmp_path


class _ClienteFalso:
    modelo = MODELO


def test_investigar_devuelve_1_con_sin_guardar_cuando_el_resultado_es_error(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        cli,
        "investigar_empresa",
        lambda empresa, **_: resultado(estado=RESULTADO_ERROR, motivo="HTTP 500 del modelo"),
    )

    codigo = cli.main(["investigar", "ACME", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 1
    assert "ACME" in salida
    assert "error" in salida.lower()
    assert "HTTP 500 del modelo" in salida
    # Nada de fichas ni de filas: `--sin-guardar` no escribe.
    assert not (entorno / "fichas").exists()
    assert list(entorno.glob("fichas/*.json")) == []


def test_investigar_imprime_el_resumen_y_dice_donde_guarda(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ficha = ficha_con_citas()
    monkeypatch.setattr(
        cli, "investigar_empresa", lambda empresa, **_: resultado(ficha=ficha)
    )

    codigo = cli.main(["investigar", "ACME"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "ACME" in salida
    assert "https://acme.example" in salida
    assert "7 de 8" in salida  # campos rellenos
    assert "7" in salida  # citas válidas
    assert "1200" in salida and "240" in salida  # tokens
    assert "ok" in salida
    assert "acme.json" in salida
    assert (entorno / "fichas" / "acme.json").is_file()


def test_investigar_sin_guardar_no_escribe_ni_ficha_ni_ejecucion(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        cli, "investigar_empresa", lambda empresa, **_: resultado(ficha=ficha_con_citas())
    )

    codigo = cli.main(["investigar", "ACME", "--sin-guardar"])

    assert codigo == 0
    salida = capsys.readouterr().out.lower()
    assert "no guardada" in salida
    assert "--sin-guardar" in salida
    assert not (entorno / "fichas").exists()

    # El comando cierra su conexión: se abre otra para mirar la misma base.
    conexion = conectar(entorno / "test.sqlite")
    try:
        assert list(conexion.execute("SELECT * FROM ejecuciones")) == []
        assert list(conexion.execute("SELECT * FROM interacciones_modelo")) == []
    finally:
        conexion.close()


def test_investigar_con_tope_alcanzado_devuelve_1(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        cli,
        "investigar_empresa",
        lambda empresa, **_: resultado(
            estado=RESULTADO_TOPE,
            ficha=ficha_con_citas(),
            motivo="tope de páginas alcanzado: 8 de 8",
        ),
    )

    codigo = cli.main(["investigar", "ACME", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 1
    assert "tope_alcanzado" in salida
    assert "tope de páginas" in salida


def test_investigar_con_error_imprime_los_errores_y_un_motivo(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Un `error` nunca sale mudo: motivo y errores de validación con su ruta.

    Es el defecto que destapó la aceptación: el validador rechazaba una fuente
    inventada y el comando se limitaba a imprimir `Resultado: error`.
    """
    monkeypatch.setattr(
        cli,
        "investigar_empresa",
        lambda empresa, **_: resultado(
            estado=RESULTADO_ERROR,
            motivo=None,
            errores=(
                "datos.n_empleados.fuentes[0]: no hay texto descargado de "
                "https://www.accenture.com/es/annual-report.pdf; la cita no se "
                "puede comprobar",
            ),
        ),
    )

    codigo = cli.main(["investigar", "ACME", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 1
    assert "Resultado: error" in salida
    # El motivo no puede faltar: remite a los errores de validación.
    assert "Motivo:" in salida
    assert "validación" in salida
    # Los errores se imprimen uno por línea y con su ruta de campo.
    assert "Error de validación: datos.n_empleados.fuentes[0]:" in salida
    assert "la cita no se puede comprobar" in salida


def test_investigar_dice_cuantas_llamadas_se_evitaron(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """El resumen muestra las llamadas que no se hicieron contra dominios bloqueados."""
    monkeypatch.setattr(
        cli,
        "investigar_empresa",
        lambda empresa, **_: resultado(
            ficha=ficha_con_citas(), llamadas_evitadas=3
        ),
    )

    assert cli.main(["investigar", "ACME", "--sin-guardar"]) == 0
    assert "Llamadas evitadas: 3" in capsys.readouterr().out


def test_investigar_sin_nombre_devuelve_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["investigar"]) == 2
    assert "nombre" in capsys.readouterr().err.lower()


def test_la_ayuda_menciona_el_comando_investigar(capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["--help"])

    salida = capsys.readouterr().out
    assert "investigar" in salida
    assert "--sin-guardar" in salida
    assert "--oferta" in salida


# --- La oferta concreta: `--oferta URL` (gate del track A) ------------------

URL_OFERTA = "https://www.getmanfred.com/ofertas-empleo/8522/acme-practicas-datos"


def insertar_oferta(conexion: sqlite3.Connection) -> None:
    """Deja una oferta en la tabla, como la habría dejado `opus-auspex ofertas`."""
    guardar_ofertas(
        [
            {
                "titulo": "Prácticas de datos (SQL y Power BI)",
                "empresa": "ACME",
                "url": URL_OFERTA,
                "ciudad": "Sevilla",
                "pais": "España",
                "modalidad": "Híbrido",
                "retribucion_texto": "900 - 1000 €",
                "fecha_publicacion": "2026-11-01",
                "tipo_titulo": "Válido",
            }
        ],
        conexion=conexion,
    )


def test_investigar_con_oferta_pasa_la_oferta_al_bucle(
    entorno: Path,
    conexion: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--oferta URL` busca la fila en `ofertas` y la entrega al bucle."""
    insertar_oferta(conexion)
    capturado: dict[str, Any] = {}

    def falso(empresa: str, **kwargs: Any) -> ResultadoInvestigacion:
        capturado.update(kwargs)
        capturado["empresa"] = empresa
        return resultado(ficha=ficha_con_citas())

    monkeypatch.setattr(cli, "investigar_empresa", falso)

    codigo = cli.main(["investigar", "ACME", "--oferta", URL_OFERTA, "--sin-guardar"])

    assert codigo == 0
    oferta = capturado["oferta"]
    assert oferta["titulo"] == "Prácticas de datos (SQL y Power BI)"
    assert oferta["empresa"] == "ACME"
    assert oferta["ciudad"] == "Sevilla"
    assert oferta["modalidad"] == "Híbrido"
    assert oferta["url"] == URL_OFERTA
    assert capturado["empresa"] == "ACME"
    assert "Investigando ACME" in capsys.readouterr().out


def test_investigar_sin_oferta_no_pasa_ninguna_oferta_al_bucle(
    entorno: Path,
    conexion: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin `--oferta` el bucle recibe `oferta=None`: el track es prospección."""
    insertar_oferta(conexion)
    capturado: dict[str, Any] = {}

    def falso(empresa: str, **kwargs: Any) -> ResultadoInvestigacion:
        capturado.update(kwargs)
        return resultado(ficha=ficha_con_citas())

    monkeypatch.setattr(cli, "investigar_empresa", falso)

    assert cli.main(["investigar", "ACME", "--sin-guardar"]) == 0
    assert capturado["oferta"] is None


def test_investigar_con_una_oferta_que_no_esta_en_la_base_devuelve_2(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Una URL que no está en `ofertas` no se inventa: se dice y se sale con 2."""
    codigo = cli.main(
        ["investigar", "ACME", "--oferta", "https://ejemplo.example/no-existe"]
    )

    assert codigo == 2
    error = capsys.readouterr().err
    assert "https://ejemplo.example/no-existe" in error
    assert "oferta" in error.lower()


def test_investigar_con_oferta_sin_url_devuelve_2(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["investigar", "ACME", "--oferta"]) == 2
    assert "--oferta" in capsys.readouterr().err


def test_investigar_con_un_argumento_de_mas_devuelve_2(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Un argumento de más sigue siendo un error de uso, con su mensaje de siempre."""
    assert cli.main(["investigar", "ACME", "OTRA"]) == 2
    assert "Opción desconocida en investigar: OTRA" in capsys.readouterr().err
