"""Pruebas del comando `opus-auspex sectores` (S13 de `odd/tasks/usarlo-a-diario.md`).

El comando completa `empresas.sector` de las empresas que ya tienen web y no lo
tienen, sin volver a investigarlas enteras: una página y una llamada al modelo
por empresa. Aquí se prueba el comando y su resumen, no las piezas: la portada y
el modelo se sustituyen por dobles, con los mismos patrones que
`test_cli_tanda.py`.

Lo que se comprueba: que rellena lo verificable y lo cuenta, que una cita que no
está en la portada deja el sector vacío y se dice por qué, que no entra en la
cola una empresa sin web ni una descartada, que el tope de la pasada sale de
`presupuesto.max_empresas_por_lote` y dice cuántas quedan, que cada empresa deja
su ejecución con el consumo y el coste reales y que `--sin-guardar` no escribe
nada.

La base es temporal (`tmp_path`) y `abrir_base` se sustituye para no tocar
`data/agente.sqlite`: ninguna prueba de este archivo escribe en `data/`.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from opus_auspex import cli
from opus_auspex.agente.modelo import Turno, Uso
from opus_auspex.config import cargar_precios
from opus_auspex.datos.db import preparar
from opus_auspex.tools.leer_url import Lectura

MODELO = "mistral-small-latest"
TOKENS_ENTRADA = 900
TOKENS_SALIDA = 40

PORTADA = (
    "Acme es una consultora de datos e inteligencia artificial para el sector "
    "público. Trabajamos con administraciones y empresas desde 2010."
)
CITA = "consultora de datos e inteligencia artificial"
SECTOR = "Consultoría de datos e inteligencia artificial"
CITA_INVENTADA = "líder mundial en soluciones de extremo a extremo"


def web_de(nombre: str) -> str:
    """Web distinta por empresa: `empresas.web` es UNIQUE en el esquema."""
    return f"https://{nombre.lower().replace(' ', '-')}.example/"


def respuesta(sector: str = SECTOR, cita: str = CITA) -> str:
    """Respuesta del modelo con la forma que pide `prompts/sector.md`."""
    return json.dumps({"sector": sector, "cita": cita})


class LectorFalso:
    """Doble de `leer_url`: devuelve la portada de prueba, sin red ni caché."""

    def __init__(self, texto: str = PORTADA) -> None:
        self.texto = texto
        self.leidas: list[str] = []

    def __call__(
        self, url: str, *, dominios_empresa: frozenset[str] = frozenset(), **_: Any
    ) -> Lectura:
        self.leidas.append(url)
        return Lectura(
            url=url,
            texto=self.texto,
            http_status=200,
            content_type="text/html",
            bytes=len(self.texto),
            desde_cache=False,
        )


class ClienteFalso:
    """Doble del cliente del modelo: cuenta las llamadas y contesta lo que toque."""

    modelo = MODELO
    prompt_sistema = "# Prompt de prueba del sector\n"

    def __init__(self, contenido: str | None = None) -> None:
        self.contenido = respuesta() if contenido is None else contenido
        self.llamadas = 0

    def pedir_turno(self, mensajes: list[dict[str, Any]]) -> Turno:
        self.llamadas += 1
        return Turno(
            contenido=self.contenido,
            llamadas=(),
            uso=Uso(tokens_entrada=TOKENS_ENTRADA, tokens_salida=TOKENS_SALIDA),
            mensaje={},
        )


@pytest.fixture()
def entorno(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    """Aísla el comando de la red, del `.env`, de `data/` y del modelo.

    `abrir_base` devuelve una conexión **nueva** cada vez, como el comando real:
    una prueba siembra empresas antes de lanzarlo y el comando cierra la suya.
    """
    monkeypatch.setattr(cli, "abrir_base", lambda: preparar(tmp_path / "test.sqlite"))
    monkeypatch.setattr(cli, "cliente_modelo", lambda: ClienteFalso())
    monkeypatch.setattr(cli.sectores_mod, "leer_url", LectorFalso())
    return tmp_path


def abrir(entorno: Path) -> sqlite3.Connection:
    """Abre la base del test, creándola si aún no existe."""
    return preparar(entorno / "test.sqlite")


def filas(entorno: Path, tabla: str) -> list[sqlite3.Row]:
    conexion = abrir(entorno)
    try:
        return list(conexion.execute(f"SELECT * FROM {tabla}"))
    finally:
        conexion.close()


def sector_de(entorno: Path, nombre: str) -> str | None:
    conexion = abrir(entorno)
    try:
        fila = conexion.execute(
            "SELECT sector FROM empresas WHERE nombre = ?", (nombre,)
        ).fetchone()
        return None if fila is None else fila["sector"]
    finally:
        conexion.close()


def insertar_empresa(
    entorno: Path,
    nombre: str,
    *,
    web: str | None = None,
    sector: str | None = None,
    descartada: bool = False,
) -> None:
    """Da de alta una empresa con la forma que mira la cola de sectores."""
    conexion = abrir(entorno)
    try:
        conexion.execute(
            "INSERT INTO empresas"
            " (nombre, nombre_normalizado, web, sector, tipo_objetivo, creada_en,"
            "  descartada)"
            " VALUES (?, ?, ?, ?, 'prospeccion', '2026-11-01T00:00:00+00:00', ?)",
            (nombre, nombre.lower(), web, sector, 1 if descartada else 0),
        )
        conexion.commit()
    finally:
        conexion.close()


# --- Camino bueno ------------------------------------------------------------


def test_sectores_rellena_el_sector_y_lo_cuenta(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """S13: el comando rellena la columna y dice cuántas quedaron y qué costó."""
    insertar_empresa(entorno, "Acme", web=web_de("Acme"))

    codigo = cli.main(["sectores"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Acme" in salida
    assert SECTOR in salida
    assert "Rellenados: 1" in salida
    assert "Sin verificar: 0" in salida
    assert "Coste total" in salida
    assert sector_de(entorno, "Acme") == SECTOR
    # El gasto queda registrado, como en el resto de comandos que llaman al modelo.
    ejecuciones = filas(entorno, "ejecuciones")
    assert len(ejecuciones) == 1
    assert ejecuciones[0]["tipo"] == "sector"
    assert ejecuciones[0]["tokens_entrada"] == TOKENS_ENTRADA
    assert (ejecuciones[0]["coste_estimado_eur"] or 0) > 0


def test_el_coste_del_resumen_es_el_de_la_tarifa_del_modelo(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """El coste no se estima a ojo: sale de `config/precios.yaml`."""
    insertar_empresa(entorno, "Acme", web=web_de("Acme"))
    esperado = cargar_precios().coste_eur(MODELO, TOKENS_ENTRADA, TOKENS_SALIDA)

    assert cli.main(["sectores"]) == 0

    assert f"Coste total: {esperado:.6f} EUR" in capsys.readouterr().out


# --- Lo que no se puede verificar -------------------------------------------


def test_una_cita_que_no_esta_en_la_portada_se_dice_y_no_rellena(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sin evidencia no hay dato: el sector se queda vacío y el motivo se imprime."""
    monkeypatch.setattr(
        cli, "cliente_modelo", lambda: ClienteFalso(respuesta(cita=CITA_INVENTADA))
    )
    insertar_empresa(entorno, "Acme", web=web_de("Acme"))

    codigo = cli.main(["sectores"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Sin verificar: 1" in salida
    assert "Rellenados: 0" in salida
    assert "Motivo:" in salida
    assert "cita" in salida
    assert sector_de(entorno, "Acme") is None


# --- La cola -----------------------------------------------------------------


def test_una_empresa_sin_web_no_entra_en_la_cola(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sin web no hay portada que leer: no se gasta ni una llamada."""
    insertar_empresa(entorno, "Sin web")
    insertar_empresa(entorno, "Con web", web=web_de("Con web"))

    codigo = cli.main(["sectores"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Sin web" not in salida
    assert "Con web" in salida
    assert "Rellenados: 1" in salida


def test_una_empresa_descartada_no_entra_en_la_cola(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Una empresa descartada en la web ya se rechazó: no se gasta en ella."""
    insertar_empresa(
        entorno, "Descartada S.L.", web=web_de("Descartada S.L."), descartada=True
    )

    codigo = cli.main(["sectores"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Descartada S.L." not in salida
    assert "Rellenados: 0" in salida
    assert filas(entorno, "ejecuciones") == []


def test_una_empresa_que_ya_tiene_sector_no_se_vuelve_a_pagar(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Completar dos veces no cuesta dos veces: la cola solo mira lo que falta."""
    insertar_empresa(entorno, "Con sector", web=web_de("Con sector"), sector="Industria")

    codigo = cli.main(["sectores"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "No hay ninguna empresa sin sector" in salida
    assert sector_de(entorno, "Con sector") == "Industria"
    assert filas(entorno, "ejecuciones") == []


# --- Tope de la pasada -------------------------------------------------------


def test_el_tope_de_la_pasada_respeta_max_empresas_por_lote_y_dice_cuantas_quedan(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """El tope sale de `presupuesto.max_empresas_por_lote`, no del código."""
    tope = cargar_precios().presupuesto.max_empresas_por_lote
    for numero in range(1, tope + 3):
        nombre = f"Empresa {numero}"
        insertar_empresa(entorno, nombre, web=web_de(nombre))

    codigo = cli.main(["sectores"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert f"Tope de empresas por pasada: {tope}" in salida
    assert "max_empresas_por_lote" in salida
    assert f"Rellenados: {tope}" in salida
    assert "Quedan 2 empresa(s) para otra pasada" in salida
    assert len(filas(entorno, "ejecuciones")) == tope


# --- Sin guardar -------------------------------------------------------------


def test_sin_guardar_no_escribe_nada(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--sin-guardar` no deja rastro: ni sector, ni ejecución, ni interacción."""
    insertar_empresa(entorno, "Acme", web=web_de("Acme"))

    codigo = cli.main(["sectores", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "--sin-guardar" in salida
    # El resumen y el coste se imprimen igual: es lo que se quiere ver antes de
    # gastar de verdad.
    assert "Rellenados: 1" in salida
    assert sector_de(entorno, "Acme") is None
    assert filas(entorno, "ejecuciones") == []
    assert filas(entorno, "interacciones_modelo") == []


# --- Argumentos y ayuda ------------------------------------------------------


@pytest.mark.parametrize(
    "argumentos",
    [["sectores", "--desconocida"], ["sectores", "sobra"]],
)
def test_sectores_con_argumentos_invalidos_devuelve_2(
    entorno: Path, argumentos: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(argumentos) == 2
    assert "Uso: opus-auspex" in capsys.readouterr().err


def test_la_ayuda_menciona_el_comando_sectores_y_su_uso(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["--help"]) == 0

    salida = capsys.readouterr().out
    assert "opus-auspex sectores [--sin-guardar]" in salida
    assert "max_empresas_por_lote" in salida
    # El docstring del módulo es la otra mitad de la documentación del comando.
    assert cli.__doc__ is not None
    assert "`opus-auspex sectores`" in cli.__doc__


# --- S19: la búsqueda cuando la portada no dice el sector --------------------

#: Portada que habla de servicios pero no dice a qué se dedica la empresa: es el
#: caso medido de Seidor, Devoteam, Equafy, PILL.AR, Compworth y 49k.
PORTADA_MUDA = (
    "Descubre nuestros servicios. Acompañamos a las organizaciones en su "
    "transformación con equipos expertos, metodologías probadas y un modelo de "
    "entrega flexible. Habla con nosotros para diseñar el proyecto que "
    "necesitas."
)

#: Texto que `leer_url` devolvería del endpoint HTML del buscador: los extractos
#: de los resultados. Aquí ya viene extraído, porque `leer_url` es un doble.
EXTRACTOS = (
    "Acme | Consultoría de datos. Acme es una consultora de datos e "
    "inteligencia artificial con sede en Sevilla. Ofertas de empleo en Acme."
)
EXTRACTO = (
    "Acme es una consultora de datos e inteligencia artificial con sede en Sevilla"
)
SECTOR_BUSQUEDA = "Consultoría de datos e inteligencia artificial"


class LectorPorUrl:
    """Doble de `leer_url` que devuelve un texto distinto según la URL."""

    def __init__(self, textos: dict[str, str]) -> None:
        self.textos = textos
        self.leidas: list[str] = []

    def __call__(
        self, url: str, *, dominios_empresa: frozenset[str] = frozenset(), **_: Any
    ) -> Lectura:
        self.leidas.append(url)
        return Lectura(
            url=url,
            texto=self.textos[url],
            http_status=200,
            content_type="text/html",
            bytes=len(self.textos[url]),
            desde_cache=False,
        )


class ClienteEnSecuencia:
    """Doble que contesta una respuesta distinta en cada llamada.

    Con S19 una empresa puede gastar dos llamadas: la de la portada (que no dice
    el sector) y la de los extractos (que sí).
    """

    modelo = MODELO
    prompt_sistema = "# Prompt de prueba del sector\n"

    def __init__(self, *contenidos: str) -> None:
        self.contenidos = list(contenidos)
        self.llamadas = 0

    def pedir_turno(self, mensajes: list[dict[str, Any]]) -> Turno:
        self.llamadas += 1
        contenido = self.contenidos[min(self.llamadas - 1, len(self.contenidos) - 1)]
        return Turno(
            contenido=contenido,
            llamadas=(),
            uso=Uso(tokens_entrada=TOKENS_ENTRADA, tokens_salida=TOKENS_SALIDA),
            mensaje={},
        )


def test_la_busqueda_rellena_el_sector_cuando_la_portada_no_lo_dice(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """S19: el comando usa el respaldo y lo cuenta como una búsqueda más."""
    cliente = ClienteEnSecuencia(
        respuesta(sector="No verificado", cita=""),
        respuesta(sector=SECTOR_BUSQUEDA, cita=EXTRACTO),
    )
    monkeypatch.setattr(cli, "cliente_modelo", lambda: cliente)
    monkeypatch.setattr(
        cli.sectores_mod,
        "leer_url",
        LectorPorUrl(
            {
                web_de("Acme"): PORTADA_MUDA,
                cli.sectores_mod.url_busqueda("Acme"): EXTRACTOS,
            }
        ),
    )
    insertar_empresa(entorno, "Acme", web=web_de("Acme"))

    codigo = cli.main(["sectores"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Rellenados: 1" in salida
    assert SECTOR_BUSQUEDA in salida
    assert EXTRACTO in salida
    assert sector_de(entorno, "Acme") == SECTOR_BUSQUEDA
    # La búsqueda es una llamada a herramienta más: se audita con su página.
    ejecucion = filas(entorno, "ejecuciones")[0]
    assert ejecucion["busquedas"] == 1
    assert ejecucion["paginas_leidas"] == 2
    assert cliente.llamadas == 2
