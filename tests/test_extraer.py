"""Pruebas de `extraer_texto`: sacar texto de sitios renderizados en el cliente.

El spike de la Fase 0.5 midió que las portadas de Indra, Izertis y Ayesa pesan
entre 198 y 552 KB y solo devuelven 478-1.974 caracteres: el contenido viaja en
JSON embebido o se pide con JavaScript. Estas pruebas usan HTML de fixture, sin
red, y comprueban qué fuente gana y qué ruido se descarta.
"""

from __future__ import annotations

import json

import pytest
import trafilatura

from opus_auspex.tools.extraer import MINIMO_CARACTERES, extraer_texto

URL = "https://www.indragroup.com/"


def _llamada_flight(fila: str) -> str:
    """Envuelve una fila en la llamada con la que Next.js empuja el *flight*.

    `json.dumps` hace el mismo escapado que la web real: comillas como `\\"`,
    saltos como `\\n` y las letras acentuadas como `\\u00f1`.
    """
    return f"self.__next_f.push([1,{json.dumps(fila)}])"


def _trozo_marcado(marcado: str) -> str:
    """Fila del *flight* con un trozo de marcado y su longitud en bytes."""
    return f"18:T{len(marcado.encode('utf-8')):x},{marcado}"


#: Portada renderizada en el cliente: el cuerpo está vacío y todo el contenido
#: viaja en el *flight*. Lleva a propósito una frase entrecomillada y acentos.
MARCADO_PORTADA = (
    '<section class="hero-video inverse has-veil">'
    "<h1>Tech for the future</h1>"
    "<p>Indra Group es una compañía global de tecnología y defensa con más de "
    "62.000 profesionales en 46 países.</p>"
    '<p>El consejero delegado dijo "crecemos con criterio" ante los analistas.</p>'
    "</section>"
)

#: Fila con el árbol de React: el texto va en `children` y el ruido en `className`.
ARBOL_REACT = (
    '14:[["$","div",null,{"className":"hero-video inverse has-veil",'
    '"children":"Minsait transforma organizaciones con plataformas digitales y '
    'analítica avanzada."}]]'
)

HTML_FLIGHT = f"""<!doctype html>
<html lang="es">
  <head><title>Indra Group</title></head>
  <body>
    <div id="root"></div>
    <script>{_llamada_flight(_trozo_marcado(MARCADO_PORTADA))}</script>
    <script>{_llamada_flight(ARBOL_REACT)}</script>
  </body>
</html>
"""

#: Una de las llamadas está rota (`\\q` no es una secuencia válida de JSON).
HTML_FLIGHT_CON_LLAMADA_ROTA = f"""<!doctype html>
<html lang="es">
  <body>
    <script>self.__next_f.push([1,"18:T5,<p>\\q texto roto sin cerrar"])</script>
    <script>{_llamada_flight(_trozo_marcado(MARCADO_PORTADA))}</script>
    <script>{_llamada_flight(ARBOL_REACT)}</script>
  </body>
</html>
"""

#: Portada con los datos de la organización en JSON-LD y casi nada de cuerpo:
#: es el caso de las webs renderizadas en el cliente.
HTML_JSON_LD = """
<!doctype html>
<html lang="es">
  <head>
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@type": "Organization",
      "name": "Indra Group",
      "description": "Indra Group es una compañía global de tecnología, defensa y aeroespacial con más de 62.000 profesionales en 46 países.",
      "address": {
        "@type": "PostalAddress",
        "addressLocality": "Sevilla",
        "addressCountry": "ES"
      },
      "numberOfEmployees": {"@type": "QuantitativeValue", "value": 62000},
      "industry": "Tecnología y defensa",
      "foundingDate": "1993",
      "sameAs": [
        "https://www.linkedin.com/company/indra",
        "https://es.wikipedia.org/wiki/Indra"
      ]
    }
    </script>
  </head>
  <body>
    <nav><a href="/es">Inicio</a></nav>
  </body>
</html>
"""

#: Estado de una aplicación Next.js: el texto útil está en `props.pageProps` y
#: el resto son claves técnicas.
HTML_NEXT_DATA = """
<!doctype html>
<html lang="es">
  <head>
    <script id="__NEXT_DATA__" type="application/json">
    {
      "props": {
        "pageProps": {
          "titulo": "Ayesa, ingeniería y tecnología",
          "descripcion": "Ayesa es una compañía global de ingeniería y tecnología con más de 3.400 profesionales y presencia directa en 16 países.",
          "id": "a1b2c3d4",
          "type": "page",
          "href": "/es/nosotros",
          "src": "/_next/static/chunks/main.js",
          "className": "hero-home",
          "slug": "home",
          "key": "k-99",
          "_buildId": "xyz-123",
          "extra": {"a": {"b": {"c": "demasiado profundo"}}}
        }
      },
      "page": "/",
      "query": {}
    }
    </script>
  </head>
  <body>
    <div id="__next"></div>
  </body>
</html>
"""

#: Página sin cuerpo: solo la cabecera. Lo único legible son los metadatos.
HTML_SOLO_METADATOS = """
<!doctype html>
<html lang="es">
  <head>
    <title>Ayesa | Ingeniería, tecnología y consultoría</title>
    <meta name="description" content="Ayesa es una compañía global de ingeniería y
      tecnología que ofrece servicios de consultoría, transformación digital y
      soluciones tecnológicas para administraciones y empresas.">
  </head>
  <body>
    <div id="app"></div>
  </body>
</html>
"""

#: Página con contenido real en el cuerpo y una navegación larga alrededor: el
#: respaldo incluiría el menú y sería más largo que el artículo.
HTML_CON_CUERPO = """
<!doctype html>
<html lang="es">
  <head><title>Quiénes somos</title></head>
  <body>
    <nav>
      <a href="/">Inicio</a> <a href="/nosotros">Nosotros</a>
      <a href="/servicios">Servicios</a> <a href="/empleo">Empleo</a>
      <a href="/contacto">Contacto</a> <a href="/blog">Blog</a>
      <a href="/casos">Casos de éxito</a> <a href="/legal">Aviso legal</a>
      <a href="/cookies">Política de cookies</a>
    </nav>
    <article><p>Somos una compañía de ingeniería con 3.400 profesionales.</p></article>
    <footer>Menú de navegación del pie con enlaces y avisos legales largos.</footer>
  </body>
</html>
"""


def test_el_json_ld_de_la_organizacion_se_aplana_a_lineas_legibles() -> None:
    texto = extraer_texto(HTML_JSON_LD, URL)

    assert "name: Indra Group" in texto
    assert "address.addressLocality: Sevilla" in texto
    assert "numberOfEmployees.value: 62000" in texto
    assert "foundingDate: 1993" in texto
    assert "industry: Tecnología y defensa" in texto


def test_el_json_ld_no_devuelve_json_crudo_ni_enlaces() -> None:
    texto = extraer_texto(HTML_JSON_LD, URL)

    assert "{" not in texto
    assert "}" not in texto
    assert '"' not in texto
    assert "schema.org" not in texto
    assert "linkedin.com" not in texto
    assert "wikipedia.org" not in texto


def test_el_estado_de_next_aporta_texto_y_descarta_las_claves_tecnicas() -> None:
    texto = extraer_texto(HTML_NEXT_DATA, URL)

    assert "titulo: Ayesa, ingeniería y tecnología" in texto
    assert "Ayesa es una compañía global de ingeniería" in texto
    for ruido in (
        "a1b2c3d4",
        "hero-home",
        "k-99",
        "_buildId",
        "xyz-123",
        "main.js",
        "/es/nosotros",
        "demasiado profundo",
    ):
        assert ruido not in texto


def test_una_pagina_con_solo_meta_description_devuelve_esa_descripcion() -> None:
    texto = extraer_texto(HTML_SOLO_METADATOS, URL)

    assert texto.startswith("descripcion: Ayesa es una compañía global")
    assert "titulo: Ayesa | Ingeniería, tecnología y consultoría" in texto


def test_prefiere_trafilatura_sobre_el_respaldo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    articulo = (
        "Somos una compañía de ingeniería con 3.400 profesionales repartidos en "
        "16 países, especializada en consultoría, transformación digital y "
        "soluciones tecnológicas para administraciones y empresas."
    )
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: articulo)

    texto = extraer_texto(HTML_CON_CUERPO, URL)

    assert texto == articulo
    assert "Menú de navegación del pie" not in texto


def test_el_flight_aporta_la_prosa_de_una_portada_renderizada_en_el_cliente() -> None:
    texto = extraer_texto(HTML_FLIGHT, URL)

    assert "Tech for the future" in texto
    assert "62.000 profesionales en 46 países" in texto
    assert "Minsait transforma organizaciones" in texto
    assert len(texto) >= MINIMO_CARACTERES


def test_el_flight_no_devuelve_identificadores_tecnicos_ni_json_crudo() -> None:
    texto = extraer_texto(HTML_FLIGHT, URL)

    for ruido in (
        "className",
        "children",
        "hero-video",
        "has-veil",
        "inverse",
        "18:",
        "[[",
        '"$"',
        "{",
        "}",
        "</",
    ):
        assert ruido not in texto


def test_una_cadena_con_ene_y_comillas_escapadas_se_desescapa_bien() -> None:
    # El fixture lleva el escapado real de la web: `\\u00f1` y `\\"`.
    assert "\\u00f1" in HTML_FLIGHT
    assert '\\"crecemos con criterio\\"' in HTML_FLIGHT

    texto = extraer_texto(HTML_FLIGHT, URL)

    assert "compañía" in texto
    assert "tecnología y defensa" in texto
    assert 'dijo "crecemos con criterio" ante los analistas' in texto


def test_una_llamada_malformada_se_salta_sin_romper_el_resto() -> None:
    texto = extraer_texto(HTML_FLIGHT_CON_LLAMADA_ROTA, URL)

    assert "texto roto" not in texto
    assert "62.000 profesionales en 46 países" in texto
    assert "Minsait transforma organizaciones" in texto


def test_un_html_sin_flight_no_cambia_el_resultado() -> None:
    # Lo que devolvía la regla de elección antes de existir la fuente del
    # *flight*: el JSON-LD aplanado, sin una sola línea de más.
    assert extraer_texto(HTML_JSON_LD, URL) == (
        "@type: Organization\n"
        "name: Indra Group\n"
        "description: Indra Group es una compañía global de tecnología, defensa y "
        "aeroespacial con más de 62.000 profesionales en 46 países.\n"
        "address.@type: PostalAddress\n"
        "address.addressLocality: Sevilla\n"
        "address.addressCountry: ES\n"
        "numberOfEmployees.@type: QuantitativeValue\n"
        "numberOfEmployees.value: 62000\n"
        "industry: Tecnología y defensa\n"
        "foundingDate: 1993"
    )


def test_el_flight_no_gana_si_trafilatura_da_mas_texto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    articulo = (
        "Somos una compañía de ingeniería con 3.400 profesionales repartidos en "
        "16 países, especializada en consultoría, transformación digital y "
        "soluciones tecnológicas para administraciones y empresas. "
    ) * 4
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: articulo)

    assert extraer_texto(HTML_FLIGHT, URL) == articulo.strip()


def test_una_pagina_vacia_devuelve_cadena_vacia() -> None:
    assert extraer_texto("<html><body></body></html>", URL) == ""
    assert extraer_texto("", URL) == ""


def test_un_fragmento_por_debajo_del_minimo_no_cuenta_como_texto() -> None:
    corto = "<html><body><nav><a href='/'>Inicio</a> <a href='/x'>Menú</a></nav></body></html>"

    assert len("Inicio Menú") < MINIMO_CARACTERES
    assert extraer_texto(corto, URL) == ""
