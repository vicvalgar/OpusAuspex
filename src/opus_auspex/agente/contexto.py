"""Política de contexto del investigador (S6).

Sin esta política, ocho páginas llenan la ventana del modelo y la calidad cae sin
que nada lo detecte. La regla de `docs/01_ARQUITECTURA.md` es:

- los **3 extractos completos más recientes**, que son los que el modelo necesita
  para citar literalmente;
- un **resumen de dos líneas** por cada página anterior, para que el modelo sepa
  qué se leyó antes sin volver a leerlo.

El resumen se construye **sin modelo**: partir de un resumen hecho por el modelo
costaría una llamada por página y podría introducir texto inventado en el
contexto. Se eligen las **dos frases más largas** del texto y se ponen en su
orden original. Motivo: en texto de web, la frase más larga es casi siempre la
que lleva el dato (cifras, cargos, fechas) y las cortas son navegación o
adornos; conservar el orden original mantiene la coherencia de la lectura.

Dos decisiones más, para que el comportamiento sea predecible:

- Si el bloque de resúmenes no cabe en su tercio del tope, se descartan primero
  los resúmenes **más antiguos**: lo reciente importa más.
- Si los extractos completos no caben, se recortan por el final y se marcan con
  `…[recortado]`. Nunca se recorta la página más reciente antes que las demás:
  el reparto es a partes iguales entre las que se retienen.

El tope de caracteres **no** se escribe aquí: lo recibe `construir_contexto` en
el argumento `max_caracteres`, y su valor vive en `max_caracteres_contexto` del
bloque `presupuesto` de `config/precios.yaml`. Es un tope de gasto, y `AGENTS.md`
prohíbe los topes fijados en el código.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

__all__ = [
    "EXTRACTOS_COMPLETOS",
    "FRACCION_RESUMENES",
    "MAX_CARACTERES_RESUMEN",
    "SENALES_RELEVANCIA",
    "Contexto",
    "Pagina",
    "construir_contexto",
    "resumir_dos_lineas",
    "seleccionar_pasajes_relevantes",
]

#: Señales léxicas (en minúsculas sin tildes) para priorizar párrafos intactos
#: cuando una página no cabe entera en el cupo de contexto.
SENALES_RELEVANCIA: tuple[str, ...] = (
    "empleado",
    "plantilla",
    "equipo",
    "oficina",
    "sede",
    "ubicacion",
    "remoto",
    "hibrido",
    "presencial",
    "practica",
    "beca",
    "becario",
    "intern",
    "junior",
    "convenio",
    "datos",
    "data",
    "analytics",
    "sql",
    "power bi",
    "python",
    "business intelligence",
    "ingresos",
    "facturacion",
    "beneficio",
    "financiacion",
    "ere",
    "despido",
    "sancion",
    "multa",
    "cnmc",
    "aepd",
    "cnmv",
    "judicial",
    "fraude",
    "borme",
)

#: Cuántos extractos van completos. Lo fija S6.
EXTRACTOS_COMPLETOS = 3

#: Tope de caracteres de un resumen de dos líneas.
MAX_CARACTERES_RESUMEN = 320

#: El bloque de resúmenes no se come más de 1/3 del contexto.
FRACCION_RESUMENES = 3

#: Marca visible de que un texto se recortó para caber.
MARCA_RECORTE = "…[recortado]"


@dataclass(frozen=True)
class Pagina:
    """Una página ya descargada: de dónde salió y su texto."""

    url: str
    texto: str


@dataclass(frozen=True)
class Contexto:
    """Texto listo para el mensaje de usuario, con su tamaño y su composición."""

    texto: str
    caracteres: int
    completas: int
    resumidas: int


def _frases(texto: str) -> list[str]:
    """Parte el texto en frases, con los espacios ya normalizados.

    Es un corte por puntuación final seguida de espacio. No pretende ser
    lingüística: una abreviatura como "S.A." parte en dos, y eso solo significa
    que el resumen elegirá otro trozo. El coste de equivocarse aquí es bajo.
    """
    limpio = " ".join(texto.split())
    if not limpio:
        return []
    return [frase for frase in re.split(r"(?<=[.!?])\s+", limpio) if frase.strip()]


def _recortar(texto: str, tope: int) -> str:
    """Deja `texto` en `tope` caracteres como mucho, marcando el corte."""
    if tope <= 0:
        return ""
    if len(texto) <= tope:
        return texto
    return texto[: max(tope - 1, 0)].rstrip() + "…"


def resumir_dos_lineas(texto: str, *, max_caracteres: int = MAX_CARACTERES_RESUMEN) -> str:
    """Resume un texto en las dos frases más largas, una por línea.

    Sin modelo y sin inventar: solo elige trozos que ya están en el texto.
    """
    frases = _frases(texto)
    if not frases:
        return ""

    # Las dos más largas, y luego en el orden en que aparecen en la página.
    mas_largas = sorted(range(len(frases)), key=lambda i: (-len(frases[i]), i))[:2]
    por_linea = max(max_caracteres // 2, 1)
    lineas = [_recortar(frases[indice], por_linea) for indice in sorted(mas_largas)]
    return "\n".join(lineas)


def _bloque_resumen(numero: int, url: str, resumen: str) -> str:
    return f"### Página {numero} (resumen)\nURL: {url}\n{resumen}"


def _largo(bloques: Sequence[str]) -> int:
    """Caracteres de los bloques más los separadores que los unen."""
    if not bloques:
        return 0
    return sum(len(bloque) for bloque in bloques) + 2 * (len(bloques) - 1)


def _bloques_resumen(anteriores: Sequence[Pagina], *, tope: int) -> list[str]:
    """Resúmenes de las páginas antiguas, recortados para no pasar de `tope`."""
    if not anteriores or tope <= 0:
        return []

    pendientes = [
        (numero, pagina.url, resumir_dos_lineas(pagina.texto))
        for numero, pagina in enumerate(anteriores, start=1)
    ]
    bloques = [_bloque_resumen(numero, url, resumen) for numero, url, resumen in pendientes]

    # Se descarta primero lo más antiguo: lo reciente importa más.
    while len(bloques) > 1 and _largo(bloques) > tope:
        bloques.pop(0)

    if _largo(bloques) > tope:
        numero, url, resumen = pendientes[-1]
        cabecera = f"### Página {numero} (resumen)\nURL: {url}\n"
        hueco = tope - len(cabecera)
        if hueco <= 0:
            return []
        bloques = [cabecera + _recortar(resumen, hueco)]

    return bloques


def seleccionar_pasajes_relevantes(
    texto: str,
    tope: int,
    *,
    senales: Sequence[str] = SENALES_RELEVANCIA,
) -> str:
    """Devuelve trozos literales intactos priorizando los más relevantes al cupo.

    Si el texto ya cabe en `tope`, lo devuelve sin tocar. Cuando supera el cupo,
    mantiene la cabecera y añade párrafos literales completos ordenados por
    densidad de señales (preservando su orden original), sin alterar ni un solo
    carácter de cada fragmento para que la verificación de citas siga exacta.
    """
    if tope <= 0:
        return ""
    if len(texto) <= tope:
        return texto

    bloques = [b.strip() for b in re.split(r"\n{2,}", texto) if b.strip()]
    if len(bloques) <= 1:
        return _recortar(texto, tope)

    def _puntuar(indice: int, bloque: str) -> tuple[int, int]:
        if indice == 0:
            return (10_000, 0)
        bajo = _sin_tildes_basico(bloque)
        hits = sum(1 for senal in senales if senal in bajo)
        return (hits, -indice)

    separador = "\n[…]\n"
    indices_ordenados = sorted(
        range(len(bloques)),
        key=lambda i: _puntuar(i, bloques[i]),
        reverse=True,
    )
    elegidos: list[int] = []
    usados = 0
    for idx in indices_ordenados:
        extra = len(bloques[idx]) + (len(separador) if elegidos else 0)
        if usados + extra <= tope:
            elegidos.append(idx)
            usados += extra
        elif not elegidos:
            return _recortar(bloques[idx], tope)

    elegidos.sort()
    return separador.join(bloques[i] for i in elegidos)


def _sin_tildes_basico(texto: str) -> str:
    """Normalización rápida local para puntuar relevancia sin importar `tools`."""
    tabla = str.maketrans("áéíóúüñÁÉÍÓÚÜÑ", "aeiouunaeiouun")
    return texto.translate(tabla).lower()


def construir_contexto(
    paginas: Sequence[Pagina],
    *,
    max_caracteres: int,
) -> Contexto:
    """Arma el texto del mensaje de usuario con la política de S6.

    `paginas` va en el orden en que se leyeron: la última es la más reciente.
    `max_caracteres` es obligatorio a propósito: sale de
    `Presupuesto.max_caracteres_contexto` (`config/precios.yaml`) y este módulo
    no tiene por qué saber cuál es el tope del proyecto.
    """
    paginas = list(paginas)
    if not paginas:
        return Contexto(texto="", caracteres=0, completas=0, resumidas=0)

    recientes = paginas[-EXTRACTOS_COMPLETOS:]
    anteriores = paginas[:-EXTRACTOS_COMPLETOS]

    bloques_resumen = _bloques_resumen(
        anteriores, tope=max(max_caracteres // FRACCION_RESUMENES, 0)
    )
    texto_resumen = "\n\n".join(bloques_resumen)

    # Reparto a partes iguales entre los extractos que se retienen. Se descuentan
    # los separadores para que el total no se pase del tope ni un carácter.
    separadores = 2 * max(len(recientes) - 1, 0) + (2 if bloques_resumen else 0)
    resto = max_caracteres - len(texto_resumen) - separadores
    cupo = max(resto // len(recientes), 0) if recientes else 0

    bloques_completos: list[str] = []
    for numero, pagina in enumerate(recientes, start=len(anteriores) + 1):
        cabecera = f"### Página {numero} (texto completo)\nURL: {pagina.url}\n"
        hueco = cupo - len(cabecera)
        if hueco <= 0:
            # No cabe ni la cabecera: se omite en vez de dejar un bloque vacío.
            continue
        bloques_completos.append(
            cabecera + seleccionar_pasajes_relevantes(pagina.texto, hueco)
        )

    texto = "\n\n".join(bloques_resumen + bloques_completos)
    return Contexto(
        texto=texto,
        caracteres=len(texto),
        completas=len(bloques_completos),
        resumidas=len(bloques_resumen),
    )
