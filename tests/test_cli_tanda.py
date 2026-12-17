"""Pruebas del comando `opus-auspex tanda` (S2 de `odd/tasks/usarlo-a-diario.md`).

`opus-auspex tanda` es `descubrir` y `lote` en un solo comando: da de alta las
candidatas nuevas y evalúa las empresas que todavía no tienen nota, en una tanda
del tope de `lote`. Aquí se prueba el comando, no las piezas: el descubrimiento,
el investigador, el verificador y el segundo pase se sustituyen por dobles, con
los mismos patrones que `test_cli_descubrir.py` y `test_cli_lote.py`.

Lo que se comprueba: que el alta y la evaluación salen de las piezas que ya
existen (no de una copia), que solo se evalúa lo que no tiene nota —también en
una segunda pasada, que es lo que hace idempotente el comando—, que la tanda
cabe en `presupuesto.max_empresas_por_lote` y dice cuántas quedan para la
siguiente, que cada empresa deja su ejecución con el consumo y el coste reales,
que un fallo no arrastra a las demás y que `--sin-guardar` no escribe nada.

La base es temporal (`tmp_path`) y `abrir_base` se sustituye para no tocar
`data/agente.sqlite`: ninguna prueba de este archivo escribe en `data/`.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from opus_auspex import cli
from opus_auspex.agente.bucle import (
    RESULTADO_OK,
    RESULTADO_TOPE,
    ResultadoInvestigacion,
)
from opus_auspex.agente.guardar import nombre_archivo
from opus_auspex.agente.contexto import Pagina
from opus_auspex.agente.modelo import ErrorModelo
from opus_auspex.agente.presupuesto import Consumo
from opus_auspex.agente.segundo_pase import ResultadoSegundoPase
from opus_auspex.agente.verificador import InformeVerificacion
from opus_auspex.config import cargar_criterios, cargar_precios
from opus_auspex.datos.db import preparar
from opus_auspex.empresas import tanda as tanda_mod
from opus_auspex.empresas.descubrir import (
    FUENTE_BUSCADOR,
    FUENTE_DIRECTORIO,
    Candidata,
    Fuente,
    InformeDescubrimiento,
)

RAIZ = Path(__file__).resolve().parents[1]
MODELO = "mistral-small-latest"
PAGINA = "https://acme.example/sobre-nosotros"
INICIO = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)
FIN = datetime(2026, 11, 8, 12, 5, tzinfo=timezone.utc)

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
    `guardar_evaluacion` reutilizaría la primera fila y las empresas se fundirían
    en una sola, que es justo lo contrario de lo que se está probando.
    """
    return f"https://{nombre.lower().replace(' ', '-')}.example"


def texto_de(ficha: dict[str, Any]) -> str:
    """Texto descargado que contiene todas las citas de la ficha.

    `guardar_ficha` valida la regla de la cita antes de escribir: sin este texto
    la ficha se rechaza y la tanda no llega a evaluar nada.
    """
    citas = [
        fuente["cita"] for dato in ficha["datos"].values() for fuente in dato["fuentes"]
    ]
    return "Texto de la página de prueba. " + " ".join(citas) + " Fin del texto."


def resultado(empresa: str, *, ficha: dict[str, Any] | None = None) -> ResultadoInvestigacion:
    """Resultado de investigación falso con un consumo conocido."""
    paginas = (Pagina(PAGINA, texto_de(ficha)),) if ficha else ()
    return ResultadoInvestigacion(
        empresa=empresa,
        web=web_de(empresa),
        ficha=ficha,
        resultado=RESULTADO_OK,
        motivo=None,
        consumo=Consumo(
            tokens_entrada=TOKENS_ENTRADA,
            tokens_salida=TOKENS_SALIDA,
            busquedas=1,
            paginas_leidas=len(paginas),
            iteraciones=2,
        ),
        paginas=paginas,
        respuesta_cruda='{"empresa": "falsa"}',
        errores=(),
        inicio=INICIO,
        fin=FIN,
        modelo=MODELO,
        prompt_hash="hash-de-prueba",
    )


def resultado_fallido(empresa: str, *, motivo: str) -> ResultadoInvestigacion:
    """Resultado del investigador cortado por presupuesto: sin ficha y con motivo.

    Es la forma que tienen los tres topes medidos el 2026-11-08 (tokens,
    iteraciones y búsquedas): el bucle devuelve `tope_alcanzado`, deja el motivo
    escrito y no entrega ficha. Antes de S16 ese intento se imprimía y se perdía.
    """
    return ResultadoInvestigacion(
        empresa=empresa,
        web=web_de(empresa),
        ficha=None,
        resultado=RESULTADO_TOPE,
        motivo=motivo,
        consumo=Consumo(
            tokens_entrada=TOKENS_ENTRADA,
            tokens_salida=TOKENS_SALIDA,
            busquedas=3,
            paginas_leidas=2,
            iteraciones=4,
        ),
        paginas=(),
        respuesta_cruda=None,
        errores=(),
        inicio=INICIO,
        fin=FIN,
        modelo=MODELO,
        prompt_hash="hash-de-prueba",
    )


class _ClienteFalso:
    modelo = MODELO


def informe_de(candidatas: tuple[Candidata, ...]) -> InformeDescubrimiento:
    """Informe de descubrimiento fijo, con sus fuentes ya repartidas."""
    fuentes = tuple(
        Fuente(nombre, tuple(c for c in candidatas if c.fuente == nombre))
        for nombre in (FUENTE_DIRECTORIO, FUENTE_BUSCADOR)
    )
    return InformeDescubrimiento(
        candidatas=candidatas,
        fuentes=fuentes,
        descartadas_ambito=(),
        truncadas=(),
        sin_provincia=0,
        tope=25,
    )


DOS_CANDIDATAS = (
    Candidata("Intellias", "https://directorio.example/pagina", FUENTE_DIRECTORIO),
    Candidata("Ayesa", "https://buscador.example/q", FUENTE_BUSCADOR),
)


@pytest.fixture()
def entorno(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    """Aísla el comando de la red, del `.env`, de `data/` y del modelo.

    `abrir_base` devuelve una conexión **nueva** cada vez, como el comando real:
    `tanda` cierra la suya al terminar y una prueba puede pasarla dos veces.
    """
    monkeypatch.setattr(cli, "abrir_base", lambda: preparar(tmp_path / "test.sqlite"))
    monkeypatch.setattr(cli, "cliente_modelo", lambda: _ClienteFalso())
    monkeypatch.setattr(cli, "DIR_FICHAS", tmp_path / "fichas")
    monkeypatch.setattr(cli, "resolver_web_empresa", lambda nombre, **__: web_de(nombre))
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
def descubrimientos(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Descubrimiento doble: apunta cada pasada y propone siempre lo mismo."""
    pasadas: list[int] = []

    def falso(**_: Any) -> InformeDescubrimiento:
        pasadas.append(1)
        return informe_de(DOS_CANDIDATAS)

    monkeypatch.setattr(cli.descubrir_mod, "descubrir", falso)
    return pasadas


@pytest.fixture()
def investigaciones(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Investigador doble que apunta a quién se llamó (la llamada al modelo)."""
    llamadas: list[str] = []

    def falso(empresa: str, **_: Any) -> ResultadoInvestigacion:
        llamadas.append(empresa)
        return resultado(empresa, ficha=ficha_de(empresa))

    monkeypatch.setattr(cli, "investigar_empresa", falso)
    return llamadas


def abrir(entorno: Path) -> sqlite3.Connection:
    """Abre la base del test, creándola si aún no existe.

    `preparar` y no `conectar`: varias pruebas siembran empresas **antes** de
    lanzar el comando, y en ese momento el archivo todavía no tiene esquema.
    """
    return preparar(entorno / "test.sqlite")


def filas(entorno: Path, tabla: str) -> list[sqlite3.Row]:
    conexion = abrir(entorno)
    try:
        return list(conexion.execute(f"SELECT * FROM {tabla}"))
    finally:
        conexion.close()


def insertar_empresa(
    entorno: Path,
    nombre: str,
    *,
    creada_en: str = "2026-11-01T00:00:00+00:00",
    descartada: bool = False,
) -> None:
    """Da de alta una empresa sin ninguna evaluación: la cola de la tanda.

    `descartada` existe para la prueba del descarte desde la web: una empresa
    marcada así ya la rechazó la persona desde su detalle, y la tanda no debe
    gastar una evaluación en ella.
    """
    conexion = abrir(entorno)
    try:
        conexion.execute(
            "INSERT INTO empresas"
            " (nombre, nombre_normalizado, tipo_objetivo, creada_en, descartada)"
            " VALUES (?, ?, 'prospeccion', ?, ?)",
            (nombre, nombre.lower(), creada_en, 1 if descartada else 0),
        )
        conexion.commit()
    finally:
        conexion.close()


def insertar_evaluacion_antigua(entorno: Path, nombre: str, *, version: int) -> None:
    """Deja una empresa con nota de una versión anterior de los criterios."""
    conexion = abrir(entorno)
    try:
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
    finally:
        conexion.close()


# --- Camino feliz ------------------------------------------------------------


def test_tanda_da_de_alta_las_candidatas_y_evalua_las_que_no_tienen_nota(
    entorno: Path,
    descubrimientos: list[int],
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S2: un solo comando da de alta y evalúa, sin pasar por `lote`."""
    codigo = cli.main(["tanda"])

    salida = capsys.readouterr().out
    assert codigo == 0
    # El descubrimiento y el alta son las piezas de `descubrir`, no una copia.
    assert descubrimientos == [1]
    assert "Fuentes:" in salida
    assert "Candidatas propuestas (2)" in salida
    assert "Dadas de alta (2)." in salida
    # El encabezado es el de la tanda: aquí sí se evalúa después, así que el de
    # `descubrir` («no se evalúan») mentiría sobre lo que viene a continuación.
    assert "la tanda evalúa después" in salida
    assert "no se evalúan" not in salida
    # Y la evaluación es la de `lote`, empresa por empresa.
    assert investigaciones == ["Intellias", "Ayesa"]
    assert "Intellias" in salida and "Ayesa" in salida
    assert "Cobertura" in salida
    assert len(filas(entorno, "empresas")) == 2
    assert len(filas(entorno, "evaluaciones")) == 2


def test_tanda_registra_cada_ejecucion_con_su_consumo_y_coste(
    entorno: Path,
    descubrimientos: list[int],
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """La tanda gasta dinero: cada empresa deja su ejecución con lo que costó."""
    precios = cargar_precios()
    por_empresa = precios.coste_eur(MODELO, TOKENS_ENTRADA, TOKENS_SALIDA)
    esperado = (por_empresa + COSTE_SEGUNDO_PASE) * 2

    codigo = cli.main(["tanda"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert f"Coste total de la tanda: {esperado:.6f} EUR" in salida
    ejecuciones = filas(entorno, "ejecuciones")
    assert len(ejecuciones) == 2
    assert all(fila["tipo"] == "investigacion" for fila in ejecuciones)
    # El consumo registrado es el real de la ejecución, no una estimación.
    assert all(fila["tokens_entrada"] == TOKENS_ENTRADA for fila in ejecuciones)
    assert all(fila["tokens_salida"] == TOKENS_SALIDA for fila in ejecuciones)
    assert all((fila["coste_estimado_eur"] or 0) > 0 for fila in ejecuciones)


def test_tanda_no_reevalua_una_empresa_que_ya_tiene_nota(
    entorno: Path,
    descubrimientos: list[int],
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Una nota de otra versión de criterios sigue siendo una nota.

    Reevaluar por cambio de criterios es lo que hace `lote`, que lo dice y avisa
    de `--reclasificar`. La tanda solo atiende lo que no tiene nota: si no,
    pasarla a diario volvería a pagar todas las empresas de la base.
    """
    version = cargar_criterios().version
    insertar_evaluacion_antigua(entorno, "Con nota", version=version - 1)

    codigo = cli.main(["tanda"])

    salida = capsys.readouterr().out
    assert codigo == 0
    # La de la base no se toca; las dos candidatas nuevas sí se evalúan.
    assert "Con nota" not in investigaciones
    assert investigaciones == ["Intellias", "Ayesa"]
    assert len(filas(entorno, "evaluaciones")) == 3


# --- Idempotencia ------------------------------------------------------------


def test_una_segunda_tanda_no_vuelve_a_evaluar_lo_que_ya_tiene_nota(
    entorno: Path,
    descubrimientos: list[int],
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S2: pasarla dos veces no paga dos veces la misma empresa."""
    assert cli.main(["tanda"]) == 0
    capsys.readouterr()
    investigaciones.clear()

    codigo = cli.main(["tanda"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert investigaciones == []
    assert "0 evaluada(s)" in salida
    assert "2 ya existía(n)" in salida
    # Y no se duplica nada en la base.
    assert len(filas(entorno, "empresas")) == 2
    assert len(filas(entorno, "evaluaciones")) == 2


# --- Tope de la tanda --------------------------------------------------------


def test_la_tanda_cabe_en_el_tope_de_lote_y_dice_cuantas_quedan(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """El tope sale de `presupuesto.max_empresas_por_lote`, no del código.

    Las que no caben se nombran al terminar: son la tanda de mañana, y sin el
    número no se sabe si la cola avanza o se atasca.
    """
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_: informe_de(()))
    tope = cargar_precios().presupuesto.max_empresas_por_lote
    nombres = [f"Empresa {numero}" for numero in range(1, tope + 3)]
    for nombre in nombres:
        insertar_empresa(entorno, nombre)

    codigo = cli.main(["tanda"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert len(investigaciones) == tope
    assert set(investigaciones) == set(nombres[:tope])
    assert f"Tanda de {tope} empresa(s) sin nota" in salida
    assert "max_empresas_por_lote" in salida
    assert "2 pendiente(s) para la próxima tanda" in salida
    assert len(filas(entorno, "evaluaciones")) == tope


def test_la_tanda_atiende_primero_lo_que_lleva_mas_tiempo_esperando(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """La cola es FIFO por `creada_en`: así una cola larga no se queda atascada.

    Si se atendiera lo más nuevo primero, una tanda con el tope lleno dejaría a
    las empresas antiguas sin nota para siempre.
    """
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_: informe_de(()))
    insertar_empresa(entorno, "Antigua", creada_en="2026-01-01T00:00:00+00:00")
    insertar_empresa(entorno, "Reciente", creada_en="2026-11-01T00:00:00+00:00")

    assert cli.main(["tanda"]) == 0

    capsys.readouterr()
    assert investigaciones == ["Antigua", "Reciente"]


# --- Sin guardar -------------------------------------------------------------


def test_tanda_sin_guardar_no_escribe_nada(
    entorno: Path,
    descubrimientos: list[int],
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--sin-guardar` no deja rastro: ni empresas, ni fichas, ni evaluaciones.

    Las candidatas nuevas no se dan de alta, así que tampoco entran en la cola:
    la tanda evalúa solo lo que ya estaba en la base y no se guarda.
    """
    insertar_empresa(entorno, "Pendiente")

    codigo = cli.main(["tanda", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "--sin-guardar" in salida
    assert investigaciones == ["Pendiente"]
    assert "evaluada" in salida
    # La base queda como estaba: la empresa de antes y nada más.
    assert [fila["nombre"] for fila in filas(entorno, "empresas")] == ["Pendiente"]
    for tabla in ("evaluaciones", "subnotas", "fuentes", "ejecuciones"):
        assert filas(entorno, tabla) == []
    assert not (entorno / "fichas").exists()


# --- Fallos ------------------------------------------------------------------


def test_la_tanda_sigue_con_las_demas_si_una_falla(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    descubrimientos: list[int],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Una empresa caída no puede tumbar las otras de la tanda."""
    llamadas: list[str] = []

    def falso(empresa: str, **_: Any) -> ResultadoInvestigacion:
        llamadas.append(empresa)
        if empresa == "Ayesa":
            raise ErrorModelo("el modelo devolvió 500")
        return resultado(empresa, ficha=ficha_de(empresa))

    monkeypatch.setattr(cli, "investigar_empresa", falso)

    codigo = cli.main(["tanda"])

    capturado = capsys.readouterr()
    assert codigo == 1
    assert llamadas == ["Intellias", "Ayesa"]
    assert "error: el modelo devolvió 500" in capturado.out
    assert "1 evaluada(s), 1 con error" in capturado.out
    assert len(filas(entorno, "evaluaciones")) == 1


# --- Un fallo deja rastro (S16) ---------------------------------------------


def test_un_fallo_de_evaluacion_deja_su_fila_en_ejecuciones(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S16: el fallo se imprime y además se registra, con su motivo y su coste.

    Medido el 2026-11-08: seis pasadas imprimieron 24 fallos y `ejecuciones`
    solo tenía 2 filas de error. Sin rastro no se sabe por qué falla una de cada
    cinco ni cuánto cuesta fallar.
    """
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_: informe_de(()))
    insertar_empresa(entorno, "Cortada")
    motivo = "tope de búsquedas alcanzado: 15 de 15; la siguiente llamada pedía 1 más"
    monkeypatch.setattr(
        cli,
        "investigar_empresa",
        lambda empresa, **_: resultado_fallido(empresa, motivo=motivo),
    )
    esperado = cargar_precios().coste_eur(MODELO, TOKENS_ENTRADA, TOKENS_SALIDA)

    codigo = cli.main(["tanda"])

    salida = capsys.readouterr().out
    assert codigo == 1
    # Lo que se imprime no cambia: el motivo sigue en la tabla del lote.
    assert f"error: {motivo}" in salida
    ejecuciones = filas(entorno, "ejecuciones")
    assert len(ejecuciones) == 1
    fila = ejecuciones[0]
    assert fila["tipo"] == "investigacion"
    assert fila["resultado"] == "error"
    assert fila["error"] == motivo
    # El consumo y el coste son los reales de la ejecución que falló.
    assert fila["modelo"] == MODELO
    assert fila["tokens_entrada"] == TOKENS_ENTRADA
    assert fila["tokens_salida"] == TOKENS_SALIDA
    assert fila["busquedas"] == 3
    assert fila["paginas_leidas"] == 2
    assert fila["coste_estimado_eur"] == pytest.approx(esperado)
    assert fila["inicio"].startswith("2026-11-08T12:00")
    assert fila["fin"].startswith("2026-11-08T12:05")
    # La empresa ya estaba en la base: la fila se cuelga de ella.
    assert fila["empresa_id"] == filas(entorno, "empresas")[0]["id"]
    # Un fallo no escribe ficha ni evaluación: no hay nota que guardar.
    assert filas(entorno, "evaluaciones") == []
    assert not (entorno / "fichas").exists()


def test_una_ficha_guardada_ilegible_deja_su_fila_en_ejecuciones(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """El otro camino mudo: una ficha guardada que no se puede leer.

    Ahí no hubo llamada al modelo, así que el consumo queda a NULL: escribir 0
    sería fingir una medición que no se hizo.
    """
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_: informe_de(()))
    insertar_empresa(entorno, "Rota")
    (entorno / "fichas").mkdir()
    ruta = entorno / "fichas" / f"{nombre_archivo('Rota')}.json"
    ruta.write_text("{ esto no es JSON", encoding="utf-8")

    codigo = cli.main(["tanda"])

    capturado = capsys.readouterr()
    assert codigo == 1
    assert "no se puede leer" in capturado.out
    ejecuciones = filas(entorno, "ejecuciones")
    assert len(ejecuciones) == 1
    fila = ejecuciones[0]
    assert fila["tipo"] == "investigacion"
    assert fila["resultado"] == "error"
    assert str(ruta) in (fila["error"] or "")
    assert fila["modelo"] is None
    assert fila["tokens_entrada"] is None
    assert fila["tokens_salida"] is None
    assert fila["busquedas"] is None
    assert fila["paginas_leidas"] is None
    assert fila["coste_estimado_eur"] is None
    assert fila["inicio"] and fila["fin"]


def test_una_excepcion_del_modelo_deja_su_fila_en_ejecuciones(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S16: si el modelo se cae, el intento tampoco se pierde.

    `ErrorModelo` sale de `_evaluar_en_lote` como excepción, no como resultado,
    así que el bucle de la tanda la convierte en «1 con error» y no escribía
    nada: ni el motivo ni el gasto ya hecho quedaban en la base.
    """
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_: informe_de(()))
    insertar_empresa(entorno, "Caida")

    def falso(empresa: str, **_: Any) -> ResultadoInvestigacion:
        raise ErrorModelo("el modelo devolvió 500")

    monkeypatch.setattr(cli, "investigar_empresa", falso)

    codigo = cli.main(["tanda"])

    capturado = capsys.readouterr()
    assert codigo == 1
    # Lo que se imprime no cambia: el motivo sigue saliendo en la tabla.
    assert "error: el modelo devolvió 500" in capturado.out
    ejecuciones = filas(entorno, "ejecuciones")
    assert len(ejecuciones) == 1
    fila = ejecuciones[0]
    assert fila["tipo"] == "investigacion"
    assert fila["resultado"] == "error"
    assert fila["error"] == "el modelo devolvió 500"
    assert fila["empresa_id"] == filas(entorno, "empresas")[0]["id"]


def test_un_fallo_conserva_el_consumo_ya_gastado(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    investigaciones: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """El gasto de la investigación no se pierde si guardarla revienta.

    La fila del fallo lleva los tokens y el coste que ya se pagaron, no ceros: un
    fallo a mitad cuesta dinero igual y sin el consumo no se sabe cuánto.
    """
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_: informe_de(()))
    insertar_empresa(entorno, "A medias")

    def rompe(*_: Any, **__: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(cli, "guardar_ficha", rompe)
    esperado = cargar_precios().coste_eur(MODELO, TOKENS_ENTRADA, TOKENS_SALIDA)

    codigo = cli.main(["tanda"])

    capturado = capsys.readouterr()
    assert codigo == 1
    assert "database is locked" in capturado.out
    ejecuciones = filas(entorno, "ejecuciones")
    # Una sola fila: la investigación no llegó a guardarse, así que la del fallo
    # es la única que cuenta este intento.
    assert len(ejecuciones) == 1
    fila = ejecuciones[0]
    assert fila["tipo"] == "investigacion"
    assert fila["resultado"] == "error"
    assert fila["error"] == "database is locked"
    assert fila["modelo"] == MODELO
    assert fila["tokens_entrada"] == TOKENS_ENTRADA
    assert fila["tokens_salida"] == TOKENS_SALIDA
    assert fila["busquedas"] == 1
    assert fila["paginas_leidas"] == 1
    assert fila["coste_estimado_eur"] == pytest.approx(esperado)


def test_una_ficha_rechazada_no_deja_dos_filas(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`FichaRechazada` ya registra en `guardar_ficha`: no se cuenta dos veces.

    `_registrar_rechazo` escribe la fila del rechazo justo antes de lanzar, así
    que el registro del bucle de la tanda tiene que dejarla pasar tal cual.
    """
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_: informe_de(()))
    insertar_empresa(entorno, "Rechazada")
    ficha = ficha_de("Rechazada")
    # Un `confirmado` sin fuentes: `validar_ficha` lo rechaza y no hay ficha.
    ficha["datos"]["sector"] = {
        "valor": "Consultoría",
        "tipo": "confirmado",
        "confianza": "Alta",
        "fuentes": [],
        "nota": None,
    }
    monkeypatch.setattr(
        cli, "investigar_empresa", lambda empresa, **_: resultado(empresa, ficha=ficha)
    )

    codigo = cli.main(["tanda"])

    capturado = capsys.readouterr()
    assert codigo == 1
    assert "no cumple el schema" in capturado.err
    ejecuciones = filas(entorno, "ejecuciones")
    assert len(ejecuciones) == 1
    assert ejecuciones[0]["resultado"] == "error"
    assert "no pasó la validación" in (ejecuciones[0]["error"] or "")


def test_sin_guardar_no_deja_ni_el_rastro_del_fallo(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--sin-guardar` sigue sin escribir nada, tampoco la fila del fallo."""
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_: informe_de(()))
    insertar_empresa(entorno, "Cortada")
    monkeypatch.setattr(
        cli,
        "investigar_empresa",
        lambda empresa, **_: resultado_fallido(
            empresa, motivo="tope de iteraciones alcanzado"
        ),
    )

    codigo = cli.main(["tanda", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 1
    assert "tope de iteraciones alcanzado" in salida
    assert "--sin-guardar" in salida
    for tabla in ("ejecuciones", "evaluaciones", "subnotas", "fuentes"):
        assert filas(entorno, tabla) == []


def test_sin_guardar_tampoco_registra_una_excepcion(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """El registro del fallo también respeta `--sin-guardar`."""
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_: informe_de(()))
    insertar_empresa(entorno, "Caida")

    def falso(empresa: str, **_: Any) -> ResultadoInvestigacion:
        raise ErrorModelo("el modelo devolvió 500")

    monkeypatch.setattr(cli, "investigar_empresa", falso)

    codigo = cli.main(["tanda", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 1
    assert "el modelo devolvió 500" in salida
    assert filas(entorno, "ejecuciones") == []


def test_la_tanda_no_gasta_en_una_empresa_descartada(
    entorno: Path, descubrimientos: list[int], investigaciones: list[str]
) -> None:
    """Una empresa descartada en la web no se evalúa: ya se rechazó.

    El descarte se marca desde el detalle de la empresa (`POST
    /empresa/<id>/descartar`, con su motivo) y es una decisión de la persona.
    Gastar una evaluación con modelo en algo que ya dijo que no es tirar el
    dinero, y además la empresa volvería a la cola en cada pasada.
    """
    insertar_empresa(entorno, "Descartada S.L.", descartada=True)
    insertar_empresa(entorno, "Pendiente S.L.")

    codigo = cli.main(["tanda"])

    assert codigo == 0
    assert "Descartada S.L." not in investigaciones
    assert "Pendiente S.L." in investigaciones


@pytest.mark.parametrize(
    "argumentos",
    [["tanda", "--desconocida"], ["tanda", "sobra"]],
)
def test_tanda_con_argumentos_invalidos_devuelve_2(
    entorno: Path, argumentos: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(argumentos) == 2
    assert "Uso: opus-auspex" in capsys.readouterr().err


# --- Ayuda -------------------------------------------------------------------


def test_la_ayuda_menciona_el_comando_tanda_y_su_uso(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["--help"]) == 0

    salida = capsys.readouterr().out
    assert "opus-auspex tanda [--sin-guardar]" in salida
    assert "max_empresas_por_lote" in salida
    # El docstring del módulo es la otra mitad de la documentación del comando.
    assert cli.__doc__ is not None
    assert "`opus-auspex tanda`" in cli.__doc__


# --- Cobertura 0 e intentos agotados -----------------------------------------


def ficha_sin_verificar(nombre: str) -> dict[str, Any]:
    """Ficha donde no se pudo verificar nada: la cobertura sale 0.

    Es lo que deja una web equivocada, una fuente bloqueada por `robots.txt` o
    una pasada del modelo que no citó nada. Medido el 2026-11-09: Percentil y
    Archer salieron así.
    """
    ficha = ficha_de(nombre)
    for dato in ficha["datos"].values():
        dato["valor"] = "No verificado"
        dato["tipo"] = "no_verificado"
        dato["fuentes"] = []
    # Las tres subnotas del modelo son la otra mitad de la cobertura: marcarlas
    # `no_verificado` deja el peso verificado en cero, que es la cobertura 0.
    for subnota in ficha["subnotas"].values():
        subnota["no_verificado"] = True
    return ficha


def insertar_intento_fallido(
    entorno: Path, nombre: str, *, tipo: str = "investigacion"
) -> None:
    """Deja una fila de `ejecuciones` como la que escribe un intento fallido."""
    conexion = abrir(entorno)
    try:
        fila = conexion.execute(
            "SELECT id FROM empresas WHERE nombre = ?", (nombre,)
        ).fetchone()
        conexion.execute(
            "INSERT INTO ejecuciones (inicio, tipo, empresa_id, resultado, error)"
            " VALUES ('2026-11-09T12:00:00+00:00', ?, ?, 'error', 'tope de prueba')",
            (tipo, fila["id"]),
        )
        conexion.commit()
    finally:
        conexion.close()


def test_una_cobertura_cero_no_se_guarda_como_nota(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Cobertura 0 no es una nota mala: es no haber verificado nada.

    Guardarla como evaluación la sacaba de la cola para siempre y la publicaba
    en el ranking con un 0,00 que se lee como «empresa mala». Ahora es un fallo:
    deja su rastro en `ejecuciones`, la tanda lo dice y la empresa vuelve a la
    cola (hasta agotar `max_intentos_por_empresa`).
    """
    monkeypatch.setattr(cli.descubrir_mod, "descubrir", lambda **_: informe_de(()))
    monkeypatch.setattr(
        cli,
        "investigar_empresa",
        lambda empresa, **_: resultado(empresa, ficha=ficha_sin_verificar(empresa)),
    )
    insertar_empresa(entorno, "Percentil")

    codigo = cli.tanda([])

    assert codigo == 1
    assert filas(entorno, "evaluaciones") == []
    # Una fila por intento: la de la investigación, con su gasto. No se añade
    # otra para el fallo, que contaría dos veces lo mismo.
    ejecuciones = filas(entorno, "ejecuciones")
    assert len(ejecuciones) == 1
    assert ejecuciones[0]["resultado"] == "ok"
    assert ejecuciones[0]["coste_estimado_eur"] is not None
    assert "cobertura 0" in capsys.readouterr().out

    # Y lo que importa: la empresa sigue en la cola, no se perdió.
    cola = tanda_mod.empresas_sin_nota(abrir(entorno), tope=20, max_intentos=3)
    assert cola.empresas == ("Percentil",)


def test_menos_intentos_que_el_tope_mantiene_la_empresa_en_la_cola(
    entorno: Path,
) -> None:
    """Un fallo no saca a nadie de la cola: los fallos medidos son transitorios."""
    insertar_empresa(entorno, "Seidor")
    insertar_intento_fallido(entorno, "Seidor")

    cola = tanda_mod.empresas_sin_nota(abrir(entorno), tope=20, max_intentos=3)

    assert cola.empresas == ("Seidor",)
    assert cola.agotadas == 0


def test_una_empresa_que_agota_sus_intentos_sale_de_la_cola_y_se_cuenta(
    entorno: Path,
) -> None:
    """Los fallos se reintentan, pero no para siempre ni en silencio.

    Una empresa que falla siempre se pagaría en cada tanda para no dejar rastro.
    Con `presupuesto.max_intentos_por_empresa` intentos sale de la cola, y la
    tanda dice cuántas quedaron así: desaparecer sin decirlo es el silencio que
    este módulo no se permite.
    """
    insertar_empresa(entorno, "Seidor")
    for _ in range(3):
        insertar_intento_fallido(entorno, "Seidor")

    cola = tanda_mod.empresas_sin_nota(abrir(entorno), tope=20, max_intentos=3)

    assert cola.empresas == ()
    assert cola.agotadas == 1


def test_las_ejecuciones_del_comando_sectores_no_gastan_intentos(
    entorno: Path,
) -> None:
    """`opus-auspex sectores` escribe `tipo='sector'` y no es un intento de evaluación."""
    insertar_empresa(entorno, "Seidor")
    for _ in range(3):
        insertar_intento_fallido(entorno, "Seidor", tipo="sector")

    cola = tanda_mod.empresas_sin_nota(abrir(entorno), tope=20, max_intentos=3)

    assert cola.empresas == ("Seidor",)
    assert cola.agotadas == 0
