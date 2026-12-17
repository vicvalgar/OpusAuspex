"""Páginas útiles descubiertas desde el `robots.txt` de una web.

Complementa a `paginas.paginas_candidatas`: cuando la portada no enlaza a
"quiénes somos" ni a empleo (pasa en las webs renderizadas en el cliente, donde
el menú se pinta con JavaScript), el `robots.txt` suele declarar los sitemaps y
en ellos sí aparecen esas rutas.

Reglas
------
- **No se descarga nada**: se recibe el `robots.txt` ya descargado por
  `leer_url`, que es quien comprueba la allowlist, `robots.txt` y el límite de
  tasa. Este módulo solo lee texto.
- Se aceptan las líneas `Sitemap:` en cualquier combinación de mayúsculas y con
  comentarios (`#`), que es como las escriben los generadores habituales.
- Si `robots.txt` no declara ningún sitemap se prueba con `/sitemap.xml`, que es
  la ruta por convención.
- Las URLs candidatas pasan por el **mismo filtro y el mismo baremo** que los
  enlaces de la portada (`paginas.paginas_candidatas`): mismo dominio o
  subdominio, sin anclas, sin correos, sin archivos y con las palabras de
  `paginas.PESOS_PALABRAS`. Se reutiliza esa función en vez de copiar los pesos,
  para que las dos vías de descubrimiento no se separen con el tiempo.
- Se devuelven como mucho `maximo` URLs, las de mayor puntuación primero. Lista
  vacía si no hay nada: **no se inventan rutas**.

Consecuencia útil de reutilizar ese filtro: una declaración `Sitemap:
https://sitio.com/sitemap.xml` no se devuelve, porque es un archivo (`.xml`) y
no una página de "nosotros" o de empleo. Este módulo propone **páginas**; leer
el XML en sí es trabajo de otra pieza.
"""

from __future__ import annotations

import re
from html import escape
from urllib.parse import urljoin, urlsplit

from opus_auspex.tools.paginas import paginas_candidatas

__all__ = ["urls_del_sitemap"]

#: Línea `Sitemap: <url>` de un `robots.txt` (el campo no distingue mayúsculas).
_LINEA_SITEMAP = re.compile(r"^\s*sitemap\s*:\s*(\S+)\s*$", re.IGNORECASE)


def urls_del_sitemap(html_robots: str, url_base: str, *, maximo: int) -> list[str]:
    """Devuelve URLs de "nosotros" o empleo declaradas en el `robots.txt`.

    `html_robots` es el contenido ya descargado de `robots.txt` y `url_base` la
    URL de la web de la empresa, que sirve para resolver las rutas relativas y
    para decidir qué es "el mismo dominio". Devuelve como mucho `maximo` URLs,
    sin repetir, o lista vacía si no hay ninguna.
    """
    if maximo <= 0:
        return []

    candidatas = _declaradas(html_robots, url_base)
    if not candidatas:
        candidatas = [urljoin(url_base, "/sitemap.xml")]

    return paginas_candidatas(_html_de_enlaces(candidatas), url_base, maximo=maximo)


def _declaradas(html_robots: str, url_base: str) -> list[str]:
    """URLs de las líneas `Sitemap:`, resueltas contra `url_base` y sin repetir."""
    urls: list[str] = []
    for linea in (html_robots or "").splitlines():
        sin_comentario = linea.split("#", 1)[0]
        casada = _LINEA_SITEMAP.match(sin_comentario)
        if casada is None:
            continue
        url = urljoin(url_base, casada.group(1))
        if url not in urls:
            urls.append(url)
    return urls


def _html_de_enlaces(urls: list[str]) -> str:
    """Envuelve las URLs en anclas para reutilizar el baremo de `paginas`.

    `paginas_candidatas` puntúa el último tramo del `href` y el texto del ancla;
    con el ancla vacía solo se puntuaría la ruta, y una declaración como
    `Sitemap: https://sitio.com/empleo` se quedaría sin puntos. El ancla lleva
    **el último tramo**, no la URL entera: con la URL entera, `company` de
    `/en/company/industries/...` promovía la página por el tramo antecesor, que
    es justo lo que S5 prohíbe.
    """
    return "".join(
        f'<a href="{escape(url, quote=True)}">{escape(_ultimo_tramo(url))}</a>'
        for url in urls
    )


def _ultimo_tramo(url: str) -> str:
    """Devuelve el último tramo de la ruta de `url` (`empleo` en `/a/empleo/`)."""
    tramos = [tramo for tramo in urlsplit(url).path.split("/") if tramo]
    return tramos[-1] if tramos else ""
