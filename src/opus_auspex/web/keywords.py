"""Vista web del análisis de keywords de ofertas (`/keywords` y `/keywords.csv`).

Módulo puro sobre `sqlite3.Connection`: no importa FastAPI y prepara todos
los textos, enlaces y filtros que pinta la plantilla `keywords.html`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlencode

from ..config import ESTADOS_CV, CatalogoKeywords
from ..ofertas.keywords import (
    ETIQUETAS_ESTADO_CV,
    ETIQUETAS_TIPO_TITULO,
    FiltrosKeywords,
    OfertaKeyword,
    ResumenKeywords,
    consultar_keywords,
    ofertas_de_keyword,
)

__all__ = [
    "CLASES_ESTADO_CV",
    "ETIQUETAS_NIVEL",
    "OPCIONES_NIVEL",
    "OPCIONES_TIPO_TITULO",
    "VistaKeywords",
    "filtros_desde_parametros",
    "leer_vista_keywords",
]

OPCIONES_TIPO_TITULO: tuple[str, ...] = ("utiles", "Válido", "Relacionado", "todas")

OPCIONES_NIVEL: tuple[str, ...] = ("", "practicas", "junior", "trainee", "becario")

ETIQUETAS_NIVEL: dict[str, str] = {
    "": "Todos los niveles",
    "practicas": "Prácticas",
    "junior": "Junior",
    "trainee": "Trainee",
    "becario": "Becario",
}

CLASES_ESTADO_CV: dict[str, str] = {
    "tengo": "kw-tengo",
    "falta": "kw-falta",
}


@dataclass(frozen=True, slots=True)
class VistaKeywords:
    """Estado completo que pinta `keywords.html`."""

    resumen: ResumenKeywords
    filtros: FiltrosKeywords
    ofertas_seleccionadas: tuple[OfertaKeyword, ...] = ()

    @property
    def frase_resumen(self) -> str:
        """Frase única de cabecera en lenguaje natural."""
        if self.resumen.total_filas_db == 0:
            return (
                "Todavía no hay keywords calculadas en la base. "
                "Pulsa Recalcular para analizar las ofertas ya guardadas."
            )
        tengo = self.resumen.conteo_cv.get("tengo", 0)
        falta = self.resumen.conteo_cv.get("falta", 0)
        total_kw = len(self.resumen.filas)
        return (
            f"{total_kw} keywords en {self.resumen.total_ofertas} ofertas "
            f"({self.resumen.ofertas_con_descripcion} con descripción) · "
            f"{tengo} en tu CV · {falta} por incorporar"
        )

    def _pares_filtro(self, *, incluir_keyword: bool = False) -> list[tuple[str, str]]:
        pares: list[tuple[str, str]] = []
        if self.filtros.tipo_titulo and self.filtros.tipo_titulo != "utiles":
            pares.append(("tipo", self.filtros.tipo_titulo))
        if self.filtros.nivel:
            pares.append(("nivel", self.filtros.nivel))
        if self.filtros.categoria:
            pares.append(("categoria", self.filtros.categoria))
        if self.filtros.estado_cv:
            pares.append(("estado", self.filtros.estado_cv))
        if self.filtros.buscar:
            pares.append(("q", self.filtros.buscar))
        if incluir_keyword and self.filtros.keyword:
            pares.append(("keyword", self.filtros.keyword))
        return pares

    @property
    def enlace_csv(self) -> str:
        """URL de descarga CSV respetando los filtros activos."""
        pares = self._pares_filtro(incluir_keyword=False)
        if not pares:
            return "/keywords.csv"
        return "/keywords.csv?" + urlencode(pares)

    def enlace_keyword(self, keyword: str) -> str:
        """URL para inspeccionar las ofertas de una keyword sin perder los filtros."""
        pares = self._pares_filtro(incluir_keyword=False)
        pares.append(("keyword", keyword))
        return "/keywords?" + urlencode(pares)

    @property
    def enlace_cerrar_keyword(self) -> str:
        """URL para cerrar el panel de ofertas de una keyword."""
        pares = self._pares_filtro(incluir_keyword=False)
        return ("/keywords?" + urlencode(pares)) if pares else "/keywords"


def filtros_desde_parametros(params: Mapping[str, str]) -> FiltrosKeywords:
    """Normaliza los parámetros GET de `/keywords`."""
    tipo = (params.get("tipo") or "utiles").strip()
    if tipo not in OPCIONES_TIPO_TITULO:
        tipo = "utiles"

    nivel = (params.get("nivel") or "").strip().lower()
    if nivel not in OPCIONES_NIVEL:
        nivel = ""

    categoria = (params.get("categoria") or "").strip()
    estado = (params.get("estado") or "").strip().lower()
    if estado not in ESTADOS_CV:
        estado = ""

    buscar = " ".join((params.get("q") or "").split())
    keyword = " ".join((params.get("keyword") or "").split())

    return FiltrosKeywords(
        tipo_titulo=tipo,
        nivel=nivel,
        categoria=categoria,
        estado_cv=estado,
        buscar=buscar,
        keyword=keyword,
    )


def leer_vista_keywords(
    conexion: sqlite3.Connection,
    catalogo: CatalogoKeywords,
    params: Mapping[str, str],
) -> VistaKeywords:
    """Construye el objeto completo para pintar `/keywords`."""
    filtros = filtros_desde_parametros(params)
    resumen = consultar_keywords(conexion, catalogo, filtros)
    ofertas: list[OfertaKeyword] = []
    if filtros.keyword:
        ofertas = ofertas_de_keyword(conexion, filtros.keyword, filtros, limite=50)
    return VistaKeywords(
        resumen=resumen,
        filtros=filtros,
        ofertas_seleccionadas=tuple(ofertas),
    )
