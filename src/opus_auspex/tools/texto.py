"""Utilidades de texto compartidas por los adaptadores de fuentes y el resolvedor.

Los nombres de empresa y los dominios se comparan sin tildes ni mayúsculas:
"Tecnología" y "tecnologia" tienen que casar, porque los dominios no llevan
tildes. Tenerlo en un solo sitio evita que cada módulo invente su propia
normalización y que dos comparaciones parecidas den resultados distintos.
"""

from __future__ import annotations

import re
import unicodedata


_RE_NO_ALNUM = re.compile(r"[^0-9a-z]+")
_RE_NO_ALNUM_ESPACIO = re.compile(r"[^0-9a-z]+")


def sin_acentos(texto: str) -> str:
    """Devuelve el texto sin tildes ni diéresis.

    Usa la descomposición NFKD y descarta las marcas combinantes: "é" se
    descompone en "e" + acento, y el acento se tira.
    """
    if texto.isascii():
        return texto
    descompuesto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in descompuesto if not unicodedata.combining(c))


def palabras(texto: str) -> list[str]:
    """Trocea el texto en palabras alfanuméricas, en minúsculas y sin acentos.

    Sirve para comparar nombres de empresa con dominios: "Indra Sistemas, S.L."
    queda como `["indra", "sistemas", "s", "l"]`.
    """
    return [p for p in _RE_NO_ALNUM.split(sin_acentos(texto).lower()) if p]


def normalizar_busqueda(texto: str) -> str:
    """Minúsculas, sin tildes, sin puntuación y con espacios colapsados."""
    return " ".join(_RE_NO_ALNUM_ESPACIO.sub(" ", sin_acentos(texto).lower()).split())
