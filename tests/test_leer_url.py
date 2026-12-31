"""Pruebas de `leer_url`: allowlist, caché, robots, tasa, reintentos y truncado.

Todo con `respx` (sin red) y una base SQLite temporal. Los límites salen de
`config/fuentes.yaml`; cuando una prueba necesita un tope distinto lo cambia con
`dataclasses.replace`, nunca con un valor escrito en el código de producción.
"""

from __future__ import annotations

import dataclasses
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx
import trafilatura

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.datos.db import preparar
from opus_auspex.tools.leer_url import (
    DescargaFallida,
    Lectura,
    RobotsDeniega,
    TextoNoExtraible,
    UrlNoPermitida,
    leer_url,
)

URL = "https://boe.es/boe/dias/2026/11/06/"
ROBOTS_URL = "https://boe.es/robots.txt"
AHORA = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)

#: Texto del artículo de fixture. Pasa del mínimo de `extraer.MINIMO_CARACTERES`
#: a propósito: desde que la extracción combina varias fuentes, un fragmento de
#: 33 caracteres ya no cuenta como texto de página y `leer_url` lo rechazaría.
TEXTO_ARTICULO = (
    "Contenido de la página de prueba: Indra Group es una compañía global de "
    "tecnología, defensa y aeroespacial con más de 62.000 profesionales en 46 "
    "países y una facturación de 5.457 millones de euros en 2025."
)
HTML = f"<html><body><article><p>{TEXTO_ARTICULO}</p></article></body></html>"


class RelojFalso:
    """Reloj falso para el limitador y los backoff: dormir no bloquea."""

    def __init__(self) -> None:
        self.instante = 0.0
        self.esperas: list[float] = []

    def reloj(self) -> float:
        return self.instante

    def esperar(self, segundos: float) -> None:
        self.esperas.append(segundos)
        self.instante += segundos


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


@pytest.fixture()
def reloj() -> RelojFalso:
    return RelojFalso()


@pytest.fixture()
def texto_extraido(monkeypatch: pytest.MonkeyPatch) -> str:
    """Fija la extracción de trafilatura: la prueba no depende de su heurística."""
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: TEXTO_ARTICULO)
    return TEXTO_ARTICULO


def _robots_permite(router: respx.MockRouter, host: str = "boe.es") -> respx.Route:
    return router.get(f"https://{host}/robots.txt").mock(
        return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
    )


def _leer(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    url: str = URL,
    *,
    momento: datetime = AHORA,
    dominios_empresa: frozenset[str] = frozenset(),
) -> Lectura:
    return leer_url(
        url,
        conexion=conexion,
        politica=politica,
        dominios_empresa=dominios_empresa,
        esperar=reloj.esperar,
        ahora=lambda: momento,
    )


def test_un_dominio_fuera_de_la_allowlist_se_rechaza_sin_tocar_la_red(
    conexion: sqlite3.Connection, politica: Politica, reloj: RelojFalso
) -> None:
    with respx.mock(assert_all_called=False) as router:
        with pytest.raises(UrlNoPermitida):
            _leer(conexion, politica, reloj, "https://sitio-inventado.example/oferta")

        assert router.calls.call_count == 0


def test_un_dominio_prohibido_se_rechaza_aunque_este_permitido(
    conexion: sqlite3.Connection, politica: Politica, reloj: RelojFalso
) -> None:
    permitidos = politica.dominios_permitidos | {"linkedin.com"}
    ampliada = dataclasses.replace(politica, dominios_permitidos=frozenset(permitidos))

    with respx.mock(assert_all_called=False) as router:
        with pytest.raises(UrlNoPermitida):
            _leer(conexion, ampliada, reloj, "https://www.linkedin.com/jobs/123")

        assert router.calls.call_count == 0


def test_robots_que_deniega_la_ruta_no_descarga_la_pagina(
    conexion: sqlite3.Connection, politica: Politica, reloj: RelojFalso
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        )
        pagina = router.get(URL).mock(return_value=httpx.Response(200, text=HTML))

        with pytest.raises(RobotsDeniega):
            _leer(conexion, politica, reloj)

        assert pagina.call_count == 0


def test_robots_con_comodines_deniega_sin_pedir_la_pagina(
    conexion: sqlite3.Connection, politica: Politica, reloj: RelojFalso
) -> None:
    """Un `Disallow: /boe/*` deniega la ruta y no se pide la página.

    Es el caso que `urllib.robotparser` no veía: con comodines, la guarda
    aprobaba rutas que el sitio prohíbe.
    """
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /boe/*\n")
        )
        pagina = router.get(URL).mock(return_value=httpx.Response(200, text=HTML))

        with pytest.raises(RobotsDeniega):
            _leer(conexion, politica, reloj)

        assert pagina.call_count == 0
        assert router.calls.call_count == 1


def test_robots_ilegible_no_descarga_la_pagina(
    conexion: sqlite3.Connection, politica: Politica, reloj: RelojFalso
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(return_value=httpx.Response(500))
        pagina = router.get(URL).mock(return_value=httpx.Response(200, text=HTML))

        with pytest.raises(RobotsDeniega):
            _leer(conexion, politica, reloj)

        assert pagina.call_count == 0


def test_la_segunda_lectura_no_hace_peticion_de_red(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        pagina = router.get(URL).mock(return_value=httpx.Response(200, text=HTML))

        primera = _leer(conexion, politica, reloj)
        segunda = _leer(conexion, politica, reloj)

    assert pagina.call_count == 1
    assert not primera.desde_cache
    assert segunda.desde_cache
    assert segunda.texto == primera.texto == texto_extraido


def test_la_cache_caduca_a_los_dias_configurados(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    caducado = AHORA - timedelta(days=politica.cache_dias + 1)
    conexion.execute(
        "INSERT INTO cache_paginas (url, descargado_en, http_status, content_type, texto, bytes)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (URL, caducado.isoformat(), 200, "text/html", "texto viejo", 10),
    )
    conexion.commit()

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        pagina = router.get(URL).mock(return_value=httpx.Response(200, text=HTML))
        lectura = _leer(conexion, politica, reloj)

    assert pagina.call_count == 1
    assert lectura.texto == texto_extraido


def test_un_429_reintenta_y_al_agotarse_falla_con_mensaje_claro(
    conexion: sqlite3.Connection, politica: Politica, reloj: RelojFalso
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        pagina = router.get(URL).mock(return_value=httpx.Response(429))

        with pytest.raises(DescargaFallida) as error:
            _leer(conexion, politica, reloj)

    assert pagina.call_count == 1 + politica.reintentos
    assert reloj.esperas == pytest.approx(list(politica.backoff_seg))
    assert "429" in str(error.value)


def test_un_500_reintenta_y_puede_acabar_bien(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        pagina = router.get(URL).mock(
            side_effect=[httpx.Response(503), httpx.Response(200, text=HTML)]
        )
        lectura = _leer(conexion, politica, reloj)

    assert pagina.call_count == 2
    assert reloj.esperas == pytest.approx([politica.backoff_seg[0]])
    assert lectura.texto == texto_extraido


def test_un_timeout_reintenta(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        pagina = router.get(URL).mock(
            side_effect=[httpx.ReadTimeout("tarde"), httpx.Response(200, text=HTML)]
        )
        lectura = _leer(conexion, politica, reloj)

    assert pagina.call_count == 2
    assert lectura.texto == texto_extraido


def test_un_404_no_reintenta(
    conexion: sqlite3.Connection, politica: Politica, reloj: RelojFalso
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        pagina = router.get(URL).mock(return_value=httpx.Response(404))

        with pytest.raises(DescargaFallida) as error:
            _leer(conexion, politica, reloj)

    assert pagina.call_count == 1
    assert reloj.esperas == []
    assert "404" in str(error.value)


def test_el_texto_se_trunca_al_maximo_configurado(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tope = 50
    corta = dataclasses.replace(politica, max_caracteres_por_pagina=tope)
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: "a" * (tope * 4))

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(return_value=httpx.Response(200, text=HTML))
        lectura = _leer(conexion, corta, reloj)

    assert len(lectura.texto) == tope


def test_usa_el_user_agent_propio_y_no_lo_rota(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        pagina = router.get(URL).mock(return_value=httpx.Response(200, text=HTML))
        _leer(conexion, politica, reloj)

    assert pagina.calls[0].request.headers["user-agent"] == politica.user_agent


def test_guarda_la_pagina_en_cache_paginas(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(return_value=httpx.Response(200, text=HTML))
        _leer(conexion, politica, reloj)

    fila = conexion.execute(
        "SELECT http_status, texto FROM cache_paginas WHERE url = ?", (URL,)
    ).fetchone()
    assert fila["http_status"] == 200
    assert fila["texto"] == texto_extraido


def test_cae_al_extractor_propio_si_trafilatura_no_devuelve_texto(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El respaldo de `html.parser` sigue existiendo, pero como degradación.

    Antes bastaba con que `trafilatura` devolviera algo, aunque fuera un menú de
    33 caracteres. Ahora `extraer_texto` descarta lo que no llega al mínimo, así
    que el respaldo solo entra cuando ninguna otra fuente lo alcanza: por eso el
    cuerpo de esta página es un párrafo de verdad y no una línea suelta.
    """
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: None)

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(
            return_value=httpx.Response(
                200,
                text=f"<html><body><p>{TEXTO_ARTICULO}</p>"
                "<script>var x = 1;</script></body></html>",
            )
        )
        lectura = _leer(conexion, politica, reloj)

    assert TEXTO_ARTICULO in lectura.texto
    assert "var x" not in lectura.texto


def test_aprovecha_el_json_embebido_de_un_sitio_renderizado_en_el_cliente(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El defecto medido en el spike: `trafilatura` devuelve solo el menú.

    Antes, cualquier texto de `trafilatura` cerraba la extracción, aunque fueran
    33 caracteres de navegación. Ahora ese fragmento no llega al mínimo y gana el
    JSON-LD, que es donde las webs renderizadas en el cliente publican sus datos.
    """
    menu = "Inicio Nosotros Servicios Empleo Contacto"
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: menu)
    html = """
    <html><head>
      <script type="application/ld+json">
      {"@type": "Organization", "name": "Indra Group",
       "description": "Compañía global de tecnología, defensa y aeroespacial con más de 62.000 profesionales en 46 países."}
      </script>
    </head><body><nav>Inicio Nosotros Servicios Empleo Contacto</nav></body></html>
    """

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(return_value=httpx.Response(200, text=html))
        lectura = _leer(conexion, politica, reloj)

    assert "name: Indra Group" in lectura.texto
    assert "62.000 profesionales" in lectura.texto


def test_sin_texto_extraible_falla(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: None)

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(
            return_value=httpx.Response(
                200, text="<html><body><script>var x = 1;</script></body></html>"
            )
        )

        with pytest.raises(TextoNoExtraible):
            _leer(conexion, politica, reloj)


def test_una_redireccion_fuera_de_la_allowlist_se_aborta_antes_de_pedirla(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(
            return_value=httpx.Response(
                302, headers={"location": "https://sitio-inventado.example/oferta"}
            )
        )
        fuera = router.get("https://sitio-inventado.example/oferta").mock(
            return_value=httpx.Response(200, text=HTML)
        )

        with pytest.raises(UrlNoPermitida):
            _leer(conexion, politica, reloj)

        assert fuera.call_count == 0


def test_permite_el_dominio_de_la_empresa_investigada(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    url = "https://empresa-ficticia.example/memoria-2025"

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router, "empresa-ficticia.example")
        router.get(url).mock(return_value=httpx.Response(200, text=HTML))
        lectura = _leer(
            conexion,
            politica,
            reloj,
            url,
            dominios_empresa=frozenset({"empresa-ficticia.example"}),
        )

    assert lectura.texto == texto_extraido


#: Portada con enlaces que puntúa `paginas.PESOS_PALABRAS` y uno que no.
HTML_PORTADA = (
    "<html><body><article><p>"
    + TEXTO_ARTICULO
    + "</p></article>"
    '<a href="/quienes-somos">Quiénes somos</a>'
    '<a href="/empleo">Empleo</a>'
    '<a href="/noticias">Noticias</a>'
    "</body></html>"
)
RAIZ = "https://boe.es/"
#: El `robots.txt` declara una página que la portada no enlaza: es la vía que
#: sirve cuando el menú se pinta con JavaScript.
ROBOTS_CON_SITEMAP = "User-agent: *\nAllow: /\nSitemap: https://boe.es/talento\n"


def test_la_raiz_del_sitio_devuelve_las_paginas_candidatas(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=ROBOTS_CON_SITEMAP)
        )
        router.get(RAIZ).mock(return_value=httpx.Response(200, text=HTML_PORTADA))
        lectura = _leer(conexion, politica, reloj, RAIZ)

    assert "https://boe.es/quienes-somos" in lectura.paginas_candidatas
    assert "https://boe.es/empleo" in lectura.paginas_candidatas
    # La línea `Sitemap:` aporta una página que la portada no enlaza.
    assert "https://boe.es/talento" in lectura.paginas_candidatas
    # Un enlace sin palabras útiles no es candidato.
    assert "https://boe.es/noticias" not in lectura.paginas_candidatas


def test_una_pagina_interior_no_devuelve_paginas_candidatas(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(return_value=httpx.Response(200, text=HTML_PORTADA))
        lectura = _leer(conexion, politica, reloj)

    assert lectura.paginas_candidatas == ()


def test_la_cache_conserva_las_paginas_candidatas(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=ROBOTS_CON_SITEMAP)
        )
        router.get(RAIZ).mock(return_value=httpx.Response(200, text=HTML_PORTADA))
        primera = _leer(conexion, politica, reloj, RAIZ)

    # Segunda lectura: sale de la caché, sin red, y no pierde los candidatos.
    with respx.mock(assert_all_called=False) as router:
        segunda = _leer(conexion, politica, reloj, RAIZ)

        assert router.calls.call_count == 0

    assert segunda.desde_cache is True
    assert segunda.paginas_candidatas == primera.paginas_candidatas


def test_las_paginas_candidatas_respetan_el_tope_de_la_politica(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    estrecha = dataclasses.replace(politica, max_paginas_candidatas=1)

    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=ROBOTS_CON_SITEMAP)
        )
        router.get(RAIZ).mock(return_value=httpx.Response(200, text=HTML_PORTADA))
        lectura = _leer(conexion, estrecha, reloj, RAIZ)

    assert len(lectura.paginas_candidatas) == 1


# --- Páginas de "no encontrada" que responden 200 (S6) -----------------------

#: Lo que devolvieron `https://databay.com` y `https://databay.com/about` en la
#: corrida end-to-end: **HTTP 200** con la página de "no encontrada" del sitio.
#: El modelo la tomó por una fuente y citó dos campos contra ella.
TEXTO_NO_ENCONTRADA = (
    "404: This page could not be found. Comprueba la dirección o vuelve a la "
    "página de inicio del sitio para seguir navegando."
)

#: Artículo real que menciona "404" y "page not found", pero no al principio:
#: la marca cae muy por debajo de la ventana que mira `leer_url`.
TEXTO_ARTICULO_SOBRE_ERRORES = (
    "Cómo interpretar los códigos de estado de una API HTTP sin confundirlos "
    "con un fallo del cliente. "
    + "Un 5xx es responsabilidad del servidor y un 4xx de la petición. " * 8
    + "Cuando la ruta no existe, el servidor responde 404 page not found."
)


def _filas_en_cache(conexion: sqlite3.Connection, url: str) -> int:
    """Cuántas filas hay en `cache_paginas` para `url`."""
    return conexion.execute(
        "SELECT COUNT(*) FROM cache_paginas WHERE url = ?", (url,)
    ).fetchone()[0]


def test_una_pagina_de_no_encontrada_no_se_entrega_ni_se_cachea(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El caso medido en Databay: HTTP 200 y el texto de "no encontrada".

    La página no es contenido: no se entrega al modelo y no queda en la caché,
    que es lo que impide volver a citarla como fuente.
    """
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: TEXTO_NO_ENCONTRADA)

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(return_value=httpx.Response(200, text=HTML))

        with pytest.raises(TextoNoExtraible) as error:
            _leer(conexion, politica, reloj)

    assert URL in str(error.value)
    assert "no encontrada" in str(error.value)
    assert _filas_en_cache(conexion, URL) == 0


def test_una_raiz_que_es_una_pagina_de_no_encontrada_tampoco_se_cachea(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El control va antes de calcular las candidatas y de guardar la caché.

    Es la otra URL medida: la raíz del sitio. Si el rechazo llegara después de
    `_paginas_candidatas`, la fila ya estaría escrita y la página seguiría
    sirviéndose desde la caché en la siguiente pasada.
    """
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: TEXTO_NO_ENCONTRADA)

    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=ROBOTS_CON_SITEMAP)
        )
        router.get(RAIZ).mock(return_value=httpx.Response(200, text=HTML_PORTADA))

        with pytest.raises(TextoNoExtraible):
            _leer(conexion, politica, reloj, RAIZ)

    assert _filas_en_cache(conexion, RAIZ) == 0


def test_una_marca_mas_abajo_en_el_texto_no_descarta_la_pagina(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un artículo que habla de errores 404 es contenido, no una página rota."""
    monkeypatch.setattr(
        trafilatura, "extract", lambda *args, **kwargs: TEXTO_ARTICULO_SOBRE_ERRORES
    )

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(return_value=httpx.Response(200, text=HTML))
        lectura = _leer(conexion, politica, reloj)

    assert lectura.texto == TEXTO_ARTICULO_SOBRE_ERRORES
    assert _filas_en_cache(conexion, URL) == 1


def test_una_pagina_normal_sigue_leyendose_y_cacheandose(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    """La página de siempre no cambia de comportamiento con la comprobación."""
    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(return_value=httpx.Response(200, text=HTML))
        lectura = _leer(conexion, politica, reloj)

    assert lectura.texto == texto_extraido
    assert _filas_en_cache(conexion, URL) == 1


def test_quitar_la_marca_de_la_configuracion_acepta_la_pagina(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Las marcas son configuración: sin ellas, la misma página se acepta."""
    sin_la_marca = dataclasses.replace(
        politica, marcadores_pagina_inexistente=("contenido retirado",)
    )
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: TEXTO_NO_ENCONTRADA)

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(return_value=httpx.Response(200, text=HTML))
        lectura = _leer(conexion, sin_la_marca, reloj)

    assert lectura.texto == TEXTO_NO_ENCONTRADA


def test_una_marca_propia_de_la_configuracion_rechaza_una_pagina_normal(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    texto_extraido: str,
) -> None:
    """Una marca nueva de la config basta para rechazar, sin tocar el código.

    La marca va sin tilde y en minúsculas contra un texto que empieza por
    "Contenido de la página de prueba": la comparación es insensible a
    mayúsculas y a tildes.
    """
    otra_marca = dataclasses.replace(
        politica, marcadores_pagina_inexistente=("contenido de la pagina de prueba",)
    )

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(return_value=httpx.Response(200, text=HTML))

        with pytest.raises(TextoNoExtraible):
            _leer(conexion, otra_marca, reloj)

    assert _filas_en_cache(conexion, URL) == 0


def test_portada_larga_con_bloque_404_oculto_no_se_descarta(
    conexion: sqlite3.Connection,
    politica: Politica,
    reloj: RelojFalso,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Portadas SSR (Next.js/Astro) con fallback 404 oculto al inicio."""
    texto_ssr = (
        "404: This page could not be found.\n"
        "This page could not be found.\n"
        + "Software y analítica de datos a medida para empresas en España. " * 35
    )
    assert len(texto_ssr) >= 1500
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: texto_ssr)

    with respx.mock(assert_all_called=False) as router:
        _robots_permite(router)
        router.get(URL).mock(return_value=httpx.Response(200, text=HTML))
        lectura = _leer(conexion, politica, reloj)

    assert "Software y analítica de datos" in lectura.texto
    assert _filas_en_cache(conexion, URL) == 1
