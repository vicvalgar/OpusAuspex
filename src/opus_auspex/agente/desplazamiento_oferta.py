# -*- coding: utf-8 -*-
"""Distancia al origen configurado medida sobre la mejor oferta de la empresa.

`carga_desplazamiento` puntúa con `modalidad` + `distancia_min_coche`.
El modelo no rellena la distancia por diseño (ninguna web corporativa publica
minutos de coche desde la ubicación de origen) y la calcula el código al ingerir cada
oferta (`ofertas.distancia.py`, tabla `tiempos_por_zona`): el resultado queda en
la columna `distancia_min` de `ofertas`. Este módulo recupera esa distancia para
la mejor oferta de la empresa, con la MISMA regla de «mejor oferta» que
`v_resumen` (migración `003_v_resumen.sql`): si esa regla cambia en la
migración, el `ORDER BY` de aquí tiene que cambiar con ella.

Sin base de datos o sin ofertas medidas devuelve `None`, y la evaluación queda
como hasta ahora: `carga_desplazamiento` no cuenta y la cobertura lo refleja.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from .guardar import normalizar_nombre

#: La regla de «mejor oferta» de la migración 003, aplicada a una sola
#: empresa y proyectada sobre su distancia medida. Los comentarios de
#: numeración van en `003_v_resumen.sql`.
SQL_MEJOR_OFERTA = """
WITH mejor AS (
  SELECT
    o.distancia_min,
    ROW_NUMBER() OVER (
      PARTITION BY o.empresa_id
      ORDER BY
        CASE
          WHEN o.estado = 'Activa'
           AND date(o.fecha_limite) IS NOT NULL
           AND date(o.fecha_limite) >= date('now') THEN 0
          WHEN o.estado = 'Activa' THEN 1
          ELSE 2
        END ASC,
        CASE
          WHEN o.estado = 'Activa'
           AND date(o.fecha_limite) IS NOT NULL
           AND date(o.fecha_limite) >= date('now') THEN date(o.fecha_limite)
        END ASC,
        CASE WHEN o.estado = 'Activa' THEN date(o.fecha_publicacion) END DESC,
        o.visto_ultima_vez DESC,
        o.id DESC
    ) AS orden
  FROM ofertas AS o
  WHERE o.empresa_id = ?
)
SELECT distancia_min FROM mejor WHERE orden = 1
"""


__all__ = [
    "SQL_MEJOR_OFERTA",
    "contexto_oferta_para_evaluacion",
    "distancia_de_la_mejor_oferta",
]

_MODALIDADES_PROHIBIDAS_FUENTE = ("linkedin", "indeed")


def contexto_oferta_para_evaluacion(
    conexion: sqlite3.Connection | None, empresa: str | None
) -> tuple[float | None, float | None, tuple[str, ...], str | None]:
    """Devuelve `(distancia_oferta_min, minutos_geo_osm, tipos_oferta_activa, modalidad_oferta)`.

    Centraliza la lectura de SQLite usada por CLI (`evaluar`, `lote`, `tanda`)
    para garantizar paridad en los criterios v7. `modalidad_oferta` solo se
    devuelve desde fuentes permitidas (nunca LinkedIn ni Indeed).
    """
    if conexion is None or not empresa:
        return None, None, (), None

    normalizado = normalizar_nombre(empresa) or (empresa or "").strip().lower()
    fila = conexion.execute(
        "SELECT id FROM empresas WHERE nombre_normalizado = ?", (normalizado,)
    ).fetchone()
    if fila is None:
        return None, None, (), None
    empresa_id = int(fila[0])

    distancia_min = distancia_de_la_mejor_oferta(conexion, empresa)

    minutos_osm: float | None = None
    try:
        from opus_auspex.tools import geo_osm

        geo = geo_osm.leer_geo_empresa(conexion, empresa_id)
        if geo is not None and geo.ok and geo.minutos_coche is not None:
            minutos_osm = float(geo.minutos_coche)
    except Exception:
        minutos_osm = None

    tipos_rows = conexion.execute(
        """
        SELECT DISTINCT tipo_titulo
        FROM ofertas
        WHERE empresa_id = ? AND estado = 'Activa' AND COALESCE(archivada, 0) = 0
          AND tipo_titulo IS NOT NULL
        """,
        (empresa_id,),
    ).fetchall()
    tipos_activos = tuple(str(r[0]) for r in tipos_rows if r[0])

    modalidad_oferta: str | None = None
    mod_row = conexion.execute(
        """
        SELECT modalidad, url, fuente
        FROM ofertas
        WHERE empresa_id = ? AND estado = 'Activa' AND COALESCE(archivada, 0) = 0
          AND modalidad IS NOT NULL AND TRIM(modalidad) <> ''
        ORDER BY CASE WHEN tipo_titulo = 'Válido' THEN 0
                      WHEN tipo_titulo = 'Relacionado' THEN 1
                      ELSE 2 END,
                 id DESC
        """,
        (empresa_id,),
    ).fetchall()
    for mr in mod_row:
        url_txt = str(mr[1] or "").lower()
        fuente_txt = str(mr[2] or "").lower()
        if any(p in url_txt or p in fuente_txt for p in _MODALIDADES_PROHIBIDAS_FUENTE):
            continue
        modalidad_oferta = str(mr[0]).strip()
        break

    return distancia_min, minutos_osm, tipos_activos, modalidad_oferta


def distancia_de_la_mejor_oferta(
    conexion: sqlite3.Connection | None, empresa: str | None
) -> float | None:
    """Distancia medida de la mejor oferta de `empresa`, o `None`.

    `None` sin conexión, sin nombre, si la empresa todavía no existe en
    `empresas` (primera evaluación de una prospección) o si su mejor oferta no
    tiene distancia medida (`distancia_min` a NULL: oferta de otra localidad,
    «Remoto» o «Extranjero», donde la distancia no aplica). Un `None` no es un
    error: es «no hay nada que medir», y la evaluación lo trata así.
    """
    if conexion is None or not empresa:
        return None

    normalizado = normalizar_nombre(empresa) or (empresa or "").strip().lower()
    fila = conexion.execute(
        "SELECT id FROM empresas WHERE nombre_normalizado = ?", (normalizado,)
    ).fetchone()
    if fila is None:
        return None
    empresa_id = int(fila[0])

    fila = conexion.execute(SQL_MEJOR_OFERTA, (empresa_id,)).fetchone()
    if fila is None:
        return None
    distancia: Any = fila[0]
    if isinstance(distancia, bool) or not isinstance(distancia, (int, float)):
        return None
    return float(distancia)
