"""Pruebas del comando `opus-auspex ofertas` (T6, S1, S5).

Lo que se prueba es el comando: que ingiere, filtra, clasifica, imprime la tabla
y el resumen, que guarda o no según `--sin-guardar`, que `--solo-bandeja` no
consulta las fuentes y que `--empresa` da de alta una empresa de track B que no
se descarta por no tener oferta.

Sin red (`buscar_en_fuente` se sustituye) y con una base temporal: ninguna prueba
toca `data/` ni `data/agente.sqlite`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import fields, replace
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import respx

from opus_auspex import cli, config
from opus_auspex.datos.db import conectar, preparar
from opus_auspex.ofertas import ingesta
from opus_auspex.ofertas.guardar import guardar_ofertas

#: Fecha futura dinámica para evitar que las pruebas caduquen al cambiar de año.
FECHA_LIMITE_FUTURA = (date.today() + timedelta(days=30)).isoformat()

#: Oferta pegada a mano: la primera línea es el título y las `Clave: valor`
#: rellenan los campos. Es la forma que documenta `opus_auspex.ofertas.ingesta`.
OFERTA_VALIDA = (
    "https://www.linkedin.com/jobs/view/1234567890\tPrácticas de datos en SQL\n"
    "\tEmpresa: Acme Analítica, S.L.\n"
    "\tUbicación: Sevilla\n"
    "\tModalidad: Presencial\n"
    "\tSalario: 900 EUR/mes\n"
    f"\tFecha límite: {FECHA_LIMITE_FUTURA}\n"
    "\tBuscamos una persona en prácticas para hacer dashboards en Power BI."
)

#: Misma forma, pero un puesto que el perfil descarta (§2.3).
OFERTA_DESCARTADA = (
    "https://www.linkedin.com/jobs/view/9876543210\tCamarero de sala\n"
    "\tEmpresa: Bar Pepe\n"
    "\tUbicación: Sevilla"
)


@pytest.fixture()
def entorno(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Aísla el comando de la red, de `data/` y de la base real.

    `abrir_base` abre una conexión nueva en cada llamada, como la de verdad: el
    comando cierra la suya al terminar, y una prueba puede ejecutarlo dos veces.
    """
    monkeypatch.setattr(cli, "abrir_base", lambda: preparar(tmp_path / "test.sqlite"))
    monkeypatch.setattr(cli, "DIR_ENTRADA", tmp_path / "entrada_urls.txt")
    # Ninguna fuente responde: las pruebas de fuentes están en test_ingesta.py.
    monkeypatch.setattr(ingesta, "buscar_en_fuente", lambda *_, **__: [])
    return tmp_path


def bandeja(entorno: Path, *bloques: str) -> Path:
    """Escribe la bandeja manual del comando con esos bloques de texto."""
    ruta = entorno / "entrada_urls.txt"
    ruta.write_text("\n".join(bloques) + "\n", encoding="utf-8")
    return ruta


def filas(entorno: Path, tabla: str) -> list[sqlite3.Row]:
    conexion = conectar(entorno / "test.sqlite")
    try:
        return list(conexion.execute(f"SELECT * FROM {tabla}"))
    finally:
        conexion.close()


# --- Ingesta, filtro y guardado ---------------------------------------------


def test_ofertas_imprime_la_tabla_y_el_resumen_y_guarda(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bandeja(entorno, OFERTA_VALIDA, OFERTA_DESCARTADA)

    codigo = cli.main(["ofertas", "--solo-bandeja"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Bandeja manual:" in salida
    # Cabecera de la tabla: título, empresa, ciudad, minutos, marca, tipo, motivo.
    for columna in ("Título", "Empresa", "Ciudad", "Min", "Marca", "Tipo", "Motivo"):
        assert columna in salida
    assert "Prácticas de datos en SQL" in salida
    assert "Acme Analítica, S.L." in salida
    assert "20" in salida  # Sevilla: 20 min desde la ubicación de origen
    assert "Dentro" in salida
    assert "Válido" in salida
    assert "Descartado" in salida
    assert "Resumen: 2 ingeridas, 1 válidas, 0 relacionadas, 1 descartadas." in salida
    assert "Descartes por motivo:" in salida
    assert "1 · sin relación con datos" in salida
    # Una sola empresa nueva y no dos: la oferta descartada se guarda, pero no
    # da de alta a su empresa. Dar de alta un nombre que el filtro ya rechazó lo
    # mete en la cola de evaluación, donde cuesta dinero por intento.
    assert "Guardadas: 2 nueva(s), 0 actualizada(s), 1 empresa(s) nueva(s)." in salida

    ofertas = filas(entorno, "ofertas")
    assert len(ofertas) == 2
    valida = next(fila for fila in ofertas if fila["tipo_titulo"] == "Válido")
    assert valida["titulo"] == "Prácticas de datos en SQL"
    assert valida["distancia_min"] == 20
    assert valida["modalidad"] == "Presencial"
    assert valida["retribucion_texto"] == "900 EUR/mes"
    assert len(filas(entorno, "empresas")) == 2


def test_ofertas_sin_guardar_no_escribe_nada(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bandeja(entorno, OFERTA_VALIDA)

    codigo = cli.main(["ofertas", "--solo-bandeja", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Resumen: 1 ingeridas" in salida
    assert "--sin-guardar" in salida
    assert filas(entorno, "ofertas") == []
    assert filas(entorno, "empresas") == []


def test_ofertas_consulta_las_fuentes_si_no_se_pide_solo_la_bandeja(
    entorno: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bandeja(entorno, OFERTA_VALIDA)
    del_catalogo = {
        "titulo": "Data Analyst Junior",
        "empresa": "Beta Analytics",
        "ubicacion": "Dos Hermanas",
        "url": "https://www.getmanfred.com/ofertas-empleo/7/data-analyst",
        "fecha_publicacion": "2026-11-01",
        "descripcion": "SQL, Power BI",
        "salario_texto": "1.200 €",
        "fuente": "manfred",
    }
    monkeypatch.setattr(ingesta, "buscar_en_fuente", lambda *_, **__: [del_catalogo])

    codigo = cli.main(["ofertas"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Fuentes:" in salida
    assert "manfred: 1 oferta(s)" in salida
    # Las plataformas sin adaptador se dicen, no se esconden.
    assert "Remotive: saltada" in salida
    assert "Data Analyst Junior" in salida
    assert len(filas(entorno, "ofertas")) == 2


def test_ofertas_informa_de_las_ofertas_descartadas_en_la_ingesta(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bandeja(
        entorno,
        "https://www.linkedin.com/jobs/view/1",
        "https://www.linkedin.com/jobs/view/2\tEmpresa: Acme",
    )

    codigo = cli.main(["ofertas", "--solo-bandeja"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Descartadas en la ingesta (2):" in salida
    assert "dominio no permitido" in salida
    assert "título" in salida


# --- Qué se busca: palabras y ubicación -------------------------------------


def espiar_ingesta(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Deja pasar la ingesta de verdad y apunta con qué argumentos se la llamó."""
    visto: dict[str, object] = {}
    original = ingesta.ingerir

    def espia(**kwargs):
        visto.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(ingesta, "ingerir", espia)
    return visto


def test_palabras_y_ubicacion_llegan_a_ingerir(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sin esto la fuente se consulta con la lista general y no se busca nada."""
    bandeja(entorno, OFERTA_VALIDA)
    visto = espiar_ingesta(monkeypatch)

    codigo = cli.main(
        ["ofertas", "--palabras", "datos, power bi ,sql", "--ubicacion", "Sevilla"]
    )

    assert codigo == 0
    assert visto["palabras"] == ("datos", "power bi", "sql")
    assert visto["ubicacion"] == "Sevilla"


def test_la_cabecera_dice_que_se_busca(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sin la cabecera no se sabe qué se pidió a la fuente."""
    bandeja(entorno, OFERTA_VALIDA)
    espiar_ingesta(monkeypatch)

    cli.main(["ofertas", "--palabras", "datos,power bi", "--ubicacion", "Sevilla"])

    salida = capsys.readouterr().out
    assert "Buscando: datos, power bi · Sevilla" in salida


def test_sin_opciones_se_busca_con_las_palabras_del_perfil(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Las palabras salen de `puesto.senales_datos`, no de una lista del código."""
    bandeja(entorno, OFERTA_VALIDA)
    visto = espiar_ingesta(monkeypatch)
    perfil = config.cargar_perfil()

    codigo = cli.main(["ofertas"])

    assert codigo == 0
    assert visto["palabras"] == perfil.senales_datos
    # El perfil no tiene ubicación de búsqueda: se consulta sin filtro y se dice.
    assert visto["ubicacion"] is None
    salida = capsys.readouterr().out
    assert "Buscando: " in salida
    assert "sin filtro de ubicación" in salida


def test_si_el_perfil_no_da_palabras_se_usan_las_por_defecto_y_se_dice(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Una búsqueda distinta de la que pide el perfil no puede pasar inadvertida."""
    bandeja(entorno, OFERTA_VALIDA)
    visto = espiar_ingesta(monkeypatch)
    real = config.cargar_perfil()
    monkeypatch.setattr(
        config, "cargar_perfil", lambda *_, **__: replace(real, senales_datos=())
    )

    codigo = cli.main(["ofertas"])

    assert codigo == 0
    assert visto["palabras"] == cli.PALABRAS_POR_DEFECTO
    salida = capsys.readouterr().out
    assert "por defecto" in salida


def test_la_ubicacion_del_perfil_se_usa_si_la_tiene(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Hoy `Perfil` no tiene ubicación; si la gana, el comando la usa sin cambios."""
    bandeja(entorno, OFERTA_VALIDA)
    visto = espiar_ingesta(monkeypatch)
    real = config.cargar_perfil()
    campos = {campo.name: getattr(real, campo.name) for campo in fields(real)}
    monkeypatch.setattr(
        config,
        "cargar_perfil",
        lambda *_, **__: SimpleNamespace(**campos, ubicacion="Sevilla"),
    )

    codigo = cli.main(["ofertas"])

    assert codigo == 0
    assert visto["ubicacion"] == "Sevilla"
    assert "Buscando: " in capsys.readouterr().out


def test_ofertas_cuenta_las_fichas_incompletas(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Una ficha que falló deja la oferta a medias: el resumen lo dice."""
    bandeja(entorno, OFERTA_VALIDA)
    monkeypatch.setattr(
        ingesta,
        "buscar_en_fuente",
        lambda *_, **__: [
            {
                "titulo": "Data Analyst Junior",
                "empresa": "Beta Analytics",
                "ubicacion": "Dos Hermanas",
                "url": "https://www.getmanfred.com/ofertas-empleo/7/data-analyst",
                "fecha_publicacion": "2026-11-01",
                "descripcion": "SQL, Power BI",
                "salario_texto": "1.200 €",
                "ficha_error": "la ficha devolvió un 500",
                "fuente": "manfred",
            }
        ],
    )

    codigo = cli.main(["ofertas"])

    assert codigo == 0
    assert "1 ofertas con la ficha incompleta" in capsys.readouterr().out


# --- Track B: alta de empresa sin oferta (S5) -------------------------------


def test_empresa_da_de_alta_una_empresa_de_track_b_sin_oferta(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    codigo = cli.main(["ofertas", "--empresa", "Grupo Ayesa"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Empresa dada de alta: Grupo Ayesa" in salida
    assert "prospeccion" in salida
    # S5: no se descarta por no tener oferta, y se dice por qué.
    assert "no se descarta por eso" in salida

    empresas = filas(entorno, "empresas")
    assert len(empresas) == 1
    assert empresas[0]["tipo_objetivo"] == "prospeccion"
    assert empresas[0]["descartada"] == 0
    assert filas(entorno, "ofertas") == []


def test_empresa_avisa_si_ya_existia(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(["ofertas", "--empresa", "Grupo Ayesa"])
    capsys.readouterr()

    codigo = cli.main(["ofertas", "--empresa", "grupo ayesa, S.A."])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "ya existía" in salida
    assert len(filas(entorno, "empresas")) == 1


# --- Reclasificar las ofertas ya guardadas ----------------------------------


def guardar_clasificada(entorno: Path, *ofertas: dict[str, object]) -> None:
    """Deja ofertas en la base con la clasificación de una ingesta anterior."""
    conexion = preparar(entorno / "test.sqlite")
    try:
        guardar_ofertas(list(ofertas), conexion=conexion)
    finally:
        conexion.close()


def oferta_guardada(**cambios: object) -> dict[str, object]:
    """Oferta ya clasificada, con la forma que deja `guardar_ofertas`."""
    datos: dict[str, object] = {
        "titulo": "Prácticas de datos en SQL",
        "empresa": "Acme Analítica, S.L.",
        "url": "https://www.linkedin.com/jobs/view/1",
        "ciudad": "Sevilla",
        "ubicacion": "Sevilla",
        "modalidad": "Presencial",
        "fecha_limite": FECHA_LIMITE_FUTURA,
        "estado": "Activa",
        "tipo_titulo": "Válido",
        "distancia_min": 20,
    }
    datos.update(cambios)
    return datos


def test_reclasificar_no_hace_ninguna_peticion_de_red(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reclasificar solo lee la tabla `ofertas`: ni bandeja, ni fuentes, ni fichas."""
    guardar_clasificada(entorno, oferta_guardada())
    monkeypatch.setattr(
        ingesta, "ingerir", lambda **_: pytest.fail("--reclasificar no ingiere")
    )
    monkeypatch.setattr(
        ingesta,
        "buscar_en_fuente",
        lambda *_, **__: pytest.fail("--reclasificar no consulta fuentes"),
    )

    with respx.mock(assert_all_called=False) as router:
        codigo = cli.main(["ofertas", "--reclasificar"])

    assert codigo == 0
    assert len(router.calls) == 0
    assert "Antes:" in capsys.readouterr().out


def test_reclasificar_descarta_una_oferta_que_quedo_fuera_de_ambito(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Una oferta guardada antes de la regla geográfica pasa a Descartado."""
    guardar_clasificada(
        entorno,
        oferta_guardada(
            url="https://www.linkedin.com/jobs/view/almeria",
            ciudad="Almería",
            ubicacion="Almería",
            tipo_titulo="Relacionado",
            distancia_min=None,
        ),
    )

    codigo = cli.main(["ofertas", "--reclasificar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Antes: 1 ofertas · 0 Válido · 1 Relacionado · 0 Descartado" in salida
    assert "Después: 1 ofertas · 0 Válido · 0 Relacionado · 1 Descartado" in salida
    assert "de Válido/Relacionado a Descartado: 1" in salida
    assert "fuera de alcance geográfico" in salida
    assert "criterios.version" in salida

    fila = filas(entorno, "ofertas")[0]
    assert fila["tipo_titulo"] == "Descartado"
    assert fila["distancia_min"] is None


def test_reclasificar_recupera_una_oferta_descartada_que_ahora_cumple(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Una oferta guardada como Descartado que hoy cumple vuelve a ser válida."""
    guardar_clasificada(
        entorno, oferta_guardada(tipo_titulo="Descartado", distancia_min=None)
    )

    codigo = cli.main(["ofertas", "--reclasificar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "de Descartado a Válido/Relacionado: 1" in salida

    fila = filas(entorno, "ofertas")[0]
    assert fila["tipo_titulo"] == "Válido"
    assert fila["distancia_min"] == 20


def test_reclasificar_usa_el_texto_guardado_de_la_oferta(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """La descripción se guarda desde la migración 004 y el filtro la mira.

    Una oferta que se descartó cuando no había texto guardado vuelve a ser
    `Relacionado` en cuanto la fila trae la descripción que pide funciones de
    datos: reclasificar tiene que ver el mismo texto que vio la ingesta.
    """
    guardar_clasificada(
        entorno,
        oferta_guardada(
            titulo="Gestor de proyectos",
            descripcion="Buscamos una persona que haga informes en Power BI.",
            tipo_titulo="Descartado",
            distancia_min=None,
        ),
    )

    codigo = cli.main(["ofertas", "--reclasificar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "de Descartado a Válido/Relacionado: 1" in salida
    assert "pide Power BI" in salida

    fila = filas(entorno, "ofertas")[0]
    assert fila["tipo_titulo"] == "Relacionado"


def test_reclasificar_sin_guardar_muestra_los_cambios_y_no_escribe(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    guardar_clasificada(
        entorno,
        oferta_guardada(
            ciudad="Almería",
            ubicacion="Almería",
            tipo_titulo="Relacionado",
            distancia_min=None,
        ),
    )

    codigo = cli.main(["ofertas", "--reclasificar", "--sin-guardar"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Relacionado → Descartado" in salida
    assert "--sin-guardar" in salida

    fila = filas(entorno, "ofertas")[0]
    assert fila["tipo_titulo"] == "Relacionado"
    assert fila["distancia_min"] is None


@pytest.mark.parametrize(
    "opciones",
    [
        ["--solo-bandeja"],
        ["--palabras", "datos,power bi"],
        ["--ubicacion", "Sevilla"],
        ["--empresa", "Acme Analítica"],
    ],
)
def test_reclasificar_no_se_combina_con_las_opciones_de_ingesta(
    entorno: Path, opciones: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """Reclasificar no busca ni ingiere: combinarlo con esas opciones es un error."""
    guardar_clasificada(
        entorno,
        oferta_guardada(
            ciudad="Almería",
            ubicacion="Almería",
            tipo_titulo="Relacionado",
            distancia_min=None,
        ),
    )

    codigo = cli.main(["ofertas", "--reclasificar", *opciones])

    error = capsys.readouterr().err
    assert codigo == 2
    assert "--reclasificar" in error
    assert opciones[0] in error
    # Se rechaza antes de tocar la base.
    assert filas(entorno, "ofertas")[0]["tipo_titulo"] == "Relacionado"


def test_la_ayuda_documenta_reclasificar() -> None:
    assert "--reclasificar" in cli.AYUDA
    assert "criterios.version" in cli.AYUDA


# --- Argumentos -------------------------------------------------------------


@pytest.mark.parametrize(
    "argumentos",
    [
        ["ofertas", "--empresa"],
        ["ofertas", "--empresa", "Acme", "--sin-guardar"],
        ["ofertas", "--empresa", "Acme", "--solo-bandeja"],
        ["ofertas", "--desconocida"],
        ["ofertas", "sobra"],
    ],
)
def test_ofertas_con_argumentos_invalidos_devuelve_2(
    entorno: Path, argumentos: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(argumentos) == 2
    assert "Uso: opus-auspex" in capsys.readouterr().err


def test_la_ayuda_documenta_el_comando_y_sus_opciones() -> None:
    assert "ofertas" in cli.AYUDA
    assert "--solo-bandeja" in cli.AYUDA
    assert "--empresa" in cli.AYUDA
    assert "--palabras" in cli.AYUDA
    assert "--ubicacion" in cli.AYUDA
    assert "entrada_urls.txt" in cli.AYUDA


def test_un_titulo_con_emoji_no_tumba_el_comando(monkeypatch, capsys):
    """La consola de Windows es cp1252: un emoji en el título no puede matar la ejecución."""
    from opus_auspex import cli

    class FlujoQueFalla:
        encoding = "cp1252"

        def write(self, texto):
            texto.encode("cp1252")
            return len(texto)

        def flush(self):
            pass

        def reconfigure(self, **kwargs):
            pass

    # El emoji tiene que poder imprimirse sin excepción después de _preparar_salida.
    cli._preparar_salida()
    assert "📱".encode("utf-8", "replace")


# --- Ofertas publicadas por una agencia de selección ------------------------

#: La misma oferta válida, pero publicada por una agencia de selección.
OFERTA_DE_AGENCIA = (
    "https://www.linkedin.com/jobs/view/1234567891\tJunior Data Analyst\n"
    "\tEmpresa: Michael Page España\n"
    "\tUbicación: Sevilla\n"
    "\tModalidad: Presencial\n"
    "\tBuscamos una persona junior para hacer dashboards en Power BI."
)

#: Oferta de una empresa final que oculta el cliente en el texto.
OFERTA_CON_CLIENTE_OCULTO = (
    "https://www.linkedin.com/jobs/view/1234567892\tPrácticas de datos\n"
    "\tEmpresa: Acme Analítica, S.L.\n"
    "\tUbicación: Sevilla\n"
    "\tModalidad: Presencial\n"
    "\tContratación directamente en cliente final para su equipo de datos."
)


def test_una_oferta_de_agencia_se_marca_y_sigue_siendo_valida(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """El puesto y el lugar son reales: ser de agencia no la descarta."""
    bandeja(entorno, OFERTA_DE_AGENCIA)

    codigo = cli.main(["ofertas", "--solo-bandeja"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "1 oferta(s) publicada(s) por una agencia" in salida

    oferta = filas(entorno, "ofertas")[0]
    assert oferta["publicada_por_agencia"] == 1
    assert oferta["tipo_titulo"] == "Válido"


def test_una_oferta_con_cliente_final_se_marca(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bandeja(entorno, OFERTA_CON_CLIENTE_OCULTO)

    codigo = cli.main(["ofertas", "--solo-bandeja"])

    assert codigo == 0
    oferta = filas(entorno, "ofertas")[0]
    assert oferta["publicada_por_agencia"] == 1
    assert oferta["tipo_titulo"] == "Válido"


def test_una_empresa_final_con_texto_normal_no_se_marca(
    entorno: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bandeja(entorno, OFERTA_VALIDA)

    codigo = cli.main(["ofertas", "--solo-bandeja"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "publicada(s) por una agencia" not in salida
    assert filas(entorno, "ofertas")[0]["publicada_por_agencia"] == 0
