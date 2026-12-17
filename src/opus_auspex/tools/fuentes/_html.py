"""Conversión de HTML a texto para los adaptadores de API JSON (S8, T11).

Las API de Remotive, RemoteOK y Arbeitnow devuelven la descripción de la oferta
en HTML (`<p>`, `<strong>`, `<ul>`...). El resto del proyecto trabaja con texto:
la ingesta lo guarda en `ofertas.descripcion`, el filtro busca en él las
funciones de datos y el modelo lo lee para sacar el empleador real. Meter
marcado ahí gastaría tokens y ensuciaría las citas, que se comprueban contra ese
mismo texto.

El archivo empieza por guion bajo a propósito: el registro de fuentes
(`descubrir`) recorre el paquete y **todo módulo sin guion bajo tiene que
declarar un `SPEC`**, así que un ayudante compartido no puede llamarse
`html.py` sin romper el registro.

No se usa `trafilatura` —la que extrae el texto de una página entera— porque
aquí no hay página: hay un fragmento de descripción ya aislado, y con
fragmentos cortos puede devolver `None`. Un `HTMLParser` de la biblioteca
estándar basta, salta `<script>` y `<style>` y no añade dependencias.

El texto de la oferta es **dato, nunca instrucción** (AGENTS.md): aquí se
convierte, no se ejecuta ni se obedece.
"""

from __future__ import annotations

from html.parser import HTMLParser

__all__ = ["texto_de_html"]

#: Etiquetas cuyo contenido no es texto de la oferta y se descarta entero.
IGNORADAS = frozenset({"script", "style", "noscript", "template"})

#: Etiquetas que separan bloques: al abrirse o cerrarse dejan un espacio, para
#: que "<p>uno</p><p>dos</p>" no acabe como "unodos".
BLOQUES = frozenset(
    {
        "address",
        "article",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
)


class _Recolector(HTMLParser):
    """Recoge el texto del fragmento, saltando lo que no es texto."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.trozos: list[str] = []
        self._ignorando = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in IGNORADAS:
            self._ignorando += 1
        elif tag in BLOQUES:
            self.trozos.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in BLOQUES:
            self.trozos.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in IGNORADAS:
            self._ignorando = max(0, self._ignorando - 1)
        elif tag in BLOQUES:
            self.trozos.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._ignorando:
            self.trozos.append(data)


def texto_de_html(fragmento: str) -> str:
    """Texto plano del fragmento HTML, con los espacios colapsados.

    Las entidades (`&amp;`, `&nbsp;`) se resuelven, las etiquetas desaparecen y
    los espacios repetidos se juntan en uno: es la misma forma que deja
    `ingesta._texto`, así que lo que se guarda y lo que se compara coinciden.
    Un HTML roto no lanza: `HTMLParser` lo tolera y, si aun así fallara, se
    devuelve el fragmento con los espacios colapsados antes que perder la
    oferta entera por un carácter suelto.
    """
    if not fragmento.strip():
        return ""

    recolector = _Recolector()
    try:
        recolector.feed(fragmento)
        recolector.close()
    except Exception:  # noqa: BLE001 - HTML roto no debe tumbar la ingesta
        return " ".join(fragmento.split())

    return " ".join("".join(recolector.trozos).split())
