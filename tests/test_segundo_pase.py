"""Pruebas del segundo pase de verificación (S2).

Todo con `respx`: sin red y sin clave real. Lo que se comprueba es el alcance del
pase (solo reputación y exclusiones), que un fallo del modelo **no** rompe la
evaluación, que el presupuesto se consulta antes de llamar y que el consumo real
queda registrado en `ejecuciones` e `interacciones_modelo`.

La ficha de partida es la del repositorio (`data/ejemplo_ficha_FICTICIA.json`), y
la puntuación se calcula con `calcular_evaluacion` de verdad: así se ve que una
empresa sin segundo pase se puntúa con lo que tenga y la cobertura lo refleja.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import respx

from opus_auspex.agente.modelo import ClienteModelo
from opus_auspex.agente.presupuesto import Presupuesto
from opus_auspex.agente.puntuacion import calcular_evaluacion
from opus_auspex.agente.segundo_pase import (
    CRITERIO_REPUTACION,
    ResultadoSegundoPase,
    aplicar_a_ficha,
    cliente_verificador,
    construir_contexto,
    segundo_pase,
)
from opus_auspex.config import cargar_criterios, cargar_precios
from opus_auspex.datos.db import preparar

RAIZ = Path(__file__).resolve().parents[1]
BASE = "https://mistral.example/v1"
URL = f"{BASE}/chat/completions"
MODELO = "mistral-large-latest"
CLAVE = "clave-de-prueba"
PROMPT = "# Prompt de prueba del verificador\n\nDevuelve solo JSON.\n"
PAGINA = "https://acme.example/sobre-nosotros"


def ficha_de_ejemplo() -> dict[str, Any]:
    """Ficha válida del repositorio, con todas las fuentes en la misma página."""
    ficha = json.loads(
        (RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8")
    )
    for dato in ficha["datos"].values():
        for fuente in dato["fuentes"]:
            fuente["url"] = PAGINA
    return ficha


def texto_de(ficha: dict[str, Any]) -> str:
    """Texto descargado que contiene todas las citas de la ficha."""
    citas = [
        fuente["cita"] for dato in ficha["datos"].values() for fuente in dato["fuentes"]
    ]
    return "Texto de la página de prueba. " + " ".join(citas) + " Fin del texto."


def cliente(prompt: str = PROMPT) -> ClienteModelo:
    return ClienteModelo(
        api_key=CLAVE,
        base_url=BASE,
        modelo=MODELO,
        prompt_sistema=prompt,
    )


def respuesta_chat(contenido: str, *, entrada: int = 900, salida: int = 120) -> dict[str, Any]:
    """Cuerpo de respuesta de un `/chat/completions` compatible con OpenAI."""
    return {
        "choices": [{"message": {"role": "assistant", "content": contenido}}],
        "usage": {"prompt_tokens": entrada, "completion_tokens": salida},
    }


def respuesta_buena() -> dict[str, Any]:
    """Lo que contesta un verificador que encuentra un problema real."""
    return {
        "veredicto": "corregir",
        "correcciones": [
            {
                "campo": "excluida",
                "valor_nuevo": True,
                "motivo": "ERE de 300 personas en 2024",
                "fuente_url": PAGINA,
            }
        ],
        "subnotas_a_ajustar": [
            {
                "criterio": CRITERIO_REPUTACION,
                "nota_nueva": 4,
                "motivo": "El ERE de 2024 está documentado en la fuente citada.",
            }
        ],
        "pendiente": ["Comprobar si el ERE sigue abierto"],
        "avisos": [],
    }


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


def filas(conexion: sqlite3.Connection, tabla: str) -> list[sqlite3.Row]:
    return list(conexion.execute(f"SELECT * FROM {tabla}"))


# --- Alcance del pase (S2) ---------------------------------------------------


@respx.mock
def test_devuelve_la_subnota_y_la_exclusion_cuando_el_modelo_responde_bien() -> None:
    respx.post(URL).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json.dumps(respuesta_buena()))
        )
    )
    ficha = ficha_de_ejemplo()

    resultado = segundo_pase(
        ficha,
        cliente=cliente(),
        textos_por_url={PAGINA: texto_de(ficha)},
    )

    assert resultado.ok
    assert resultado.veredicto == "corregir"
    assert set(resultado.subnotas) == {CRITERIO_REPUTACION}
    assert resultado.subnotas[CRITERIO_REPUTACION]["nota"] == 4.0
    assert resultado.subnotas[CRITERIO_REPUTACION]["no_verificado"] is False
    assert "ERE de 2024" in resultado.subnotas[CRITERIO_REPUTACION]["evidencia"]
    assert resultado.excluida is True
    assert resultado.motivo_exclusion == "ERE de 300 personas en 2024"
    assert resultado.pendiente == ("Comprobar si el ERE sigue abierto",)


@respx.mock
def test_la_ficha_corregida_puntua_con_lo_que_dice_el_segundo_pase() -> None:
    respx.post(URL).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json.dumps(respuesta_buena()))
        )
    )
    ficha = ficha_de_ejemplo()
    criterios = cargar_criterios()

    resultado = segundo_pase(
        ficha, cliente=cliente(), textos_por_url={PAGINA: texto_de(ficha)}
    )
    evaluada = aplicar_a_ficha(ficha, resultado)
    evaluacion = calcular_evaluacion(evaluada, criterios)

    assert evaluada["excluida"] is True
    assert evaluada["motivo_exclusion"] == "ERE de 300 personas en 2024"
    assert evaluada["subnotas"][CRITERIO_REPUTACION]["nota"] == 4.0
    assert evaluacion.excluida
    assert evaluacion.nota_encaje == 0.0
    assert evaluacion.banda == criterios.banda_excluida
    # La ficha de entrada no se muta: el verificador produce vistas nuevas.
    assert ficha["excluida"] is False
    assert ficha["subnotas"][CRITERIO_REPUTACION]["nota"] != 4.0


@respx.mock
def test_solo_acepta_ajustes_de_reputacion() -> None:
    respuesta = respuesta_buena()
    respuesta["subnotas_a_ajustar"] = [
        {"criterio": "salud_financiera", "nota_nueva": 1, "motivo": "sospechosa"},
        {"criterio": "madurez_datos_y_stack", "nota_nueva": 2, "motivo": "poca"},
    ]
    respx.post(URL).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat(json.dumps(respuesta)))
    )

    resultado = segundo_pase(ficha_de_ejemplo(), cliente=cliente())

    assert resultado.subnotas == {}
    assert any("salud_financiera" in aviso for aviso in resultado.avisos)


# --- Un fallo del modelo no rompe la evaluación ------------------------------


@respx.mock
def test_un_fallo_del_modelo_devuelve_vacio_e_informa() -> None:
    respx.post(URL).mock(return_value=respx.MockResponse(500, text="boom"))
    ficha = ficha_de_ejemplo()

    resultado = segundo_pase(ficha, cliente=cliente())

    assert not resultado.ok
    assert resultado.vacio
    assert "500" in (resultado.error or "")
    assert resultado.subnotas == {}
    assert resultado.excluida is None
    # Y la ficha se sigue pudiendo puntuar con lo que traía.
    evaluada = aplicar_a_ficha(ficha, resultado)
    assert evaluada == ficha
    assert calcular_evaluacion(evaluada, cargar_criterios()).nota_encaje > 0


@respx.mock
def test_una_respuesta_que_no_es_json_devuelve_vacio_e_informa() -> None:
    respx.post(URL).mock(
        return_value=respx.MockResponse(200, json=respuesta_chat("no soy JSON"))
    )

    resultado = segundo_pase(ficha_de_ejemplo(), cliente=cliente())

    assert not resultado.ok
    assert resultado.vacio
    assert "JSON" in (resultado.error or "")


@respx.mock
def test_el_presupuesto_se_consulta_antes_de_llamar() -> None:
    ruta = respx.post(URL).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json.dumps(respuesta_buena()))
        )
    )
    agotado = Presupuesto(cargar_precios().presupuesto)
    for _ in range(agotado.topes.max_iteraciones_agente):
        agotado.registrar_iteracion()

    resultado = segundo_pase(ficha_de_ejemplo(), cliente=cliente(), presupuesto=agotado)

    assert not ruta.called
    assert not resultado.ok
    assert resultado.vacio
    assert "iteraciones" in (resultado.error or "")


# --- Registro del consumo (S2) ----------------------------------------------


@respx.mock
def test_registra_la_ejecucion_y_la_interaccion_del_verificador(
    conexion: sqlite3.Connection,
) -> None:
    respx.post(URL).mock(
        return_value=respx.MockResponse(
            200, json=respuesta_chat(json.dumps(respuesta_buena()), entrada=900, salida=120)
        )
    )
    precios = cargar_precios()

    resultado = segundo_pase(
        ficha_de_ejemplo(), cliente=cliente(), conexion=conexion, precios=precios
    )

    ejecuciones = filas(conexion, "ejecuciones")
    assert len(ejecuciones) == 1
    ejecucion = ejecuciones[0]
    assert ejecucion["tipo"] == "verificacion"
    assert ejecucion["modelo"] == MODELO
    assert ejecucion["tokens_entrada"] == 900
    assert ejecucion["tokens_salida"] == 120
    assert ejecucion["resultado"] == "ok"
    assert ejecucion["error"] is None
    assert ejecucion["coste_estimado_eur"] == pytest.approx(
        precios.coste_eur(MODELO, 900, 120)
    )
    assert resultado.coste_eur == pytest.approx(precios.coste_eur(MODELO, 900, 120))

    interacciones = filas(conexion, "interacciones_modelo")
    assert len(interacciones) == 1
    interaccion = interacciones[0]
    assert interaccion["ejecucion_id"] == ejecucion["id"]
    assert interaccion["rol"] == "verificador"
    assert interaccion["modelo"] == MODELO
    assert interaccion["respuesta_cruda"] == resultado.respuesta_cruda
    assert interaccion["prompt_hash"]


@respx.mock
def test_un_fallo_del_modelo_tambien_queda_registrado(
    conexion: sqlite3.Connection,
) -> None:
    respx.post(URL).mock(return_value=respx.MockResponse(500, text="boom"))

    segundo_pase(ficha_de_ejemplo(), cliente=cliente(), conexion=conexion)

    ejecuciones = filas(conexion, "ejecuciones")
    assert len(ejecuciones) == 1
    assert ejecuciones[0]["tipo"] == "verificacion"
    assert ejecuciones[0]["resultado"] == "error"
    assert "500" in ejecuciones[0]["error"]
    # Sin respuesta del modelo no hay interacción que guardar.
    assert filas(conexion, "interacciones_modelo") == []


# --- Contexto y prompt -------------------------------------------------------


def test_el_contexto_lleva_la_ficha_y_los_extractos_de_las_fuentes() -> None:
    ficha = ficha_de_ejemplo()

    contexto = construir_contexto(ficha, {PAGINA: texto_de(ficha)})

    assert "## Ficha del investigador" in contexto
    assert "Dato: sector" in contexto
    assert ficha["datos"]["sector"]["fuentes"][0]["cita"] in contexto
    # El extracto es el párrafo que contiene la cita, no la página entera.
    assert "Fin del texto" in contexto
    assert "no se descargó" not in contexto


def test_sin_texto_descargado_lo_dice_en_vez_de_inventarlo() -> None:
    contexto = construir_contexto(ficha_de_ejemplo(), {})

    assert "no se descargó el texto de esta URL" in contexto


def test_el_tope_de_caracteres_recorta_extractos_y_no_la_ficha() -> None:
    ficha = ficha_de_ejemplo()

    contexto = construir_contexto(
        ficha, {PAGINA: texto_de(ficha)}, max_caracteres=900
    )

    assert "## Ficha del investigador" in contexto
    assert "tope de caracteres del contexto" in contexto


def test_el_cliente_del_verificador_usa_el_prompt_del_verificador() -> None:
    construido = cliente_verificador(
        {
            "LLM_API_KEY": CLAVE,
            "LLM_BASE_URL": BASE,
            "LLM_MODEL_VERIFICACION": MODELO,
        }
    )

    assert construido.modelo == MODELO
    assert "revisor independiente" in construido.prompt_sistema
    assert "ficha" in construido.prompt_sistema.lower()


def test_un_resultado_vacio_no_toca_la_ficha() -> None:
    ficha = ficha_de_ejemplo()

    assert aplicar_a_ficha(ficha, ResultadoSegundoPase()) == ficha
