"""Extracción determinista y análisis de keywords de ofertas (sin LLM).

Lee el catálogo configurable de `config/keywords.yaml`, busca cada término y
sus alias por palabra completa (sin tildes ni mayúsculas) en el título y en la
descripción de las ofertas guardadas en SQLite, y cruza el resultado con el
inventario del CV (`tengo`, `falta`).

Este módulo es puro sobre `sqlite3.Connection` y no importa FastAPI: se usa
tanto desde la ingesta (`guardar.py`), como desde el CLI (`workia keywords`) y
el panel web (`/keywords` y `/empresa/{id}`).
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache

from opus_auspex.config import CatalogoKeywords, cargar_keywords
from opus_auspex.tools.texto import sin_acentos

__all__ = [
    "ETIQUETAS_ESTADO_CV",
    "ETIQUETAS_TIPO_TITULO",
    "FilaKeyword",
    "FiltrosKeywords",
    "KeywordDetectada",
    "MatchCV",
    "OfertaKeyword",
    "ResumenKeywords",
    "ResumenRecalculo",
    "actualizar_keywords_oferta",
    "consultar_keywords",
    "exportar_csv",
    "extraer_keywords",
    "keywords_de_ofertas",
    "match_cv_de_ofertas",
    "ofertas_de_keyword",
    "recalcular_keywords",
    "resumen_match_cv",
]

ETIQUETAS_ESTADO_CV: dict[str, str] = {
    "tengo": "En tu CV",
    "falta": "Falta en tu CV",
}

ETIQUETAS_TIPO_TITULO: dict[str, str] = {
    "utiles": "Válido + Relacionado",
    "Válido": "Solo Válido",
    "Relacionado": "Solo Relacionado",
    "todas": "Todas (incl. descartadas)",
}


@dataclass(frozen=True, slots=True)
class KeywordDetectada:
    """Una keyword encontrada en el título y/o descripción de una oferta."""

    keyword: str
    categoria_id: str
    categoria: str
    en_titulo: bool
    en_desc: bool
    estado_cv: str


@dataclass(frozen=True, slots=True)
class ResumenRecalculo:
    """Balance de una pasada completa de recálculo sobre la tabla `ofertas`."""

    ofertas_procesadas: int
    ofertas_con_keywords: int
    total_apariciones: int
    keywords_unicas: int


@dataclass(frozen=True, slots=True)
class FiltrosKeywords:
    """Filtros combinables para consultar el ranking de keywords."""

    tipo_titulo: str = "utiles"
    nivel: str = ""
    categoria: str = ""
    estado_cv: str = ""
    buscar: str = ""
    keyword: str = ""

    def activos(self) -> bool:
        """¿Hay algún filtro distinto al estado por defecto?"""
        return bool(
            self.tipo_titulo != "utiles"
            or self.nivel
            or self.categoria
            or self.estado_cv
            or self.buscar
        )


@dataclass(frozen=True, slots=True)
class FilaKeyword:
    """Una fila agregada del ranking de keywords del mercado."""

    keyword: str
    categoria_id: str
    categoria: str
    ofertas: int
    porcentaje: float
    en_titulo: int
    estado_cv: str

    @property
    def porcentaje_texto(self) -> str:
        """Porcentaje con coma decimal en español."""
        return f"{self.porcentaje:.1f}".replace(".", ",") + " %"

    @property
    def estado_cv_texto(self) -> str:
        """Etiqueta legible del estado respecto al CV."""
        return ETIQUETAS_ESTADO_CV.get(self.estado_cv, self.estado_cv)


@dataclass(frozen=True, slots=True)
class OfertaKeyword:
    """Una oferta concreta en la que aparece una keyword seleccionada."""

    oferta_id: int
    empresa_id: int
    empresa: str
    titulo: str
    url: str
    tipo_titulo: str | None
    nivel: str | None
    modalidad: str | None
    en_titulo: bool


@dataclass(frozen=True, slots=True)
class ResumenKeywords:
    """Resultado completo de `consultar_keywords` para CLI, CSV y web."""

    total_ofertas: int
    ofertas_con_descripcion: int
    filas: tuple[FilaKeyword, ...]
    categorias: tuple[tuple[str, str], ...]
    conteo_cv: dict[str, int]
    total_filas_db: int


def _normalizar(texto: str | None) -> str:
    """Minúsculas, sin tildes y espacios simples para comparar de forma estable."""
    if not texto:
        return ""
    limpio = sin_acentos(texto).lower()
    return " ".join(limpio.split())


@lru_cache(maxsize=8)
def _compilar_catalogo(
    catalogo: CatalogoKeywords,
) -> tuple[tuple[str, str, str, str, tuple[tuple[str, re.Pattern[str]], ...]], ...]:
    """Compila los patrones de palabra completa de cada keyword del catálogo."""
    compiladas: list[
        tuple[str, str, str, str, tuple[tuple[str, re.Pattern[str]], ...]]
    ] = []
    for kw in catalogo.keywords:
        patrones: list[tuple[str, re.Pattern[str]]] = []
        for alias in kw.alias:
            alias_norm = _normalizar(alias)
            if not alias_norm:
                continue
            patron = re.compile(
                rf"(?<![a-z0-9]){re.escape(alias_norm)}(?![a-z0-9])"
            )
            patrones.append((alias_norm, patron))
        compiladas.append(
            (kw.nombre, kw.categoria_id, kw.categoria, kw.estado_cv, tuple(patrones))
        )
    return tuple(compiladas)


def extraer_keywords(
    titulo: str | None,
    descripcion: str | None,
    catalogo: CatalogoKeywords,
) -> list[KeywordDetectada]:
    """Extrae de forma determinista las keywords presentes en título y descripción."""
    titulo_norm = _normalizar(titulo)
    desc_norm = _normalizar(descripcion)
    if not titulo_norm and not desc_norm:
        return []

    encontradas: list[KeywordDetectada] = []
    for nombre, cat_id, cat_nombre, estado_cv, patrones in _compilar_catalogo(catalogo):
        # Comprobar primero en C si la subcadena existe evita ejecutar
        # cientos de regex con lookarounds sobre textos largos.
        en_titulo = bool(
            titulo_norm
            and any(alias in titulo_norm and p.search(titulo_norm) for alias, p in patrones)
        )
        en_desc = bool(
            desc_norm
            and any(alias in desc_norm and p.search(desc_norm) for alias, p in patrones)
        )
        if en_titulo or en_desc:
            encontradas.append(
                KeywordDetectada(
                    keyword=nombre,
                    categoria_id=cat_id,
                    categoria=cat_nombre,
                    en_titulo=en_titulo,
                    en_desc=en_desc,
                    estado_cv=estado_cv,
                )
            )
    return encontradas


def actualizar_keywords_oferta(
    conexion: sqlite3.Connection,
    oferta_id: int,
    titulo: str | None,
    descripcion: str | None,
    catalogo: CatalogoKeywords | None = None,
) -> list[KeywordDetectada]:
    """Reemplaza las keywords guardadas de una oferta sin abrir nueva transacción."""
    cat = catalogo or cargar_keywords()
    detectadas = extraer_keywords(titulo, descripcion, cat)

    conexion.execute(
        "DELETE FROM oferta_keywords WHERE oferta_id = ?",
        (oferta_id,),
    )
    if detectadas:
        conexion.executemany(
            "INSERT INTO oferta_keywords (oferta_id, keyword, categoria, en_titulo, en_desc)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (
                    oferta_id,
                    kw.keyword,
                    kw.categoria_id,
                    1 if kw.en_titulo else 0,
                    1 if kw.en_desc else 0,
                )
                for kw in detectadas
            ],
        )
    return detectadas


def recalcular_keywords(
    conexion: sqlite3.Connection,
    catalogo: CatalogoKeywords | None = None,
) -> ResumenRecalculo:
    """Recalcula `oferta_keywords` para todas las ofertas de la base en una transacción."""
    cat = catalogo or cargar_keywords()
    ofertas = conexion.execute(
        "SELECT id, titulo, descripcion FROM ofertas ORDER BY id"
    ).fetchall()

    filas_a_insertar: list[tuple[int, str, str, int, int]] = []
    ofertas_con_kw = 0
    unicas: set[str] = set()

    for fila in ofertas:
        detectadas = extraer_keywords(fila["titulo"], fila["descripcion"], cat)
        if detectadas:
            ofertas_con_kw += 1
        oferta_id = int(fila["id"])
        for kw in detectadas:
            unicas.add(kw.keyword)
            filas_a_insertar.append(
                (
                    oferta_id,
                    kw.keyword,
                    kw.categoria_id,
                    1 if kw.en_titulo else 0,
                    1 if kw.en_desc else 0,
                )
            )

    with conexion:
        conexion.execute("DELETE FROM oferta_keywords")
        if filas_a_insertar:
            conexion.executemany(
                "INSERT INTO oferta_keywords (oferta_id, keyword, categoria, en_titulo, en_desc)"
                " VALUES (?, ?, ?, ?, ?)",
                filas_a_insertar,
            )

    return ResumenRecalculo(
        ofertas_procesadas=len(ofertas),
        ofertas_con_keywords=ofertas_con_kw,
        total_apariciones=len(filas_a_insertar),
        keywords_unicas=len(unicas),
    )


def _filtro_ofertas_sql(
    filtros: FiltrosKeywords, *, alias_tabla: str = "o"
) -> tuple[str, list[object]]:
    """Construye la cláusula WHERE para filtrar el universo de ofertas."""
    condiciones: list[str] = []
    parametros: list[object] = []

    tipo = (filtros.tipo_titulo or "utiles").strip()
    if tipo == "utiles":
        condiciones.append(f"{alias_tabla}.tipo_titulo IN ('Válido', 'Relacionado')")
    elif tipo in ("Válido", "Relacionado"):
        condiciones.append(f"{alias_tabla}.tipo_titulo = ?")
        parametros.append(tipo)

    nivel = (filtros.nivel or "").strip().lower()
    if nivel:
        condiciones.append(f"LOWER(COALESCE({alias_tabla}.nivel, '')) = ?")
        parametros.append(nivel)

    where = ("WHERE " + " AND ".join(condiciones)) if condiciones else ""
    return where, parametros


def consultar_keywords(
    conexion: sqlite3.Connection,
    catalogo: CatalogoKeywords,
    filtros: FiltrosKeywords | None = None,
) -> ResumenKeywords:
    """Agrega las keywords detectadas aplicando los filtros de mercado y CV."""
    activos = filtros or FiltrosKeywords()
    where_ofertas, params_ofertas = _filtro_ofertas_sql(activos, alias_tabla="o")

    totales = conexion.execute(
        f"""
        SELECT
            COUNT(*) AS total,
            SUM(
                CASE
                    WHEN o.descripcion IS NOT NULL AND length(trim(o.descripcion)) > 0
                    THEN 1 ELSE 0
                END
            ) AS con_desc
        FROM ofertas o
        {where_ofertas}
        """,
        params_ofertas,
    ).fetchone()

    total_ofertas = int(totales["total"] or 0) if totales is not None else 0
    ofertas_con_desc = int(totales["con_desc"] or 0) if totales is not None else 0

    total_filas_db = int(
        conexion.execute("SELECT COUNT(*) FROM oferta_keywords").fetchone()[0]
    )

    condiciones_kw: list[str] = []
    params_kw: list[object] = list(params_ofertas)
    if where_ofertas:
        # Reutilizamos las condiciones de `o` quitando el prefijo "WHERE ".
        condiciones_kw.append(where_ofertas[len("WHERE ") :])

    if activos.categoria:
        condiciones_kw.append("ok.categoria = ?")
        params_kw.append(activos.categoria)

    where_kw = ("WHERE " + " AND ".join(condiciones_kw)) if condiciones_kw else ""
    agregadas = conexion.execute(
        f"""
        SELECT
            ok.keyword,
            ok.categoria,
            COUNT(*) AS ofertas,
            SUM(ok.en_titulo) AS en_titulo
        FROM oferta_keywords ok
        JOIN ofertas o ON o.id = ok.oferta_id
        {where_kw}
        GROUP BY ok.keyword, ok.categoria
        ORDER BY ofertas DESC, en_titulo DESC, ok.keyword COLLATE NOCASE ASC
        """,
        params_kw,
    ).fetchall()

    por_nombre = catalogo.por_nombre()
    nombres_cat = dict(catalogo.categorias)
    buscar_norm = _normalizar(activos.buscar)

    conteo_cv: dict[str, int] = {"tengo": 0, "falta": 0}
    filas: list[FilaKeyword] = []

    for row in agregadas:
        nombre_kw = str(row["keyword"])
        cat_id = str(row["categoria"])
        definicion = por_nombre.get(nombre_kw)
        cat_nombre = (
            definicion.categoria
            if definicion is not None
            else nombres_cat.get(cat_id, cat_id)
        )
        estado_cv = definicion.estado_cv if definicion is not None else "falta"

        if buscar_norm and (
            buscar_norm not in _normalizar(nombre_kw)
            and buscar_norm not in _normalizar(cat_nombre)
        ):
            continue

        conteo_cv[estado_cv] = conteo_cv.get(estado_cv, 0) + 1
        if activos.estado_cv and estado_cv != activos.estado_cv:
            continue

        n_ofertas = int(row["ofertas"])
        porcentaje = round((n_ofertas / total_ofertas) * 100, 1) if total_ofertas else 0.0
        filas.append(
            FilaKeyword(
                keyword=nombre_kw,
                categoria_id=cat_id,
                categoria=cat_nombre,
                ofertas=n_ofertas,
                porcentaje=porcentaje,
                en_titulo=int(row["en_titulo"] or 0),
                estado_cv=estado_cv,
            )
        )

    return ResumenKeywords(
        total_ofertas=total_ofertas,
        ofertas_con_descripcion=ofertas_con_desc,
        filas=tuple(filas),
        categorias=catalogo.categorias,
        conteo_cv=conteo_cv,
        total_filas_db=total_filas_db,
    )


def ofertas_de_keyword(
    conexion: sqlite3.Connection,
    keyword: str,
    filtros: FiltrosKeywords | None = None,
    limite: int = 50,
) -> list[OfertaKeyword]:
    """Lista las ofertas concretas que contienen una keyword, respetando filtros."""
    limpio = keyword.strip()
    if not limpio:
        return []

    activos = filtros or FiltrosKeywords()
    where_ofertas, params_ofertas = _filtro_ofertas_sql(activos, alias_tabla="o")
    condiciones = ["ok.keyword = ?"]
    parametros: list[object] = [limpio]
    if where_ofertas:
        condiciones.append(where_ofertas[len("WHERE ") :])
        parametros.extend(params_ofertas)
    if activos.categoria:
        condiciones.append("ok.categoria = ?")
        parametros.append(activos.categoria)
    parametros.append(limite)

    filas = conexion.execute(
        f"""
        SELECT
            o.id AS oferta_id,
            o.empresa_id,
            e.nombre AS empresa,
            o.titulo,
            o.url,
            o.tipo_titulo,
            o.nivel,
            o.modalidad,
            ok.en_titulo
        FROM oferta_keywords ok
        JOIN ofertas o ON o.id = ok.oferta_id
        JOIN empresas e ON e.id = o.empresa_id
        WHERE {' AND '.join(condiciones)}
        ORDER BY ok.en_titulo DESC, o.visto_ultima_vez DESC, o.id DESC
        LIMIT ?
        """,
        parametros,
    ).fetchall()

    return [
        OfertaKeyword(
            oferta_id=int(f["oferta_id"]),
            empresa_id=int(f["empresa_id"]),
            empresa=str(f["empresa"]),
            titulo=str(f["titulo"]),
            url=str(f["url"]),
            tipo_titulo=f["tipo_titulo"],
            nivel=f["nivel"],
            modalidad=f["modalidad"],
            en_titulo=bool(f["en_titulo"]),
        )
        for f in filas
    ]


def keywords_de_ofertas(
    conexion: sqlite3.Connection,
    oferta_ids: Iterable[int],
    catalogo: CatalogoKeywords | None = None,
) -> dict[int, tuple[KeywordDetectada, ...]]:
    """Lee en una sola consulta las keywords guardadas de un conjunto de ofertas."""
    ids = list(dict.fromkeys(int(oid) for oid in oferta_ids))
    if not ids:
        return {}

    cat = catalogo or cargar_keywords()
    por_nombre = cat.por_nombre()
    nombres_cat = dict(cat.categorias)

    marcas = ", ".join("?" for _ in ids)
    filas = conexion.execute(
        f"""
        SELECT oferta_id, keyword, categoria, en_titulo, en_desc
        FROM oferta_keywords
        WHERE oferta_id IN ({marcas})
        ORDER BY en_titulo DESC, keyword COLLATE NOCASE ASC
        """,
        ids,
    ).fetchall()

    agrupadas: dict[int, list[KeywordDetectada]] = defaultdict(list)
    for f in filas:
        nombre_kw = str(f["keyword"])
        cat_id = str(f["categoria"])
        definicion = por_nombre.get(nombre_kw)
        agrupadas[int(f["oferta_id"])].append(
            KeywordDetectada(
                keyword=nombre_kw,
                categoria_id=cat_id,
                categoria=(
                    definicion.categoria
                    if definicion is not None
                    else nombres_cat.get(cat_id, cat_id)
                ),
                en_titulo=bool(f["en_titulo"]),
                en_desc=bool(f["en_desc"]),
                estado_cv=(
                    definicion.estado_cv if definicion is not None else "falta"
                ),
            )
        )

    # Orden estable: primero lo que falta/en_progreso o por importancia?
    # Priorizamos en_titulo primero y luego orden dentro del estado CV o alfabético
    # ya resuelto por la query; devolvemos tuplas inmutables.
    return {oid: tuple(lista) for oid, lista in agrupadas.items()}


@dataclass(frozen=True, slots=True)
class MatchCV:
    """Resumen determinista de coincidencia entre una oferta y el CV actual."""

    tengo: int
    total: int
    porcentaje: int
    faltantes: tuple[str, ...] = ()

    @property
    def nivel(self) -> str:
        """Nivel visual: `alto` (>=70%), `medio` (>=40%) o `bajo`."""
        if self.porcentaje >= 70:
            return "alto"
        if self.porcentaje >= 40:
            return "medio"
        return "bajo"

    @property
    def etiqueta(self) -> str:
        """Texto corto para insignias en ranking y triaje."""
        return f"CV {self.porcentaje} % ({self.tengo}/{self.total})"

    @property
    def tooltip(self) -> str:
        """Detalle de skills coincidentes o faltantes para el atributo title."""
        if not self.faltantes:
            return f"Tu CV cubre {self.tengo} de {self.total} skills detectadas."
        lista = ", ".join(self.faltantes[:6])
        extra = f" (+{len(self.faltantes) - 6})" if len(self.faltantes) > 6 else ""
        return f"Tu CV cubre {self.tengo}/{self.total} skills. Faltan: {lista}{extra}"


def resumen_match_cv(keywords: Iterable[KeywordDetectada]) -> MatchCV | None:
    """Calcula el % de coincidencia con el CV desde una lista de keywords."""
    lista = list(keywords)
    if not lista:
        return None
    tengo = sum(1 for kw in lista if kw.estado_cv == "tengo")
    faltantes = tuple(kw.keyword for kw in lista if kw.estado_cv != "tengo")
    total = len(lista)
    porcentaje = round((tengo / total) * 100)
    return MatchCV(tengo=tengo, total=total, porcentaje=porcentaje, faltantes=faltantes)


def match_cv_de_ofertas(
    conexion: sqlite3.Connection,
    oferta_ids: Iterable[int],
    catalogo: CatalogoKeywords | None = None,
) -> dict[int, MatchCV]:
    """Calcula en una sola consulta el match de CV para un conjunto de ofertas."""
    por_oferta = keywords_de_ofertas(conexion, oferta_ids, catalogo=catalogo)
    resultado: dict[int, MatchCV] = {}
    for oid, kws in por_oferta.items():
        match = resumen_match_cv(kws)
        if match is not None:
            resultado[oid] = match
    return resultado


def exportar_csv(resumen: ResumenKeywords) -> str:
    """Serializa el ranking de keywords a CSV con BOM UTF-8 y separador `;`."""
    salida = io.StringIO()
    salida.write("\ufeff")
    escritor = csv.writer(salida, delimiter=";", lineterminator="\n")
    escritor.writerow(
        ["Keyword", "Categoría", "Ofertas", "% ofertas", "En título", "Tu CV"]
    )
    for fila in resumen.filas:
        escritor.writerow(
            [
                fila.keyword,
                fila.categoria,
                fila.ofertas,
                f"{fila.porcentaje:.1f}".replace(".", ","),
                fila.en_titulo,
                fila.estado_cv_texto,
            ]
        )
    return salida.getvalue()
