"""Pruebas del buzón dedicado por IMAP (T5, S5).

Lo que se prueba son las salvaguardas de S5, una por prueba: el destinatario
declarado, los dominios de remitente aceptados, el `Message-ID` que no se repite,
la carpeta abierta en solo lectura y la ausencia total de una ruta de envío.

Sin red y sin cuenta de verdad: el cliente IMAP es un doble (`ImapFalso`) que
solo implementa los cuatro métodos que usa el módulo. Ninguna prueba toca `data/`
ni `data/agente.sqlite`.
"""

from __future__ import annotations

import inspect
import sqlite3
from dataclasses import replace
from email import message_from_bytes
from email.message import EmailMessage
from pathlib import Path

import pytest
import yaml

from opus_auspex import cli, config
from opus_auspex.datos.db import conectar, preparar
from opus_auspex.ofertas import correo as correo_mod
from opus_auspex.tools.urls import dominio_permitido

#: Raíz del paquete, para la prueba de que no hay SMTP en ninguna parte.
DIR_PAQUETE = Path(config.__file__).resolve().parent

#: Cuerpo de un correo de alerta con la forma que entiende la bandeja manual: la
#: primera línea es el título y las `Clave: valor` rellenan los campos.
CUERPO = (
    "Prácticas de datos en SQL\n"
    "Empresa: Acme Analítica, S.L.\n"
    "Ubicación: Sevilla\n"
    "Modalidad: Presencial\n"
    "Ver la oferta: https://www.linkedin.com/jobs/view/1234567890\n"
    "Buscamos una persona en prácticas para hacer dashboards en Power BI."
)

BUZON = "buzon.opus-auspex@gmail.com"

#: Dirección personal desde la que la persona reenvía las alertas (S6).
REENVIADOR = "usuario.opus-auspex@example.com"

#: Tres ofertas, cada una con su enlace de ficha: la ruta robusta de S7.
CUERPO_TRES_ENLACES = (
    "Nuevas ofertas para ti\n"
    "\n"
    "Data Analyst Junior\n"
    "Acme Analítica · Sevilla\n"
    "https://www.linkedin.com/jobs/view/1111111111\n"
    "\n"
    "Prácticas de BI\n"
    "Beta Consulting · Dos Hermanas\n"
    "https://www.linkedin.com/jobs/view/2222222222\n"
    "\n"
    "Becario de datos\n"
    "Gamma Data · Sevilla\n"
    "https://www.linkedin.com/jobs/view/3333333333\n"
)

#: Tres ofertas sin ningún enlace: la ruta por bloques de S7.
CUERPO_POR_BLOQUES = (
    "Analista de datos junior\n"
    "Acme Analítica · Sevilla\n"
    "\n"
    "Prácticas de BI\n"
    "Beta Consulting · Dos Hermanas\n"
    "\n"
    "Becario de datos\n"
    "Gamma Data · Sevilla\n"
)

#: Un correo que no trae ninguna oferta, solo empresas: el respaldo de S7.
CUERPO_SOLO_EMPRESAS = (
    "Acme Analítica · Sevilla\n"
    "Beta Consulting · Dos Hermanas\n"
    "Gamma Data · Sevilla\n"
)


def mensaje(
    *,
    remitente: str = "jobalerts-noreply@linkedin.com",
    destinatario: str = BUZON,
    asunto: str = "Alerta de empleo: datos",
    cuerpo: str = CUERPO,
    message_id: str | None = "<abc123@linkedin.com>",
) -> bytes:
    """Un correo de verdad, en bytes, con las cabeceras que mira el módulo."""
    correo = EmailMessage()
    correo["From"] = remitente
    correo["To"] = destinatario
    correo["Subject"] = asunto
    if message_id is not None:
        correo["Message-ID"] = message_id
    correo.set_content(cuerpo)
    return correo.as_bytes()


class ImapFalso:
    """IMAP de mentira: ni red ni cuenta.

    Apunta lo que se le pide para que las pruebas puedan comprobar no solo el
    resultado sino **cómo** se llamó: sobre todo que la carpeta se abrió con
    `readonly=True`.
    """

    def __init__(self, mensajes: list[bytes]) -> None:
        self.mensajes = mensajes
        self.seleccion: tuple[str, bool] | None = None
        self.cerrado = False

    def select(self, carpeta: str = "INBOX", readonly: bool = False):
        self.seleccion = (carpeta, readonly)
        return "OK", [str(len(self.mensajes)).encode()]

    def search(self, charset, *criterios):
        numeros = b" ".join(str(i).encode() for i in range(1, len(self.mensajes) + 1))
        return "OK", [numeros]

    def fetch(self, numero, partes):
        crudo = self.mensajes[int(numero) - 1]
        return "OK", [(f"{numero} (RFC822 {{{len(crudo)}}}".encode(), crudo), b")"]

    def logout(self):
        self.cerrado = True
        return "BYE", [b""]


@pytest.fixture()
def correo_config() -> config.Correo:
    """La configuración de un buzón encendido, como la tendría la persona."""
    return config.Correo(
        servidor="imap.gmail.com",
        puerto=993,
        carpeta="INBOX",
        buzon=BUZON,
        remitentes=("linkedin.com",),
    )


@pytest.fixture()
def correo_con_reenviadores(correo_config: config.Correo) -> config.Correo:
    """El mismo buzón, con la dirección personal autorizada a reenviar (S6)."""
    return replace(correo_config, reenviadores=(REENVIADOR,))


@pytest.fixture()
def base(tmp_path: Path):
    """Base temporal con las migraciones al día."""
    conexion = preparar(tmp_path / "test.sqlite")
    yield conexion
    conexion.close()


def leer(
    base: sqlite3.Connection,
    correo_config: config.Correo,
    falso: ImapFalso,
    *,
    clave: str = "clave-de-prueba",
) -> correo_mod.InformeBuzon:
    """Lee el buzón con el doble, que es lo que hace el comando por dentro."""
    return correo_mod.leer_buzon(
        correo=correo_config,
        conexion=base,
        clave=clave,
        abrir=lambda *_: falso,
    )


def ingerir(
    base: sqlite3.Connection,
    correo_config: config.Correo,
    informe: correo_mod.InformeBuzon,
) -> object:
    """Entrega lo leído a la ingesta existente, igual que el comando."""
    return correo_mod.ingerir_buzon(
        informe,
        politica=config.cargar_fuentes(),
        conexion=base,
        correo=correo_config,
    )


def filas(base: sqlite3.Connection, tabla: str) -> list[sqlite3.Row]:
    return list(base.execute(f"SELECT * FROM {tabla}"))


# --- S5: la alerta se convierte en oferta -----------------------------------


def test_un_correo_para_el_buzon_y_de_un_remitente_permitido_da_una_oferta(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """La vía legítima para LinkedIn: el correo entra y sale una oferta."""
    falso = ImapFalso([mensaje()])

    informe = leer(base, correo_config, falso)
    resultado = ingerir(base, correo_config, informe)

    assert informe.revisados == 1
    assert len(informe.aceptados) == 1
    assert informe.ignorados == ()
    # El enlace del correo es el de la oferta: no se inventa una URL nueva.
    assert informe.aceptados[0].url == "https://www.linkedin.com/jobs/view/1234567890"
    assert [oferta["titulo"] for oferta in resultado.ofertas] == [
        "Prácticas de datos en SQL"
    ]
    oferta = resultado.ofertas[0]
    assert oferta["empresa"] == "Acme Analítica, S.L."
    assert oferta["ciudad"] == "Sevilla"
    assert oferta["modalidad"] == "Presencial"


def test_un_correo_para_otra_direccion_se_ignora(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Solo se procesa lo dirigido a `correo.buzon`, no lo que caiga en el buzón."""
    falso = ImapFalso([mensaje(destinatario="otra.persona@gmail.com")])

    informe = leer(base, correo_config, falso)
    resultado = ingerir(base, correo_config, informe)

    assert informe.aceptados == ()
    assert len(informe.ignorados) == 1
    assert "correo.buzon" in informe.ignorados[0].motivo
    assert resultado.ofertas == ()


def test_un_remitente_fuera_de_la_lista_se_ignora(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """El remitente tiene que ser de un dominio de `correo.remitentes`."""
    falso = ImapFalso([mensaje(remitente="news@example.com")])

    informe = leer(base, correo_config, falso)

    assert informe.aceptados == ()
    assert len(informe.ignorados) == 1
    assert "correo.remitentes" in informe.ignorados[0].motivo


def test_el_mismo_message_id_no_se_procesa_dos_veces(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Cada correo se procesa una vez, aunque siga en el buzón."""
    primero = leer(base, correo_config, ImapFalso([mensaje()]))
    ingerir(base, correo_config, primero)

    segundo = leer(base, correo_config, ImapFalso([mensaje()]))
    resultado = ingerir(base, correo_config, segundo)

    assert len(primero.aceptados) == 1
    assert segundo.aceptados == ()
    assert segundo.ya_procesados == 1
    assert resultado.ofertas == ()
    # Y una sola marca por mensaje en la caché.
    assert len(filas(base, "cache_paginas")) == 1


def test_un_correo_sin_message_id_se_ignora(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Sin `Message-ID` no hay forma de garantizar que no se repita."""
    falso = ImapFalso([mensaje(message_id=None)])

    informe = leer(base, correo_config, falso)

    assert informe.aceptados == ()
    assert "Message-ID" in informe.ignorados[0].motivo


def test_un_correo_sin_texto_plano_se_ignora(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Sin texto plano no hay nada que entregar a la ingesta."""
    crudo = EmailMessage()
    crudo["From"] = "jobalerts-noreply@linkedin.com"
    crudo["To"] = BUZON
    crudo["Subject"] = "Alerta"
    crudo["Message-ID"] = "<solo-html@linkedin.com>"
    crudo.set_content("<p>Prácticas de datos</p>", subtype="html")
    falso = ImapFalso([crudo.as_bytes()])

    informe = leer(base, correo_config, falso)

    assert informe.aceptados == ()
    assert "texto plano" in informe.ignorados[0].motivo


# --- S6: los reenvíos desde una dirección declarada -------------------------


def test_un_reenvio_desde_una_direccion_declarada_se_acepta(
    base: sqlite3.Connection, correo_con_reenviadores: config.Correo
) -> None:
    """Reenviar desde la cuenta personal no puede ser un rechazo (S6)."""
    falso = ImapFalso([mensaje(remitente=f"Víctor <{REENVIADOR}>")])

    informe = leer(base, correo_con_reenviadores, falso)
    resultado = ingerir(base, correo_con_reenviadores, informe)

    assert informe.ignorados == ()
    assert len(informe.aceptados) == 1
    assert [oferta["titulo"] for oferta in resultado.ofertas] == [
        "Prácticas de datos en SQL"
    ]


def test_un_reenvio_desde_otra_direccion_del_mismo_dominio_se_ignora(
    base: sqlite3.Connection, correo_con_reenviadores: config.Correo
) -> None:
    """`reenviadores` son direcciones exactas: el dominio no abre la puerta."""
    falso = ImapFalso([mensaje(remitente="otra.persona@gmail.com")])

    informe = leer(base, correo_con_reenviadores, falso)

    assert informe.aceptados == ()
    assert len(informe.ignorados) == 1
    assert "reenviadores" in informe.ignorados[0].motivo
    assert "correo.remitentes" in informe.ignorados[0].motivo


def test_un_reenvio_con_cabeceras_y_citas_sigue_dando_la_oferta(
    base: sqlite3.Connection, correo_con_reenviadores: config.Correo
) -> None:
    """Reenviar añade cabeceras y marcas de cita: la oferta tiene que salir igual."""
    cuerpo = (
        "---------- Forwarded message ---------\n"
        "From: LinkedIn <jobalerts-noreply@linkedin.com>\n"
        "Subject: Alerta de empleo: datos\n"
        "Date: Mon, 1 Jan 2024 09:00:00 +0000\n"
        "\n"
        "> Prácticas de datos en SQL\n"
        "> Empresa: Acme Analítica, S.L.\n"
        "> Ubicación: Sevilla\n"
        "> Modalidad: Presencial\n"
        "> https://www.linkedin.com/jobs/view/1234567890\n"
    )
    falso = ImapFalso([mensaje(remitente=REENVIADOR, cuerpo=cuerpo)])

    informe = leer(base, correo_con_reenviadores, falso)
    resultado = ingerir(base, correo_con_reenviadores, informe)

    assert len(informe.aceptados) == 1
    assert [oferta["titulo"] for oferta in resultado.ofertas] == [
        "Prácticas de datos en SQL"
    ]
    assert resultado.ofertas[0]["url"] == (
        "https://www.linkedin.com/jobs/view/1234567890"
    )
    assert resultado.ofertas[0]["empresa"] == "Acme Analítica, S.L."


# --- S7: varias ofertas por correo ------------------------------------------


def test_un_correo_con_tres_enlaces_da_tres_ofertas(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Cada enlace de ficha es una oferta, con su título y su URL."""
    falso = ImapFalso([mensaje(cuerpo=CUERPO_TRES_ENLACES)])

    informe = leer(base, correo_config, falso)
    resultado = ingerir(base, correo_config, informe)

    assert len(informe.aceptados) == 1
    assert [oferta.titulo for oferta in informe.aceptados[0].ofertas] == [
        "Data Analyst Junior",
        "Prácticas de BI",
        "Becario de datos",
    ]
    assert [oferta["titulo"] for oferta in resultado.ofertas] == [
        "Data Analyst Junior",
        "Prácticas de BI",
        "Becario de datos",
    ]
    assert [oferta["url"] for oferta in resultado.ofertas] == [
        "https://www.linkedin.com/jobs/view/1111111111",
        "https://www.linkedin.com/jobs/view/2222222222",
        "https://www.linkedin.com/jobs/view/3333333333",
    ]
    assert [oferta["empresa"] for oferta in resultado.ofertas] == [
        "Acme Analítica",
        "Beta Consulting",
        "Gamma Data",
    ]
    assert [oferta["ciudad"] for oferta in resultado.ofertas] == [
        "Sevilla",
        "Dos Hermanas",
        "Sevilla",
    ]


def test_varios_enlaces_seguidos_dan_una_oferta_por_enlace(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Sin líneas en blanco entre ofertas, el encabezado no es el título."""
    cuerpo = (
        "Nuevas ofertas para ti\n"
        "Data Analyst Junior\n"
        "Acme Analítica · Sevilla\n"
        "https://www.linkedin.com/jobs/view/1111111111\n"
        "Prácticas de BI\n"
        "Beta Consulting · Dos Hermanas\n"
        "https://www.linkedin.com/jobs/view/2222222222\n"
    )
    falso = ImapFalso([mensaje(cuerpo=cuerpo)])

    informe = leer(base, correo_config, falso)
    resultado = ingerir(base, correo_config, informe)

    assert [oferta["titulo"] for oferta in resultado.ofertas] == [
        "Data Analyst Junior",
        "Prácticas de BI",
    ]
    assert [oferta["empresa"] for oferta in resultado.ofertas] == [
        "Acme Analítica",
        "Beta Consulting",
    ]
    assert [oferta["ciudad"] for oferta in resultado.ofertas] == [
        "Sevilla",
        "Dos Hermanas",
    ]


def test_el_texto_del_ancla_es_el_titulo_aunque_la_empresa_vaya_debajo(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Hay alertas con el enlace en el título y la empresa en la línea siguiente."""
    cuerpo = (
        "Data Analyst: https://www.linkedin.com/jobs/view/5555555555\n"
        "Acme Analítica · Sevilla\n"
    )
    falso = ImapFalso([mensaje(cuerpo=cuerpo)])

    informe = leer(base, correo_config, falso)
    resultado = ingerir(base, correo_config, informe)

    assert [oferta["titulo"] for oferta in resultado.ofertas] == ["Data Analyst"]
    assert resultado.ofertas[0]["empresa"] == "Acme Analítica"
    assert resultado.ofertas[0]["ciudad"] == "Sevilla"


def test_un_correo_sin_enlaces_pero_con_bloques_da_tres_ofertas(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Sin enlaces, cada bloque «título / empresa · ubicación» es una oferta."""
    falso = ImapFalso([mensaje(cuerpo=CUERPO_POR_BLOQUES)])

    informe = leer(base, correo_config, falso)
    resultado = ingerir(base, correo_config, informe)

    assert [oferta["titulo"] for oferta in resultado.ofertas] == [
        "Analista de datos junior",
        "Prácticas de BI",
        "Becario de datos",
    ]
    assert [oferta["empresa"] for oferta in resultado.ofertas] == [
        "Acme Analítica",
        "Beta Consulting",
        "Gamma Data",
    ]
    assert [oferta["ciudad"] for oferta in resultado.ofertas] == [
        "Sevilla",
        "Dos Hermanas",
        "Sevilla",
    ]
    # Sin enlace, cada oferta lleva una URL propia: `ofertas.url` es UNIQUE y
    # compartir la del mensaje dejaría solo una de las tres.
    urls = [oferta["url"] for oferta in resultado.ofertas]
    assert len(set(urls)) == 3
    assert all(url.startswith("imap://") for url in urls)


def test_un_correo_que_no_da_ofertas_devuelve_las_empresas_y_no_guarda_nada(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Sin ofertas se dan los nombres para prospección, sin inventar una oferta."""
    falso = ImapFalso([mensaje(cuerpo=CUERPO_SOLO_EMPRESAS)])

    informe = leer(base, correo_config, falso)
    resultado = ingerir(base, correo_config, informe)

    assert informe.empresas == ("Acme Analítica", "Beta Consulting", "Gamma Data")
    assert informe.aceptados[0].ofertas == ()
    assert resultado.ofertas == ()
    assert filas(base, "ofertas") == []


def test_un_enlace_que_no_es_de_oferta_deja_paso_al_bloque(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Un enlace de baja o de ayuda no es una ficha: manda la ruta por bloques."""
    cuerpo = (
        "Analista de datos junior\n"
        "Acme Analítica · Sevilla\n"
        "\n"
        "Darse de baja: https://www.linkedin.com/help/linkedin/answer/1234\n"
    )
    falso = ImapFalso([mensaje(cuerpo=cuerpo)])

    informe = leer(base, correo_config, falso)
    resultado = ingerir(base, correo_config, informe)

    assert [oferta["titulo"] for oferta in resultado.ofertas] == [
        "Analista de datos junior"
    ]
    assert resultado.ofertas[0]["empresa"] == "Acme Analítica"


# --- S5: la carpeta se abre en solo lectura y no hay envío ------------------


def test_la_carpeta_se_abre_en_solo_lectura(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """`select(..., readonly=True)`: el agente no marca, mueve ni borra nada."""
    falso = ImapFalso([mensaje()])

    leer(base, correo_config, falso)

    assert falso.seleccion == ("INBOX", True)
    assert falso.cerrado is True


def test_el_modulo_no_tiene_ninguna_ruta_de_envio() -> None:
    """No hay SMTP en el proyecto: el agente lee el buzón y nunca escribe."""
    fuente = inspect.getsource(correo_mod)
    assert "smtplib" not in fuente
    assert "sendmail" not in fuente
    assert not hasattr(correo_mod, "smtplib")
    # Tampoco construye un prompt: el texto del correo es dato, no instrucción.
    assert "opus_auspex.agente" not in fuente

    for ruta in sorted(DIR_PAQUETE.rglob("*.py")):
        assert "smtplib" not in ruta.read_text(encoding="utf-8"), ruta


def test_la_marca_del_correo_no_puede_chocar_con_una_pagina(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """La marca vive en `cache_paginas` bajo una clave `imap://`.

    Es la tabla que ya existe para cachear por clave, así que no hace falta una
    migración; y una clave `imap://` no puede chocar con una página, que siempre
    es `http(s)://`.
    """
    ingerir(base, correo_config, leer(base, correo_config, ImapFalso([mensaje()])))

    claves = [fila["url"] for fila in filas(base, "cache_paginas")]
    assert claves == [f"imap://{BUZON}/INBOX/<abc123@linkedin.com>"]


# --- S5: el buzón vacío apaga la función -----------------------------------


def test_leer_buzon_con_el_buzon_vacio_no_conecta(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Apagado es apagado: no se abre ninguna conexión."""

    def no_conectar(*_, **__):
        raise AssertionError("no se debe conectar con el buzón apagado")

    with pytest.raises(correo_mod.CorreoApagado):
        correo_mod.leer_buzon(
            correo=replace(correo_config, buzon=""),
            conexion=base,
            clave="clave-de-prueba",
            abrir=no_conectar,
        )


def test_el_comando_dice_que_esta_apagado_y_sale_con_cero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Con `correo.buzon` vacío el comando lo dice y no conecta."""
    apagado = config.Correo(
        servidor="imap.gmail.com",
        puerto=993,
        carpeta="INBOX",
        buzon="",
        remitentes=("linkedin.com",),
    )
    monkeypatch.setattr(cli.config, "cargar_correo", lambda: apagado)

    def no_conectar(*_, **__):
        raise AssertionError("no se debe conectar con el buzón apagado")

    monkeypatch.setattr(correo_mod, "_abrir_imap", no_conectar)

    codigo = cli.main(["correo"])

    assert codigo == 0
    assert "apagad" in capsys.readouterr().out


# --- El comando -------------------------------------------------------------


@pytest.fixture()
def entorno(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, correo_config: config.Correo
) -> Path:
    """Aísla el comando de la base real, del `.env` y de la red."""
    monkeypatch.setattr(cli, "abrir_base", lambda: preparar(tmp_path / "test.sqlite"))
    monkeypatch.setattr(cli.config, "cargar_correo", lambda: correo_config)
    monkeypatch.setattr(cli, "leer_env", lambda: {"CORREO_CLAVE": "clave-de-prueba"})
    return tmp_path


def test_el_comando_ingiere_y_guarda_la_oferta(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sin `--sin-guardar` la oferta queda en la base, clasificada."""
    monkeypatch.setattr(correo_mod, "_abrir_imap", lambda *_: ImapFalso([mensaje()]))

    codigo = cli.main(["correo"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert f"Buzón: {BUZON}" in salida
    assert "1 aceptado(s)" in salida
    assert "Prácticas de datos en SQL" in salida
    assert "Resumen: 1 ingeridas, 1 válidas, 0 relacionadas, 0 descartadas." in salida
    assert "Guardadas: 1 nueva(s)" in salida

    guardadas = filas(conectar(entorno / "test.sqlite"), "ofertas")
    assert [fila["titulo"] for fila in guardadas] == ["Prácticas de datos en SQL"]
    assert guardadas[0]["tipo_titulo"] == "Válido"
    assert guardadas[0]["distancia_min"] == 20  # Sevilla desde la ubicación de origen


def test_el_comando_sin_guardar_no_escribe_nada(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--sin-guardar` no guarda la oferta ni marca el correo como procesado."""
    monkeypatch.setattr(correo_mod, "_abrir_imap", lambda *_: ImapFalso([mensaje()]))

    codigo = cli.main(["correo", "--sin-guardar"])

    assert codigo == 0
    assert "no guardad" in capsys.readouterr().out.lower()
    conexion = conectar(entorno / "test.sqlite")
    try:
        assert filas(conexion, "ofertas") == []
        assert filas(conexion, "cache_paginas") == []
    finally:
        conexion.close()


def test_el_comando_sin_clave_falla_y_lo_dice(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """La contraseña va en `.env`: sin ella no se intenta la conexión."""
    monkeypatch.setattr(cli, "leer_env", lambda: {})
    monkeypatch.setattr(
        correo_mod,
        "_abrir_imap",
        lambda *_: pytest.fail("sin clave no se conecta"),
    )

    codigo = cli.main(["correo"])

    assert codigo == 1
    assert "CORREO_CLAVE" in capsys.readouterr().err


# --- El bloque `correo` de config/fuentes.yaml ------------------------------


def test_el_archivo_real_trae_el_bloque_correo() -> None:
    """El bloque existe en el archivo real y se carga con la forma esperada.

    No se fija el proveedor ni la dirección: el buzón es de la persona y cambia
    (hoy es Mailo; antes de configurarlo, el archivo decía Gmail). Lo que sí se
    fija es la forma que no puede cambiar sin romper algo: puerto TLS, carpeta
    `INBOX` y las alertas de LinkedIn como remitente aceptado.
    """
    correo = config.cargar_correo()

    assert correo.servidor.strip()
    assert correo.puerto == 993
    assert correo.carpeta == "INBOX"
    assert "linkedin.com" in correo.remitentes
    # `buzon` es el interruptor: con dirección la función está encendida.
    assert correo.activo is bool(correo.buzon.strip())
    # Un reenviador es siempre una dirección completa, nunca un dominio suelto.
    assert all("@" in reenviador for reenviador in correo.reenviadores)


def escribir_fuentes(tmp_path: Path, **cambios: object) -> Path:
    """Un `fuentes.yaml` mínimo con el bloque `correo`, para probar la carga."""
    bloque: dict[str, object] = {
        "servidor": "imap.gmail.com",
        "puerto": 993,
        "carpeta": "INBOX",
        "buzon": BUZON,
        "remitentes": ["linkedin.com"],
        "reenviadores": [],
        "destinatarios_aceptados": [],
    }
    bloque.update(cambios)
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(yaml.safe_dump({"correo": bloque}), encoding="utf-8")
    return archivo


def test_cargar_correo_lee_el_bloque(tmp_path: Path) -> None:
    correo = config.cargar_correo(escribir_fuentes(tmp_path))

    assert correo.puerto == 993
    assert correo.buzon == BUZON
    assert correo.remitentes == ("linkedin.com",)
    assert correo.reenviadores == ()
    assert correo.activo is True


def test_cargar_correo_lee_los_reenviadores(tmp_path: Path) -> None:
    """Las direcciones se guardan en minúsculas, que es como se comparan."""
    correo = config.cargar_correo(
        escribir_fuentes(tmp_path, reenviadores=[REENVIADOR.upper()])
    )

    assert correo.reenviadores == (REENVIADOR,)


def test_sin_reenviadores_falla(tmp_path: Path) -> None:
    """Como las demás claves del bloque: si falta, es una errata y se dice."""
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(
        yaml.safe_dump(
            {
                "correo": {
                    "servidor": "imap.gmail.com",
                    "puerto": 993,
                    "carpeta": "INBOX",
                    "buzon": BUZON,
                    "remitentes": ["linkedin.com"],
                }
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(config.ErrorConfiguracion, match="reenviadores"):
        config.cargar_correo(archivo)


def test_un_reenviador_con_comodin_falla(tmp_path: Path) -> None:
    """`*@gmail.com` abriría la lista entera: no es una dirección exacta."""
    with pytest.raises(config.ErrorConfiguracion, match="reenviadores"):
        config.cargar_correo(
            escribir_fuentes(tmp_path, reenviadores=["*@gmail.com"])
        )


def test_un_reenviador_sin_arroba_falla(tmp_path: Path) -> None:
    """Un dominio suelto no es una dirección y no casaría nunca."""
    with pytest.raises(config.ErrorConfiguracion, match="reenviadores"):
        config.cargar_correo(escribir_fuentes(tmp_path, reenviadores=["gmail.com"]))


def test_reenviadores_que_no_es_una_lista_falla(tmp_path: Path) -> None:
    with pytest.raises(config.ErrorConfiguracion, match="reenviadores"):
        config.cargar_correo(
            escribir_fuentes(tmp_path, reenviadores=REENVIADOR)
        )


def test_los_reenviadores_no_entran_en_la_allowlist_de_descarga(
    tmp_path: Path,
) -> None:
    """Autorizar un reenvío no da permiso para descargar ese dominio."""
    correo = config.cargar_correo(
        escribir_fuentes(tmp_path, reenviadores=[REENVIADOR])
    )
    politica = config.cargar_fuentes()

    assert correo.reenviadores == (REENVIADOR,)
    assert "gmail.com" not in politica.dominios_permitidos
    assert (
        dominio_permitido(
            "https://gmail.com/",
            permitidos=politica.dominios_permitidos,
            prohibidos=politica.dominios_prohibidos,
        )
        is False
    )


def test_un_puerto_que_no_es_entero_falla(tmp_path: Path) -> None:
    """`puerto: "993"` con comillas es una errata, no un puerto."""
    with pytest.raises(config.ErrorConfiguracion, match="puerto"):
        config.cargar_correo(escribir_fuentes(tmp_path, puerto="993"))


def test_un_puerto_fuera_de_rango_falla(tmp_path: Path) -> None:
    with pytest.raises(config.ErrorConfiguracion, match="puerto"):
        config.cargar_correo(escribir_fuentes(tmp_path, puerto=0))


def test_un_remitente_con_arroba_falla(tmp_path: Path) -> None:
    """`remitentes` son dominios, no direcciones: una arroba no casaría nunca."""
    with pytest.raises(config.ErrorConfiguracion, match="remitentes"):
        config.cargar_correo(
            escribir_fuentes(tmp_path, remitentes=["alguien@linkedin.com"])
        )


def test_un_remitente_sin_punto_falla(tmp_path: Path) -> None:
    with pytest.raises(config.ErrorConfiguracion, match="remitentes"):
        config.cargar_correo(escribir_fuentes(tmp_path, remitentes=["linkedin"]))


def test_remitentes_que_no_es_una_lista_falla(tmp_path: Path) -> None:
    with pytest.raises(config.ErrorConfiguracion, match="remitentes"):
        config.cargar_correo(escribir_fuentes(tmp_path, remitentes="linkedin.com"))


def test_un_buzon_sin_arroba_falla(tmp_path: Path) -> None:
    """Un buzón mal escrito apagaría la comprobación del destinatario."""
    with pytest.raises(config.ErrorConfiguracion, match="buzon"):
        config.cargar_correo(escribir_fuentes(tmp_path, buzon="buzon.opus-auspex"))


def test_un_buzon_encendido_sin_remitentes_falla(tmp_path: Path) -> None:
    """Encendido y sin remitentes aceptaría cero correos en silencio."""
    with pytest.raises(config.ErrorConfiguracion, match="remitentes"):
        config.cargar_correo(escribir_fuentes(tmp_path, remitentes=[]))


def test_sin_bloque_correo_falla(tmp_path: Path) -> None:
    """Sin bloque no hay forma de saber si está apagado o mal configurado."""
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text("version: 2\n", encoding="utf-8")

    with pytest.raises(config.ErrorConfiguracion, match="correo"):
        config.cargar_correo(archivo)


def test_un_correo_sin_ofertas_da_de_alta_sus_empresas(
    entorno: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sin ofertas que sacar, la empresa queda fichada para prospección.

    Es la idea del usuario: «quizás en un correo vayan más de una oferta, pero al
    menos así tenemos fichadas empresas para la prospección». No se inventa una
    oferta: se da de alta la empresa.
    """
    # Sin enlaces ni «empresa · ubicación»: la ruta por bloques no saca nada y
    # entra el respaldo de empresas, que solo reconoce la forma etiquetada.
    cuerpo = "Nuevas ofertas para ti\nEmpresa: Acme Analítica\nMira las novedades."
    monkeypatch.setattr(
        correo_mod,
        "_abrir_imap",
        lambda *_: ImapFalso([mensaje(cuerpo=cuerpo, message_id="<emp1@linkedin.com>")]),
    )

    codigo = cli.main(["correo"])

    salida = capsys.readouterr().out
    assert codigo == 0
    assert "Empresas reconocidas en los correos (prospección)" in salida
    assert "Acme Analítica" in salida
    assert "dadas de alta: 1" in salida

    empresas = filas(conectar(entorno / "test.sqlite"), "empresas")
    assert "Acme Analítica" in [fila["nombre"] for fila in empresas]


# --- S7 con la plantilla real de LinkedIn -----------------------------------
#
# El cuerpo de abajo es la forma real de una alerta de LinkedIn en texto plano,
# recortada a dos ofertas. Se copió de un correo de verdad (una alerta de «Data
# Analyst» reenviada desde Gmail), no se inventó: cada línea rara de las que
# aparecen aquí estaba en el original.
CUERPO_LINKEDIN = (
    "[image: Mercury Insurance]\n"
    "https://www.linkedin.com/comm/jobs/view/111?trk=company_logo\n"
    "Data Analyst Claims\n"
    "https://www.linkedin.com/comm/jobs/view/111?trk=jobcard_body\n"
    "\n"
    "Mercury Insurance · United States\n"
    "[image: radar icon]\n"
    "\n"
    "Actively recruiting\n"
    "https://www.linkedin.com/comm/jobs/view/111?trk=job_posting\n"
    "[image: Salute]\n"
    "https://www.linkedin.com/comm/jobs/view/222?trk=company_logo\n"
    "Data Analyst\n"
    "https://www.linkedin.com/comm/jobs/view/222?trk=jobcard_body\n"
    "\n"
    "Salute · United States\n"
    "[image: radar icon]\n"
    "\n"
    "Actively recruiting\n"
    "https://www.linkedin.com/comm/jobs/view/222?trk=job_posting\n"
    "See all jobs\n"
    "https://www.linkedin.com/comm/jobs/search-results/?keywords=Data+Analyst\n"
)


def test_la_plantilla_de_linkedin_no_produce_ofertas_basura() -> None:
    """De dos ofertas salen dos, no ocho.

    La primera versión de S7 sacaba una oferta por cada bloque con enlace, y con
    la plantilla de LinkedIn eso son tres bloques por oferta: el logo
    (`[image: Empresa]`), el badge (`Actively recruiting`) y la tarjeta de
    verdad. Los dos primeros los descartaba el filtro después, pero dejaban dos
    filas `Descartado` por oferta en la base.
    """
    ofertas = correo_mod._ofertas_por_enlace(CUERPO_LINKEDIN)

    assert [oferta.titulo for oferta in ofertas] == [
        "Data Analyst Claims",
        "Data Analyst",
    ]


def test_la_empresa_y_la_ubicacion_vienen_del_parrafo_siguiente() -> None:
    """La tarjeta de LinkedIn pone «empresa · ubicación» DESPUÉS del título.

    Va en su propio párrafo, así que el bloque de la oferta no lo veía y las dos
    ofertas salían sin empresa y sin ciudad. Sin ubicación no hay distancia, y
    sin distancia la oferta no se puede colocar.
    """
    ofertas = correo_mod._ofertas_por_enlace(CUERPO_LINKEDIN)

    assert "Empresa: Mercury Insurance" in ofertas[0].texto
    assert "Ubicación: United States" in ofertas[0].texto
    assert "Empresa: Salute" in ofertas[1].texto


def test_el_asunto_con_palabras_codificadas_se_lee_como_texto() -> None:
    """El asunto de un reenvío llega codificado y así se estaba imprimiendo.

    `=?UTF-8?Q?Fwd=3A_V=C3=ADctor...?=` es el asunto real del correo de prueba:
    sin decodificar, el informe del buzón es ilegible.
    """
    # Se interpreta como lo hace `_descargar`: `message_from_bytes` sin `policy`
    # es `compat32`, que deja la palabra codificada tal cual. Con `EmailMessage`
    # (política `default`) la cabecera ya vendría decodificada y la prueba no
    # probaría nada.
    mensaje = message_from_bytes(
        b"Subject: =?UTF-8?Q?Fwd=3A_V=C3=ADctor=3A_your_job_alert_for_Data_Analyst?="
        b"\n\n"
    )

    assert (
        correo_mod._cabecera(mensaje, "Subject")
        == "Fwd: Víctor: your job alert for Data Analyst"
    )


def test_un_bloque_sin_titulo_no_es_una_oferta() -> None:
    """Un enlace de ficha sin título encima no es una oferta: es la tarjeta rota.

    Sin título no hay nada que clasificar, y la fila solo ensucia la base.
    """
    cuerpo = (
        "[image: Acme]\n"
        "https://www.linkedin.com/comm/jobs/view/333?trk=company_logo\n"
        "\n"
        "Acme · Sevilla\n"
    )

    assert correo_mod._ofertas_por_enlace(cuerpo) == ()


def test_un_enlace_de_indeed_es_una_oferta() -> None:
    """Indeed pone el identificador en la query, no en la ruta.

    `https://es.indeed.com/viewjob?jk=<id>` es la forma de la ficha; sin esta
    entrada, un reenvío de Indeed caía a la ruta por bloques, que es peor.
    """
    assert correo_mod._es_enlace_de_oferta("https://es.indeed.com/viewjob?jk=abc123")
    assert correo_mod._es_enlace_de_oferta("https://www.indeed.com/m/viewjob?jk=abc123")
    assert not correo_mod._es_enlace_de_oferta("https://es.indeed.com/ofertas")


def test_un_enlace_de_glassdoor_com_es_una_oferta() -> None:
    """Glassdoor no siempre está en el dominio español."""
    assert correo_mod._es_enlace_de_oferta(
        "https://www.glassdoor.com/job-listing/data-analyst-acme-JV.htm"
    )


def test_un_enlace_de_tecnoempleo_es_una_oferta() -> None:
    """Las fichas de Tecnoempleo van con `rf-<id>`, no con `rc-`.

    Capturas reales del portal (`tests/fixtures/tecnoempleo_lista.html`):
    `/especialista-en-migracion-datos-michael-page/sql/rf-48401dbf02d61300ad4d`.
    Con el patrón antiguo (`rc-`) estos enlaces no se reconocían como ficha y
    caían a la ruta por bloques, que es peor y más frágil.
    """
    assert correo_mod._es_enlace_de_oferta(
        "https://www.tecnoempleo.com/especialista-en-migracion-datos-michael-page/"
        "sql/rf-48401dbf02d61300ad4d"
    )
    # La referencia de empresa (`re-`) no es ficha de oferta.
    assert not correo_mod._es_enlace_de_oferta(
        "https://www.tecnoempleo.com/cajamar-tecnologia/re-166959"
    )


def test_la_etiqueta_de_conexiones_no_es_un_titulo() -> None:
    """«2 connections» es un aviso de LinkedIn, no un puesto.

    Apareció en la primera alerta real de España y el filtro la descartaba
    después, dejando una fila basura por correo.
    """
    assert not correo_mod._es_titulo("2 connections")
    assert not correo_mod._es_titulo("15 Connections")


def test_un_reenvio_automatico_conserva_el_destinatario_original(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Gmail reenvía conservando el `To:` original, y así se acepta.

    El reenvío automático de Gmail no reescribe el destinatario: la alerta llega
    al buzón con `To: <la cuenta de la persona>`. Sin aceptar esa dirección
    habría que reenviar a mano cada correo, que es justo lo que no se quiere.
    """
    correo = replace(correo_config, destinatarios_aceptados=(REENVIADOR,))
    falso = ImapFalso([mensaje(destinatario=REENVIADOR)])

    informe = leer(base, correo, falso)

    assert len(informe.aceptados) == 1
    assert informe.ignorados == ()


def test_un_destinatario_que_no_esta_aceptado_se_sigue_ignorando(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Aceptar una dirección no abre la puerta a cualquier otra.

    La lista es blanca: el buzón más las direcciones declaradas, y nada más.
    """
    correo = replace(correo_config, destinatarios_aceptados=(REENVIADOR,))
    falso = ImapFalso([mensaje(destinatario="otra.cuenta@example.com")])

    informe = leer(base, correo, falso)

    assert informe.aceptados == ()
    assert len(informe.ignorados) == 1
    assert "destinatario" in informe.ignorados[0].motivo


# --- S15: la alerta real de LinkedIn (el digest) ----------------------------
#
# El cuerpo de abajo es el de un **digest** de alerta de LinkedIn, no el de la
# confirmación de la alerta. Se copió de un correo de verdad y no se inventó: la
# tarjeta pone «título / empresa / ciudad» en un párrafo y el enlace en el
# siguiente, con el texto del ancla «View job:». Con las reglas de S7 esas
# ofertas se perdían (el párrafo del título no tiene enlaces y el del enlace no
# tiene título) y las tres salían tituladas «View job».
CUERPO_DIGEST_LINKEDIN = (
    "Your job alert for Data Analyst in Spain\n"
    "3 new jobs match your preferences.\n"
    "\n"
    "Graduate data scientist\n"
    "Bending Spoons\n"
    "Spain\n"
    "\n"
    "This company is actively hiring\n"
    "View job: https://www.linkedin.com/comm/jobs/view/4487648202/?trackingId=...\n"
    "\n"
    "---------------------------------------------------------\n"
    "\n"
    "Customer Strategy Analyst - Santander Insurance\n"
    "Santander\n"
    "Madrid\n"
    "\n"
    "This company is actively hiring\n"
    "View job: https://www.linkedin.com/comm/jobs/view/4398580109/?trackingId=...\n"
    "\n"
    "---------------------------------------------------------\n"
    "\n"
    "Senior Product Analyst\n"
    "Pennylane\n"
    "Madrid\n"
    "\n"
    "This company is actively hiring\n"
    "View job: https://www.linkedin.com/comm/jobs/view/4444494589/?trackingId=...\n"
    "\n"
    "See all jobs on LinkedIn:  "
    "https://www.linkedin.com/comm/jobs/search-results/?keywords=...\n"
    "\n"
    "Stand out and let hirers know when a role they've posted is your top choice.\n"
    "https://www.linkedin.com/comm/premium/products/?upsellOrderOrigin=...\n"
    "\n"
    "This email was intended for Alex García (Data Analyst | Master's in "
    "Business Analyti...\n"
    "Learn why we included this: "
    "https://www.linkedin.com/help/linkedin/answer/4788?lang=en&lipi=...\n"
    "You are receiving Job Alert emails.\n"
    "\n"
    "Manage your job alerts:  https://www.linkedin.com/comm/jobs/alerts?lipi=...\n"
)


def test_la_alerta_real_de_linkedin_da_las_tres_ofertas(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """El digest da tres ofertas con su empresa y su ciudad, no tres «View job».

    Cada tarjeta del digest es «título / empresa / ciudad» en un párrafo y el
    enlace en el siguiente, así que el título hay que sacarlo de la primera
    línea del bloque y la empresa y la ciudad de las dos líneas que la siguen.
    """
    falso = ImapFalso([mensaje(cuerpo=CUERPO_DIGEST_LINKEDIN)])

    informe = leer(base, correo_config, falso)
    resultado = ingerir(base, correo_config, informe)

    assert len(informe.aceptados) == 1
    assert len(informe.aceptados[0].ofertas) == 3
    assert [oferta["titulo"] for oferta in resultado.ofertas] == [
        "Graduate data scientist",
        "Customer Strategy Analyst - Santander Insurance",
        "Senior Product Analyst",
    ]
    assert [oferta["empresa"] for oferta in resultado.ofertas] == [
        "Bending Spoons",
        "Santander",
        "Pennylane",
    ]
    assert [oferta["ciudad"] for oferta in resultado.ofertas] == [
        "Spain",
        "Madrid",
        "Madrid",
    ]
    # Las dos etiquetas de la plantilla no son un puesto: ni el ancla ni el aviso
    # de «activamente contratando» pueden acabar como título de una oferta.
    titulos = [oferta["titulo"] for oferta in resultado.ofertas]
    assert "View job" not in titulos
    assert "This company is actively hiring" not in titulos
    # Y las tres se quedan: ninguna se descarta por falta de título.
    assert resultado.descartes == ()
    # Cada oferta conserva su ficha: no se cruzan los enlaces entre tarjetas.
    fichas = [
        oferta["url"].split("/view/")[1].split("/")[0]
        for oferta in resultado.ofertas
    ]
    assert fichas == ["4487648202", "4398580109", "4444494589"]


def test_el_digest_une_el_parrafo_del_titulo_con_el_del_enlace() -> None:
    """El párrafo sin fichas se une al siguiente cuando el siguiente las trae.

    Es la unión de S15: sin ella el párrafo del título se quedaba sin enlace y el
    del enlace sin título, y las tres ofertas se perdían.
    """
    ofertas = correo_mod._ofertas_por_enlace(CUERPO_DIGEST_LINKEDIN)

    assert [oferta.titulo for oferta in ofertas] == [
        "Graduate data scientist",
        "Customer Strategy Analyst - Santander Insurance",
        "Senior Product Analyst",
    ]
    assert "Empresa: Bending Spoons" in ofertas[0].texto
    assert "Ubicación: Spain" in ofertas[0].texto
    assert "Empresa: Santander" in ofertas[1].texto
    assert "Ubicación: Madrid" in ofertas[1].texto
    assert "Empresa: Pennylane" in ofertas[2].texto


def test_las_etiquetas_del_digest_no_son_titulos() -> None:
    """«View job» es el texto del ancla y «This company is actively hiring» es
    chrome del portal: ninguno de los dos es el puesto (S15)."""
    assert not correo_mod._es_titulo("This company is actively hiring")
    assert not correo_mod._es_titulo("Actively hiring")
    for etiqueta in ("View job", "View", "See job", "Apply", "Apply now"):
        enlace = "https://www.linkedin.com/comm/jobs/view/4487648202"
        assert correo_mod._texto_del_ancla(f"{etiqueta}: {enlace}", enlace) == ""


def test_el_encabezado_de_la_alerta_no_se_une_a_una_tarjeta_con_titulo() -> None:
    """La unión de S15 solo actúa cuando la tarjeta se quedaría **sin** título.

    En la plantilla de tres enlaces el párrafo del encabezado («Nuevas ofertas
    para ti») precede a una tarjeta que ya trae su título, así que no se une: si
    se uniera, el encabezado de la alerta acabaría dentro de la descripción de
    una oferta que ya estaba bien.
    """
    ofertas = correo_mod._ofertas_por_enlace(CUERPO_TRES_ENLACES)

    assert [oferta.titulo for oferta in ofertas] == [
        "Data Analyst Junior",
        "Prácticas de BI",
        "Becario de datos",
    ]
    assert "Nuevas ofertas para ti" not in ofertas[0].texto


def test_la_plantilla_de_confirmacion_no_une_la_linea_de_empresa() -> None:
    """«Mercury Insurance · United States» sigue siendo de la oferta ANTERIOR.

    En la plantilla de confirmación esa línea va en su propio párrafo, debajo de
    la tarjeta, y la coloca `_con_empresa_y_ubicacion`. La unión de S15 no puede
    tratarla como el título de la tarjeta siguiente: la segunda oferta saldría
    con la empresa y la ciudad de la primera.
    """
    ofertas = correo_mod._ofertas_por_enlace(CUERPO_LINKEDIN)

    assert [oferta.titulo for oferta in ofertas] == [
        "Data Analyst Claims",
        "Data Analyst",
    ]
    assert "Empresa: Mercury Insurance" in ofertas[0].texto
    assert "Ubicación: United States" in ofertas[0].texto
    assert "Mercury Insurance" not in ofertas[1].texto
    assert "Salute" not in ofertas[0].texto


def test_el_encabezado_del_correo_de_confirmacion_no_es_un_titulo() -> None:
    """«Your job alert has been created: *Data Analyst* in *Spain*» es el aviso.

    Apareció como oferta válida en la primera pasada real: el encabezado del
    correo de confirmación lleva el título de la búsqueda dentro, así que el
    filtro lo daba por buena oferta y creaba una empresa con nombre de frase.
    """
    assert not correo_mod._es_titulo(
        "Your job alert has been created: *Data Analyst* in *Spain*"
    )


# --- S1: una oferta por tarjeta en el digest real ---------------------------
#
# Los dos cuerpos de abajo son los `text/plain` de dos alertas de LinkedIn del
# 2026-11-11, copiados del buzón y **despojados** de lo que no es plantilla: el
# nombre del destinatario y los tokens de seguimiento de cada enlace. Nada más
# se ha tocado —ni los títulos, ni las empresas, ni las localidades, ni el orden
# de las líneas—, así que la lista de títulos que se afirma aquí es la que traía
# el correo de verdad.
#
# La plantilla real pone **cada dato en su propio párrafo**: título, empresa y
# localidad, uno debajo de otro separados por líneas en blanco, y después el
# aviso de contratación (`This company is actively hiring`), el botón de la
# tarjeta (`Apply with resume & profile`) o la etiqueta de contactos de la
# empresa (`1 company alum`), y por último `View job: <enlace>`. La corrida del
# 2026-11-11 ingirió 24 ofertas y 11 eran fantasma porque el extractor leía el
# párrafo inmediatamente anterior al enlace como título: eso convertía la
# localidad («Budapest», «Hungary», «London», «Barcelona» ×3) y el botón
# («Apply with resume & profile» ×4, «1 company alum») en ofertas.
DIR_FIXTURES = Path(__file__).resolve().parent / "fixtures"

#: Los títulos que de verdad trae `linkedin_digest_espana.txt`, en orden.
TITULOS_DIGEST_ESPANA = (
    "Junior Data Scientist",
    "Business Analyst - Power BI - Inglés alto",
    "Data Analyst",
    "Junior Digital Analytics",
    "Commercial Controller Netherlands",
    "Intern Data Analytics - Supply Chain",
)

#: Los títulos fantasma medidos en la corrida del 2026-11-11. Ninguno puede
#: volver a salir como oferta: son la localidad o el chrome de la tarjeta.
TITULOS_FANTASMA = frozenset(
    {
        "Budapest",
        "Hungary",
        "London",
        "Barcelona",
        "Spain",
        "Granada",
        "Madrid",
        "Seville",
        "Apply with resume & profile",
        "1 company alum",
        "This company is actively hiring",
        "View job",
    }
)


def cuerpo_de_fixture(nombre: str) -> str:
    """Cuerpo `text/plain` de un correo guardado en `tests/fixtures/`."""
    return (DIR_FIXTURES / nombre).read_text(encoding="utf-8")


def empresa_y_ubicacion_de(oferta: correo_mod.OfertaEnCorreo) -> tuple[str, str]:
    """Empresa y ubicación tal como quedan etiquetadas en el texto de la oferta.

    Se queda con la **primera** aparición de cada etiqueta, que es lo que hace la
    ingesta: si el texto trae una segunda, la ficha no la usa y la prueba tampoco
    puede darla por buena.
    """
    empresa = ubicacion = ""
    for linea in oferta.texto.splitlines():
        if not empresa and linea.startswith("Empresa: "):
            empresa = linea.removeprefix("Empresa: ")
        elif not ubicacion and linea.startswith("Ubicación: "):
            ubicacion = linea.removeprefix("Ubicación: ")
    return empresa, ubicacion


def test_el_digest_real_da_una_oferta_por_tarjeta(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """Seis tarjetas dan seis ofertas, y ninguna es una localidad ni un botón.

    Es la medición de S1 sobre el digest real: el título es el puesto, no la
    línea que queda justo encima del enlace.
    """
    falso = ImapFalso([mensaje(cuerpo=cuerpo_de_fixture("linkedin_digest_espana.txt"))])

    informe = leer(base, correo_config, falso)

    assert len(informe.aceptados) == 1
    ofertas = informe.aceptados[0].ofertas
    assert [oferta.titulo for oferta in ofertas] == list(TITULOS_DIGEST_ESPANA)
    assert not (set(TITULOS_DIGEST_ESPANA) & TITULOS_FANTASMA)
    # Cada tarjeta conserva su ficha: no se cruzan los enlaces entre tarjetas.
    assert [oferta.url.split("/view/")[1].split("/")[0] for oferta in ofertas] == [
        "4488825855",
        "4487408534",
        "4472748194",
        "4487798945",
        "4487412315",
        "4489100638",
    ]


def test_el_digest_real_rellena_la_empresa_y_la_localidad_de_cada_tarjeta(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """La empresa y la localidad salen de sus propias líneas, no del título.

    La tercera tarjeta tiene por localidad un **país** («Spain») y la quinta
    lleva la etiqueta `1 company alum` entre la localidad y el enlace: las dos
    se leen bien solo si los campos se toman por posición.
    """
    falso = ImapFalso([mensaje(cuerpo=cuerpo_de_fixture("linkedin_digest_espana.txt"))])

    informe = leer(base, correo_config, falso)

    assert [
        empresa_y_ubicacion_de(oferta) for oferta in informe.aceptados[0].ofertas
    ] == [
        ("Joinrs", "Spain"),
        ("knowmad mood", "Granada"),
        ("Tripledot Studios", "Barcelona"),
        ("Redegal", "Madrid"),
        ("Whitewater Group", "Seville"),
        ("Henkel", "Barcelona"),
    ]


def test_el_boton_de_la_tarjeta_no_es_un_titulo(
    base: sqlite3.Connection, correo_config: config.Correo
) -> None:
    """«Apply with resume & profile» es el botón de la tarjeta, no el puesto.

    Es el cuerpo de la otra alerta del mismo día: dos tarjetas llevan el botón y
    otras cuatro no llevan ni aviso ni botón, así que la localidad queda pegada
    al enlace. Las seis tienen que salir con su puesto.
    """
    falso = ImapFalso(
        [mensaje(cuerpo=cuerpo_de_fixture("linkedin_digest_espana_boton.txt"))]
    )

    informe = leer(base, correo_config, falso)

    ofertas = informe.aceptados[0].ofertas
    assert [oferta.titulo for oferta in ofertas] == [
        "Product Data Analyst",
        "Staff Marketing Data Analyst",
        "Senior Data Analyst (Gaming)",
        "Data Analyst",
        "Staff Marketing Data Analyst",
        "Staff Marketing Data Analyst",
    ]
    assert "Apply with resume & profile" not in [oferta.titulo for oferta in ofertas]
    assert "Barcelona" not in [oferta.titulo for oferta in ofertas]
    # La tarjeta con botón y la tarjeta sin aviso, las dos con sus campos.
    assert empresa_y_ubicacion_de(ofertas[2]) == ("Bring It On", "Spain")
    assert empresa_y_ubicacion_de(ofertas[1]) == ("Doctoralia México", "Barcelona")


def test_la_localidad_sola_no_es_un_titulo() -> None:
    """Una tarjeta que acaba en la localidad no titula la oferta con ella.

    Es el caso medido de «Barcelona» ×3: sin aviso ni botón, la línea que queda
    encima del enlace es la localidad, y el retroceso desde el enlace la tomaba
    por el puesto.
    """
    cuerpo = (
        "Your job alert for Data Analyst in Spain\n"
        "\n"
        "Data Analyst\n"
        "\n"
        "Tripledot Studios\n"
        "\n"
        "Barcelona\n"
        "\n"
        "View job: https://www.linkedin.com/comm/jobs/view/4472748194/?trk=x\n"
    )

    ofertas = correo_mod._ofertas_por_enlace(cuerpo)

    assert [oferta.titulo for oferta in ofertas] == ["Data Analyst"]
    assert "Empresa: Tripledot Studios" in ofertas[0].texto
    assert "Ubicación: Barcelona" in ofertas[0].texto


def test_el_chrome_de_la_tarjeta_no_es_un_titulo() -> None:
    """El botón y la etiqueta de contactos de la empresa no son un puesto (S1)."""
    assert not correo_mod._es_titulo("Apply with resume & profile")
    assert not correo_mod._es_titulo("1 company alum")
