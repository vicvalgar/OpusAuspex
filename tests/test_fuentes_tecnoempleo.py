"""Pruebas del adaptador de Tecnoempleo (S8, T10).

Todo con `respx`: ninguna prueba toca la red real. El HTML de `tests/fixtures/`
es un fragmento **real** recortado del portal, descargado el 2026-11-06 con el
User-Agent de `config/fuentes.yaml`: si el portal cambia el marcado, lo que hay
que actualizar es el fixture, no la prueba.

Se prueban las dos fases de S8: la lista (una petición por palabra clave, con
tope de páginas) y la ficha (solo de los títulos que pasan el filtro), además del
control de `robots.txt` y de que el registro descubre la fuente.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.datos.db import preparar
from opus_auspex.ofertas import ingesta
from opus_auspex.tools.fuentes import ErrorFuente, descubrir
from opus_auspex.tools.fuentes import tecnoempleo

LISTA = "https://www.tecnoempleo.com/ofertas-trabajo/"
ROBOTS = "https://www.tecnoempleo.com/robots.txt"

#: La portada se pide sin parámetros; las búsquedas llevan `?te=...&pr=...`.
#: Los patrones van anclados porque `respx` hace que un patrón sin consulta case
#: también con las URLs que sí la llevan.
RE_PORTADA = rf"^{re.escape(LISTA)}$"
RE_BUSQUEDA = rf"^{re.escape(LISTA)}\?.*$"

FIXTURES = Path(__file__).parent / "fixtures"

#: Las cuatro ofertas del listado de fixture, en el orden en que aparecen.
URL_SEVILLA = (
    "https://www.tecnoempleo.com/especialista-en-migracion-datos-michael-page"
    "/sql/rf-48401dbf02d61300ad4d"
)
URL_REMOTA = (
    "https://www.tecnoempleo.com/especialistas-arquitecto-datos-grafos-ontol-grupo-"
    "/knowledge-graphs-neo4j/rf-52cb15ddb205932a1a47"
)
URL_DESCARTADA = (
    "https://www.tecnoempleo.com/jefe-equipo-java-arelance/sql-db"
    "/rf-390218801270a398f147"
)
URL_ALMERIA = (
    "https://www.tecnoempleo.com/tecnico-reporting-regulatorio-cajamar-tecnologia"
    "/orep-finrep/rf-54161e47d2ea9340494f"
)


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


def _fixture(nombre: str) -> str:
    """HTML real guardado en `tests/fixtures/`."""
    return (FIXTURES / nombre).read_text(encoding="utf-8")


def _robots(router: respx.MockRouter, texto: str = "User-agent: *\nAllow: /\n"):
    return router.get(ROBOTS).mock(return_value=httpx.Response(200, text=texto))


def _portada(router: respx.MockRouter, html: str | None = None):
    return router.get(url__regex=RE_PORTADA).mock(
        return_value=httpx.Response(
            200, text=html if html is not None else _fixture("tecnoempleo_lista.html")
        )
    )


def _listado(router: respx.MockRouter, html: str | None = None):
    return router.get(url__regex=RE_BUSQUEDA).mock(
        return_value=httpx.Response(
            200, text=html if html is not None else _fixture("tecnoempleo_lista.html")
        )
    )


def _ficha(router: respx.MockRouter, url: str, html: str):
    return router.get(url).mock(return_value=httpx.Response(200, text=html))


def _todas_las_fichas(router: respx.MockRouter) -> dict[str, respx.Route]:
    """Las tres fichas buenas del listado de fixture, cada una con su HTML real."""
    return {
        URL_SEVILLA: _ficha(router, URL_SEVILLA, _fixture("tecnoempleo_ficha.html")),
        URL_REMOTA: _ficha(
            router, URL_REMOTA, _fixture("tecnoempleo_ficha_remota.html")
        ),
        URL_ALMERIA: _ficha(
            router, URL_ALMERIA, _fixture("tecnoempleo_ficha_sin_modalidad.html")
        ),
    }


def _ejecutar(conexion: sqlite3.Connection, politica: Politica, **kwargs):
    """Llama al adaptador sin dormir de verdad: el limitador espera con un no-op."""
    return tecnoempleo.run(
        politica=politica,
        conexion=conexion,
        esperar=lambda _segundos: None,
        **kwargs,
    )


# --- Fase 1: la lista -------------------------------------------------------


def test_la_lista_trae_titulo_empresa_localidad_y_url(
    politica: Politica, conexion: sqlite3.Connection
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots(router)
        portada = _portada(router)
        busqueda = _listado(router)
        _todas_las_fichas(router)

        ofertas = _ejecutar(conexion, politica, palabras=("datos",), ubicacion="Sevilla")

    assert [oferta["titulo"] for oferta in ofertas] == [
        "Especialista en Migración de Datos",
        "Especialistas / Arquitecto/a Datos, Grafos y Ontol",
        "Jefe/a de Equipo Java",
        "Técnico Reporting Regulatorio",
    ]

    sevilla = ofertas[0]
    assert sevilla["empresa"] == "Michael Page"
    assert sevilla["ubicacion"] == "Sevilla"
    assert sevilla["url"] == URL_SEVILLA
    assert sevilla["fecha_publicacion"] == "2026-11-04"
    assert sevilla["fuente"] == "tecnoempleo"

    # La localidad buscada se traduce al código de provincia del propio portal
    # (274 = Sevilla), que se saca de su <select name="pr">, no de una tabla.
    assert portada.called
    assert "pr=274" in str(busqueda.calls[0].request.url)

    # Lo que solo está en la ficha se lee de la ficha.
    assert sevilla["descripcion"].startswith("Perfil buscado")
    assert sevilla["salario_texto"] == "27.000 € - 36.000 € Bruto/año"


def test_la_paginacion_se_detiene_en_el_tope(
    politica: Politica, conexion: sqlite3.Connection
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots(router)
        busqueda = _listado(router)
        _todas_las_fichas(router)

        ofertas = _ejecutar(conexion, politica, palabras=("datos",), max_paginas=2)

    # Dos páginas y ni una más: el tope se respeta aunque la página 2 traiga
    # ofertas (el fixture es el mismo, así que la deduplicación deja cuatro).
    assert busqueda.call_count == 2
    assert "pagina=2" in str(busqueda.calls[1].request.url)
    assert len(ofertas) == 4


def test_una_localidad_que_no_es_provincia_busca_sin_provincia_y_filtra(
    politica: Politica, conexion: sqlite3.Connection
) -> None:
    """Alcobendas no es una provincia del portal: se busca y se filtra en código."""
    with respx.mock(assert_all_called=False) as router:
        _robots(router)
        _portada(router)
        busqueda = _listado(router)

        ofertas = _ejecutar(
            conexion, politica, palabras=("datos",), ubicacion="Alcobendas"
        )

    assert "pr=" not in str(busqueda.calls[0].request.url)
    assert ofertas == []


# --- Fase 2: la ficha -------------------------------------------------------


def test_solo_se_leen_las_fichas_de_los_titulos_que_pasan_el_filtro(
    politica: Politica, conexion: sqlite3.Connection
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots(router)
        _listado(router)
        fichas = _todas_las_fichas(router)
        descartada = _ficha(router, URL_DESCARTADA, _fixture("tecnoempleo_ficha.html"))

        ofertas = _ejecutar(conexion, politica, palabras=("datos",))

    assert fichas[URL_SEVILLA].called
    assert fichas[URL_REMOTA].called
    # Almería está fuera del ámbito geográfico: se descarta con lo que trae la
    # lista y no se gasta una petición en su ficha.
    assert not fichas[URL_ALMERIA].called
    # "Jefe/a de Equipo Java" no pasa el filtro: su ficha no se pide.
    assert not descartada.called

    sin_ficha = next(oferta for oferta in ofertas if oferta["url"] == URL_DESCARTADA)
    assert sin_ficha["descripcion"] == ""
    assert "ficha_error" not in sin_ficha


def test_una_ficha_que_falla_no_rompe_la_fuente(
    politica: Politica, conexion: sqlite3.Connection
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots(router)
        _listado(router)
        _ficha(router, URL_SEVILLA, _fixture("tecnoempleo_ficha.html"))
        rota = router.get(URL_REMOTA).mock(return_value=httpx.Response(500))
        _ficha(router, URL_ALMERIA, _fixture("tecnoempleo_ficha_sin_modalidad.html"))

        ofertas = _ejecutar(conexion, politica, palabras=("datos",))

    assert len(ofertas) == 4
    # Se reintenta lo que dice la política antes de darse por vencido.
    assert rota.call_count == politica.reintentos + 1

    caida = next(oferta for oferta in ofertas if oferta["url"] == URL_REMOTA)
    # La oferta sale con lo que traía la lista y con el fallo anotado.
    assert caida["titulo"] == "Especialistas / Arquitecto/a Datos, Grafos y Ontol"
    assert caida["empresa"] == "Grupo Digital"
    assert caida["modalidad"] == "Remoto"
    assert "500" in caida["ficha_error"]

    # Y las demás fichas se leyeron igual.
    sevilla = next(oferta for oferta in ofertas if oferta["url"] == URL_SEVILLA)
    assert sevilla["descripcion"].startswith("Perfil buscado")


def test_la_modalidad_sale_con_los_valores_canonicos(
    politica: Politica, conexion: sqlite3.Connection
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots(router)
        _listado(router)
        _todas_las_fichas(router)

        ofertas = _ejecutar(conexion, politica, palabras=("datos",))

    por_url = {oferta["url"]: oferta for oferta in ofertas}
    assert por_url[URL_SEVILLA]["modalidad"] == "Híbrido"
    assert por_url[URL_REMOTA]["modalidad"] == "Remoto"
    # La ficha no la dice y la lista tampoco: se queda vacía, no se inventa.
    assert por_url[URL_ALMERIA]["modalidad"] == ""
    # Almería está fuera del ámbito y su ficha no se lee, así que las sedes
    # adicionales que solo viven ahí no llegan; la ubicación del listado sí.
    assert por_url[URL_ALMERIA]["ubicaciones_adicionales"] == ""
    assert por_url[URL_ALMERIA]["ubicacion"]


def test_la_modalidad_presencial_y_extranjera_tambien_se_traducen(
    politica: Politica, conexion: sqlite3.Connection
) -> None:
    """El portal usa «(Presencial)» y «(Extranjero)»; el fixture real no los trae.

    Se cambia solo el paréntesis de la Ubicación del panel sobre el HTML real
    para cubrir los dos valores canónicos que faltan, sin inventar un fixture.
    """
    real = _fixture("tecnoempleo_ficha.html")
    for texto, esperada in (("Presencial", "Presencial"), ("Extranjero", "Extranjero")):
        ficha = real.replace(">Sevilla</a> (Híbrido)", f">Sevilla</a> ({texto})")
        assert ficha != real

        with respx.mock(assert_all_called=False) as router:
            _robots(router)
            _listado(router)
            _ficha(router, URL_SEVILLA, ficha)
            _ficha(router, URL_REMOTA, _fixture("tecnoempleo_ficha_remota.html"))
            _ficha(router, URL_ALMERIA, _fixture("tecnoempleo_ficha_sin_modalidad.html"))

            ofertas = _ejecutar(conexion, politica, palabras=("datos",))

        sevilla = next(oferta for oferta in ofertas if oferta["url"] == URL_SEVILLA)
        assert sevilla["modalidad"] == esperada


# --- Controles de la política y registro ------------------------------------


def test_robots_que_deniega_el_listado_detiene_la_fuente(
    politica: Politica, conexion: sqlite3.Connection
) -> None:
    """Si algún día nos bloquean, el código se detiene solo: no se esquiva."""
    with respx.mock(assert_all_called=False) as router:
        _robots(router, "User-agent: *\nDisallow: /\n")
        cualquiera = router.get(url__regex=RE_BUSQUEDA).mock(
            return_value=httpx.Response(200, text=_fixture("tecnoempleo_lista.html"))
        )

        with pytest.raises(ErrorFuente, match="robots.txt"):
            _ejecutar(conexion, politica, palabras=("datos",))

    assert not cualquiera.called


def test_sin_conexion_no_se_descarga_nada(politica: Politica) -> None:
    """Sin base no hay caché de robots.txt, y sin robots.txt no se descarga."""
    with pytest.raises(ErrorFuente, match="robots.txt"):
        tecnoempleo.run(politica=politica, conexion=None, palabras=("datos",))


def test_la_ingesta_usa_el_adaptador_y_normaliza_a_la_tabla_ofertas(
    politica: Politica, conexion: sqlite3.Connection, tmp_path: Path
) -> None:
    """El adaptador encaja en `buscar_en_fuente` y en la forma de `ofertas`.

    Sin palabras clave se recorre el listado general: la portada es la primera
    página y la paginación sigue por `?pagina=N`.
    """
    with respx.mock(assert_all_called=False) as router:
        _robots(router)
        _portada(router)
        _listado(router)
        _todas_las_fichas(router)

        informe = ingesta.ingerir(
            politica=politica,
            conexion=conexion,
            ruta_bandeja=tmp_path / "vacia.txt",
            fuentes=["Tecnoempleo"],
            hoy=date(2026, 11, 6),
            esperar=lambda _segundos: None,
        )

    assert [fuente.id for fuente in informe.fuentes] == ["tecnoempleo"]
    assert informe.fuentes[0].ofertas == 4
    assert informe.fuentes[0].error is None

    sevilla = next(oferta for oferta in informe.ofertas if oferta["url"] == URL_SEVILLA)
    assert sevilla["titulo"] == "Especialista en Migración de Datos"
    assert sevilla["empresa"] == "Michael Page"
    assert sevilla["ciudad"] == "Sevilla"
    assert sevilla["modalidad"] == "Híbrido"
    assert sevilla["retribucion_texto"] == "27.000 € - 36.000 € Bruto/año"
    assert sevilla["fecha_publicacion"] == "2026-11-04"
    assert sevilla["estado"] == "Activa"


def test_el_registro_descubre_la_fuente_tecnoempleo() -> None:
    registro = descubrir()

    assert "tecnoempleo" in registro
    spec = registro["tecnoempleo"]
    assert spec.modo == "html"
    assert "www.tecnoempleo.com" in spec.dominios
    assert spec.atribucion.nombre == "Tecnoempleo"
    assert spec.atribucion.url == "https://www.tecnoempleo.com"
    assert callable(spec.run)


def test_el_registro_sigue_descubriendo_manfred() -> None:
    """PRESERVE: añadir fuentes nuevas no cambia las que ya estaban.

    El registro se autodescubre con `pkgutil`: cada adaptador del paquete
    aparece aquí solo, sin lista que mantener a mano. Por eso esta prueba es el
    aviso de que la lista cambió **a propósito**: si un módulo nuevo entra sin
    que nadie lo espere, la igualdad falla y obliga a mirarlo.

    La lista se amplió con `arbeitnow` y `remoteok` (T11), con `greenhouse` y
    `lever` (S4, T4: una fuente por ATS del empleador), con `himalayas` y
    `jobicy` (APIs JSON públicas) y con `monid` (adaptador opt-in de LinkedIn
    vía Monid); `remotive` sigue fuera porque su `robots.txt` prohíbe `/api/*`
    (ver el informe de T11).
    """
    registro = descubrir()

    assert sorted(registro) == [
        "arbeitnow",
        "ashby",
        "greenhouse",
        "himalayas",
        "jobicy",
        "lever",
        "manfred",
        "monid",
        "recruitee",
        "remoteok",
        "smartrecruiters",
        "teamtailor",
        "tecnoempleo",
    ]
    assert registro["manfred"].modo == "json"
    assert registro["manfred"].atribucion.nombre == "Manfred"
