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
