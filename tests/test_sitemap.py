"""Pruebas de `urls_del_sitemap`: descubrir páginas desde el `robots.txt`.

Cuando la portada no enlaza a "quiénes somos" ni a empleo (webs renderizadas en
el cliente), el `robots.txt` declara rutas que sí existen. Estas pruebas usan
texto de fixture: la función no descarga nada, solo lee lo que recibe.
"""

from __future__ import annotations

from opus_auspex.tools.sitemap import urls_del_sitemap

URL_BASE = "https://www.indragroup.com/"

ROBOTS = """
User-agent: *
Allow: /
Disallow: /admin

# Sitemaps declarados por el generador del sitio
Sitemap: https://www.indragroup.com/nosotros
Sitemap: https://www.indragroup.com/empleo
Sitemap: https://careers.indragroup.com/ofertas
Sitemap: https://otro-dominio.example/empleo
Sitemap: https://www.indragroup.com/sitemap.xml
"""


def test_devuelve_las_urls_de_nosotros_y_empleo_del_mismo_dominio() -> None:
    urls = urls_del_sitemap(ROBOTS, URL_BASE, maximo=10)

    assert urls == [
        "https://www.indragroup.com/nosotros",
        "https://www.indragroup.com/empleo",
        "https://careers.indragroup.com/ofertas",
    ]


def test_descarta_los_otros_dominios() -> None:
    urls = urls_del_sitemap(ROBOTS, URL_BASE, maximo=10)

    assert all("otro-dominio.example" not in url for url in urls)


def test_no_devuelve_el_archivo_del_sitemap_como_si_fuera_una_pagina() -> None:
    urls = urls_del_sitemap(ROBOTS, URL_BASE, maximo=10)

    assert all(not url.endswith(".xml") for url in urls)


def test_respeta_el_maximo_pedido() -> None:
    assert len(urls_del_sitemap(ROBOTS, URL_BASE, maximo=2)) == 2
    assert urls_del_sitemap(ROBOTS, URL_BASE, maximo=0) == []


def test_sin_sitemap_declarado_devuelve_lista_vacia() -> None:
    assert urls_del_sitemap("User-agent: *\nAllow: /\n", URL_BASE, maximo=5) == []


def test_sin_robots_devuelve_lista_vacia() -> None:
    assert urls_del_sitemap("", URL_BASE, maximo=5) == []


def test_acepta_el_campo_en_otra_caja_y_rutas_relativas() -> None:
    robots = "SITEMAP: /empleo\nsitemap: nosotros\n"

    urls = urls_del_sitemap(robots, URL_BASE, maximo=5)

    assert urls == [
        "https://www.indragroup.com/empleo",
        "https://www.indragroup.com/nosotros",
    ]


def test_no_repite_la_misma_url() -> None:
    robots = "Sitemap: https://www.indragroup.com/empleo\nSitemap: /empleo\n"

    assert urls_del_sitemap(robots, URL_BASE, maximo=5) == [
        "https://www.indragroup.com/empleo"
    ]


def test_una_palabra_de_un_tramo_antecesor_no_promueve_la_url_del_sitemap() -> None:
    """S5: una ruta profunda no se cuela por una palabra de un tramo padre.

    El ancla que se sintetiza para puntuar la URL no puede llevar la ruta
    entera, o `company` del tramo antecesor promueve `industries/...` igual que
    en los enlaces de la portada.
    """
    robots = (
        "User-agent: *\nAllow: /\n"
        "Sitemap: https://www.indragroup.com/en/company/industries/chemical-industry\n"
    )

    assert urls_del_sitemap(robots, URL_BASE, maximo=10) == []
