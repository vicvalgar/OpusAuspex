"""Pruebas del cliente del modelo (S4 de `odd/tasks/fase-1b-bucle-investigador.md`).

Todo con `respx`: sin red y sin clave real. Lo que se comprueba es el contrato
del proveedor (cabecera `Authorization`, modelo en el cuerpo), el parseo del JSON
—incluido el envuelto en valla de código—, el **único** reintento de reparación y
que la excepción final lleve la respuesta cruda para poder guardarla.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from opus_auspex.agente.modelo import (
    ClienteModelo,
    ErrorHTTPModelo,
    ErrorModelo,
    RespuestaInvalida,
    Uso,
)

RAIZ = Path(__file__).resolve().parents[1]
BASE = "https://mistral.example/v1"
URL = f"{BASE}/chat/completions"
MODELO = "mistral-small-latest"
CLAVE = "clave-de-prueba"
PROMPT = "# Prompt de prueba\n\nDevuelve solo el JSON de la ficha.\n"


def ficha_ficticia() -> dict[str, Any]:
    return json.loads((RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8"))


def respuesta_chat(contenido: str, *, entrada: int = 120, salida: int = 30) -> dict[str, Any]:
    """Cuerpo de respuesta de un `/chat/completions` compatible con OpenAI."""
    return {
        "choices": [{"message": {"role": "assistant", "content": contenido}}],
        "usage": {"prompt_tokens": entrada, "completion_tokens": salida},
    }


def cliente(**cambios: Any) -> ClienteModelo:
    opciones: dict[str, Any] = {
        "api_key": CLAVE,
        "base_url": BASE,
        "modelo": MODELO,
        "prompt_sistema": PROMPT,
    }
    opciones.update(cambios)
    return ClienteModelo(**opciones)


@respx.mock
def test_manda_authorization_y_modelo_y_devuelve_tokens() -> None:
    ruta = respx.post(URL).mock(
        return_value=httpx.Response(200, json=respuesta_chat(json.dumps(ficha_ficticia())))
    )

    respuesta = cliente().pedir_ficha("CONTEXTO DE PRUEBA")

    assert ruta.call_count == 1
    peticion = ruta.calls[0].request
    assert peticion.headers["authorization"] == f"Bearer {CLAVE}"
    cuerpo = json.loads(peticion.content)
    assert cuerpo["model"] == MODELO
    assert cuerpo["temperature"] == 0
    assert "top_p" not in cuerpo
    assert cuerpo["messages"][0]["role"] == "system"
    assert cuerpo["messages"][1] == {"role": "user", "content": "CONTEXTO DE PRUEBA"}

    assert respuesta.uso == Uso(tokens_entrada=120, tokens_salida=30)
    assert respuesta.datos["empresa"] == ficha_ficticia()["empresa"]
    assert respuesta.reintentos == 0


@respx.mock
def test_parsea_json_envuelto_en_valla_de_codigo() -> None:
    contenido = "```json\n" + json.dumps(ficha_ficticia()) + "\n```"
    respx.post(URL).mock(return_value=httpx.Response(200, json=respuesta_chat(contenido)))

    respuesta = cliente().pedir_ficha("contexto")

    assert respuesta.datos["empresa"] == ficha_ficticia()["empresa"]
    assert respuesta.cruda == contenido


@respx.mock
def test_un_json_invalido_dispara_exactamente_un_reintento() -> None:
    rota = '{"empresa": "Solo esto"}'
    ruta = respx.post(URL).mock(
        side_effect=[
            httpx.Response(200, json=respuesta_chat(rota)),
            httpx.Response(200, json=respuesta_chat(json.dumps(ficha_ficticia()))),
        ]
    )

    respuesta = cliente().pedir_ficha("contexto")

    assert ruta.call_count == 2
    assert respuesta.reintentos == 1
    assert respuesta.datos["empresa"] == ficha_ficticia()["empresa"]
    # El reintento acumula el consumo de las dos llamadas.
    assert respuesta.uso == Uso(tokens_entrada=240, tokens_salida=60)

    mensajes = json.loads(ruta.calls[1].request.content)["messages"]
    assert mensajes[-2] == {"role": "assistant", "content": rota}
    assert mensajes[-1]["role"] == "user"
    assert "subnotas" in mensajes[-1]["content"]


@respx.mock
def test_si_el_segundo_intento_falla_la_excepcion_lleva_la_respuesta_cruda() -> None:
    segunda = '{"empresa": "Sigue sin cumplir el esquema"}'
    ruta = respx.post(URL).mock(
        side_effect=[
            httpx.Response(200, json=respuesta_chat("esto no es JSON")),
            httpx.Response(200, json=respuesta_chat(segunda)),
        ]
    )

    with pytest.raises(RespuestaInvalida) as fallo:
        cliente().pedir_ficha("contexto")

    assert ruta.call_count == 2
    assert fallo.value.respuesta_cruda == segunda
    assert fallo.value.errores
    assert fallo.value.uso == Uso(tokens_entrada=240, tokens_salida=60)


@respx.mock
def test_una_cita_que_no_esta_en_el_texto_tambien_pide_reparacion() -> None:
    ficha = ficha_ficticia()
    url = ficha["datos"]["sector"]["fuentes"][0]["url"]
    ruta = respx.post(URL).mock(
        side_effect=[
            httpx.Response(200, json=respuesta_chat(json.dumps(ficha))),
            httpx.Response(200, json=respuesta_chat(json.dumps(ficha))),
        ]
    )

    with pytest.raises(RespuestaInvalida) as fallo:
        cliente().pedir_ficha("contexto", textos_por_url={url: "Otra cosa distinta."})

    assert ruta.call_count == 2
    assert any(url in error for error in fallo.value.errores)


@respx.mock
def test_un_error_http_propaga_el_estado_y_un_trozo_del_cuerpo() -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(500, text="fallo interno del proveedor")
    )

    with pytest.raises(ErrorHTTPModelo) as fallo:
        cliente().pedir_ficha("contexto")

    assert fallo.value.estado == 500
    assert "500" in str(fallo.value)
    assert "fallo interno" in str(fallo.value)


def test_por_defecto_no_inyecta_el_esquema_porque_el_prompt_ya_trae_el_esqueleto() -> None:
    """El esquema completo costaba el 43 % del presupuesto de entrada.

    Con `max_tokens_entrada_por_empresa: 30000`, inyectar el JSON Schema en cada
    petición subía el mensaje de sistema de 11.473 a 18.042 caracteres: el
    esquema solo se comía unos 13k tokens en 8 iteraciones. El prompt ya trae el
    esqueleto exacto de la ficha, que es lo que el spike demostró necesario, así
    que por defecto **no** se inyecta nada.
    """
    sistema = cliente().mensajes("contexto")[0]["content"]

    assert '"$defs"' not in sistema
    assert sistema == PROMPT


def test_inyectar_el_esquema_es_una_opcion_explicita() -> None:
    """La inyección sigue disponible, pero hay que pedirla a propósito."""
    sistema = cliente(inyectar_esquema=True).mensajes("contexto")[0]["content"]

    assert '"$defs"' in sistema
    assert sistema.count('"$defs"') == 1


def test_no_duplica_el_esquema_si_el_prompt_ya_lo_trae() -> None:
    esquema = {"$id": "https://opus-auspex.local/schemas/ficha_empresa.v2.json", "$defs": {}}
    prompt = PROMPT + "\n```json\n" + json.dumps(esquema) + "\n```\n"

    sistema = cliente(prompt_sistema=prompt, inyectar_esquema=True).mensajes("contexto")[0][
        "content"
    ]

    assert sistema.count('"$defs"') == 1


def test_tolera_barra_final_en_la_url_base() -> None:
    assert cliente(base_url=BASE + "/").url_completions == URL


def test_desde_entorno_usa_el_modelo_de_extraccion() -> None:
    variables = {
        "LLM_API_KEY": CLAVE,
        "LLM_BASE_URL": BASE,
        "LLM_MODEL_EXTRACCION": MODELO,
        "LLM_MODEL_VERIFICACION": "mistral-large-latest",
    }

    construido = ClienteModelo.desde_entorno(variables)

    assert construido.modelo == MODELO
    assert construido.base_url == BASE


def test_desde_entorno_falla_si_falta_una_clave() -> None:
    with pytest.raises(ErrorModelo):
        ClienteModelo.desde_entorno({})


@respx.mock
def test_la_reparacion_no_reenvia_un_turno_vacio() -> None:
    """S4: un turno sin contenido ni herramientas no viaja en la reparación.

    Mistral responde `HTTP 400` con el código `3240` («Assistant message must
    have either content or tool_calls, but not none») si se le manda un
    `assistant` vacío. Un turno final vacío no puede romper el reintento.
    """
    ruta = respx.post(URL).mock(
        return_value=httpx.Response(200, json=respuesta_chat(""))
    )
    sujeto = cliente()
    mensajes = [{"role": "user", "content": "Investiga ACME"}]

    turno = sujeto.pedir_turno(mensajes)
    assert turno.contenido == ""

    with pytest.raises(RespuestaInvalida):
        sujeto.interpretar(mensajes, turno)

    reparacion = json.loads(ruta.calls[1].request.content)["messages"]
    vacios = [
        mensaje
        for mensaje in reparacion
        if mensaje["role"] == "assistant"
        and not mensaje.get("content")
        and not mensaje.get("tool_calls")
    ]
    assert vacios == []


@respx.mock
def test_reintenta_429_respetando_retry_after() -> None:
    esperas: list[float] = []
    ruta = respx.post(URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "3"}, text="rate limit"),
            httpx.Response(200, json=respuesta_chat(json.dumps(ficha_ficticia()))),
        ]
    )

    respuesta = cliente(esperar=esperas.append).pedir_ficha("contexto")

    assert ruta.call_count == 2
    assert esperas == [3.0]
    assert respuesta.datos["empresa"] == ficha_ficticia()["empresa"]


@respx.mock
def test_reintenta_503_con_backoff_exponencial_y_propaga_al_agotar() -> None:
    esperas: list[float] = []
    ruta = respx.post(URL).mock(return_value=httpx.Response(503, text="saturado"))

    with pytest.raises(ErrorHTTPModelo) as fallo:
        cliente(max_reintentos_http=2, backoff_base_seg=2.0, esperar=esperas.append).pedir_ficha(
            "contexto"
        )

    assert ruta.call_count == 3
    assert esperas == [2.0, 4.0]
    assert fallo.value.estado == 503


@respx.mock
def test_response_format_solo_se_manda_sin_herramientas() -> None:
    ruta = respx.post(URL).mock(
        return_value=httpx.Response(200, json=respuesta_chat(json.dumps(ficha_ficticia())))
    )
    sujeto = cliente(response_format="json_object")

    sujeto.pedir_turno([{"role": "user", "content": "hola"}])
    cuerpo_sin_tools = json.loads(ruta.calls[0].request.content)
    assert cuerpo_sin_tools["response_format"] == {"type": "json_object"}

    sujeto.pedir_turno(
        [{"role": "user", "content": "hola"}],
        herramientas=[{"type": "function", "function": {"name": "leer_url"}}],
    )
    cuerpo_con_tools = json.loads(ruta.calls[1].request.content)
    assert "response_format" not in cuerpo_con_tools


def test_desde_entorno_lee_response_format_y_permite_omitir_muestreo() -> None:
    construido = ClienteModelo.desde_entorno(
        {
            "LLM_API_KEY": CLAVE,
            "LLM_BASE_URL": BASE,
            "LLM_MODEL_EXTRACCION": MODELO,
            "LLM_RESPONSE_FORMAT": "json_object",
            "LLM_TEMPERATURE": "none",
            "LLM_TOP_P": "omitir",
        }
    )

    assert construido.response_format == "json_object"
    assert construido.temperature is None
    assert construido.top_p is None


@respx.mock
def test_omite_temperature_y_top_p_cuando_son_none() -> None:
    ruta = respx.post(URL).mock(
        return_value=httpx.Response(200, json=respuesta_chat(json.dumps(ficha_ficticia())))
    )

    cliente(temperature=None, top_p=None).pedir_turno(
        [{"role": "user", "content": "hola"}]
    )

    cuerpo = json.loads(ruta.calls[0].request.content)
    assert "temperature" not in cuerpo
    assert "top_p" not in cuerpo


@respx.mock
def test_endpoint_local_funciona_sin_api_key() -> None:
    url_local = "http://127.0.0.1:11434/v1/chat/completions"
    ruta = respx.post(url_local).mock(
        return_value=httpx.Response(200, json=respuesta_chat(json.dumps(ficha_ficticia())))
    )

    construido = ClienteModelo.desde_entorno(
        {
            "LLM_BASE_URL": "http://127.0.0.1:11434/v1",
            "LLM_MODEL_EXTRACCION": "modelo-local",
        }
    )
    respuesta = construido.pedir_ficha("contexto")

    assert ruta.call_count == 1
    assert "authorization" not in ruta.calls[0].request.headers
    assert respuesta.datos["empresa"] == ficha_ficticia()["empresa"]
