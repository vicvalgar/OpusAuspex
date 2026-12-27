"""Limpieza y archivado periódico de ofertas y candidaturas antiguas.

Permite mantener la base manejable sin borrar historial:
- Archiva ofertas `Caducada` o más antiguas que `N` días (por defecto 14, leído
  de `config/criterios.yaml` → `verificacion.archivar_ofertas_dias`) siempre que
  no tengan `fecha_limite` futura ni una candidatura abierta asociada.
- Archiva candidaturas cerradas (`Descartada` o `Sin respuesta`) más antiguas
  que `verificacion.archivar_candidaturas_dias`.
- Calcula cuántas ofertas activas son recientes (`<= dias`) para mostrarlo en el
  triaje y en el ranking.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from opus_auspex.tools.cache import ahora_utc, marca

__all__ = [
    "ESTADOS_CANDIDATURA_ARCHIVABLES",
    "ESTADOS_CANDIDATURA_CERRADOS",
    "InformeLimpieza",
    "InformePurgaCache",
    "archivar_candidaturas_antiguas",
    "archivar_ofertas_antiguas",
    "compactar_base",
    "contar_ofertas_recientes",
    "es_oferta_reciente",
    "fecha_efectiva_oferta",
    "marcar_candidatura_archivada",
    "marcar_oferta_archivada",
    "parsear_fecha_iso",
    "purgar_cache_y_trazas",
]

#: Estados de candidatura que se pueden archivar automáticamente tras el plazo.
ESTADOS_CANDIDATURA_ARCHIVABLES = ("Descartada", "Sin respuesta")

#: Estados de candidatura considerados cerrados (no bloquean el archivado de su oferta).
ESTADOS_CANDIDATURA_CERRADOS = frozenset({"Descartada", "Sin respuesta"})


@dataclass(frozen=True)
class InformeLimpieza:
    """Resumen de una pasada de archivado automático (sin coste de modelo)."""

    dias_ofertas: int
    dias_candidaturas: int
    ofertas_activas_antes: int
    ofertas_recientes: int
    ofertas_archivadas_caducadas: int
    ofertas_archivadas_antiguas: int
    ofertas_activas_archivadas: int
    candidaturas_archivadas: int
    escritas: bool

    @property
    def ofertas_archivadas_total(self) -> int:
        """Total de ofertas archivadas en esta pasada."""
        return self.ofertas_archivadas_caducadas + self.ofertas_archivadas_antiguas

    @property
    def ofertas_activas_despues(self) -> int:
        """Ofertas activas no archivadas que quedan visibles tras la pasada."""
        return max(0, self.ofertas_activas_antes - self.ofertas_activas_archivadas)


@dataclass(frozen=True)
class InformePurgaCache:
    """Resumen de filas caducadas eliminadas de cachés y trazas del modelo."""

    cache_paginas_borradas: int
    cache_robots_borradas: int
    interacciones_borradas: int
    escritas: bool

    @property
    def total_borradas(self) -> int:
        """Total de filas eliminadas entre las tres tablas."""
        return (
            self.cache_paginas_borradas
            + self.cache_robots_borradas
            + self.interacciones_borradas
        )


def purgar_cache_y_trazas(
    conexion: sqlite3.Connection,
    *,
    dias_cache_paginas: int = 7,
    horas_cache_robots: int = 24,
    dias_interacciones: int | None = None,
    ahora: datetime | None = None,
    escribir: bool = True,
) -> InformePurgaCache:
    """Elimina entradas caducadas de `cache_paginas`, `cache_robots` y trazas."""
    momento = ahora or ahora_utc()
    corte_paginas = marca(momento - timedelta(days=max(0, dias_cache_paginas)))
    corte_robots = marca(momento - timedelta(hours=max(0, horas_cache_robots)))
    corte_interacciones = (
        marca(momento - timedelta(days=max(0, dias_interacciones)))
        if dias_interacciones is not None
        else None
    )

    paginas = int(
        conexion.execute(
            "SELECT COUNT(*) FROM cache_paginas WHERE substr(descargado_en, 1, 19) < substr(?, 1, 19)",
            (corte_paginas,),
        ).fetchone()[0]
    )
    robots = int(
        conexion.execute(
            "SELECT COUNT(*) FROM cache_robots WHERE substr(descargado_en, 1, 19) < substr(?, 1, 19)",
            (corte_robots,),
        ).fetchone()[0]
    )
    interacciones = 0
    if corte_interacciones is not None:
        interacciones = int(
            conexion.execute(
                "SELECT COUNT(*) FROM interacciones_modelo WHERE substr(creado_en, 1, 19) < substr(?, 1, 19)",
                (corte_interacciones,),
            ).fetchone()[0]
        )

    if escribir and (paginas or robots or interacciones):
        with conexion:
            if paginas:
                conexion.execute(
                    "DELETE FROM cache_paginas WHERE substr(descargado_en, 1, 19) < substr(?, 1, 19)",
                    (corte_paginas,),
                )
            if robots:
                conexion.execute(
                    "DELETE FROM cache_robots WHERE substr(descargado_en, 1, 19) < substr(?, 1, 19)",
                    (corte_robots,),
                )
            if interacciones and corte_interacciones is not None:
                conexion.execute(
                    "DELETE FROM interacciones_modelo WHERE substr(creado_en, 1, 19) < substr(?, 1, 19)",
                    (corte_interacciones,),
                )

    return InformePurgaCache(
        cache_paginas_borradas=paginas,
        cache_robots_borradas=robots,
        interacciones_borradas=interacciones,
        escritas=escribir,
    )


def compactar_base(conexion: sqlite3.Connection) -> None:
    """Ejecuta `VACUUM` fuera de transacción para devolver espacio al disco."""
    conexion.commit()
    conexion.execute("VACUUM")


def parsear_fecha_iso(valor: object) -> date | None:
    """Extrae un `date` de `AAAA-MM-DD` o de un timestamp ISO (`AAAA-MM-DDTHH...`)."""
    if not isinstance(valor, str):
        return None
    limpio = valor.strip()
    if len(limpio) < 10:
        return None
    try:
        return date.fromisoformat(limpio[:10])
    except ValueError:
        return None


def fecha_efectiva_oferta(
    fecha_publicacion: object, visto_primera_vez: object
) -> date | None:
    """Fecha de referencia para medir la antigüedad real de una oferta.

    Usa `fecha_publicacion` si es una fecha ISO válida; en caso contrario cae a
    `visto_primera_vez`. Nunca usa `visto_ultima_vez` para evitar que una
    re-ingesta de una oferta antigua la haga parecer nueva.
    """
    return parsear_fecha_iso(fecha_publicacion) or parsear_fecha_iso(visto_primera_vez)


def es_oferta_reciente(
    fecha_publicacion: object,
    visto_primera_vez: object,
    *,
    dias: int = 14,
    hoy: date | None = None,
) -> bool:
    """Indica si la oferta tiene `<= dias` días de antigüedad respecto a `hoy`."""
    referencia = hoy or date.today()
    fecha = fecha_efectiva_oferta(fecha_publicacion, visto_primera_vez)
    if fecha is None:
        return False
    return (referencia - fecha).days <= dias


def contar_ofertas_recientes(
    conexion: sqlite3.Connection,
    *,
    dias: int = 14,
    hoy: date | None = None,
) -> int:
    """Cuenta ofertas `Activa`, no archivadas y con antigüedad `<= dias` días."""
    referencia = hoy or date.today()
    corte = (referencia - timedelta(days=dias)).isoformat()
    fila = conexion.execute(
        """
        SELECT COUNT(*)
        FROM ofertas
        WHERE archivada = 0
          AND estado = 'Activa'
          AND COALESCE(
                NULLIF(substr(TRIM(fecha_publicacion), 1, 10), ''),
                substr(TRIM(visto_primera_vez), 1, 10)
              ) >= ?
        """,
        (corte,),
    ).fetchone()
    return int(fila[0]) if fila else 0


def _ofertas_protegidas_por_candidatura(conexion: sqlite3.Connection) -> set[int]:
    """Ids de oferta con alguna candidatura abierta (no archivada y no cerrada)."""
    filas = conexion.execute(
        """
        SELECT DISTINCT oferta_id
        FROM candidaturas
        WHERE oferta_id IS NOT NULL
          AND archivada = 0
          AND estado NOT IN ('Descartada', 'Sin respuesta')
        """
    ).fetchall()
    return {int(fila[0]) for fila in filas}


def archivar_ofertas_antiguas(
    conexion: sqlite3.Connection,
    *,
    dias_ofertas: int = 14,
    dias_candidaturas: int = 30,
    hoy: date | None = None,
    ahora: datetime | None = None,
    escribir: bool = True,
) -> InformeLimpieza:
    """Archiva ofertas caducadas/antiguas y candidaturas cerradas antiguas.

    No borra filas: marca `archivada = 1` y `archivada_en`.
    Reglas para `ofertas` (con `archivada = 0`):
    - `estado == 'Sin oferta pública'`: nunca se archiva por antigüedad.
    - Si tiene una candidatura abierta vinculada: se protege y no se archiva.
    - `estado == 'Caducada'`: se archiva siempre.
    - Si tiene `fecha_limite` válida y futura (`>= hoy`): no se archiva.
    - Si su `fecha_efectiva_oferta` tiene más de `dias_ofertas` días respecto a
      `hoy` (o si su `fecha_limite` ya venció): se archiva.
    """
    momento = ahora or ahora_utc()
    referencia = hoy or momento.date()
    marca_tiempo = marca(momento)

    activas_antes = int(
        conexion.execute(
            "SELECT COUNT(*) FROM ofertas WHERE archivada = 0 AND estado = 'Activa'"
        ).fetchone()[0]
    )
    protegidas = _ofertas_protegidas_por_candidatura(conexion)

    filas_ofertas = conexion.execute(
        """
        SELECT id, estado, fecha_publicacion, fecha_limite, visto_primera_vez
        FROM ofertas
        WHERE archivada = 0
        """
    ).fetchall()

    ids_caducadas: list[int] = []
    ids_antiguas: list[int] = []
    for fila in filas_ofertas:
        oferta_id = int(fila["id"])
        estado = str(fila["estado"] or "")
        if estado == "Sin oferta pública" or oferta_id in protegidas:
            continue
        if estado == "Caducada":
            ids_caducadas.append(oferta_id)
            continue

        limite = parsear_fecha_iso(fila["fecha_limite"])
        if limite is not None:
            if limite < referencia:
                ids_caducadas.append(oferta_id)
            continue

        fecha_ef = fecha_efectiva_oferta(
            fila["fecha_publicacion"], fila["visto_primera_vez"]
        )
        if fecha_ef is not None and (referencia - fecha_ef).days > dias_ofertas:
            ids_antiguas.append(oferta_id)

    filas_cand = conexion.execute(
        """
        SELECT id, fecha_proximo_paso, fecha_contacto
        FROM candidaturas
        WHERE archivada = 0
          AND estado IN ('Descartada', 'Sin respuesta')
        """
    ).fetchall()
    ids_candidaturas: list[int] = []
    for fila in filas_cand:
        fecha_cand = parsear_fecha_iso(fila["fecha_proximo_paso"]) or parsear_fecha_iso(
            fila["fecha_contacto"]
        )
        if fecha_cand is not None and (referencia - fecha_cand).days > dias_candidaturas:
            ids_candidaturas.append(int(fila["id"]))

    if escribir:
        with conexion:
            if ids_caducadas:
                conexion.executemany(
                    "UPDATE ofertas SET archivada = 1, archivada_en = ?, estado = 'Caducada'"
                    " WHERE id = ?",
                    [(marca_tiempo, oid) for oid in ids_caducadas],
                )
            if ids_antiguas:
                conexion.executemany(
                    "UPDATE ofertas SET archivada = 1, archivada_en = ? WHERE id = ?",
                    [(marca_tiempo, oid) for oid in ids_antiguas],
                )
            if ids_candidaturas:
                conexion.executemany(
                    "UPDATE candidaturas SET archivada = 1, archivada_en = ? WHERE id = ?",
                    [(marca_tiempo, cid) for cid in ids_candidaturas],
                )

    activas_archivadas = 0
    if ids_caducadas or ids_antiguas:
        estados_previos = {int(f["id"]): str(f["estado"] or "") for f in filas_ofertas}
        activas_archivadas = sum(
            1
            for oid in (*ids_caducadas, *ids_antiguas)
            if estados_previos.get(oid) == "Activa"
        )

    recientes = contar_ofertas_recientes(conexion, dias=dias_ofertas, hoy=referencia)

    return InformeLimpieza(
        dias_ofertas=dias_ofertas,
        dias_candidaturas=dias_candidaturas,
        ofertas_activas_antes=activas_antes,
        ofertas_recientes=recientes,
        ofertas_archivadas_caducadas=len(ids_caducadas),
        ofertas_archivadas_antiguas=len(ids_antiguas),
        ofertas_activas_archivadas=activas_archivadas,
        candidaturas_archivadas=len(ids_candidaturas),
        escritas=escribir,
    )


def archivar_candidaturas_antiguas(
    conexion: sqlite3.Connection,
    *,
    dias: int = 30,
    hoy: date | None = None,
    ahora: datetime | None = None,
    escribir: bool = True,
) -> int:
    """Archiva solo candidaturas cerradas con antigüedad > `dias`."""
    momento = ahora or ahora_utc()
    referencia = hoy or momento.date()
    marca_tiempo = marca(momento)
    filas = conexion.execute(
        """
        SELECT id, fecha_proximo_paso, fecha_contacto
        FROM candidaturas
        WHERE archivada = 0
          AND estado IN ('Descartada', 'Sin respuesta')
        """
    ).fetchall()
    ids = [
        int(fila["id"])
        for fila in filas
        if (
            (fecha := parsear_fecha_iso(fila["fecha_proximo_paso"]) or parsear_fecha_iso(fila["fecha_contacto"]))
            is not None
            and (referencia - fecha).days > dias
        )
    ]
    if escribir and ids:
        with conexion:
            conexion.executemany(
                "UPDATE candidaturas SET archivada = 1, archivada_en = ? WHERE id = ?",
                [(marca_tiempo, cid) for cid in ids],
            )
    return len(ids)


def marcar_oferta_archivada(
    conexion: sqlite3.Connection,
    oferta_id: int,
    *,
    archivada: bool = True,
    caducada: bool = False,
    ahora: datetime | None = None,
) -> bool:
    """Archiva o restaura una oferta concreta. Si `caducada=True`, marca `Caducada`."""
    existe = conexion.execute(
        "SELECT id FROM ofertas WHERE id = ?", (oferta_id,)
    ).fetchone()
    if existe is None:
        return False
    momento = marca(ahora or ahora_utc())
    with conexion:
        if archivada:
            if caducada:
                conexion.execute(
                    "UPDATE ofertas SET archivada = 1, archivada_en = ?, estado = 'Caducada'"
                    " WHERE id = ?",
                    (momento, oferta_id),
                )
            else:
                conexion.execute(
                    "UPDATE ofertas SET archivada = 1, archivada_en = ? WHERE id = ?",
                    (momento, oferta_id),
                )
        else:
            conexion.execute(
                "UPDATE ofertas SET archivada = 0, archivada_en = NULL WHERE id = ?",
                (oferta_id,),
            )
    return True


def marcar_candidatura_archivada(
    conexion: sqlite3.Connection,
    candidatura_id: int,
    *,
    archivada: bool = True,
    ahora: datetime | None = None,
) -> bool:
    """Archiva o restaura manualmente una candidatura."""
    existe = conexion.execute(
        "SELECT id FROM candidaturas WHERE id = ?", (candidatura_id,)
    ).fetchone()
    if existe is None:
        return False
    momento = marca(ahora or ahora_utc())
    with conexion:
        if archivada:
            conexion.execute(
                "UPDATE candidaturas SET archivada = 1, archivada_en = ? WHERE id = ?",
                (momento, candidatura_id),
            )
        else:
            conexion.execute(
                "UPDATE candidaturas SET archivada = 0, archivada_en = NULL WHERE id = ?",
                (candidatura_id,),
            )
    return True
