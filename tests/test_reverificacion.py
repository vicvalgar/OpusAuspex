"""Pruebas de la Fase 6b: ofertas vivas y reverificación de favoritas.

Dos mitades con dos exigencias distintas:

- **La comprobación de vida es determinista y gratis.** Se prueba con `respx`
  sobre el `leer_url` de verdad (allowlist, `robots.txt` y caché incluidos) y se
  comprueba, mirando las peticiones que se hicieron, que **no se llama al
  modelo**. Las cuatro reglas del plan están cubiertas: viva, posible caducada,
  `404` → caducada, y `403` / `robots.txt` que deniega → el estado no se toca.
- **La reverificación con modelo solo toca a las favoritas que tocan.** Se prueba
  el umbral de días (20 no, 22 sí), que la evaluación nueva se **añade** sin
  borrar la anterior, y que la ejecución se registra como `reverificacion`.

El bloqueo se prueba aparte, sin base ni red: dos pasadas simultáneas, la
liberación al terminar y el bloqueo huérfano de un proceso muerto.

Todo con base SQLite temporal y sin la base real: nada de esto toca `data/`.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from opus_auspex import cli
from opus_auspex.agente import reverificacion as reverificacion_mod
from opus_auspex.agente.bloqueo import BloqueoOcupado, bloqueo_exclusivo, esta_huerfano
from opus_auspex.agente.confirmar_web import ResultadoConfirmacion
from opus_auspex.agente.bucle import (
    HERRAMIENTA_LEER_URL,
    TIPO_INVESTIGACION,
    TIPO_REVERIFICACION,
    investigar,
)
from opus_auspex.agente.guardar import guardar_evaluacion
from opus_auspex.agente.modelo import ClienteModelo
from opus_auspex.agente.puntuacion import calcular_evaluacion
from opus_auspex.agente.reverificacion import (
    ESTADO_ACTIVA,
    ESTADO_CADUCADA,
    ESTADO_POSIBLE_CADUCADA,
    comprobar_vida_ofertas,
    plan_reverificacion,
    reverificar_favoritas,
)
from opus_auspex.agente.segundo_pase import ResultadoSegundoPase
from opus_auspex.config import cargar_criterios, cargar_fuentes, cargar_precios
from opus_auspex.datos.db import preparar
from opus_auspex.ofertas.guardar import guardar_ofertas
from opus_auspex.tools.cache import marca
from opus_auspex.tools.leer_url import Lectura

RAIZ = Path(__file__).resolve().parents[1]

#: Modelo de prueba. `respx` intercepta el `/chat/completions`; no hay red.
BASE_MODELO = "https://mistral.example/v1"
URL_MODELO = f"{BASE_MODELO}/chat/completions"
MODELO = "mistral-small-latest"
CLAVE = "clave-de-prueba"
PROMPT = "# Prompt de prueba\n\nDevuelve solo el JSON de la ficha.\n"

#: Web de la empresa de prueba. `acme.example` no está en `config/fuentes.yaml`,
#: así que solo se descarga porque es el dominio de la empresa favorita.
WEB = "https://acme.example"
URL_OFERTA = "https://acme.example/oferta/practicas-datos"
#: Texto de la portada de la empresa. El bucle la lee para comprobar que la web
#: es la empresa antes de usarla como fuente (S8), así que el doble tiene que
#: servirla como sirve la página de la oferta.
PORTADA = (
    "ACME. Consultoría de datos y analítica en Sevilla. Trabajamos con SQL, "
    "Power BI y Python para clientes de Andalucía."
)
URL_ROBOTS = "https://acme.example/robots.txt"
TITULO = "Prácticas de Datos"

#: Instante fijo de la pasada: la fecha de `visto_ultima_vez` tiene que ser
#: predecible, y la de la evaluación nueva también.
AHORA = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
HOY = AHORA.date()

HTML_CON_TITULO = (
    "<html><head><title>Oferta</title></head><body>"
    f"<h1>{TITULO}</h1>"
    "<p>Buscamos un becario de datos con SQL y Power BI para nuestro equipo "
    "de analítica en Sevilla.</p></body></html>"
)
HTML_SIN_TITULO = (
    "<html><head><title>Empleo</title></head><body>"
    "<h1>Ofertas de empleo</h1>"
    "<p>Ahora mismo no hay ninguna oferta publicada en esta página. Vuelve a "
    "consultarla más adelante.</p></body></html>"
)

#: `robots.txt` que lo prohíbe todo para cualquiera.
ROBOTS_DENEGANDO = "User-agent: *\nDisallow: /\n"


# --- Piezas de prueba -------------------------------------------------------


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


def oferta_de_favorita(
    conexion: sqlite3.Connection,
    *,
    url: str = URL_OFERTA,
    titulo: str = TITULO,
    estado: str = ESTADO_ACTIVA,
    favorita: bool = True,
    web: str | None = WEB,
    empresa: str = "ACME",
) -> int:
    """Da de alta una oferta de una empresa favorita y devuelve su id."""
    guardar_ofertas(
        [
            {
                "titulo": titulo,
                "empresa": empresa,
                "url": url,
                "ciudad": "Sevilla",
                "estado": estado,
                "tipo_titulo": "Válido",
            }
        ],
        conexion=conexion,
        ahora=AHORA,
    )
    conexion.execute(
        "UPDATE empresas SET web = ?, favorita = ? WHERE nombre = ?",
        (web, 1 if favorita else 0, empresa),
    )
    conexion.commit()
    fila = conexion.execute("SELECT id FROM ofertas WHERE url = ?", (url,)).fetchone()
    return int(fila["id"])


def oferta_guardada(conexion: sqlite3.Connection, oferta_id: int) -> sqlite3.Row:
    return conexion.execute(
        "SELECT * FROM ofertas WHERE id = ?", (oferta_id,)
    ).fetchone()


def ficha_de_ejemplo() -> dict[str, Any]:
    """Ficha ficticia del repositorio, con todas las fuentes en la oferta."""
    ficha = json.loads(
        (RAIZ / "data" / "ejemplo_ficha_FICTICIA.json").read_text(encoding="utf-8")
    )
    for dato in ficha["datos"].values():
        for fuente in dato["fuentes"]:
            fuente["url"] = URL_OFERTA
    return ficha


def texto_de(ficha: dict[str, Any]) -> str:
    """Texto descargado que contiene literalmente todas las citas de la ficha."""
    citas = [
        fuente["cita"] for dato in ficha["datos"].values() for fuente in dato["fuentes"]
    ]
    return "Texto de la página de prueba. " + " ".join(citas) + " Fin del texto."


def web_de(empresa: str) -> str:
    """Web de la empresa de prueba. `empresas.web` es UNIQUE: una por empresa."""
    return WEB if empresa == "ACME" else f"https://{empresa.lower()}.example"


def evaluacion_previa(
    conexion: sqlite3.Connection,
    *,
    fecha: str,
    empresa: str = "ACME",
    nota: float | None = None,
    sin_nota: bool = False,
) -> int:
    """Deja guardada una evaluación de `empresa` con la fecha indicada.

    `nota` fija la nota de la fila (la de la ficha de ejemplo es 6,85) y
    `sin_nota` la deja a `NULL`, que es lo que pasa cuando una evaluación no
    tiene ningún criterio verificado. La columna lo admite: el CHECK solo dice
    que, si hay nota, está entre 0 y 10.
    """
    ficha = ficha_de_ejemplo()
    ficha["empresa"] = empresa
    criterios = cargar_criterios()
    evaluacion = calcular_evaluacion(ficha, criterios)
    if nota is not None:
        evaluacion = replace(evaluacion, nota_encaje=nota)
    conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, web, favorita, creada_en)"
        " VALUES (?, ?, ?, 1, ?)"
        " ON CONFLICT (nombre_normalizado) DO UPDATE SET favorita = 1",
        (empresa, empresa.lower(), web_de(empresa), marca(AHORA)),
    )
    conexion.commit()
    evaluacion_id = guardar_evaluacion(
        ficha,
        evaluacion,
        conexion=conexion,
        criterios=criterios,
        web=web_de(empresa),
        fecha_consulta=fecha,
    )
    if sin_nota:
        conexion.execute(
            "UPDATE evaluaciones SET nota_encaje = NULL WHERE id = ?",
            (evaluacion_id,),
        )
        conexion.commit()
    return evaluacion_id


def respuesta_herramienta(url: str) -> dict[str, Any]:
    """Cuerpo de un `/chat/completions` en el que el modelo pide leer una página."""
    return {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_0",
                            "type": "function",
                            "function": {
                                "name": HERRAMIENTA_LEER_URL,
                                "arguments": json.dumps({"url": url}),
                            },
                        }
                    ],
                }
            }
        ],
        "usage": {"prompt_tokens": 900, "completion_tokens": 100},
    }


def respuesta_modelo(ficha: dict[str, Any]) -> dict[str, Any]:
    """Cuerpo de un `/chat/completions` con la ficha y sin llamadas a herramienta."""
    return {
        "choices": [{"message": {"role": "assistant", "content": json.dumps(ficha)}}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 300},
    }


def turnos(ficha: dict[str, Any], *, url: str = URL_OFERTA) -> list[httpx.Response]:
    """Dos turnos: el modelo lee la página y después entrega la ficha.

    Sin la lectura previa no hay texto descargado y la regla de la cita degrada
    los datos: el bucle valida la ficha contra lo que se leyó de verdad.
    """
    return [
        httpx.Response(200, json=respuesta_herramienta(url)),
        httpx.Response(200, json=respuesta_modelo(ficha)),
    ]


class Herramientas:
    """Dobles de las tres herramientas del bucle, con registro de lo pedido.

    `falla_en_lectura` hace que esa lectura (la enésima, empezando en 1) lance:
    sirve para comprobar que una empresa que se rompe no arrastra a las demás de
    la pasada.

    La portada de la empresa (`WEB`) viene servida de serie: el bucle la lee una
    vez por empresa para comprobar que el sitio es la empresa (S8), antes de
    usar la web como fuente. Por eso cada empresa gasta **dos** lecturas: la
    portada y la página de la oferta.
    """

    def __init__(
        self,
        textos: dict[str, str] | None = None,
        *,
        falla_en_lectura: int | None = None,
    ) -> None:
        self.textos = {WEB: PORTADA, **(textos or {})}
        self.falla_en_lectura = falla_en_lectura
        self.leidas: list[str] = []

    def resolver(self, nombre: str, **_: Any) -> str | None:
        return WEB

    def leer(self, url: str, **_: Any) -> Lectura:
        self.leidas.append(url)
        if self.falla_en_lectura == len(self.leidas):
            raise ValueError(f"la lectura de {url} se rompió")
        texto = self.textos.get(url)
        if texto is None:
            raise AssertionError(f"la prueba no preparó el texto de {url}")
        return Lectura(
            url=url,
            texto=texto,
            http_status=200,
            content_type="text/html",
            bytes=len(texto),
            desde_cache=False,
        )

    def confirmar(self, empresa: str, url: str, texto: str, **_: Any) -> ResultadoConfirmacion:
        """Doble de la comprobación de identidad de la web (S8): dice que sí."""
        return ResultadoConfirmacion(es_la_empresa=True, motivo="es la empresa")

    def buscar(self, fuente: str, palabras: Any = (), **_: Any) -> list[dict[str, str]]:
        return []


@pytest.fixture()
def cliente() -> ClienteModelo:
    return ClienteModelo(
        api_key=CLAVE,
        base_url=BASE_MODELO,
        modelo=MODELO,
        prompt_sistema=PROMPT,
    )


# --- Mitad gratis: ¿sigue viva la oferta? -----------------------------------


@respx.mock
def test_una_oferta_viva_sigue_activa(conexion: sqlite3.Connection) -> None:
    """La URL responde y el título sigue en la página: la oferta está viva."""
    oferta_id = oferta_de_favorita(conexion)
    respx.get(URL_ROBOTS).mock(return_value=httpx.Response(404))
    respx.get(URL_OFERTA).mock(
        return_value=httpx.Response(200, html=HTML_CON_TITULO)
    )

    despues = AHORA + timedelta(days=1)
    informe = comprobar_vida_ofertas(conexion, ahora=lambda: despues)

    assert [resultado.estado_nuevo for resultado in informe.ofertas] == [ESTADO_ACTIVA]
    assert informe.cambiadas == ()
    assert len(informe.activas) == 1
    fila = oferta_guardada(conexion, oferta_id)
    assert fila["estado"] == ESTADO_ACTIVA
    # Se vio la oferta, así que `visto_ultima_vez` avanza a esta pasada.
    assert fila["visto_ultima_vez"] == marca(despues)
    assert fila["visto_primera_vez"] == marca(AHORA)


@respx.mock
def test_la_pagina_vive_pero_sin_el_titulo_es_posible_caducada(
    conexion: sqlite3.Connection,
) -> None:
    """La URL responde pero ya no anuncia ese puesto: posible caducada."""
    oferta_id = oferta_de_favorita(conexion)
    respx.get(URL_ROBOTS).mock(return_value=httpx.Response(404))
    respx.get(URL_OFERTA).mock(
        return_value=httpx.Response(200, html=HTML_SIN_TITULO)
    )

    informe = comprobar_vida_ofertas(conexion, ahora=lambda: AHORA)

    assert informe.ofertas[0].estado_nuevo == ESTADO_POSIBLE_CADUCADA
    assert len(informe.cambiadas) == 1
    assert oferta_guardada(conexion, oferta_id)["estado"] == ESTADO_POSIBLE_CADUCADA


@respx.mock
def test_un_404_marca_la_oferta_caducada(conexion: sqlite3.Connection) -> None:
    """Un 404 es lo único que prueba que la oferta ya no existe."""
    oferta_id = oferta_de_favorita(conexion)
    respx.get(URL_ROBOTS).mock(return_value=httpx.Response(404))
    respx.get(URL_OFERTA).mock(return_value=httpx.Response(404))

    despues = AHORA + timedelta(days=1)
    informe = comprobar_vida_ofertas(conexion, ahora=lambda: despues)

    assert informe.ofertas[0].estado_nuevo == ESTADO_CADUCADA
    assert informe.ofertas[0].visto is False
    fila = oferta_guardada(conexion, oferta_id)
    assert fila["estado"] == ESTADO_CADUCADA
    # No se vio la oferta: escribir la fecha de la pasada diría lo contrario.
    assert fila["visto_ultima_vez"] == marca(AHORA)


@respx.mock
def test_un_410_marca_la_oferta_caducada(conexion: sqlite3.Connection) -> None:
    """`410 Gone` es lo que devuelve un portal cuando retira el anuncio."""
    oferta_id = oferta_de_favorita(conexion)
    respx.get(URL_ROBOTS).mock(return_value=httpx.Response(404))
    respx.get(URL_OFERTA).mock(return_value=httpx.Response(410))

    comprobar_vida_ofertas(conexion, ahora=lambda: AHORA)

    assert oferta_guardada(conexion, oferta_id)["estado"] == ESTADO_CADUCADA


@respx.mock
def test_un_403_no_cambia_el_estado(conexion: sqlite3.Connection) -> None:
    """Un sitio que nos bloquea no ha dicho nada de la oferta."""
    oferta_id = oferta_de_favorita(conexion)
    respx.get(URL_ROBOTS).mock(return_value=httpx.Response(404))
    respx.get(URL_OFERTA).mock(return_value=httpx.Response(403))

    despues = AHORA + timedelta(days=1)
    informe = comprobar_vida_ofertas(conexion, ahora=lambda: despues)

    assert informe.ofertas[0].estado_nuevo is None
    assert "403" in informe.ofertas[0].motivo
    assert len(informe.sin_prueba) == 1
    fila = oferta_guardada(conexion, oferta_id)
    assert fila["estado"] == ESTADO_ACTIVA
    # Y no se toca `visto_ultima_vez`: no se vio nada.
    assert fila["visto_ultima_vez"] == marca(AHORA)


@respx.mock
def test_robots_que_deniega_no_cambia_el_estado(conexion: sqlite3.Connection) -> None:
    """Si `robots.txt` prohíbe la ruta, no se descarga y no se concluye nada."""
    oferta_id = oferta_de_favorita(conexion)
    respx.get(URL_ROBOTS).mock(
        return_value=httpx.Response(200, text=ROBOTS_DENEGANDO)
    )
    pagina = respx.get(URL_OFERTA).mock(
        return_value=httpx.Response(200, html=HTML_SIN_TITULO)
    )

    informe = comprobar_vida_ofertas(conexion, ahora=lambda: AHORA)

    assert informe.ofertas[0].estado_nuevo is None
    assert "robots" in informe.ofertas[0].motivo
    assert pagina.call_count == 0
    assert oferta_guardada(conexion, oferta_id)["estado"] == ESTADO_ACTIVA


@respx.mock
def test_la_comprobacion_de_vida_no_llama_al_modelo(
    conexion: sqlite3.Connection,
) -> None:
    """La mitad gratis tiene que seguir siendo gratis: ni una petición al modelo.

    Se miran las peticiones que se hicieron de verdad: solo `robots.txt` y la
    página de la oferta. Si alguien metiera una llamada al modelo aquí, `respx`
    fallaría por petición sin simular y, además, esta comprobación lo diría.
    """
    oferta_de_favorita(conexion)
    respx.get(URL_ROBOTS).mock(return_value=httpx.Response(404))
    respx.get(URL_OFERTA).mock(return_value=httpx.Response(200, html=HTML_CON_TITULO))

    comprobar_vida_ofertas(conexion, ahora=lambda: AHORA)

    pedidas = [str(llamada.request.url) for llamada in respx.calls]
    assert sorted(pedidas) == sorted([URL_ROBOTS, URL_OFERTA])
    assert all("chat/completions" not in url for url in pedidas)


@respx.mock
def test_sin_guardar_no_escribe_el_estado(conexion: sqlite3.Connection) -> None:
    """`--sin-guardar` deja la base como estaba, pero el informe se calcula."""
    oferta_id = oferta_de_favorita(conexion)
    respx.get(URL_ROBOTS).mock(return_value=httpx.Response(404))
    respx.get(URL_OFERTA).mock(return_value=httpx.Response(404))

    informe = comprobar_vida_ofertas(conexion, ahora=lambda: AHORA, escribir=False)

    assert informe.ofertas[0].estado_nuevo == ESTADO_CADUCADA
    assert oferta_guardada(conexion, oferta_id)["estado"] == ESTADO_ACTIVA


@respx.mock
def test_las_ofertas_sin_oferta_publica_no_se_comprueban(
    conexion: sqlite3.Connection,
) -> None:
    """Su URL es la página de empleo: buscar el título ahí sería un falso positivo."""
    oferta_id = oferta_de_favorita(conexion, estado="Sin oferta pública")
    respx.get(URL_ROBOTS).mock(return_value=httpx.Response(404))
    pagina = respx.get(URL_OFERTA).mock(return_value=httpx.Response(404))

    informe = comprobar_vida_ofertas(conexion, ahora=lambda: AHORA)

    assert informe.ofertas[0].estado_nuevo is None
    assert pagina.call_count == 0
    assert oferta_guardada(conexion, oferta_id)["estado"] == "Sin oferta pública"


@respx.mock
def test_una_empresa_no_favorita_no_se_comprueba(conexion: sqlite3.Connection) -> None:
    """La pasada es de favoritas: el resto de la base no se toca."""
    oferta_de_favorita(conexion, favorita=False)
    respx.get(URL_ROBOTS).mock(return_value=httpx.Response(404))
    pagina = respx.get(URL_OFERTA).mock(return_value=httpx.Response(404))

    informe = comprobar_vida_ofertas(conexion, ahora=lambda: AHORA)

    assert informe.ofertas == ()
    assert pagina.call_count == 0


# --- El encargo de la reverificación ---------------------------------------


@respx.mock
def test_la_reverificacion_lleva_la_ficha_anterior_y_pide_deltas(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """El encargo de una reverificación trae la ficha anterior y el mandato de deltas."""
    ficha = ficha_de_ejemplo()
    herramientas = Herramientas({URL_OFERTA: texto_de(ficha)})
    respx.post(URL_MODELO).mock(side_effect=turnos(ficha))

    resultado = investigar(
        "ACME",
        cliente=cliente,
        conexion=conexion,
        ficha_anterior=ficha,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == "ok"
    assert resultado.tipo_ejecucion == TIPO_REVERIFICACION
    encargo = json.loads(respx.calls[0].request.content)["messages"][1]["content"]
    assert "REVERIFICACIÓN" in encargo
    assert "2026-11-05" in encargo
    assert "solo los deltas" in encargo or "deltas" in encargo
    # La ficha anterior viaja entera y con sus citas.
    assert "EMPRESA FICTICIA" in encargo


@respx.mock
def test_una_investigacion_normal_no_lleva_el_bloqueo_de_deltas(
    conexion: sqlite3.Connection, cliente: ClienteModelo
) -> None:
    """Sin ficha anterior el encargo es el de siempre: nada de deltas."""
    ficha = ficha_de_ejemplo()
    herramientas = Herramientas({URL_OFERTA: texto_de(ficha)})
    respx.post(URL_MODELO).mock(side_effect=turnos(ficha))

    resultado = investigar(
        "ACME",
        cliente=cliente,
        conexion=conexion,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert resultado.resultado == "ok"
    assert resultado.tipo_ejecucion == TIPO_INVESTIGACION
    encargo = json.loads(respx.calls[0].request.content)["messages"][1]["content"]
    assert "REVERIFICACIÓN" not in encargo


# --- El umbral de días ------------------------------------------------------


def test_una_evaluacion_de_hace_20_dias_no_se_reverifica(
    conexion: sqlite3.Connection,
) -> None:
    """20 días no superan el umbral de 21: la empresa está al día."""
    evaluacion_previa(conexion, fecha=(HOY - timedelta(days=20)).isoformat())

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=7)

    assert plan.candidatas == ()
    assert plan.al_dia == 1
    assert not plan.hay_trabajo


def test_una_evaluacion_de_hace_22_dias_si_se_reverifica(
    conexion: sqlite3.Connection,
) -> None:
    """22 días superan el umbral de 21: la empresa entra en la pasada."""
    evaluacion_previa(conexion, fecha=(HOY - timedelta(days=22)).isoformat())

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=7)

    assert len(plan.candidatas) == 1
    assert plan.candidatas[0].dias == 22
    assert plan.candidatas[0].fecha_consulta == (HOY - timedelta(days=22)).isoformat()
    assert plan.candidatas[0].ficha["empresa"] == "ACME"


def test_una_favorita_con_nota_por_debajo_del_umbral_no_se_reverifica(
    conexion: sqlite3.Connection,
) -> None:
    """6,4 no llega al 6,5 del plan: no se gasta dinero en volver a mirarla."""
    evaluacion_previa(
        conexion, fecha=(HOY - timedelta(days=22)).isoformat(), nota=6.4
    )

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=7)

    assert plan.candidatas == ()
    assert plan.bajo_nota == 1
    assert plan.al_dia == 0
    assert not plan.hay_trabajo


def test_una_favorita_justo_en_el_umbral_si_se_reverifica(
    conexion: sqlite3.Connection,
) -> None:
    """6,5 es «nota ≥ 6,5»: el umbral incluye el valor, no lo excluye."""
    evaluacion_previa(
        conexion, fecha=(HOY - timedelta(days=22)).isoformat(), nota=6.5
    )

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=7)

    assert [candidata.empresa for candidata in plan.candidatas] == ["ACME"]
    assert plan.candidatas[0].nota == 6.5
    assert plan.bajo_nota == 0


def test_una_favorita_sin_nota_no_se_reverifica(
    conexion: sqlite3.Connection,
) -> None:
    """Sin nota no hay nada que comparar con el umbral: no entra."""
    evaluacion_previa(
        conexion, fecha=(HOY - timedelta(days=22)).isoformat(), sin_nota=True
    )

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=7)

    assert plan.candidatas == ()
    assert plan.sin_nota == 1
    assert plan.bajo_nota == 0


def test_el_resumen_cuenta_las_excluidas_por_nota(
    conexion: sqlite3.Connection,
) -> None:
    """Sin el recuento no se sabe por qué una favorita no se revisó."""
    evaluacion_previa(
        conexion, fecha=(HOY - timedelta(days=22)).isoformat(), nota=6.4
    )
    evaluacion_previa(
        conexion,
        fecha=(HOY - timedelta(days=25)).isoformat(),
        empresa="Beta",
        sin_nota=True,
    )
    evaluacion_previa(
        conexion,
        fecha=(HOY - timedelta(days=30)).isoformat(),
        empresa="Gamma",
        nota=7.5,
    )
    evaluacion_previa(
        conexion, fecha=(HOY - timedelta(days=5)).isoformat(), empresa="Delta"
    )

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=7)

    assert [candidata.empresa for candidata in plan.candidatas] == ["Gamma"]
    assert plan.bajo_nota == 1
    assert plan.sin_nota == 1
    assert plan.al_dia == 1
    resumen = plan.resumen
    assert "1 a reverificar" in resumen
    assert "2 fuera por nota" in resumen
    assert "1 por debajo del umbral" in resumen
    assert "1 sin nota" in resumen
    assert "1 al día" in resumen


def test_una_favorita_sin_evaluacion_previa_no_entra_en_el_plan(
    conexion: sqlite3.Connection,
) -> None:
    """Sin ficha anterior no hay reverificación: eso es investigar."""
    conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, web, favorita, creada_en)"
        " VALUES ('ACME', 'acme', ?, 1, ?)",
        (WEB, marca(AHORA)),
    )
    conexion.commit()

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=7)

    assert plan.candidatas == ()
    assert plan.sin_evaluacion == 1


def test_el_tope_deja_fuera_a_las_que_menos_urgen(conexion: sqlite3.Connection) -> None:
    """Con tope 1 se reverifica la más antigua y se dice cuántas quedan."""
    evaluacion_previa(conexion, fecha=(HOY - timedelta(days=30)).isoformat())
    conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, web, favorita, creada_en)"
        " VALUES ('Beta', 'beta', ?, 1, ?)",
        ("https://beta.example", marca(AHORA)),
    )
    conexion.commit()
    evaluacion_previa(
        conexion, fecha=(HOY - timedelta(days=25)).isoformat(), empresa="Beta"
    )

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=1)

    assert [candidata.empresa for candidata in plan.candidatas] == ["ACME"]
    assert plan.pendientes == 1


# --- La evaluación nueva se añade, no se pisa -------------------------------


@respx.mock
def test_la_reverificacion_guarda_una_evaluacion_nueva_y_conserva_la_anterior(
    conexion: sqlite3.Connection,
    cliente: ClienteModelo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La tabla versiona por fecha: la evaluación de antes sigue ahí."""
    fecha_previa = (HOY - timedelta(days=22)).isoformat()
    evaluacion_previa(conexion, fecha=fecha_previa)
    # El segundo pase tiene su propia prueba; aquí se aísla para no gastar otra
    # llamada ni depender del `.env`.
    monkeypatch.setattr(
        reverificacion_mod, "segundo_pase", lambda *_, **__: ResultadoSegundoPase()
    )

    ficha = ficha_de_ejemplo()
    ficha["fecha_consulta"] = fecha_previa  # el modelo copia la fecha anterior
    herramientas = Herramientas({URL_OFERTA: texto_de(ficha)})
    respx.post(URL_MODELO).mock(side_effect=turnos(ficha))

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=7)
    informe = reverificar_favoritas(
        plan,
        conexion=conexion,
        cliente=cliente,
        politica=cargar_fuentes(),
        criterios=cargar_criterios(),
        precios=cargar_precios(),
        directorio=tmp_path / "fichas",
        ahora=lambda: AHORA,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert informe.fallos == ()
    assert informe.resultados[0].resultado == "reverificada"
    assert informe.resultados[0].nota is not None

    fechas = [
        fila["fecha_consulta"]
        for fila in conexion.execute(
            "SELECT fecha_consulta FROM evaluaciones ORDER BY fecha_consulta"
        )
    ]
    # La de antes sigue y la nueva se añade con la fecha de hoy, aunque el
    # modelo hubiera copiado la fecha de la ficha anterior.
    assert fechas == [fecha_previa, HOY.isoformat()]

    ejecuciones = list(
        conexion.execute("SELECT tipo, resultado FROM ejecuciones ORDER BY id")
    )
    assert ejecuciones[0]["tipo"] == TIPO_REVERIFICACION
    assert ejecuciones[0]["resultado"] == "ok"


@respx.mock
def test_la_reverificacion_sin_guardar_no_escribe_nada(
    conexion: sqlite3.Connection,
    cliente: ClienteModelo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`--sin-guardar` calcula la nota nueva y no toca la base ni las fichas."""
    fecha_previa = (HOY - timedelta(days=22)).isoformat()
    evaluacion_previa(conexion, fecha=fecha_previa)
    monkeypatch.setattr(
        reverificacion_mod, "segundo_pase", lambda *_, **__: ResultadoSegundoPase()
    )

    ficha = ficha_de_ejemplo()
    herramientas = Herramientas({URL_OFERTA: texto_de(ficha)})
    respx.post(URL_MODELO).mock(side_effect=turnos(ficha))

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=7)
    informe = reverificar_favoritas(
        plan,
        conexion=conexion,
        cliente=cliente,
        politica=cargar_fuentes(),
        criterios=cargar_criterios(),
        precios=cargar_precios(),
        escribir=False,
        directorio=tmp_path / "fichas",
        ahora=lambda: AHORA,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert informe.resultados[0].evaluacion_id is None
    assert not (tmp_path / "fichas").exists()
    assert conexion.execute("SELECT COUNT(*) FROM ejecuciones").fetchone()[0] == 0
    fechas = [
        fila["fecha_consulta"]
        for fila in conexion.execute("SELECT fecha_consulta FROM evaluaciones")
    ]
    assert fechas == [fecha_previa]


@respx.mock
def test_una_empresa_que_falla_no_arrastra_a_las_demas(
    conexion: sqlite3.Connection,
    cliente: ClienteModelo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La pasada programada tiene que terminar aunque una empresa se rompa."""
    evaluacion_previa(conexion, fecha=(HOY - timedelta(days=30)).isoformat())
    evaluacion_previa(
        conexion, fecha=(HOY - timedelta(days=25)).isoformat(), empresa="Beta"
    )
    monkeypatch.setattr(
        reverificacion_mod, "segundo_pase", lambda *_, **__: ResultadoSegundoPase()
    )

    ficha = ficha_de_ejemplo()
    # La primera empresa se lee bien y la segunda se rompe al leer. Cada empresa
    # gasta dos lecturas (la portada de la comprobación de S8 y la oferta), así
    # que la lectura que se rompe es la cuarta.
    herramientas = Herramientas({URL_OFERTA: texto_de(ficha)}, falla_en_lectura=4)
    respx.post(URL_MODELO).mock(side_effect=turnos(ficha) + turnos(ficha))

    plan = plan_reverificacion(conexion, hoy=HOY, cada_dias=21, nota_minima=6.5, tope=7)
    informe = reverificar_favoritas(
        plan,
        conexion=conexion,
        cliente=cliente,
        politica=cargar_fuentes(),
        criterios=cargar_criterios(),
        precios=cargar_precios(),
        directorio=tmp_path / "fichas",
        ahora=lambda: AHORA,
        resolver=herramientas.resolver,
        leer=herramientas.leer,
        buscar=herramientas.buscar,
        confirmar=herramientas.confirmar,
    )

    assert [fila.resultado for fila in informe.resultados] == [
        "reverificada",
        "error",
    ]
    assert len(informe.fallos) == 1
    assert "se rompió" in informe.fallos[0].detalle


# --- Bloqueo de la pasada ---------------------------------------------------


def test_el_bloqueo_impide_una_segunda_pasada_simultanea(tmp_path: Path) -> None:
    """Con el bloqueo tomado, la segunda pasada no entra y se dice por qué."""
    ruta = tmp_path / "reverificar.lock"

    with bloqueo_exclusivo(ruta, minutos_huerfano=180) as cerrojo:
        assert ruta.exists()
        assert cerrojo.heredado is False
        with pytest.raises(BloqueoOcupado) as fallo:
            with bloqueo_exclusivo(ruta, minutos_huerfano=180):
                pytest.fail("la segunda pasada no debería haber entrado")

    assert "en marcha" in str(fallo.value)
    assert str(ruta) in str(fallo.value)


def test_el_bloqueo_se_libera_al_terminar(tmp_path: Path) -> None:
    """Al salir del `with`, el fichero desaparece y la siguiente pasada entra."""
    ruta = tmp_path / "reverificar.lock"

    with bloqueo_exclusivo(ruta, minutos_huerfano=180):
        pass

    assert not ruta.exists()
    with bloqueo_exclusivo(ruta, minutos_huerfano=180):
        assert ruta.exists()


def test_el_bloqueo_se_libera_aunque_la_pasada_falle(tmp_path: Path) -> None:
    """El `finally` del context manager es lo que evita un bloqueo eterno."""
    ruta = tmp_path / "reverificar.lock"

    with pytest.raises(RuntimeError):
        with bloqueo_exclusivo(ruta, minutos_huerfano=180):
            raise RuntimeError("la pasada se rompió a mitad")

    assert not ruta.exists()


def _envejecer(ruta: Path, *, minutos: int) -> None:
    """Pone la fecha de modificación del bloqueo `minutos` antes de `AHORA`.

    Se toca el `mtime` en vez de esperar: la antigüedad es lo que decide si un
    bloqueo es huérfano y esperar cuatro horas no es una prueba.
    """
    instante = AHORA.timestamp() - minutos * 60
    os.utime(ruta, (instante, instante))


def test_un_bloqueo_huerfano_no_bloquea_para_siempre(tmp_path: Path) -> None:
    """Un bloqueo de un proceso muerto se retira y la pasada sigue."""
    ruta = tmp_path / "reverificar.lock"
    ruta.write_text('{"programa": "opus-auspex reverificar", "pid": 999999}\n', encoding="utf-8")
    _envejecer(ruta, minutos=4 * 60)  # cuatro horas: más de los 180 minutos

    assert esta_huerfano(ruta, minutos=180, momento=AHORA) is True

    with bloqueo_exclusivo(ruta, minutos_huerfano=180, ahora=lambda: AHORA) as cerrojo:
        assert cerrojo.heredado is True
        assert cerrojo.pid == os.getpid()

    assert not ruta.exists()


def test_un_bloqueo_reciente_no_es_huerfano(tmp_path: Path) -> None:
    """Un bloqueo de hace un minuto es una pasada en marcha, no un muerto."""
    ruta = tmp_path / "reverificar.lock"
    ruta.write_text('{"pid": 1234}\n', encoding="utf-8")
    _envejecer(ruta, minutos=1)

    assert esta_huerfano(ruta, minutos=180, momento=AHORA) is False


# --- El comando -------------------------------------------------------------


@pytest.fixture()
def entorno_cli(
    monkeypatch: pytest.MonkeyPatch,
    conexion: sqlite3.Connection,
    tmp_path: Path,
) -> Path:
    """Aísla `opus-auspex reverificar` de la red, del `.env` y de `data/`."""
    monkeypatch.setattr(cli, "abrir_base", lambda: conexion)
    monkeypatch.setattr(cli, "RUTA_BLOQUEO", tmp_path / "reverificar.lock")
    monkeypatch.setattr(cli, "DIR_FICHAS", tmp_path / "fichas")
    return tmp_path


def test_el_comando_sale_con_codigo_3_si_ya_hay_una_pasada(
    entorno_cli: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Un programador de tareas distingue \"se solapó\" de \"falló\"."""
    ruta = entorno_cli / "reverificar.lock"
    ruta.write_text('{"pid": 1234}\n', encoding="utf-8")

    codigo = cli.main(["reverificar"])

    assert codigo == cli.SALIDA_BLOQUEADA
    assert "en marcha" in capsys.readouterr().err
    # El bloqueo de la otra pasada no se toca.
    assert ruta.exists()


def test_el_comando_libera_el_bloqueo_y_termina(
    entorno_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Una pasada completa sin nada que hacer sale con 0 y sin bloqueo."""
    monkeypatch.setattr(
        reverificacion_mod,
        "comprobar_vida_ofertas",
        lambda *_, **__: reverificacion_mod.InformeVida(),
    )
    monkeypatch.setattr(
        reverificacion_mod,
        "plan_reverificacion",
        lambda *_, **__: reverificacion_mod.PlanReverificacion(),
    )

    codigo = cli.main(["reverificar"])

    assert codigo == 0
    assert not (entorno_cli / "reverificar.lock").exists()


def test_el_comando_retira_un_bloqueo_huerfano(
    entorno_cli: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Un bloqueo de un proceso muerto no puede dejar la pasada sin correr."""
    ruta = entorno_cli / "reverificar.lock"
    ruta.write_text('{"pid": 999999}\n', encoding="utf-8")
    antiguo = time.time() - 24 * 60 * 60
    os.utime(ruta, (antiguo, antiguo))  # un día entero: más de 180 minutos
    monkeypatch.setattr(
        reverificacion_mod,
        "comprobar_vida_ofertas",
        lambda *_, **__: reverificacion_mod.InformeVida(),
    )
    monkeypatch.setattr(
        reverificacion_mod,
        "plan_reverificacion",
        lambda *_, **__: reverificacion_mod.PlanReverificacion(),
    )

    codigo = cli.main(["reverificar"])

    assert codigo == 0
    assert "huérfano" in capsys.readouterr().out
    assert not ruta.exists()


def test_el_comando_rechaza_una_opcion_desconocida(entorno_cli: Path) -> None:
    """Los argumentos se validan antes de tocar la base o el bloqueo."""
    assert cli.main(["reverificar", "--loquesea"]) == 2
    assert not (entorno_cli / "reverificar.lock").exists()
