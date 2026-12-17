"""Pruebas de `resolver_web_empresa` (S9), sin red real.

`respx` intercepta tanto `robots.txt` como la búsqueda. La base SQLite es
temporal (`tmp_path`) y el reloj se inyecta para probar la caché sin esperar.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.datos.db import preparar
from opus_auspex.tools.resolver_web_empresa import (
    ErrorBusqueda,
    resolver_web_empresa,
    url_busqueda,
)

ROBOTS = "https://html.duckduckgo.com/robots.txt"
BUSQUEDA = "https://html.duckduckgo.com/html/"
AHORA = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


def _resultado(url: str) -> str:
    """Enlace de resultado tal y como lo devuelve el HTML de DuckDuckGo."""
    return "//duckduckgo.com/l/?uddg=" + quote(url, safe="")


def _html(*enlaces: str) -> str:
    filas = "".join(
        f'<a class="result__a" href="{enlace}">resultado</a>' for enlace in enlaces
    )
    return f"<html><body>{filas}</body></html>"


def _html_titulado(*pares: tuple[str, str]) -> str:
    """Resultados con el título que DuckDuckGo muestra junto al enlace."""
    filas = "".join(
        f'<a class="result__a" href="{enlace}">{titulo}</a>'
        for enlace, titulo in pares
    )
    return f"<html><body>{filas}</body></html>"


def _mock_robots(router: respx.MockRouter) -> respx.Route:
    return router.get(ROBOTS).mock(
        return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
    )


def _resolver(
    conexion: sqlite3.Connection,
    politica: Politica,
    nombre: str,
    *,
    momento: datetime = AHORA,
) -> str | None:
    return resolver_web_empresa(
        nombre,
        politica=politica,
        conexion=conexion,
        esperar=lambda _segundos: None,
        ahora=lambda: momento,
    )


def test_la_url_de_busqueda_lleva_sitio_oficial() -> None:
    assert (
        url_busqueda("Acme")
        == "https://html.duckduckgo.com/html/?q=acme+sitio+oficial"
    )


def test_desenvuelve_un_enlace_uddg(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://acme.example/sobre-nosotros"))
            )
        )

        assert _resolver(conexion, politica, "Acme") == "https://acme.example"


def test_descarta_un_dominio_de_la_lista_negra(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200,
                text=_html(_resultado("https://www.linkedin.com/company/indra")),
            )
        )

        assert _resolver(conexion, politica, "Indra") is None


def test_descarta_un_dominio_prohibido_por_la_politica(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://www.bing.com/search?q=acme"))
            )
        )

        assert _resolver(conexion, politica, "Acme") is None


def test_descarta_un_dominio_sin_palabra_distintiva_del_nombre(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://www.empresa-ejemplo.com"))
            )
        )

        # "sistemas" es genérica; la palabra distintiva es "indra".
        assert _resolver(conexion, politica, "Indra Sistemas") is None


def test_acepta_un_dominio_que_contiene_la_palabra_distintiva(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200,
                text=_html(_resultado("https://www.indracompany.com/es")),
            )
        )

        assert (
            _resolver(conexion, politica, "Indra Sistemas")
            == "https://indracompany.com"
        )


@pytest.mark.parametrize(
    ("nombre", "url"),
    [
        ("Sanfire", "https://sanfire.in/"),
        ("Norus", "https://norus.cl/"),
        # El `www.` se quita del resultado, pero no puede tapar el país: si el
        # filtro mirase el host tal cual, este caso se colaría.
        ("Norus", "https://www.norus.cl/"),
    ],
)
def test_descarta_un_dominio_de_otro_pais(
    conexion: sqlite3.Connection, politica: Politica, nombre: str, url: str
) -> None:
    """S1: un TLD de otro país no es la web de una empresa andaluza.

    Medido: `Sanfire` resolvió `sanfire.in` (India) y `Norus` resolvió
    `norus.cl` (Chile); las dos se investigaron y dieron cobertura 0.
    """
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(200, text=_html(_resultado(url)))
        )

        assert _resolver(conexion, politica, nombre) is None


def test_un_dominio_de_otro_pais_no_gana_al_es(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """S1 descarta antes de elegir: un ajeno no gana aunque salga primero.

    Si el filtro de país se aplicara después de quedarse con el primer
    resultado, `sanfire.in` seguiría siendo la web de la empresa aunque el
    buscador ofreciera su `.es` en segundo lugar.
    """
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200,
                text=_html(
                    _resultado("https://sanfire.in/"),
                    _resultado("https://sanfire.es/"),
                ),
            )
        )

        assert _resolver(conexion, politica, "Sanfire") == "https://sanfire.es"


@pytest.mark.parametrize(
    "url",
    [
        # El TLD es `com`: el `es` de en medio no es el país del host.
        "https://acme.es.com/",
        # El TLD es `eses`, no `es`: tampoco hay país ajeno que descartar.
        "https://acme.eses/",
        # El TLD es `com`: un `in` en medio no convierte el host en indio.
        "https://acme.in.com/",
    ],
)
def test_el_pais_se_mira_en_la_ultima_etiqueta(
    conexion: sqlite3.Connection, politica: Politica, url: str
) -> None:
    """S1 compara la última etiqueta del host, no el texto del dominio."""
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(200, text=_html(_resultado(url)))
        )

        assert _resolver(conexion, politica, "Acme") == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "https://acme.com/",
        "https://acme.es/",
        "https://acme.eu/",
        "https://acme.io/",
    ],
)
def test_acepta_los_genericos_y_el_es(
    conexion: sqlite3.Connection, politica: Politica, url: str
) -> None:
    """S1: los genéricos y `es` siguen admitidos; muchas empresas los usan."""
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(200, text=_html(_resultado(url)))
        )

        assert _resolver(conexion, politica, "Acme") == url.rstrip("/")


def test_un_es_en_la_lista_negra_sigue_rechazado(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """El país no adelanta a la lista negra: `glassdoor.es` cae por vetado."""
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://www.glassdoor.es/empresas"))
            )
        )

        assert _resolver(conexion, politica, "Glassdoor") is None


def test_un_es_que_falla_el_filtro_de_sensatez_sigue_rechazado(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """El país no sustituye al filtro de sensatez: un `.es` ajeno sigue cayendo."""
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://www.empresa-ejemplo.es/"))
            )
        )

        assert _resolver(conexion, politica, "Indra Sistemas") is None


def test_la_lista_de_tlds_viene_de_la_configuracion(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """S1 no lleva ningún TLD escrito en el código: la lista manda."""
    solo_com = replace(politica, tlds_de_otros_paises=("com",))

    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://acme.com/"))
            )
        )

        assert _resolver(conexion, solo_com, "Acme") is None

    # `in` no está en esa política, así que el mismo host que S1 descarta con la
    # lista real se acepta aquí: el comportamiento sale de la lista.
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://norus.in/"))
            )
        )

        assert _resolver(conexion, solo_com, "Norus") == "https://norus.in"


def test_prefiere_el_dominio_que_es_el_nombre_exacto(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """Gana `durcal.com` sobre `shailadurcal.net`, aunque llegue después.

    El filtro de sensatez acepta cualquier dominio que contenga el nombre, así
    que sin esta preferencia ganaba el primero que devolvía el buscador y se
    cacheaba como la web de la empresa un dominio que no era suyo.
    """
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200,
                text=_html(
                    _resultado("https://shailadurcal.net/"),
                    _resultado("https://durcal.com/"),
                ),
            )
        )

        assert _resolver(conexion, politica, "Durcal") == "https://durcal.com"


def test_sin_coincidencia_exacta_se_queda_el_primero(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """La preferencia reordena, no descarta: sin exacto sigue ganando el primero."""
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://shailadurcal.net/"))
            )
        )

        assert _resolver(conexion, politica, "Durcal") == "https://shailadurcal.net"


def test_el_titulo_con_el_nombre_completo_gana_al_primero(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """S9b: `Drop Consulting` en el título - antes que `dropbox.com`.

    `dropbox.com` contiene `drop` solo como subcadena y no es la web de
    Drop Consulting. Medido: la empresa se dio de alta con `dropbox.com`
    porque llegaba primera y el filtro de sensatez la dejaba pasar. La
    candidata buena lleva la forma societaria pegada, así que ni su etiqueta
    (`dropconsultingsl`) es exactamente el nombre pegado: solo el título dice
    el nombre completo, y eso tiene que bastar para ganarle a Dropbox.
    """
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200,
                text=_html_titulado(
                    (_resultado("https://dropbox.com/"), "Dropbox"),
                    (
                        _resultado("https://dropconsultingsl.com/"),
                        "Drop Consulting S.L. - Consultoría de datos",
                    ),
                ),
            )
        )

        assert _resolver(conexion, politica, "Drop Consulting") == (
            "https://dropconsultingsl.com"
        )


def test_un_titulo_que_no_dice_el_nombre_completo_no_gana(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """`Dropbox` no contiene `drop` como palabra entera: sigue el primero."""
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200,
                text=_html_titulado(
                    (_resultado("https://dropbox.com/"), "Dropbox"),
                    (
                        _resultado("https://dropbox.com/empresas"),
                        "Dropbox para empresas",
                    ),
                ),
            )
        )

        assert _resolver(conexion, politica, "Drop Consulting") == "https://dropbox.com"


def test_sin_resultados_validos_devuelve_none(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """La búsqueda trajo resultados, pero ninguno sirve: eso sí es «sin web»."""
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://linkedin.com/in/acme"))
            )
        )

        assert _resolver(conexion, politica, "Acme") is None


def test_una_busqueda_sin_un_solo_resultado_no_se_cachea(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """HTTP 200 sin resultados es un bloqueo del buscador, no «no tiene web».

    Cachearlo dejaba a la empresa sin web para siempre: el 2026-11-10 había 43
    búsquedas guardadas así, con el texto vacío, y detrás 44 empresas atascadas
    en cobertura 0.
    """
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(return_value=httpx.Response(200, text=_html()))

        with pytest.raises(ErrorBusqueda):
            _resolver(conexion, politica, "Acme")

    # No se cacheó: la siguiente llamada vuelve a preguntar, y si ahora sí hay
    # resultados, la empresa queda resuelta.
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://acme.example/"))
            )
        )

        assert _resolver(conexion, politica, "Acme") == "https://acme.example"


def test_la_segunda_resolucion_no_hace_peticion_de_red(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://acme.example/"))
            )
        )

        primera = _resolver(conexion, politica, "Acme")

        assert primera == "https://acme.example"
        # robots.txt + búsqueda.
        assert router.calls.call_count == 2

    with respx.mock(assert_all_called=False) as router_sin_rutas:
        segunda = _resolver(conexion, politica, "Acme")

        assert segunda == primera
        assert router_sin_rutas.calls.call_count == 0


def test_la_segunda_resolucion_de_un_no_encontrado_tampoco_toca_la_red(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_robots(router)
        router.get(BUSQUEDA).mock(
            return_value=httpx.Response(
                200, text=_html(_resultado("https://linkedin.com/in/acme"))
            )
        )

        assert _resolver(conexion, politica, "Acme") is None

    with respx.mock(assert_all_called=False) as router_sin_rutas:
        assert _resolver(conexion, politica, "Acme") is None
        assert router_sin_rutas.calls.call_count == 0


def test_si_robots_deniega_no_se_busca(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS).mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        )
        busqueda = router.get(BUSQUEDA).mock(
            return_value=httpx.Response(200, text=_html())
        )

        with pytest.raises(ErrorBusqueda, match="robots"):
            _resolver(conexion, politica, "Acme")

        assert busqueda.call_count == 0
