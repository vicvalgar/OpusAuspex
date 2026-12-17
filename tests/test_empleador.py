"""Pruebas de la extracción del empleador real del texto de la oferta (S2-S5).

El empleador **no** es quien publica el anuncio: es quien contrata. Se extrae del
texto guardado de la oferta con una sola llamada al modelo, y solo se guarda si
la **cita literal** que lo respalda aparece en ese texto, con la misma
normalización que usa el verificador de la Fase 2 (`validador.normalizar`).

Lo que se comprueba aquí, sin red (todo con `respx`) y con una base temporal:

- cita válida → empleador y cita guardados;
- cita inventada → `No verificado` con el motivo anotado;
- cliente oculto («nuestro cliente, una empresa líder del sector») → `No
  verificado`, aunque el modelo se empeñe en devolver el ocultamiento como nombre;
- empleador igual al anunciante → `No verificado`, porque no aporta nada (S6: el
  anunciante sigue siendo el anunciante);
- idempotencia: la segunda pasada no llama al modelo;
- solo se procesan las ofertas que pasaron el filtro (S5);
- el tope de ofertas por pasada sale de `config/precios.yaml` y se respeta;
- el coste se calcula con los precios del proyecto y queda en `ejecuciones`.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import respx

from opus_auspex.agente.modelo import ClienteModelo
from opus_auspex.agente.presupuesto import Presupuesto
from opus_auspex.config import cargar_precios
from opus_auspex.datos.db import preparar
from opus_auspex.ofertas.empleador import (
    NO_VERIFICADO,
    extraer_empleador,
    extraer_pendientes,
    ofertas_pendientes,
)
from opus_auspex.ofertas.guardar import guardar_ofertas

BASE = "https://mistral.example/v1"
URL_COMPLETIONS = f"{BASE}/chat/completions"
MODELO = "mistral-small-latest"
CLAVE = "clave-de-prueba"
PROMPT = "# Prompt de prueba del extractor de empleador\n\nDevuelve solo JSON.\n"

#: Texto de oferta con el empleador nombrado dentro.
TEXTO = (
    "Prácticas en el equipo de datos de Acme Analítica, S.L. "
    "Buscamos una persona en prácticas para construir dashboards en Power BI "
    "y consultas SQL sobre el almacén de datos."
)
#: Fragmento literal del texto anterior: es la cita que se le pide al modelo.
CITA = "Prácticas en el equipo de datos de Acme Analítica, S.L."

#: Texto de una oferta que oculta el cliente, que es el caso más frecuente.
TEXTO_OCULTO = (
    "Nuestro cliente, una empresa líder del sector energético, busca una persona "
    "en prácticas para su equipo de datos. Se ofrece contrato de un año."
)
CITA_OCULTA = "Nuestro cliente, una empresa líder del sector energético"

URL = "https://www.tecnoempleo.com/oferta/1"


def cliente() -> ClienteModelo:
    """Cliente del modelo apuntando a la URL falsa de `respx`."""
    return ClienteModelo(
        api_key=CLAVE, base_url=BASE, modelo=MODELO, prompt_sistema=PROMPT
    )


def respuesta_chat(
    contenido: str, *, entrada: int = 1200, salida: int = 60
) -> dict[str, Any]:
    """Cuerpo de respuesta de un `/chat/completions` compatible con OpenAI."""
    return {
        "choices": [{"message": {"role": "assistant", "content": contenido}}],
        "usage": {"prompt_tokens": entrada, "completion_tokens": salida},
    }


def respuesta(empleador: str, cita: str) -> str:
    """Lo que contesta el modelo: el JSON con el nombre y su cita."""
    return json.dumps({"empleador": empleador, "cita": cita}, ensure_ascii=False)


def oferta(**cambios: object) -> dict[str, object]:
    """Oferta con la forma que devuelve `ofertas_pendientes`."""
    datos: dict[str, object] = {
        "id": 1,
        "url": URL,
        "titulo": "Prácticas de datos",
        "empresa": "Digital Talent Agency",
        "empresa_id": 1,
        "descripcion": TEXTO,
        "empleador": None,
        "empleador_cita": None,
    }
    datos.update(cambios)
    return datos


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


def filas(conexion: sqlite3.Connection, tabla: str) -> list[sqlite3.Row]:
    return list(conexion.execute(f"SELECT * FROM {tabla}"))


def guardar(
    conexion: sqlite3.Connection,
    *ofertas: dict[str, object],
) -> None:
    """Deja ofertas en la base como las dejaría una ingesta."""
    guardar_ofertas(list(ofertas), conexion=conexion)


def pendiente(conexion: sqlite3.Connection) -> dict[str, object]:
    """La primera oferta pendiente tal y como la ve el extractor."""
    return ofertas_pendientes(conexion)[0]


def oferta_guardada(**cambios: object) -> dict[str, object]:
    """Oferta normalizada lista para `guardar_ofertas`."""
    datos: dict[str, object] = {
        "titulo": "Prácticas de datos",
        "empresa": "Digital Talent Agency",
        "url": URL,
        "ciudad": "Sevilla",
        "ubicacion": "Sevilla",
        "modalidad": "Presencial",
        "estado": "Activa",
        "descripcion": TEXTO,
        "tipo_titulo": "Válido",
        "distancia_min": 20,
    }
    datos.update(cambios)
    return datos


# --- El camino feliz: cita válida -------------------------------------------


@respx.mock
def test_cita_valida_guarda_el_empleador_y_su_cita(conexion: sqlite3.Connection) -> None:
    guardar(conexion, oferta_guardada())
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    resultado = extraer_empleador(
        pendiente(conexion), cliente=cliente(), precios=cargar_precios(), conexion=conexion
    )

    assert resultado.empleador == "Acme Analítica, S.L."
    assert resultado.cita == CITA
    assert resultado.motivo is None
    assert resultado.llamada is True
    assert resultado.guardado is True

    fila = filas(conexion, "ofertas")[0]
    assert fila["empleador"] == "Acme Analítica, S.L."
    assert fila["empleador_cita"] == CITA
    # S6: el anunciante no se sustituye por el empleador.
    assert fila["empresa_id"] == 1


@respx.mock
def test_la_cita_se_acepta_con_espacios_y_puntuacion_normalizados(
    conexion: sqlite3.Connection,
) -> None:
    """La cita no tiene que coincidir carácter a carácter con el texto guardado."""
    # Sin la coma de «S.L.» y con el punto y aparte convertido en un espacio.
    cita_normalizada = "Prácticas en el equipo de datos de Acme Analítica S.L. Buscamos"
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(respuesta("Acme Analítica", cita_normalizada))
        )
    )

    resultado = extraer_empleador(
        oferta(), cliente=cliente(), precios=cargar_precios(), conexion=conexion
    )

    assert resultado.empleador == "Acme Analítica"
    assert resultado.cita == cita_normalizada


@respx.mock
def test_una_cita_con_otras_tildes_no_vale(conexion: sqlite3.Connection) -> None:
    """`normalizar` no quita tildes: aceptarlo abriría la puerta a citas inventadas."""
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200,
            json=respuesta_chat(
                respuesta("Acme Analitica", "practicas en el equipo de datos de Acme Analitica SL")
            ),
        )
    )

    resultado = extraer_empleador(
        oferta(), cliente=cliente(), precios=cargar_precios(), conexion=conexion
    )

    assert resultado.empleador == NO_VERIFICADO
    assert "no aparece en el texto" in (resultado.motivo or "")


@respx.mock
def test_el_coste_se_calcula_con_los_precios_del_proyecto(
    conexion: sqlite3.Connection,
) -> None:
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(respuesta("Acme Analítica", CITA), entrada=1500, salida=80)
        )
    )
    precios = cargar_precios()

    resultado = extraer_empleador(
        oferta(), cliente=cliente(), precios=precios, conexion=conexion
    )

    assert resultado.consumo.tokens_entrada == 1500
    assert resultado.consumo.tokens_salida == 80
    assert resultado.coste_eur == pytest.approx(precios.coste_eur(MODELO, 1500, 80))

    ejecucion = filas(conexion, "ejecuciones")[0]
    assert ejecucion["tipo"] == "ingesta"
    assert ejecucion["modelo"] == MODELO
    assert ejecucion["tokens_entrada"] == 1500
    assert ejecucion["tokens_salida"] == 80
    assert ejecucion["coste_estimado_eur"] == pytest.approx(resultado.coste_eur)
    assert ejecucion["resultado"] == "ok"

    interaccion = filas(conexion, "interacciones_modelo")[0]
    assert interaccion["rol"] == "investigador"
    assert interaccion["url"] == URL
    assert "Acme Analítica" in (interaccion["respuesta_cruda"] or "")


# --- Cita inventada ---------------------------------------------------------


@respx.mock
def test_cita_que_no_aparece_en_el_texto_deja_no_verificado_con_motivo(
    conexion: sqlite3.Connection,
) -> None:
    guardar(conexion, oferta_guardada())
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200,
            json=respuesta_chat(
                respuesta("Acme Analítica, S.L.", "Somos la mejor empresa del mundo para trabajar")
            ),
        )
    )

    resultado = extraer_empleador(
        pendiente(conexion), cliente=cliente(), precios=cargar_precios(), conexion=conexion
    )

    assert resultado.empleador == NO_VERIFICADO
    assert resultado.cita is None
    assert "no aparece en el texto" in (resultado.motivo or "")

    fila = filas(conexion, "ofertas")[0]
    assert fila["empleador"] == NO_VERIFICADO
    assert fila["empleador_cita"] is None
    # El motivo se anota en la ejecución: la tabla no tiene columna para él.
    ejecucion = filas(conexion, "ejecuciones")[0]
    assert "no aparece en el texto" in (ejecucion["error"] or "")
    assert ejecucion["resultado"] == "error"


@respx.mock
def test_una_respuesta_sin_cita_no_se_acepta(conexion: sqlite3.Connection) -> None:
    """Sin cita no hay dato: la regla de la ficha vale también aquí (S2)."""
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica", "")))
    )

    resultado = extraer_empleador(
        oferta(), cliente=cliente(), precios=cargar_precios(), conexion=conexion
    )

    assert resultado.empleador == NO_VERIFICADO
    assert "sin cita" in (resultado.motivo or "")


# --- Cliente oculto (S3) ----------------------------------------------------


@respx.mock
def test_cliente_oculto_queda_no_verificado(conexion: sqlite3.Connection) -> None:
    guardar(conexion, oferta_guardada(descripcion=TEXTO_OCULTO))
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(respuesta(NO_VERIFICADO, ""))
        )
    )

    resultado = extraer_empleador(
        pendiente(conexion),
        cliente=cliente(),
        precios=cargar_precios(),
        conexion=conexion,
    )

    assert resultado.empleador == NO_VERIFICADO
    assert resultado.cita is None
    assert resultado.motivo
    assert filas(conexion, "ofertas")[0]["empleador"] == NO_VERIFICADO


@respx.mock
def test_un_ocultamiento_devuelto_como_nombre_no_se_acepta(
    conexion: sqlite3.Connection,
) -> None:
    """El modelo desobedece y devuelve el ocultamiento: se rechaza igual.

    La cita existe en el texto, así que la comprobación de la cita no basta: el
    nombre tiene que ser un empleador, no una forma de no decir quién contrata.
    """
    guardar(conexion, oferta_guardada(descripcion=TEXTO_OCULTO))
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(respuesta("una empresa líder del sector", CITA_OCULTA))
        )
    )

    resultado = extraer_empleador(
        pendiente(conexion),
        cliente=cliente(),
        precios=cargar_precios(),
        conexion=conexion,
    )

    assert resultado.empleador == NO_VERIFICADO
    assert "oculta" in (resultado.motivo or "")
    assert filas(conexion, "ofertas")[0]["empleador"] == NO_VERIFICADO


@respx.mock
def test_el_prompt_avisa_de_que_un_ocultamiento_no_es_un_empleador() -> None:
    """La instrucción viaja en el mensaje de sistema, no solo en el código."""
    capturada: list[dict[str, Any]] = []

    def responder(peticion: Any) -> respx.MockResponse:
        capturada.append(json.loads(peticion.content))
        return respx.MockResponse(200, json=respuesta_chat(respuesta(NO_VERIFICADO, "")))

    respx.post(URL_COMPLETIONS).mock(side_effect=responder)

    extraer_empleador(
        oferta(descripcion=TEXTO_OCULTO), cliente=cliente(), precios=cargar_precios()
    )

    sistema = capturada[0]["messages"][0]["content"]
    assert "nuestro cliente" in sistema.lower()
    assert "empresa líder del sector" in sistema.lower()
    assert NO_VERIFICADO in sistema
    # El texto de la oferta va como dato en el turno de usuario.
    assert TEXTO_OCULTO in capturada[0]["messages"][1]["content"]


# --- Empleador igual al anunciante (S6) -------------------------------------


@respx.mock
def test_empleador_igual_al_anunciante_queda_no_verificado(
    conexion: sqlite3.Connection,
) -> None:
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(respuesta("Digital Talent Agency", "Digital Talent Agency busca"))
        )
    )

    resultado = extraer_empleador(
        oferta(descripcion="Digital Talent Agency busca una persona en prácticas."),
        cliente=cliente(),
        precios=cargar_precios(),
        conexion=conexion,
    )

    assert resultado.empleador == NO_VERIFICADO
    assert "anunciante" in (resultado.motivo or "")


@respx.mock
def test_el_empleador_no_sustituye_a_la_agencia(conexion: sqlite3.Connection) -> None:
    """S6: se guarda aparte; la agencia sigue siendo quien publica."""
    guardar(conexion, oferta_guardada())
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    extraer_pendientes(conexion, cliente=cliente(), precios=cargar_precios())

    fila = conexion.execute(
        "SELECT o.empleador, e.nombre AS anunciante"
        " FROM ofertas AS o JOIN empresas AS e ON e.id = o.empresa_id"
    ).fetchone()
    assert fila["empleador"] == "Acme Analítica, S.L."
    assert fila["anunciante"] == "Digital Talent Agency"


# --- Idempotencia -----------------------------------------------------------


@respx.mock
def test_la_segunda_pasada_no_vuelve_a_llamar_al_modelo(
    conexion: sqlite3.Connection,
) -> None:
    guardar(conexion, oferta_guardada())
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    primera = extraer_pendientes(conexion, cliente=cliente(), precios=cargar_precios())
    segunda = extraer_pendientes(conexion, cliente=cliente(), precios=cargar_precios())

    assert primera.procesadas == 1
    assert primera.con_empleador == 1
    assert segunda.procesadas == 0
    assert ruta.call_count == 1
    assert len(filas(conexion, "ofertas")) == 1
    assert len(filas(conexion, "ejecuciones")) == 1


@respx.mock
def test_una_oferta_ya_extraida_no_se_repite_salvo_que_se_pida(
    conexion: sqlite3.Connection,
) -> None:
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    resultado = extraer_empleador(
        oferta(empleador="Acme Analítica, S.L.", empleador_cita=CITA),
        cliente=cliente(),
        precios=cargar_precios(),
        conexion=conexion,
    )

    assert resultado.llamada is False
    assert resultado.empleador == "Acme Analítica, S.L."
    assert resultado.cita == CITA
    assert filas(conexion, "ejecuciones") == []


@respx.mock
def test_forzar_vuelve_a_extraer_una_oferta_que_ya_tenia_empleador(
    conexion: sqlite3.Connection,
) -> None:
    guardar(conexion, oferta_guardada())
    conexion.execute(
        "UPDATE ofertas SET empleador = ?, empleador_cita = ?", ("Nombre viejo", "cita vieja")
    )
    conexion.commit()
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    informe = extraer_pendientes(
        conexion, cliente=cliente(), precios=cargar_precios(), forzar=True
    )

    assert informe.procesadas == 1
    assert filas(conexion, "ofertas")[0]["empleador"] == "Acme Analítica, S.L."


# --- Solo las ofertas útiles y con texto (S5) -------------------------------


@respx.mock
def test_solo_se_procesan_las_ofertas_que_pasaron_el_filtro(
    conexion: sqlite3.Connection,
) -> None:
    guardar(
        conexion,
        oferta_guardada(url=f"{URL}-valida", tipo_titulo="Válido"),
        oferta_guardada(url=f"{URL}-relacionada", tipo_titulo="Relacionado"),
        oferta_guardada(url=f"{URL}-descartada", tipo_titulo="Descartado"),
        oferta_guardada(url=f"{URL}-sin-clasificar", tipo_titulo=None),
    )
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    informe = extraer_pendientes(conexion, cliente=cliente(), precios=cargar_precios())

    assert informe.procesadas == 2
    assert ruta.call_count == 2
    pendientes = {fila["url"] for fila in ofertas_pendientes(conexion, forzar=True)}
    assert pendientes == {f"{URL}-valida", f"{URL}-relacionada"}
    descartada = conexion.execute(
        "SELECT empleador FROM ofertas WHERE url = ?", (f"{URL}-descartada",)
    ).fetchone()
    assert descartada["empleador"] is None


@respx.mock
def test_una_oferta_sin_texto_no_gasta_una_llamada(conexion: sqlite3.Connection) -> None:
    """Sin texto guardado no hay de dónde extraer: no se llama al modelo."""
    guardar(conexion, oferta_guardada(descripcion=""))
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    informe = extraer_pendientes(conexion, cliente=cliente(), precios=cargar_precios())

    assert informe.procesadas == 1
    assert informe.no_verificado == 1
    assert ruta.call_count == 0
    assert "texto" in (informe.resultados[0].motivo or "")
    # No se escribe: si mañana una ingesta trae el texto, la oferta se puede
    # extraer. Guardar `No verificado` la cerraría para siempre.
    assert filas(conexion, "ofertas")[0]["empleador"] is None


# --- Tope por pasada --------------------------------------------------------


@respx.mock
def test_el_tope_de_ofertas_por_pasada_se_respeta(conexion: sqlite3.Connection) -> None:
    guardar(
        conexion,
        oferta_guardada(url=f"{URL}-1"),
        oferta_guardada(url=f"{URL}-2"),
        oferta_guardada(url=f"{URL}-3"),
    )
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    informe = extraer_pendientes(
        conexion, cliente=cliente(), precios=cargar_precios(), tope=2
    )

    assert informe.procesadas == 2
    assert informe.pendientes_restantes == 1
    assert ruta.call_count == 2


@respx.mock
def test_el_tope_por_defecto_sale_de_config_precios(
    conexion: sqlite3.Connection,
) -> None:
    precios = dataclasses.replace(
        cargar_precios(),
        presupuesto=dataclasses.replace(
            cargar_precios().presupuesto, max_ofertas_por_pasada_empleador=1
        ),
    )
    guardar(conexion, oferta_guardada(url=f"{URL}-1"), oferta_guardada(url=f"{URL}-2"))
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    informe = extraer_pendientes(conexion, cliente=cliente(), precios=precios)

    assert informe.tope == 1
    assert informe.procesadas == 1
    assert ruta.call_count == 1


# --- Presupuesto y fallos del modelo ----------------------------------------


@respx.mock
def test_el_presupuesto_se_consulta_antes_de_llamar(conexion: sqlite3.Connection) -> None:
    precios = cargar_precios()
    agotado = Presupuesto(
        dataclasses.replace(precios.presupuesto, max_iteraciones_agente=0)
    )
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    resultado = extraer_empleador(
        oferta(),
        cliente=cliente(),
        precios=precios,
        conexion=conexion,
        presupuesto=agotado,
    )

    assert resultado.empleador == NO_VERIFICADO
    assert resultado.llamada is False
    assert "tope" in (resultado.motivo or "")
    assert ruta.call_count == 0


@respx.mock
def test_un_fallo_del_modelo_no_rompe_la_pasada(conexion: sqlite3.Connection) -> None:
    """Un 500 del proveedor deja la oferta en `No verificado` y sigue."""
    respx.post(URL_COMPLETIONS).mock(return_value=respx.MockResponse(500, text="boom"))

    resultado = extraer_empleador(
        oferta(), cliente=cliente(), precios=cargar_precios(), conexion=conexion
    )

    assert resultado.empleador == NO_VERIFICADO
    assert resultado.error
    # Un fallo técnico no es un dato sobre la oferta: la fila se queda como
    # estaba y la oferta se reintenta en la pasada siguiente.
    assert resultado.guardado is False
    ejecucion = filas(conexion, "ejecuciones")[0]
    assert ejecucion["resultado"] == "error"
    assert "500" in (ejecucion["error"] or "")


@respx.mock
def test_una_respuesta_que_no_es_json_deja_no_verificado(
    conexion: sqlite3.Connection,
) -> None:
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat("El empleador es Acme, seguro."))
    )

    resultado = extraer_empleador(
        oferta(), cliente=cliente(), precios=cargar_precios(), conexion=conexion
    )

    assert resultado.empleador == NO_VERIFICADO
    assert "JSON" in (resultado.motivo or "")


# --- Sin guardar ------------------------------------------------------------


@respx.mock
def test_sin_guardar_no_escribe_en_la_base(conexion: sqlite3.Connection) -> None:
    guardar(conexion, oferta_guardada())
    respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    informe = extraer_pendientes(
        conexion, cliente=cliente(), precios=cargar_precios(), escribir=False
    )

    assert informe.con_empleador == 1
    assert informe.coste_eur > 0
    assert filas(conexion, "ofertas")[0]["empleador"] is None
    assert filas(conexion, "ejecuciones") == []
    assert filas(conexion, "interacciones_modelo") == []


# --- Consulta de pendientes -------------------------------------------------


def test_las_pendientes_traen_el_anunciante_y_el_texto(
    conexion: sqlite3.Connection,
) -> None:
    guardar(conexion, oferta_guardada())

    pendientes = ofertas_pendientes(conexion)

    assert len(pendientes) == 1
    fila = pendientes[0]
    assert fila["url"] == URL
    assert fila["empresa"] == "Digital Talent Agency"
    assert fila["descripcion"] == TEXTO
    assert fila["empleador"] is None


# --- Ofertas publicadas por una agencia de selección ------------------------


@respx.mock
def test_las_ofertas_de_agencia_no_se_procesan_y_se_cuentan(
    conexion: sqlite3.Connection,
) -> None:
    """En una oferta de agencia el empleador no está: la agencia lo oculta.

    Gastar una llamada en un nombre que no existe es tirar dinero, así que se
    omiten y se cuentan aparte en el informe.
    """
    guardar(
        conexion,
        oferta_guardada(url=f"{URL}-final"),
        oferta_guardada(url=f"{URL}-agencia", publicada_por_agencia=1),
    )
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    informe = extraer_pendientes(conexion, cliente=cliente(), precios=cargar_precios())

    assert informe.procesadas == 1
    assert informe.omitidas_por_agencia == 1
    assert ruta.call_count == 1
    pendientes = {fila["url"] for fila in ofertas_pendientes(conexion, forzar=True)}
    assert pendientes == {f"{URL}-final"}


@respx.mock
def test_incluir_agencias_procesa_las_ofertas_de_agencia(
    conexion: sqlite3.Connection,
) -> None:
    """La opción existe para poder comprobarlo a mano, no para el día a día."""
    guardar(
        conexion,
        oferta_guardada(url=f"{URL}-final"),
        oferta_guardada(url=f"{URL}-agencia", publicada_por_agencia=1),
    )
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    informe = extraer_pendientes(
        conexion, cliente=cliente(), precios=cargar_precios(), incluir_agencias=True
    )

    assert informe.procesadas == 2
    assert informe.omitidas_por_agencia == 0
    assert ruta.call_count == 2


@respx.mock
def test_una_oferta_de_agencia_no_gasta_la_llamada_ni_pide_cliente(
    conexion: sqlite3.Connection,
) -> None:
    """La omisión se decide antes de tocar el modelo, no después."""
    ruta = respx.post(URL_COMPLETIONS).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(respuesta("Acme Analítica, S.L.", CITA)))
    )

    resultado = extraer_empleador(
        oferta(publicada_por_agencia=1),
        cliente=cliente(),
        precios=cargar_precios(),
        conexion=conexion,
    )

    assert resultado.llamada is False
    assert resultado.empleador == NO_VERIFICADO
    assert "agencia" in (resultado.motivo or "")
    assert ruta.call_count == 0
    assert filas(conexion, "ejecuciones") == []
