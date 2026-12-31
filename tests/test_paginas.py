"""Pruebas de `paginas_candidatas`: descubrir páginas útiles de la web de una empresa.

El spike de viabilidad midió que leer solo la portada deja la ficha casi vacía
(Ayesa: 0 de 8 campos con la portada, 5 de 8 con `/nosotros` y `/unete`). Esta
función solo propone URLs; no descarga nada. Por eso las pruebas son de
clasificación y orden, sin red.
"""

from __future__ import annotations

from opus_auspex.tools.paginas import paginas_candidatas

URL_BASE = "https://www.indragroup.com/"

#: Portada de fixture con enlaces variados: útiles, de otro dominio, anclas,
#: correos, teléfonos, archivos y ruido sin puntuación.
HTML_PORTADA = """
<!doctype html>
<html lang="es">
  <body>
    <nav>
      <a href="#contenido">Saltar al contenido</a>
      <a href="/">Portada</a>
      <a href="mailto:empleo@indragroup.com">Escríbenos</a>
      <a href="tel:+34910000000">Llámanos</a>
      <a href="https://otro-dominio.example/nosotros">Nosotros (otro dominio)</a>
      <a href="/documentos/memoria-2025.pdf">Memoria anual</a>
      <a href="/static/oficina.jpg">Nuestra oficina</a>
      <a href="/noticias">Noticias</a>
      <a href="https://careers.indragroup.com/ofertas">Empleo</a>
      <a href="/unete">Únete al equipo</a>
      <a href="/nosotros">Sobre nosotros</a>
    </nav>
  </body>
</html>
"""


def test_devuelve_las_paginas_de_nosotros_y_empleo_primero() -> None:
    urls = paginas_candidatas(HTML_PORTADA, URL_BASE, maximo=5)

    # El host puntúa (`careers` es señal de empleo) y el último tramo también,
    # así que el enlace de empleo vuelve al segundo puesto, detrás de `/nosotros`
    # y delante de `/unete`.
    assert urls == [
        "https://www.indragroup.com/nosotros",
        "https://careers.indragroup.com/ofertas",
        "https://www.indragroup.com/unete",
    ]


def test_ignora_los_enlaces_de_otros_dominios() -> None:
    urls = paginas_candidatas(HTML_PORTADA, URL_BASE, maximo=10)

    assert all("otro-dominio.example" not in url for url in urls)
    assert "https://otro-dominio.example/nosotros" not in urls


def test_ignora_anclas_correos_telefonos_y_archivos() -> None:
    urls = paginas_candidatas(HTML_PORTADA, URL_BASE, maximo=10)

    assert all("#" not in url for url in urls)
    assert all("mailto:" not in url for url in urls)
    assert all("tel:" not in url for url in urls)
    assert all(not url.endswith((".pdf", ".jpg")) for url in urls)


def test_resuelve_las_urls_relativas_contra_la_base() -> None:
    html = '<a href="/quienes-somos">Quiénes somos</a>'

    assert paginas_candidatas(html, URL_BASE, maximo=5) == [
        "https://www.indragroup.com/quienes-somos"
    ]


def test_respeta_el_maximo_pedido() -> None:
    assert len(paginas_candidatas(HTML_PORTADA, URL_BASE, maximo=2)) == 2
    assert paginas_candidatas(HTML_PORTADA, URL_BASE, maximo=0) == []


def test_no_repite_la_misma_url() -> None:
    html = """
    <a href="/empleo">Empleo</a>
    <a href="/empleo#ofertas">Trabaja con nosotros</a>
    <a href="/empleo">Careers</a>
    """

    assert paginas_candidatas(html, URL_BASE, maximo=10) == [
        "https://www.indragroup.com/empleo"
    ]


def test_sin_enlaces_utiles_devuelve_lista_vacia() -> None:
    html = """
    <a href="/noticias">Noticias</a>
    <a href="#arriba">Arriba</a>
    <a href="https://otro-dominio.example/empleo">Empleo en otro sitio</a>
    """

    assert paginas_candidatas(html, URL_BASE, maximo=5) == []


def test_sin_html_devuelve_lista_vacia() -> None:
    assert paginas_candidatas("", URL_BASE, maximo=5) == []


def test_una_palabra_de_un_tramo_antecesor_no_promueve_la_pagina() -> None:
    """`company` está en un tramo antecesor: no basta para ser candidata."""
    html = '<a href="/en/company/industries/chemical-industry">Ver más</a>'

    assert paginas_candidatas(html, URL_BASE, maximo=6) == []


def test_el_ultimo_tramo_de_la_ruta_sigue_promoviendo_la_pagina() -> None:
    """El mismo tramo antecesor no estorba cuando el último tramo dice algo."""
    html = '<a href="/en/company/about-us">Conócenos</a>'

    assert paginas_candidatas(html, URL_BASE, maximo=6) == [
        "https://www.indragroup.com/en/company/about-us"
    ]


def test_el_host_si_promueve_la_pagina() -> None:
    """El subdominio `careers` es señal: es la página de empleo del sitio.

    Evidencia de T4: sin el host, `careers.<dominio>/ofertas` con ancla neutra se
    perdía, y `ofertas` no está en `PESOS_PALABRAS`. El host puntúa; los tramos
    antecesores de la ruta, no.
    """
    html = '<a href="https://careers.indragroup.com/ofertas">Ver más</a>'

    assert paginas_candidatas(html, URL_BASE, maximo=5) == [
        "https://careers.indragroup.com/ofertas"
    ]


def test_la_query_no_promueve_la_pagina() -> None:
    html = '<a href="/noticias?seccion=empleo">Noticias</a>'

    assert paginas_candidatas(html, URL_BASE, maximo=5) == []


def test_la_barra_final_no_cambia_el_ultimo_tramo() -> None:
    con_barra = '<a href="/quienes-somos/">Ver</a><a href="/empleo/">Ver</a>'
    sin_barra = '<a href="/quienes-somos">Ver</a><a href="/empleo">Ver</a>'

    assert paginas_candidatas(con_barra, URL_BASE, maximo=5) == [
        "https://www.indragroup.com/quienes-somos/",
        "https://www.indragroup.com/empleo/",
    ]
    # Misma puntuación y mismo orden con y sin barra final: la barra no cambia
    # el tramo que se puntúa (las URLs devueltas sí conservan la barra).
    def sin_barra_final(html: str) -> list[str]:
        return [url.rstrip("/") for url in paginas_candidatas(html, URL_BASE, maximo=5)]

    assert sin_barra_final(con_barra) == sin_barra_final(sin_barra)


def test_el_texto_del_ancla_puntua_aunque_la_ruta_sea_opaca() -> None:
    html = '<a href="/p/9f3a2b">Empleo</a>'

    assert paginas_candidatas(html, URL_BASE, maximo=5) == [
        "https://www.indragroup.com/p/9f3a2b"
    ]


def test_un_ancla_con_la_url_completa_como_texto_sigue_puntuando() -> None:
    """Contrato con `sitemap.urls_del_sitemap`: envuelve cada URL en un ancla
    cuyo `href` y cuyo texto son la URL entera."""
    url = "https://www.indragroup.com/empleo"
    html = f'<a href="{url}">{url}</a>'

    assert paginas_candidatas(html, URL_BASE, maximo=5) == [url]


def test_una_pagina_de_contacto_o_de_oficinas_es_candidata() -> None:
    """`sede_local` vive en la página de oficinas, no en la portada.

    Medido en la Fase 2: ninguna web corporativa publicaba la sede en la portada
    (0/9). El dato está en "contacto", "oficinas" o "dónde estamos", así que esas
    páginas tienen que entrar en la lista de candidatas.
    """
    html = (
        '<a href="/contacto">Contacto</a>'
        '<a href="/oficinas">Nuestras oficinas</a>'
        '<a href="/donde-estamos">Dónde estamos</a>'
    )

    urls = paginas_candidatas(html, URL_BASE, maximo=6)

    assert "https://www.indragroup.com/contacto" in urls
    assert "https://www.indragroup.com/oficinas" in urls
    assert "https://www.indragroup.com/donde-estamos" in urls


def test_el_aviso_legal_es_candidato_porque_lleva_el_domicilio() -> None:
    """La ley obliga a publicar el domicilio social en el aviso legal.

    Es la fuente de `sede_local` que no depende de Google Maps ni de un
    buscador: está en la web de la empresa, por obligación legal (LSSI).
    """
    html = (
        '<a href="/aviso-legal">Aviso legal</a>'
        '<a href="/legal/aviso-legal">Información legal</a>'
    )

    urls = paginas_candidatas(html, URL_BASE, maximo=6)

    assert "https://www.indragroup.com/aviso-legal" in urls
    assert "https://www.indragroup.com/legal/aviso-legal" in urls


def test_deduplica_parametros_de_tracking_y_prioriza_practicas() -> None:
    html = (
        '<a href="/careers">Careers</a>'
        '<a href="/careers?_gl=1*abc&utm_source=test&fbclid=xyz">Careers tracked</a>'
        '<a href="/internships">Internships</a>'
    )

    urls = paginas_candidatas(html, URL_BASE, maximo=6)

    assert urls.count("https://www.indragroup.com/careers") == 1
    assert all("_gl=" not in u and "utm_" not in u and "fbclid=" not in u for u in urls)
    assert "https://www.indragroup.com/internships" in urls
