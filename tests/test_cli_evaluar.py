"""Pruebas del comando `opus-auspex evaluar` (T5, S8).

El verificador, el segundo pase y la investigación se sustituyen por dobles: lo
que se prueba aquí es el comando, no las piezas. Se comprueba lo que imprime
(nota, cobertura, banda, detalle, degradados y coste), que guarda la evaluación,
que `--sin-guardar` no escribe nada, que `--ficha` reutiliza un JSON concreto y
que el código de salida es 0 solo si la empresa quedó evaluada.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from opus_auspex import cli
from opus_auspex.agente import verificador
from opus_auspex.agente.bucle import (
    RESULTADO_ERROR,
    RESULTADO_OK,
    ResultadoInvestigacion,
)
from opus_auspex.agente.contexto import Pagina
from opus_auspex.agente.presupuesto import Consumo
from opus_auspex.agente.segundo_pase import ResultadoSegundoPase
from opus_auspex.agente.verificador import InformeVerificacion, ResultadoCampo
from opus_auspex.config import cargar_criterios
from opus_auspex.agente.puntuacion import calcular_evaluacion
from opus_auspex.datos.db import conectar, preparar
from opus_auspex.ofertas.guardar import guardar_ofertas
from opus_auspex.tools.leer_url import Lectura
from opus_auspex.tools.resolver_web_empresa import ErrorBusqueda

RAIZ = Path(__file__).resolve().parents[1]
MODELO = "mistral-small-latest"
PAGINA = "https://acme.example/sobre-nosotros"
#: Web de la empresa de prueba. `acme.example` no está en `config/fuentes.yaml`,
#: así que solo se acepta si el comando resuelve que es el dominio de la empresa.
WEB = "https://acme.example"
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
    ficha: dict[str, Any] | None = None,
    estado: str = RESULTADO_OK,
    motivo: str | None = None,
    errores: tuple[str, ...] = (),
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
    """Aísla el comando de la red, del `.env` y de `data/`."""
    monkeypatch.setattr(cli, "abrir_base", lambda: conexion)
    monkeypatch.setattr(cli, "cliente_modelo", lambda: _ClienteFalso())
    monkeypatch.setattr(cli, "DIR_FICHAS", tmp_path / "fichas")
    # Una ficha reutilizada no trae `web`, así que el comando la resuelve: se
    # sustituye para no salir a buscar por DuckDuckGo desde las pruebas.
    monkeypatch.setattr(cli, "resolver_web_empresa", lambda *_, **__: WEB)
    return tmp_path


@pytest.fixture()
def verificacion(monkeypatch: pytest.MonkeyPatch) -> InformeVerificacion:
    """Verificador doble: la ficha pasa tal cual y un campo se degrada."""
    ficha = ficha_con_citas()
    ficha["datos"]["sede_local"] = {
        "valor": "No verificado",
        "tipo": "no_verificado",
        "confianza": "Baja",
        "fuentes": [],
        "nota": "la cita no aparece entera en el texto descargado",
    }
    informe = InformeVerificacion(
        ficha=ficha,
        campos=(
            ResultadoCampo(campo="sector", sobrevive=True),
            ResultadoCampo(
                campo="sede_local",
                sobrevive=False,
                comprobacion="cita_en_texto",
                url=PAGINA,
                motivo="la cita no aparece entera en el texto descargado",
            ),
        ),
    )
    monkeypatch.setattr(cli, "verificar_ficha", lambda *_, **__: informe)
    return informe


@pytest.fixture()
def segundo(monkeypatch: pytest.MonkeyPatch) -> ResultadoSegundoPase:
    """Segundo pase doble: sin cambios, con un coste conocido."""
    resultado_pase = ResultadoSegundoPase(
        veredicto="sin_cambios", modelo=MODELO, coste_eur=0.002
    )
    monkeypatch.setattr(cli, "segundo_pase", lambda *_, **__: resultado_pase)
    return resultado_pase


def abrir(entorno: Path) -> sqlite3.Connection:
    """Abre la base del test: el comando cierra la suya al terminar."""
    return conectar(entorno / "test.sqlite")


def filas(entorno: Path, tabla: str) -> list[sqlite3.Row]:
    conexion = abrir(entorno)
    try:
        return list(conexion.execute(f"SELECT * FROM {tabla}"))
    finally:
        conexion.close()


def guardar_ficha_temporal(tmp_path: Path, ficha: dict[str, Any]) -> Path:
    """Deja una ficha en el directorio que el comando mira."""
    directorio = tmp_path / "fichas"
    directorio.mkdir(parents=True, exist_ok=True)
    ruta = directorio / "acme.json"
    ruta.write_text(json.dumps(ficha, ensure_ascii=False), encoding="utf-8")
    return ruta


# --- Camino feliz ------------------------------------------------------------


def test_evaluar_imprime_la_banda_y_guarda_la_evaluacion(
    entorno: Path,
    verificacion: InformeVerificacion,
    segundo: ResultadoSegundoPase,
    capsys: pytest.CaptureFixture[str],
) -> None:
    guardar_ficha_temporal(entorno, ficha_con_citas())
    esperada = calcular_evaluacion(verificacion.ficha, cargar_criterios())

    codigo = cli.main(["evaluar", "ACME"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Empresa: ACME" in salida
    assert f"Nota de encaje: {esperada.nota_encaje:.2f} / 10" in salida
    assert f"Cobertura: {esperada.cobertura:.2f}" in salida
    assert f"Confianza: {esperada.confianza_global}" in salida
    assert f"Banda: {esperada.banda}" in salida
    assert "Detalle por criterio:" in salida
    assert "madurez_datos_y_stack" in salida
    assert "carga_desplazamiento" in salida
    assert "Datos degradados (1):" in salida
    assert "la cita no aparece entera en el texto descargado" in salida
    assert "Coste total:" in salida
    assert "Evaluación guardada" in salida

    assert len(filas(entorno, "evaluaciones")) == 1
    assert len(filas(entorno, "empresas")) == 1
    assert len(filas(entorno, "subnotas")) == len(cargar_criterios().pesos)
    assert len(filas(entorno, "fuentes")) > 0


def test_evaluar_sin_guardar_no_escribe_nada(
    entorno: Path,
    verificacion: InformeVerificacion,
    segundo: ResultadoSegundoPase,
    capsys: pytest.CaptureFixture[str],
) -> None:
    guardar_ficha_temporal(entorno, ficha_con_citas())

    codigo = cli.main(["evaluar", "ACME", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Banda:" in salida
    assert "no guardada" in salida.lower()
    assert "--sin-guardar" in salida

    for tabla in ("empresas", "evaluaciones", "subnotas", "fuentes", "ejecuciones"):
        assert filas(entorno, tabla) == []


def test_evaluar_reutiliza_la_ficha_indicada(
    entorno: Path,
    verificacion: InformeVerificacion,
    segundo: ResultadoSegundoPase,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ruta = entorno / "otra.json"
    ruta.write_text(json.dumps(ficha_con_citas(), ensure_ascii=False), encoding="utf-8")

    codigo = cli.main(["evaluar", "ACME", "--ficha", str(ruta), "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Ficha reutilizada" in salida
    assert str(ruta) in salida


def test_evaluar_resuelve_la_web_que_la_ficha_no_trae(
    entorno: Path,
    segundo: ResultadoSegundoPase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """C1: sin `web`, el verificador real degradaba todos los datos citados.

    La ficha guardada no lleva `web` (el schema no la tiene) y `acme.example` no
    está en `config/fuentes.yaml`: si el comando no resuelve que es el dominio de
    la empresa, el verificador real no puede aceptar ninguna fuente y degrada la
    ficha entera a `no_verificado`.
    """
    ficha = ficha_con_citas()
    guardar_ficha_temporal(entorno, ficha)
    pedidas: list[str] = []

    def resolver(nombre: str, **_: Any) -> str:
        pedidas.append(nombre)
        return WEB

    monkeypatch.setattr(cli, "resolver_web_empresa", resolver)
    monkeypatch.setattr(
        verificador,
        "leer_url",
        lambda url, **_: Lectura(
            url=url,
            texto=texto_de(ficha),
            http_status=200,
            content_type="text/html",
            bytes=len(texto_de(ficha)),
            desde_cache=False,
        ),
    )

    codigo = cli.main(["evaluar", "ACME", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Datos degradados: ninguno" in salida
    assert pedidas == ["ACME"]


@pytest.mark.parametrize(
    "fallo",
    [
        lambda *_, **__: None,
        lambda *_, **__: (_ for _ in ()).throw(ErrorBusqueda("robots.txt 403")),
    ],
    ids=["sin-dominio", "busqueda-fallida"],
)
def test_evaluar_avisa_si_no_puede_resolver_la_web(
    entorno: Path,
    segundo: ResultadoSegundoPase,
    monkeypatch: pytest.MonkeyPatch,
    fallo: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """C1: sin web no se falla en silencio; se avisa de lo que se degradará."""
    guardar_ficha_temporal(entorno, ficha_con_citas())
    monkeypatch.setattr(cli, "resolver_web_empresa", fallo)

    codigo = cli.main(["evaluar", "ACME", "--sin-guardar"])

    error = capsys.readouterr().err
    assert codigo == 0
    assert "no se pudo resolver la web" in error
    assert "no podrá aceptar la web corporativa" in error


def test_evaluar_investiga_si_no_hay_ficha_guardada(
    entorno: Path,
    verificacion: InformeVerificacion,
    segundo: ResultadoSegundoPase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ficha = ficha_con_citas()
    monkeypatch.setattr(
        cli, "investigar_empresa", lambda empresa, **_: resultado(ficha=ficha)
    )
    # `guardar_ficha` escribirá la ficha de verdad en el directorio temporal.
    monkeypatch.setattr(cli, "DIR_FICHAS", entorno / "fichas")

    codigo = cli.main(["evaluar", "ACME"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Campos rellenos: 7 de 8" in salida  # el resumen de la investigación
    assert "Banda:" in salida
    assert (entorno / "fichas" / "acme.json").is_file()
    assert len(filas(entorno, "evaluaciones")) == 1


def test_evaluar_no_reutiliza_una_ficha_sin_datos(
    entorno: Path,
    verificacion: InformeVerificacion,
    segundo: ResultadoSegundoPase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Una ficha con todo «No verificado» no es una ficha: se vuelve a investigar.

    Reutilizarla dejaba la empresa en cobertura 0 en cada pasada, sin gastar
    modelo y sin manera de salir de la cola. Medido el 2026-11-10: 44 de las 45
    empresas que acabaron en cobertura 0 tenían una ficha así guardada.
    """
    vacia = ficha_con_citas()
    for dato in vacia["datos"].values():
        dato["valor"] = "No verificado"
        dato["tipo"] = "no_verificado"
        dato["fuentes"] = []
    guardar_ficha_temporal(entorno, vacia)

    ficha = ficha_con_citas()
    monkeypatch.setattr(
        cli, "investigar_empresa", lambda empresa, **_: resultado(ficha=ficha)
    )
    monkeypatch.setattr(cli, "DIR_FICHAS", entorno / "fichas")

    codigo = cli.main(["evaluar", "ACME"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Ficha reutilizada" not in salida
    # Investigó de verdad: el resumen de la investigación está en la salida.
    assert "Campos rellenos: 7 de 8" in salida
    assert len(filas(entorno, "evaluaciones")) == 1


# --- Errores -----------------------------------------------------------------


def test_evaluar_sin_nombre_devuelve_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["evaluar"]) == 2
    assert "nombre" in capsys.readouterr().err.lower()


def test_evaluar_con_opcion_desconocida_devuelve_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["evaluar", "ACME", "--inventada"]) == 2
    assert "--inventada" in capsys.readouterr().err


def test_evaluar_sin_ficha_que_evaluar_devuelve_1(
    entorno: Path,
    verificacion: InformeVerificacion,
    segundo: ResultadoSegundoPase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli, "investigar_empresa", lambda empresa, **_: resultado(ficha=None)
    )

    assert cli.main(["evaluar", "ACME", "--sin-guardar"]) == 1
    assert "no la entregó" in capsys.readouterr().err


def test_evaluar_sin_ficha_dice_por_que(
    entorno: Path,
    verificacion: InformeVerificacion,
    segundo: ResultadoSegundoPase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Sin ficha que evaluar el comando explica el motivo, no solo que falta."""
    monkeypatch.setattr(
        cli,
        "investigar_empresa",
        lambda empresa, **_: resultado(
            ficha=None,
            estado=RESULTADO_ERROR,
            motivo=None,
            errores=(
                "datos.n_empleados.fuentes[0]: no hay texto descargado de "
                "https://www.accenture.com/es/annual-report.pdf; la cita no se "
                "puede comprobar",
            ),
        ),
    )

    codigo = cli.main(["evaluar", "ACME", "--sin-guardar"])

    capturado = capsys.readouterr()
    assert codigo == 1
    assert "no la entregó" in capturado.err
    # El motivo y los errores de validación, también por stderr.
    assert "Motivo:" in capturado.err
    assert "validación" in capturado.err
    assert "datos.n_empleados.fuentes[0]" in capturado.err
    assert "la cita no se puede comprobar" in capturado.err
    # Y el resumen de la investigación los imprime igual.
    assert "Error de validación: datos.n_empleados.fuentes[0]:" in capturado.out


def test_evaluar_con_una_ficha_ilegible_devuelve_1(
    entorno: Path,
    verificacion: InformeVerificacion,
    segundo: ResultadoSegundoPase,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ruta = entorno / "rota.json"
    ruta.write_text("{esto no es json", encoding="utf-8")

    assert cli.main(["evaluar", "ACME", "--ficha", str(ruta)]) == 1
    assert "no es JSON válido" in capsys.readouterr().err


def test_la_ayuda_menciona_el_comando_evaluar(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli.main(["--help"])

    salida = capsys.readouterr().out
    assert "evaluar" in salida
    assert "--ficha" in salida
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
                "modalidad": "Híbrido",
                "tipo_titulo": "Válido",
            }
        ],
        conexion=conexion,
    )


def test_evaluar_con_oferta_investiga_con_ella(
    entorno: Path,
    conexion: sqlite3.Connection,
    verificacion: InformeVerificacion,
    segundo: ResultadoSegundoPase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Si hay que investigar, `--oferta` llega al bucle con la fila de `ofertas`."""
    insertar_oferta(conexion)
    capturado: dict[str, Any] = {}

    def falso(empresa: str, **kwargs: Any) -> ResultadoInvestigacion:
        capturado.update(kwargs)
        return resultado(ficha=ficha_con_citas())

    monkeypatch.setattr(cli, "investigar_empresa", falso)
    monkeypatch.setattr(cli, "DIR_FICHAS", entorno / "fichas")

    codigo = cli.main(["evaluar", "ACME", "--oferta", URL_OFERTA, "--sin-guardar"])

    assert codigo == 0
    assert capturado["oferta"]["titulo"] == "Prácticas de datos (SQL y Power BI)"
    assert capturado["oferta"]["ciudad"] == "Sevilla"
    assert "Banda:" in capsys.readouterr().out


def test_evaluar_con_una_oferta_que_no_esta_en_la_base_devuelve_2(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    codigo = cli.main(
        ["evaluar", "ACME", "--oferta", "https://ejemplo.example/no-existe"]
    )

    assert codigo == 2
    error = capsys.readouterr().err
    assert "https://ejemplo.example/no-existe" in error
    assert "oferta" in error.lower()
