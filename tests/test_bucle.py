"""Pruebas del bucle del investigador (S1-S6 de `odd/tasks/fase-1b-bucle-investigador.md`).

Todo con `respx` para el modelo y una base SQLite temporal: sin red y sin la base
real. Las tres herramientas (`resolver_web_empresa`, `leer_url`,
`buscar_en_fuente`) se sustituyen por dobles para que la prueba hable solo del
bucle: del orden de las consultas al presupuesto, del corte y del turno final.
Que `leer_url` reciba el dominio de la empresa sí se comprueba, porque es lo que
hace que la allowlist acepte la web corporativa.

Los topes nunca se escriben en la prueba: se cambian con `dataclasses.replace`
sobre los reales de `config/precios.yaml`.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from opus_auspex.agente.bucle import (
    HERRAMIENTA_BUSCAR,
    HERRAMIENTA_LEER_URL,
    HERRAMIENTA_RESOLVER,
    RESULTADO_ERROR,
    RESULTADO_OK,
    RESULTADO_TOPE,
    investigar,
)
from opus_auspex.agente.confirmar_web import ResultadoConfirmacion
from opus_auspex.agente.modelo import ClienteModelo
from opus_auspex.agente.presupuesto import Consumo, Presupuesto
from opus_auspex.config import Presupuesto as TopesPresupuesto
from opus_auspex.config import cargar_fuentes, cargar_precios
from opus_auspex.datos.db import preparar
from opus_auspex.tools.leer_url import (
    DescargaFallida,
    Lectura,
    RobotsDeniega,
    TextoNoExtraible,
    UrlNoPermitida,
)

RAIZ = Path(__file__).resolve().parents[1]
BASE = "https://mistral.example/v1"
URL_MODELO = f"{BASE}/chat/completions"
MODELO = "mistral-small-latest"
CLAVE = "clave-de-prueba"
PROMPT = "# Prompt de prueba\n\nDevuelve solo el JSON de la ficha.\n"

EMPRESA = "ACME"
WEB = "https://acme.example"
PAGINA = "https://acme.example/sobre-nosotros"
OTRA_PAGINA = "https://acme.example/empleo"

#: Texto de la portada de la empresa: el que se lee para comprobar que la web
#: es la empresa (S8). Las pruebas que no van sobre la lectura de la portada lo
#: sirven para que la comprobación no se mezcle con lo que prueban.
PORTADA_EMPRESA = "ACME - Portada de la empresa investigada, con su menú."

#: Rutas de entrada del archivo real, ya pegadas al host de la prueba (S1).
RUTAS_DE_ENTRADA = tuple(
    f"{WEB}{ruta}" for ruta in cargar_fuentes().rutas_de_entrada
)
ENTRADA = RUTAS_DE_ENTRADA[0]


# --- Piezas de prueba -------------------------------------------------------


def ficha_de_ejemplo() -> dict[str, Any]:
    return json.loads(
        (RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8")
    )


def ficha_con_citas(url: str) -> dict[str, Any]:
    """Ficha válida del repositorio, con todas las fuentes apuntando a `url`."""
    ficha = ficha_de_ejemplo()
    for dato in ficha["datos"].values():
        for fuente in dato["fuentes"]:
            fuente["url"] = url
    return ficha


def texto_de(ficha: dict[str, Any]) -> str:
    """Texto descargado que contiene literalmente todas las citas de la ficha."""
    citas = [
        fuente["cita"]
        for dato in ficha["datos"].values()
        for fuente in dato["fuentes"]
    ]
    return "Texto de la página de prueba. " + " ".join(citas) + " Fin del texto."


def ficha_sin_datos() -> dict[str, Any]:
    """Ficha válida sin una sola cita: todo "No verificado" (S8 al revés)."""
    ficha = ficha_de_ejemplo()
    for campo in ficha["datos"]:
        ficha["datos"][campo] = {
            "valor": "No verificado",
            "tipo": "no_verificado",
            "confianza": "Baja",
            "fuentes": [],
            "nota": None,
        }
    ficha["datos_a_verificar_a_mano"] = []
    return ficha


def respuesta_turno(
    contenido: str = "",
    *,
    llamadas: list[tuple[str, dict[str, Any]]] | None = None,
    entrada: int = 100,
    salida: int = 20,
) -> dict[str, Any]:
    """Cuerpo de un `/chat/completions` con o sin llamadas a herramienta."""
    mensaje: dict[str, Any] = {"role": "assistant", "content": contenido}
    if llamadas:
        mensaje["tool_calls"] = [
            {
                "id": f"call_{indice}",
                "type": "function",
                "function": {"name": nombre, "arguments": json.dumps(argumentos)},
            }
            for indice, (nombre, argumentos) in enumerate(llamadas)
        ]
    return {
        "choices": [{"message": mensaje}],
        "usage": {"prompt_tokens": entrada, "completion_tokens": salida},
    }


def lectura(
    url: str, texto: str, candidatas: tuple[str, ...] = ()
) -> Lectura:
    return Lectura(
        url=url,
        texto=texto,
        http_status=200,
        content_type="text/html",
        bytes=len(texto),
        desde_cache=False,
        paginas_candidatas=candidatas,
    )


class HerramientasFalsas:
    """Dobles de las tres herramientas, con registro de lo que se pidió."""

    def __init__(
        self,
        textos: dict[str, str] | None = None,
        *,
        web: str | None = WEB,
        fallos: dict[str, Exception] | None = None,
        ofertas: list[dict[str, str]] | None = None,
        candidatas: dict[str, tuple[str, ...]] | None = None,
        confirmacion: ResultadoConfirmacion | None = None,
    ) -> None:
        self.textos = textos or {}
        self.web = web
        self.fallos = fallos or {}
        self.ofertas = ofertas if ofertas is not None else []
        self.candidatas = candidatas or {}
        self.confirmacion = confirmacion or ResultadoConfirmacion(
            es_la_empresa=True, motivo="la portada es de la empresa"
        )
        self.leidas: list[tuple[str, frozenset[str]]] = []
        self.resueltas: list[str] = []
        self.buscadas: list[tuple[str, tuple[str, ...]]] = []
        self.confirmadas: list[tuple[str, str, str]] = []

    def resolver(self, nombre: str, **_: Any) -> str | None:
        self.resueltas.append(nombre)
        if "resolver" in self.fallos:
            raise self.fallos["resolver"]
        return self.web

    def leer(self, url: str, *, dominios_empresa: frozenset[str] = frozenset(), **_: Any) -> Lectura:
        self.leidas.append((url, dominios_empresa))
        if url in self.fallos:
            raise self.fallos[url]
        texto = self.textos.get(url)
        if texto is None:
            raise DescargaFallida(
                f"La página {url} respondió HTTP 404; ese estado no se reintenta"
            )
        return lectura(url, texto, self.candidatas.get(url, ()))

    def confirmar(self, empresa: str, url: str, texto: str, **_: Any) -> ResultadoConfirmacion:
        """Doble de la confirmación por contenido: nunca llama a un modelo."""
        self.confirmadas.append((empresa, url, texto))
        return self.confirmacion

    def buscar(self, fuente: str, palabras: tuple[str, ...] = (), **_: Any) -> list[dict[str, str]]:
        self.buscadas.append((fuente, tuple(palabras)))
        if "buscar" in self.fallos:
            raise self.fallos["buscar"]
        return self.ofertas


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


@pytest.fixture()
def cliente() -> ClienteModelo:
    return ClienteModelo(
        api_key=CLAVE,
        base_url=BASE,
        modelo=MODELO,
        prompt_sistema=PROMPT,
    )


def presupuesto(**cambios: int) -> Presupuesto:
    """Presupuesto con los topes reales del proyecto y los cambios de la prueba."""
    topes: TopesPresupuesto = dataclasses.replace(
        cargar_precios().presupuesto, **cambios
    )
    return Presupuesto(topes)


def test_reservar_deja_libre_el_turno_de_cierre() -> None:
    """S3: el bucle trabaja con una iteración apartada para el cierre.

    Sin la reserva, el bucle gastaba el último turno trabajando y después no
    cabía el cierre: la ejecución se perdía sin ficha.
    """
    sujeto = presupuesto(max_iteraciones_agente=2)

    assert sujeto.puede_iterar(reservar=1)
    sujeto.registrar_iteracion()

    decision = sujeto.puede_iterar(reservar=1)
    assert not decision
    assert "reservados para el cierre" in (decision.motivo or "")
    # El turno que se apartó sigue disponible para `_intentar_cierre`.
    assert sujeto.puede_iterar()


def test_reservar_deja_libres_los_tokens_del_cierre() -> None:
    """S3: los tokens del cierre se apartan antes de gastar el turno de trabajo."""
    sujeto = presupuesto(max_tokens_entrada_por_empresa=100)

    assert sujeto.puede_gastar_tokens(entrada=60, reservar=30)
    assert not sujeto.puede_gastar_tokens(entrada=80, reservar=30)
    # Sin reserva, el cierre cabe: eso es lo que se apartó.
    assert sujeto.puede_gastar_tokens(entrada=80)


# --- S1: el presupuesto se consulta antes de cada herramienta ---------------


@respx.mock
def test_corta_cuando_el_presupuesto_no_permite_la_siguiente_pagina(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S1: la segunda página no se descarga y el motivo viaja en el resultado."""
    ficha = ficha_con_citas(WEB)
    herramientas = HerramientasFalsas({WEB: texto_de(ficha)})
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            # Cierre: el modelo entrega la ficha con lo que ya leyó (S2).
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        presupuesto=presupuesto(max_paginas_leidas_por_empresa=1),
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_TOPE
    assert resultado.motivo is not None
    assert "páginas" in resultado.motivo
    # La página que pide el modelo no se pidió: el corte ocurre ANTES de la
    # llamada. La única página del presupuesto la gastó la portada de la web
    # resuelta, que se lee para comprobar que es la empresa (S8).
    assert [url for url, _ in herramientas.leidas] == [WEB]
    assert resultado.consumo.paginas_leidas == 1
    # S2: la ejecución no se descarta; se guarda la ficha con lo obtenido.
    assert resultado.ficha is not None
    assert any(
        "cortada" in pendiente.lower()
        for pendiente in resultado.ficha["datos_a_verificar_a_mano"]
    )
    assert ruta.call_count == 2


@respx.mock
def test_el_corte_por_iteraciones_todavia_pide_el_cierre(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S3: la última iteración se aparta para el cierre en vez de gastarse.

    Antes el bucle usaba las dos iteraciones trabajando y después no cabía el
    cierre, así que la ejecución se guardaba sin ficha.
    """
    ficha = ficha_con_citas(WEB)
    herramientas = HerramientasFalsas({WEB: texto_de(ficha), PAGINA: texto_de(ficha)})

    def responder(peticion: httpx.Request) -> httpx.Response:
        """Sigue pidiendo herramientas hasta que se le pide el cierre."""
        mensajes = json.loads(peticion.content)["messages"]
        if any("Se ha agotado el presupuesto" in str(m.get("content") or "") for m in mensajes):
            return httpx.Response(200, json=respuesta_turno(json.dumps(ficha)))
        return httpx.Response(
            200,
            json=respuesta_turno(
                llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
            ),
        )

    ruta = respx.post(URL_MODELO).mock(side_effect=responder)

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        presupuesto=presupuesto(max_iteraciones_agente=2),
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_TOPE
    assert resultado.motivo is not None
    assert "iteraciones" in resultado.motivo
    assert resultado.consumo.iteraciones == 2
    assert ruta.call_count == 2
    # S3: el turno apartado se usa para el cierre y la ficha se guarda.
    assert resultado.ficha is not None
    assert any(
        "cortada" in pendiente.lower()
        for pendiente in resultado.ficha["datos_a_verificar_a_mano"]
    )
    # S4: ningún `assistant` vacío viaja al proveedor.
    for peticion in ruta.calls:
        enviados = json.loads(peticion.request.content)["messages"]
        assert all(
            mensaje.get("content") or mensaje.get("tool_calls")
            for mensaje in enviados
            if mensaje["role"] == "assistant"
        )


# --- S3: un turno sin herramientas es el final ------------------------------


@respx.mock
def test_un_turno_sin_herramientas_termina_el_bucle(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S3: el modelo contesta con la ficha y no se le vuelve a llamar."""
    herramientas = HerramientasFalsas({WEB: PORTADA_EMPRESA})
    ruta = respx.post(URL_MODELO).mock(
        return_value=httpx.Response(
            200, json=respuesta_turno(json.dumps(ficha_sin_datos()))
        )
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK
    assert resultado.consumo.iteraciones == 1
    assert ruta.call_count == 1
    # La única lectura es la portada de la web resuelta, que el código pide para
    # comprobar que es la empresa (S8); el modelo no pidió ninguna herramienta.
    assert [url for url, _ in herramientas.leidas] == [WEB]


# --- S5, S6 y S10: despacho de herramientas, contexto y respuesta cruda -----


@respx.mock
def test_una_ficha_valida_produce_resultado_ok(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """El camino completo: leer una página, citarla y entregar la ficha."""
    ficha = ficha_con_citas(PAGINA)
    herramientas = HerramientasFalsas({WEB: PORTADA_EMPRESA, PAGINA: texto_de(ficha)})
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK
    assert resultado.motivo is None
    assert resultado.ficha is not None
    assert resultado.ficha["empresa"] == ficha["empresa"]
    assert resultado.respuesta_cruda == json.dumps(ficha)
    # La portada (S8) y la página que pidió el modelo, en ese orden.
    assert [pagina.url for pagina in resultado.paginas] == [WEB, PAGINA]
    # Las 7 citas de la ficha de ejemplo aparecen en el texto descargado.
    assert resultado.citas_validas == 7
    # Siete de los ocho campos traen dato; `practicas_programa` es "No verificado".
    assert resultado.campos_rellenos == 7
    assert resultado.prompt_hash
    assert ruta.call_count == 2

    # El segundo turno lleva el texto de la página en el contexto (S6) y el
    # acuse de la herramienta, no la página entera.
    segundo = json.loads(ruta.calls[1].request.content)
    contenidos = [mensaje.get("content") or "" for mensaje in segundo["messages"]]
    assert any("URL: " + PAGINA in contenido for contenido in contenidos)
    acuse = [m for m in segundo["messages"] if m["role"] == "tool"]
    assert len(acuse) == 1
    assert "contexto" in acuse[0]["content"]
    assert texto_de(ficha) not in acuse[0]["content"]


@respx.mock
def test_si_la_descarga_redirige_la_cita_con_la_url_pedida_cuenta(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """La URL final y la pedida se quedan con el mismo texto.

    Cuando la descarga redirige, el modelo solo conoce la URL que pidió y por
    ella cita. Con el texto indexado solo bajo la URL final, el validador no
    encontraba el texto de la cita y la ficha entera se degradaba sin motivo.
    """
    ficha = ficha_con_citas(PAGINA)
    url_final = PAGINA + "-canonica"
    herramientas = HerramientasFalsas({WEB: PORTADA_EMPRESA, PAGINA: texto_de(ficha)})

    def leer_redirigida(
        url: str, *, dominios_empresa: frozenset[str] = frozenset(), **_: Any
    ) -> Lectura:
        lectura_original = herramientas.leer(url, dominios_empresa=dominios_empresa)
        if url == PAGINA:
            return lectura(url_final, herramientas.textos[PAGINA])
        return lectura_original

    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=leer_redirigida,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK, resultado.motivo
    assert resultado.citas_validas == 7
    assert PAGINA in resultado.textos_por_url
    assert url_final in resultado.textos_por_url
    assert ruta.call_count == 2


@respx.mock
def test_declara_las_tres_herramientas_y_el_dominio_de_la_empresa(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """Las herramientas van en `tools` y `leer_url` recibe el dominio de la empresa."""
    ficha = ficha_con_citas(PAGINA)
    herramientas = HerramientasFalsas({WEB: PORTADA_EMPRESA, PAGINA: texto_de(ficha)})
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha))),
        ]
    )

    investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    cuerpo = json.loads(ruta.calls[0].request.content)
    nombres = [herramienta["function"]["name"] for herramienta in cuerpo["tools"]]
    assert nombres == [HERRAMIENTA_LEER_URL, HERRAMIENTA_RESOLVER, HERRAMIENTA_BUSCAR]
    assert cuerpo["tools"][0]["function"]["parameters"]["required"] == ["url"]

    # El dominio de la empresa viaja para que la allowlist lo acepte. La primera
    # lectura es la portada de la web resuelta (S8), que ya llega con el dominio
    # registrado.
    assert herramientas.leidas == [
        (WEB, frozenset({"acme.example"})),
        (PAGINA, frozenset({"acme.example"})),
    ]
    # La web se resolvió antes del primer turno.
    assert herramientas.resueltas == [EMPRESA]


@respx.mock
def test_un_404_se_anota_y_el_modelo_decide(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S5: un 404 no se reintenta; se cuenta al modelo y la ejecución sigue."""
    herramientas = HerramientasFalsas({WEB: PORTADA_EMPRESA})
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha_sin_datos()))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK
    # La única página pagada es la portada de la comprobación (S8); el 404 no
    # gasta página y no bloquea el dominio.
    assert resultado.consumo.paginas_leidas == 1
    segundo = json.loads(ruta.calls[1].request.content)
    acuse = [m for m in segundo["messages"] if m["role"] == "tool"][0]["content"]
    assert "404" in acuse
    assert acuse.startswith("ERROR")


# --- Dominios bloqueados: no se insiste contra ellos -------------------------


@respx.mock
def test_un_dominio_denegado_por_robots_no_se_vuelve_a_pedir(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """Un `robots.txt` que deniega bloquea el dominio para el resto del bucle.

    Es el defecto que destapó la aceptación: el modelo insistía con otra URL del
    mismo dominio hasta agotar los tokens de entrada sin leer una sola página.
    """
    herramientas = HerramientasFalsas(
        {WEB: PORTADA_EMPRESA},
        fallos={PAGINA: RobotsDeniega(f"robots.txt no permite leer {PAGINA}: HTTP 403")},
    )
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            # Insiste con otra URL del mismo dominio, y con el host `www.`:
            # ninguna de las dos debe llegar a `leer`.
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": "https://www.acme.example/empleo"})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha_sin_datos()))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK
    # Solo la primera URL llegó a `leer_url`: la segunda no generó llamada. La
    # lectura previa es la portada de la comprobación (S8), la única página
    # pagada.
    assert [url for url, _ in herramientas.leidas] == [WEB, PAGINA]
    assert resultado.consumo.paginas_leidas == 1
    # El contador de llamadas evitadas viaja en el resultado.
    assert resultado.llamadas_evitadas == 1

    # Los dos acuses dicen que el dominio está bloqueado y que no se insista.
    tercero = json.loads(ruta.calls[2].request.content)
    acuses = [m["content"] for m in tercero["messages"] if m["role"] == "tool"]
    assert len(acuses) == 2
    for acuse in acuses:
        assert acuse.startswith("ERROR")
        assert "robots.txt" in acuse
        assert "bloqueado" in acuse
        assert "No vuelvas a pedir" in acuse
        assert "otra fuente" in acuse


@respx.mock
def test_una_url_no_permitida_bloquea_el_dominio(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """Un fallo definitivo de dominio (`UrlNoPermitida`) tampoco se reintenta."""
    herramientas = HerramientasFalsas(
        {WEB: PORTADA_EMPRESA},
        fallos={
            PAGINA: UrlNoPermitida(
                f"El dominio de {PAGINA} no está en la allowlist de config/fuentes.yaml"
            )
        }
    )
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": OTRA_PAGINA})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha_sin_datos()))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert [url for url, _ in herramientas.leidas] == [WEB, PAGINA]
    assert resultado.llamadas_evitadas == 1
    tercero = json.loads(ruta.calls[2].request.content)
    acuse = [m for m in tercero["messages"] if m["role"] == "tool"][1]["content"]
    assert "allowlist" in acuse
    assert "No vuelvas a pedir" in acuse


@respx.mock
def test_un_timeout_no_bloquea_el_dominio(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """Un fallo transitorio no cierra el dominio: otra ruta se puede probar."""
    ficha = ficha_con_citas(OTRA_PAGINA)
    herramientas = HerramientasFalsas(
        {WEB: PORTADA_EMPRESA, OTRA_PAGINA: texto_de(ficha)},
        fallos={
            PAGINA: DescargaFallida(
                f"La página {PAGINA} agotó los reintentos: timeout de lectura"
            )
        },
    )
    respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": OTRA_PAGINA})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    # La segunda URL del mismo dominio sí se pidió: el timeout es transitorio.
    assert [url for url, _ in herramientas.leidas] == [WEB, PAGINA, OTRA_PAGINA]
    assert resultado.llamadas_evitadas == 0
    assert resultado.resultado == RESULTADO_OK
    # La portada de la comprobación (S8) y la página que sí se leyó.
    assert resultado.consumo.paginas_leidas == 2


@respx.mock
def test_buscar_en_fuente_devuelve_un_resumen_y_no_el_listado(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """El acuse de `buscar_en_fuente` resume: el listado entero no cabe."""
    ofertas = [
        {
            "titulo": f"Analista de datos {numero}",
            "empresa": EMPRESA,
            "ubicacion": "Sevilla",
            "url": f"https://getmanfred.com/ofertas-empleo/{numero}/x",
        }
        for numero in range(30)
    ]
    herramientas = HerramientasFalsas(ofertas=ofertas)
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_BUSCAR, {"fuente": "manfred", "palabras": ["datos"]})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha_sin_datos()))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK
    assert resultado.consumo.busquedas == 2  # la web inicial y la búsqueda
    assert herramientas.buscadas == [("manfred", ("datos",))]
    segundo = json.loads(ruta.calls[1].request.content)
    acuse = [m for m in segundo["messages"] if m["role"] == "tool"][0]["content"]
    assert "30 oferta(s)" in acuse
    assert "Analista de datos 29" not in acuse


# --- Errores del modelo y reparación (S4) -----------------------------------


@respx.mock
def test_un_error_del_modelo_deja_resultado_error(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    herramientas = HerramientasFalsas()
    respx.post(URL_MODELO).mock(return_value=httpx.Response(500, text="fallo interno"))

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_ERROR
    assert resultado.ficha is None
    assert resultado.motivo is not None
    assert "500" in resultado.motivo


@respx.mock
def test_una_ficha_invalida_tras_la_reparacion_deja_la_respuesta_cruda(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S4: un solo reintento; si el segundo también falla, se guarda la cruda."""
    rota = '{"empresa": "Solo esto"}'
    herramientas = HerramientasFalsas()
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(200, json=respuesta_turno(rota)),
            httpx.Response(200, json=respuesta_turno(rota)),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_ERROR
    assert resultado.ficha is None
    assert resultado.respuesta_cruda == rota
    assert resultado.errores
    assert ruta.call_count == 2


# --- La oferta concreta: contexto y track (gate del track A) ----------------

#: Oferta tal como la devuelve la tabla `ofertas` (con el nombre de la empresa).
OFERTA = {
    "titulo": "Prácticas de datos (SQL y Power BI)",
    "tipo_titulo": "Válido",
    "empresa": EMPRESA,
    "ciudad": "Sevilla",
    "pais": "España",
    "modalidad": "Híbrido",
    "retribucion_texto": "900 - 1000 €",
    "fecha_publicacion": "2026-11-01",
    "fecha_limite": "2026-12-01",
    "estado": "Activa",
    "url": "https://www.getmanfred.com/ofertas-empleo/8522/acme-practicas-datos",
}


def contexto_inicial(ruta: Any) -> str:
    """Mensaje de encargo (el de usuario) de la primera petición al modelo."""
    cuerpo = json.loads(ruta.calls[0].request.content)
    return cuerpo["messages"][1]["content"]


@respx.mock
def test_con_oferta_el_contexto_la_incluye_y_el_tipo_objetivo_es_oferta(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """El modelo ve el título y la ubicación de la oferta, y el track es `oferta`.

    Sin esto no puede rellenar `titulo_puesto`, `modalidad` ni `sede_local`,
    que son los tres campos del gate del track A.
    """
    ficha = ficha_con_citas(PAGINA)
    herramientas = HerramientasFalsas({WEB: PORTADA_EMPRESA, PAGINA: texto_de(ficha)})
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        oferta=OFERTA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK
    assert resultado.ficha is not None
    assert resultado.ficha["tipo_objetivo"] == "oferta"

    contexto = contexto_inicial(ruta)
    assert OFERTA["titulo"] in contexto
    assert "Sevilla" in contexto
    assert "Híbrido" in contexto
    assert "900 - 1000 €" in contexto
    assert OFERTA["url"] in contexto
    # Se le dice explícitamente que hay una oferta y qué hacer con ella.
    assert "oferta concreta" in contexto
    assert "titulo_puesto" in contexto
    assert "No verificado" in contexto


@respx.mock
def test_sin_oferta_el_tipo_objetivo_es_prospeccion(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """Sin oferta el track es `prospeccion`, aunque el modelo diga otra cosa."""
    ficha = ficha_con_citas(PAGINA)
    assert ficha["tipo_objetivo"] == "oferta"  # la del ejemplo
    herramientas = HerramientasFalsas({WEB: PORTADA_EMPRESA, PAGINA: texto_de(ficha)})
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK
    assert resultado.ficha is not None
    assert resultado.ficha["tipo_objetivo"] == "prospeccion"

    contexto = contexto_inicial(ruta)
    assert "prospeccion" in contexto
    assert "oferta concreta" not in contexto


# --- T3: la raíz del sitio ofrece las páginas candidatas --------------------


@respx.mock
def test_la_raiz_del_sitio_ofrece_las_paginas_candidatas(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """El acuse de `leer_url` lista las páginas que pueden aportar datos.

    Son una pista, no una descarga: el modelo sigue decidiendo cuál abre con el
    presupuesto de páginas que le queda.
    """
    candidatas = (f"{WEB}/quienes-somos", f"{WEB}/empleo")
    herramientas = HerramientasFalsas(
        {WEB: "Portada de la empresa, con su menú."},
        candidatas={WEB: candidatas},
    )
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": WEB})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha_sin_datos()))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK
    segundo = json.loads(ruta.calls[1].request.content)
    acuse = [m for m in segundo["messages"] if m["role"] == "tool"][0]["content"]
    assert acuse.startswith("OK")
    for candidata in candidatas:
        assert candidata in acuse
    # Se ofrecen, no se descargan: las dos páginas que se pagaron son la portada
    # (una para comprobar que es la empresa, S8, y otra porque el modelo la pidió
    # después). Ninguna candidata se descargó.
    assert resultado.consumo.paginas_leidas == 2


# --- T8: la web se confirma por su contenido antes de usarla como fuente ----


PORTADA = "Databay - Rotating Proxy Provider. Rotating proxies for scraping at scale."


class ResolverTardio(HerramientasFalsas):
    """Resuelve la web solo cuando la pide el modelo, no antes del primer turno.

    Es el caso de L14: el código no resuelve nada y es el modelo quien llama a
    `resolver_web_empresa`, así que la comprobación tiene que viajar en el acuse
    de la herramienta.
    """

    def __init__(self, *argumentos: Any, **cambios: Any) -> None:
        super().__init__(*argumentos, **cambios)
        self.primera = True

    def resolver(self, nombre: str, **_: Any) -> str | None:
        encontrada = super().resolver(nombre, **_)
        if self.primera:
            self.primera = False
            return None
        return encontrada


@respx.mock
def test_la_web_resuelta_que_no_es_la_empresa_queda_rechazada_con_el_motivo(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S8: el modelo dice que no; el dominio no se usa y el agente lo sabe."""
    herramientas = HerramientasFalsas(
        {WEB: PORTADA},
        confirmacion=ResultadoConfirmacion(
            es_la_empresa=False, motivo="es un proveedor de proxies rotativos"
        ),
    )
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(llamadas=[(HERRAMIENTA_LEER_URL, {"url": WEB})]),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha_sin_datos()))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    # La portada se leyó una vez, para comprobarla, y esa página se pagó.
    assert herramientas.confirmadas == [(EMPRESA, WEB, PORTADA)]
    assert [url for url, _ in herramientas.leidas] == [WEB]
    assert resultado.consumo.paginas_leidas == 1
    # El modelo pidió leer el dominio rechazado y no se volvió a descargar.
    assert resultado.llamadas_evitadas == 1
    # Un sitio que no es la empresa no queda registrado como su web.
    assert resultado.web is None

    # El encargo ya se lo dice antes del primer turno.
    encargo = contexto_inicial(ruta)
    assert "no es la empresa investigada" in encargo
    assert "proxies rotativos" in encargo

    # Y el acuse de la herramienta dice que el dominio está bloqueado y por qué.
    segundo = json.loads(ruta.calls[1].request.content)
    acuse = [m for m in segundo["messages"] if m["role"] == "tool"][0]["content"]
    assert acuse.startswith("ERROR")
    assert "bloqueado" in acuse
    assert "no ser la empresa investigada" in acuse
    assert "proxies rotativos" in acuse
    assert "No vuelvas a pedir" in acuse
    # El texto de una web rechazada no entra en la conversación: no es fuente.
    assert PORTADA not in ruta.calls[1].request.content.decode()


@respx.mock
def test_la_web_confirmada_deja_la_portada_en_el_contexto_y_se_paga_una_vez(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S8: el modelo dice que sí; la portada ya leída entra en el contexto."""
    herramientas = HerramientasFalsas({WEB: PORTADA})
    ruta = respx.post(URL_MODELO).mock(
        return_value=httpx.Response(
            200, json=respuesta_turno(json.dumps(ficha_sin_datos()))
        )
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK
    assert resultado.web == WEB
    # Una sola página: la de la comprobación. Su texto va en el contexto, así que
    # no hay que volver a pagarla.
    assert resultado.consumo.paginas_leidas == 1
    assert [url for url, _ in herramientas.leidas] == [WEB]
    assert herramientas.confirmadas == [(EMPRESA, WEB, PORTADA)]

    primero = json.loads(ruta.calls[0].request.content)
    contenidos = [mensaje.get("content") or "" for mensaje in primero["messages"]]
    assert any(PORTADA in contenido for contenido in contenidos)
    assert any("URL: " + WEB in contenido for contenido in contenidos)
    # El dominio queda registrado para la allowlist, como hasta ahora.
    assert herramientas.leidas[0][1] == frozenset({"acme.example"})


@respx.mock
def test_si_la_confirmacion_falla_la_investigacion_sigue(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S8: una comprobación caída no demuestra que la web sea falsa."""
    herramientas = HerramientasFalsas(
        {WEB: PORTADA}, confirmacion=ResultadoConfirmacion(error="500 boom")
    )
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(llamadas=[(HERRAMIENTA_LEER_URL, {"url": WEB})]),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha_sin_datos()))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == RESULTADO_OK
    assert resultado.web == WEB
    # El dominio no se bloquea: el modelo puede volver a pedir la página.
    assert resultado.llamadas_evitadas == 0
    assert [url for url, _ in herramientas.leidas] == [WEB, WEB]
    assert resultado.consumo.paginas_leidas == 2
    # Se avisa de que la web no se pudo comprobar, y la ejecución no se corta.
    assert any(
        "no se pudo comprobar" in aviso and "boom" in aviso
        for aviso in resultado.avisos
    )
    # La portada ya pagada sigue en el contexto.
    segundo = json.loads(ruta.calls[1].request.content)
    assert PORTADA in segundo["messages"][-1]["content"]


@respx.mock
def test_el_resolvedor_avisa_al_modelo_cuando_la_web_no_es_la_empresa(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S8: la comprobación viaja en el resultado de `resolver_web_empresa`."""
    herramientas = ResolverTardio(
        {WEB: PORTADA},
        confirmacion=ResultadoConfirmacion(
            es_la_empresa=False, motivo="es un proveedor de proxies"
        ),
    )
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_RESOLVER, {"nombre": "Databay"})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha_sin_datos()))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert herramientas.confirmadas == [(EMPRESA, WEB, PORTADA)]
    assert resultado.web is None
    segundo = json.loads(ruta.calls[1].request.content)
    acuse = [m for m in segundo["messages"] if m["role"] == "tool"][0]["content"]
    assert acuse.startswith("ERROR")
    assert "no es la empresa investigada" in acuse
    assert "proveedor de proxies" in acuse
    assert HERRAMIENTA_RESOLVER in acuse
    assert PORTADA not in ruta.calls[1].request.content.decode()


@respx.mock
def test_el_resolvedor_confirma_y_deja_la_portada_en_el_contexto(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S8: si la web es la empresa, el acuse lo dice y la portada ya está leída."""
    herramientas = ResolverTardio({WEB: PORTADA})
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_RESOLVER, {"nombre": "Databay"})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha_sin_datos()))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.consumo.paginas_leidas == 1
    segundo = json.loads(ruta.calls[1].request.content)
    acuse = [m for m in segundo["messages"] if m["role"] == "tool"][0]["content"]
    assert acuse.startswith("OK")
    assert WEB in acuse
    assert "es la empresa" in acuse
    assert PORTADA in segundo["messages"][-1]["content"]


@respx.mock
def test_la_confirmacion_no_se_mezcla_con_el_consumo_del_investigador(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S8: la comprobación tiene su propio presupuesto y su propio coste."""
    herramientas = HerramientasFalsas(
        {WEB: PORTADA},
        confirmacion=ResultadoConfirmacion(
            es_la_empresa=True,
            motivo="es la empresa",
            modelo=MODELO,
            consumo=Consumo(tokens_entrada=1200, tokens_salida=60),
            coste_eur=0.0007,
        ),
    )
    respx.post(URL_MODELO).mock(
        return_value=httpx.Response(
            200,
            json=respuesta_turno(json.dumps(ficha_sin_datos()), entrada=100, salida=20),
        )
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    # El consumo del investigador no incluye la llamada de la comprobación.
    assert resultado.consumo.tokens_entrada == 100
    assert resultado.consumo.tokens_salida == 20
    assert resultado.consumo.iteraciones == 1
    # La comprobación lleva su propio consumo y coste, como el segundo pase.
    assert len(resultado.confirmaciones) == 1
    confirmacion = resultado.confirmaciones[0]
    assert confirmacion.consumo.tokens_entrada == 1200
    assert confirmacion.consumo.tokens_salida == 60
    assert confirmacion.coste_eur == pytest.approx(0.0007)


# --- S1 (buscar-mejor): rutas de entrada cuando la raíz no se lee -----------


@respx.mock
def test_la_raiz_con_404_entra_por_la_primera_ruta_de_entrada(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S1: la raíz responde 404; el bucle entra por `/es/` y sigue desde ahí."""
    herramientas = HerramientasFalsas(
        {ENTRADA: PORTADA_EMPRESA},
        fallos={
            WEB: DescargaFallida(
                f"La página {WEB} respondió HTTP 404; ese estado no se reintenta"
            )
        },
    )
    ruta = respx.post(URL_MODELO).mock(
        return_value=httpx.Response(
            200, json=respuesta_turno(json.dumps(ficha_sin_datos()))
        )
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    # La raíz se intentó una vez y, al fallar, la primera ruta de entrada. No se
    # probaron las demás: la primera ya se leyó.
    assert [url for url, _ in herramientas.leidas] == [WEB, ENTRADA]
    # Solo se paga la lectura que funcionó: el intento fallido no gasta página.
    assert resultado.consumo.paginas_leidas == 1
    # La web que queda registrada es la que se pudo leer, no la raíz.
    assert resultado.web == ENTRADA
    # La comprobación se hace sobre el texto de la ruta que se leyó.
    assert herramientas.confirmadas == [(EMPRESA, ENTRADA, PORTADA_EMPRESA)]
    # Y su texto entra en el contexto del primer turno, como cualquier portada.
    primero = json.loads(ruta.calls[0].request.content)
    contenidos = [mensaje.get("content") or "" for mensaje in primero["messages"]]
    assert any(PORTADA_EMPRESA in contenido for contenido in contenidos)
    assert any("URL: " + ENTRADA in contenido for contenido in contenidos)
    # Queda rastro de por qué se entró por ahí.
    assert any(
        WEB in aviso and ENTRADA in aviso for aviso in resultado.avisos
    )


@respx.mock
def test_la_raiz_con_soft_404_entra_por_una_ruta_de_entrada(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S1: la raíz responde 200 con "no encontrada"; se entra por otra ruta."""
    herramientas = HerramientasFalsas(
        {ENTRADA: PORTADA_EMPRESA},
        fallos={
            WEB: TextoNoExtraible(
                f"La página {WEB} parece una página de \"no encontrada\" (su "
                "texto empieza por la marca 'this page could not be found'); no "
                "se entrega al modelo ni se cachea"
            )
        },
    )
    respx.post(URL_MODELO).mock(
        return_value=httpx.Response(
            200, json=respuesta_turno(json.dumps(ficha_sin_datos()))
        )
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert [url for url, _ in herramientas.leidas] == [WEB, ENTRADA]
    assert resultado.consumo.paginas_leidas == 1
    assert resultado.web == ENTRADA
    assert herramientas.confirmadas == [(EMPRESA, ENTRADA, PORTADA_EMPRESA)]


@respx.mock
def test_si_ninguna_ruta_de_entrada_se_lee_el_dominio_sigue_abierto(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S1: sin raíz y sin rutas de entrada, se avisa pero no se cierra el dominio.

    Cerrarlo por una portada muerta impediría al modelo probar `/empleo` o
    `/contacto`, que pueden existir. Es la misma regla que en `leer_url`: un
    fallo de lectura se anota y decide el modelo.
    """
    herramientas = HerramientasFalsas(
        {},
        fallos={
            WEB: DescargaFallida(
                f"La página {WEB} respondió HTTP 404; ese estado no se reintenta"
            )
        },
    )
    ruta = respx.post(URL_MODELO).mock(
        side_effect=[
            httpx.Response(
                200,
                json=respuesta_turno(
                    llamadas=[(HERRAMIENTA_LEER_URL, {"url": PAGINA})]
                ),
            ),
            httpx.Response(200, json=respuesta_turno(json.dumps(ficha_sin_datos()))),
        ]
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    # Se probaron la raíz y todas las rutas de entrada, en el orden del archivo,
    # y después la ruta que pidió el modelo: el dominio no se cerró.
    assert [url for url, _ in herramientas.leidas] == [WEB, *RUTAS_DE_ENTRADA, PAGINA]
    # Ninguna lectura funcionó: no se cobró ni una página ni se confirmó nada.
    assert resultado.consumo.paginas_leidas == 0
    assert herramientas.confirmadas == []
    # El dominio sigue disponible para que el modelo pruebe otra ruta.
    assert resultado.web == WEB
    assert any("no se pudo leer ninguna entrada" in aviso for aviso in resultado.avisos)

    # No se evita la llamada: el modelo puede intentarlo con otra ruta.
    assert resultado.llamadas_evitadas == 0
    segundo = json.loads(ruta.calls[1].request.content)
    acuse = [m for m in segundo["messages"] if m["role"] == "tool"][0]["content"]
    assert acuse.startswith("ERROR")
    # El acuse es el del fallo de lectura, no el de un dominio cerrado.
    assert "404" in acuse
    assert "bloqueado" not in acuse
    # El encargo conserva el fallo original, para que el modelo sepa qué pasó
    # antes de decidir qué leer.
    encargo = contexto_inicial(ruta)
    assert "404" in encargo
    assert "ninguna ruta de entrada" in encargo


@respx.mock
def test_un_robots_que_deniega_la_raiz_no_prueba_rutas_de_entrada(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S1: `robots.txt` es definitivo para el dominio; no se insiste."""
    herramientas = HerramientasFalsas(
        # La ruta de entrada se leería si se probara: la prueba demuestra que no
        # se prueba.
        {ENTRADA: PORTADA_EMPRESA},
        fallos={WEB: RobotsDeniega(f"robots.txt no permite leer {WEB}: HTTP 403")},
    )
    respx.post(URL_MODELO).mock(
        return_value=httpx.Response(
            200, json=respuesta_turno(json.dumps(ficha_sin_datos()))
        )
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert [url for url, _ in herramientas.leidas] == [WEB]
    assert resultado.consumo.paginas_leidas == 0
    assert resultado.web is None
    assert herramientas.confirmadas == []
    assert any("robots.txt" in aviso for aviso in resultado.avisos)


@respx.mock
def test_una_ruta_de_entrada_denegada_por_robots_para_la_lista(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """S1: si una ruta de entrada la deniega `robots.txt`, no se sigue probando."""
    assert len(RUTAS_DE_ENTRADA) > 1, "la prueba necesita otra ruta detrás"
    primera, segunda = RUTAS_DE_ENTRADA[0], RUTAS_DE_ENTRADA[1]
    herramientas = HerramientasFalsas(
        {segunda: PORTADA_EMPRESA},
        fallos={
            WEB: DescargaFallida(
                f"La página {WEB} respondió HTTP 404; ese estado no se reintenta"
            ),
            primera: RobotsDeniega(
                f"robots.txt no permite leer {primera}: HTTP 403"
            ),
        },
    )
    respx.post(URL_MODELO).mock(
        return_value=httpx.Response(
            200, json=respuesta_turno(json.dumps(ficha_sin_datos()))
        )
    )

    resultado = investigar(
        EMPRESA,
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert [url for url, _ in herramientas.leidas] == [WEB, primera]
    assert resultado.consumo.paginas_leidas == 0
    assert resultado.web is None
    assert any("robots.txt" in aviso for aviso in resultado.avisos)


def test_el_motivo_del_error_lleva_el_detalle_de_la_validacion() -> None:
    """El motivo guarda los errores concretos, no una promesa de detalle.

    El motivo es lo único que queda en `ejecuciones.error`. Antes decía «el
    detalle está en los errores de validación», y esos errores no se guardaban
    en ningún sitio: una tanda con fichas inválidas no dejaba forma de saber qué
    campo fallaba. Se vio en la tanda real del 2026-11-08 (Colliers, Valsea y
    Velocity).
    """
    from opus_auspex.agente.bucle import _motivo_de_error

    motivo = _motivo_de_error(
        ["datos.sector: falta la cita", "datos.n_empleados: tipo inválido"]
    )

    assert "datos.sector: falta la cita" in motivo
    assert "datos.n_empleados: tipo inválido" in motivo
