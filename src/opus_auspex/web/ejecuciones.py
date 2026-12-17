"""Lectura de ejecuciones, consumo de tokens, errores y alerta de gasto mensual.

Fase 7 de `docs/04_PLAN_POR_FASES.md` y ruta `/ejecuciones` de `PRODUCT.md`.
Este módulo es puro sobre `sqlite3.Connection` y no importa FastAPI: todo lo que
pinta la plantilla sale calculado y formateado desde aquí para poder probarlo
sin abrir un puerto.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

#: Valores canónicos de `ejecuciones.tipo` tras la migración 009.
TIPOS_EJECUCION: tuple[str, ...] = (
    "investigacion",
    "verificacion",
    "reverificacion",
    "ingesta",
    "sector",
)

#: Valores canónicos de `ejecuciones.resultado`.
RESULTADOS_EJECUCION: tuple[str, ...] = ("ok", "error", "tope_alcanzado")

#: Etiquetas legibles para la interfaz, con inicial mayúscula.
ETIQUETAS_TIPO: dict[str, str] = {
    "investigacion": "Investigación",
    "verificacion": "Verificación",
    "reverificacion": "Reverificación",
    "ingesta": "Ingesta",
    "sector": "Sector",
}

ETIQUETAS_RESULTADO: dict[str, str] = {
    "ok": "Correcta",
    "error": "Error",
    "tope_alcanzado": "Tope alcanzado",
}

_MAX_CARACTERES_ERROR = 110


def _euros(valor: float) -> str:
    """Formatea un importe en euros con dos decimales y coma española."""
    return f"{valor:.2f}".replace(".", ",")


def _euros_preciso(valor: float) -> str:
    """Formatea importes unitarios pequeños (p. ej. por ejecución) con 4 decimales."""
    return f"{valor:.4f}".replace(".", ",")


def _entero(valor: int) -> str:
    """Formatea enteros con separador de miles en punto."""
    return f"{valor:,}".replace(",", ".")


def _normalizar_error(texto: str | None) -> str:
    """Resume un mensaje de error en una línea corta para agrupar causas."""
    limpio = " ".join((texto or "").split())
    if not limpio:
        return "Sin detalle de error registrado"
    if len(limpio) <= _MAX_CARACTERES_ERROR:
        return limpio
    return limpio[: _MAX_CARACTERES_ERROR - 1].rstrip() + "…"


@dataclass(frozen=True, slots=True)
class ResumenMensual:
    """Consumo y resultados agregados de un mes (`YYYY-MM`)."""

    mes: str
    total: int
    ok: int
    errores: int
    topes: int
    tokens_entrada: int
    tokens_salida: int
    coste_eur: float

    @property
    def coste_texto(self) -> str:
        return f"{_euros(self.coste_eur)} €"

    @property
    def tokens_entrada_texto(self) -> str:
        return _entero(self.tokens_entrada)

    @property
    def tokens_salida_texto(self) -> str:
        return _entero(self.tokens_salida)

    @property
    def tasa_error_texto(self) -> str:
        if not self.total:
            return "0 %"
        pct = round(self.errores / self.total * 100)
        return f"{pct} %"


@dataclass(frozen=True, slots=True)
class ResumenTipo:
    """Agregado por tipo de ejecución (`investigacion`, `verificacion`, etc.)."""

    tipo: str
    total: int
    ok: int
    errores: int
    topes: int
    coste_eur: float

    @property
    def tipo_texto(self) -> str:
        return ETIQUETAS_TIPO.get(self.tipo, self.tipo.capitalize())

    @property
    def coste_texto(self) -> str:
        return f"{_euros(self.coste_eur)} €"

    @property
    def tasa_error_texto(self) -> str:
        if not self.total:
            return "0 %"
        pct = round(self.errores / self.total * 100)
        return f"{pct} %"


@dataclass(frozen=True, slots=True)
class ErrorFrecuente:
    """Motivo de fallo agrupado con su número de apariciones."""

    mensaje: str
    cantidad: int


@dataclass(frozen=True, slots=True)
class FilaEjecucion:
    """Una ejecución reciente para la tabla de detalle."""

    id: int
    inicio: str
    tipo: str
    empresa_id: int | None
    empresa_nombre: str | None
    modelo: str | None
    tokens_entrada: int | None
    tokens_salida: int | None
    paginas_leidas: int | None
    coste_eur: float | None
    resultado: str | None
    error: str | None

    @property
    def tipo_texto(self) -> str:
        return ETIQUETAS_TIPO.get(self.tipo, self.tipo.capitalize())

    @property
    def resultado_texto(self) -> str:
        if not self.resultado:
            return "En curso"
        return ETIQUETAS_RESULTADO.get(self.resultado, self.resultado)

    @property
    def resultado_clase(self) -> str:
        if self.resultado == "ok":
            return "estado-ok"
        if self.resultado == "error":
            return "estado-error"
        if self.resultado == "tope_alcanzado":
            return "estado-tope"
        return ""

    @property
    def fecha_corta(self) -> str:
        return self.inicio[:16].replace("T", " ")

    @property
    def tokens_texto(self) -> str:
        if self.tokens_entrada is None and self.tokens_salida is None:
            return "—"
        ent = _entero(self.tokens_entrada or 0)
        sal = _entero(self.tokens_salida or 0)
        return f"{ent} / {sal}"

    @property
    def coste_texto(self) -> str:
        if self.coste_eur is None:
            return "—"
        return f"{_euros_preciso(self.coste_eur)} €"

    @property
    def error_corto(self) -> str | None:
        if not self.error:
            return None
        return _normalizar_error(self.error)


@dataclass(frozen=True, slots=True)
class VistaEjecuciones:
    """Estado completo que pinta `/ejecuciones`."""

    mes_actual: str
    total: int
    ok: int
    errores: int
    topes: int
    coste_total_eur: float
    gasto_mes_eur: float
    limite_mensual_eur: float
    aviso_gasto: str | None
    por_mes: tuple[ResumenMensual, ...]
    por_tipo: tuple[ResumenTipo, ...]
    errores_frecuentes: tuple[ErrorFrecuente, ...]
    recientes: tuple[FilaEjecucion, ...]
    filtro_tipo: str | None
    filtro_resultado: str | None
    resumen: str

    @property
    def coste_total_texto(self) -> str:
        return f"{_euros(self.coste_total_eur)} €"

    @property
    def gasto_mes_texto(self) -> str:
        return f"{_euros(self.gasto_mes_eur)} €"

    @property
    def limite_mensual_texto(self) -> str:
        return f"{_euros(self.limite_mensual_eur)} €"

    @property
    def porcentaje_limite_mes(self) -> int:
        """Porcentaje consumido del límite mensual (0..100) para la barra plana."""
        if self.limite_mensual_eur <= 0:
            return 0
        pct = round(self.gasto_mes_eur / self.limite_mensual_eur * 100)
        return min(100, max(0, pct))

    @property
    def filtros_activos(self) -> bool:
        return bool(self.filtro_tipo or self.filtro_resultado)


def gasto_del_mes(base: sqlite3.Connection, *, hoy: date) -> float:
    """Devuelve la suma de `coste_estimado_eur` en el mes de `hoy` (`YYYY-MM`)."""
    prefijo = hoy.strftime("%Y-%m")
    fila = base.execute(
        "SELECT COALESCE(SUM(coste_estimado_eur), 0.0) AS total "
        "FROM ejecuciones WHERE substr(inicio, 1, 7) = ?",
        (prefijo,),
    ).fetchone()
    return float(fila["total"]) if fila is not None else 0.0


def aviso_gasto_mensual(
    base: sqlite3.Connection, *, hoy: date, limite_eur: float
) -> str | None:
    """Devuelve el texto de alerta si el gasto del mes alcanza o supera el límite."""
    if limite_eur <= 0:
        return None
    gasto = gasto_del_mes(base, hoy=hoy)
    if gasto < limite_eur:
        return None
    return (
        f"Gasto del mes en curso: {_euros(gasto)} € "
        f"(límite configurado: {_euros(limite_eur)} €)."
    )


def _construir_resumen(
    *,
    total: int,
    ok: int,
    errores: int,
    topes: int,
    gasto_mes: float,
    coste_total: float,
    mes_actual: str,
) -> str:
    """Frase resumen de cabecera sin tarjetas KPI."""
    if total == 0:
        return (
            "Todavía no hay ejecuciones registradas. Ejecuta `opus-auspex investigar` "
            "o `opus-auspex lote` para ver el consumo y los resultados aquí."
        )
    partes = [
        f"{_entero(total)} ejecuciones registradas",
        f"{_entero(ok)} correctas",
        f"{_entero(errores)} con error",
    ]
    if topes:
        partes.append(f"{_entero(topes)} con tope alcanzado")
    partes.append(f"gasto en {mes_actual}: {_euros(gasto_mes)} €")
    partes.append(f"acumulado total: {_euros(coste_total)} €")
    return " · ".join(partes) + "."


def leer_ejecuciones(
    base: sqlite3.Connection,
    *,
    hoy: date,
    limite_eur: float,
    tipo: str | None = None,
    resultado: str | None = None,
    limite: int = 100,
) -> VistaEjecuciones:
    """Lee métricas agregadas, errores frecuentes y últimas ejecuciones."""
    tipo_limpio = tipo.strip() if tipo and tipo.strip() in TIPOS_EJECUCION else None
    res_limpio = (
        resultado.strip()
        if resultado and resultado.strip() in RESULTADOS_EJECUCION
        else None
    )
    mes_actual = hoy.strftime("%Y-%m")

    totales = base.execute(
        """
        SELECT
          COUNT(*) AS total,
          COALESCE(SUM(CASE WHEN resultado = 'ok' THEN 1 ELSE 0 END), 0) AS ok,
          COALESCE(SUM(CASE WHEN resultado = 'error' THEN 1 ELSE 0 END), 0) AS errores,
          COALESCE(SUM(CASE WHEN resultado = 'tope_alcanzado' THEN 1 ELSE 0 END), 0) AS topes,
          COALESCE(SUM(coste_estimado_eur), 0.0) AS coste_total
        FROM ejecuciones
        """
    ).fetchone()
    total = int(totales["total"])
    ok = int(totales["ok"])
    errores = int(totales["errores"])
    topes = int(totales["topes"])
    coste_total = float(totales["coste_total"])

    gasto_mes = gasto_del_mes(base, hoy=hoy)
    aviso = (
        f"Gasto del mes en curso: {_euros(gasto_mes)} € "
        f"(límite configurado: {_euros(limite_eur)} €)."
        if limite_eur > 0 and gasto_mes >= limite_eur
        else None
    )

    filas_mes = base.execute(
        """
        SELECT
          substr(inicio, 1, 7) AS mes,
          COUNT(*) AS total,
          COALESCE(SUM(CASE WHEN resultado = 'ok' THEN 1 ELSE 0 END), 0) AS ok,
          COALESCE(SUM(CASE WHEN resultado = 'error' THEN 1 ELSE 0 END), 0) AS errores,
          COALESCE(SUM(CASE WHEN resultado = 'tope_alcanzado' THEN 1 ELSE 0 END), 0) AS topes,
          COALESCE(SUM(tokens_entrada), 0) AS tokens_entrada,
          COALESCE(SUM(tokens_salida), 0) AS tokens_salida,
          COALESCE(SUM(coste_estimado_eur), 0.0) AS coste_eur
        FROM ejecuciones
        GROUP BY substr(inicio, 1, 7)
        ORDER BY mes DESC
        """
    ).fetchall()
    por_mes = tuple(
        ResumenMensual(
            mes=str(f["mes"]),
            total=int(f["total"]),
            ok=int(f["ok"]),
            errores=int(f["errores"]),
            topes=int(f["topes"]),
            tokens_entrada=int(f["tokens_entrada"]),
            tokens_salida=int(f["tokens_salida"]),
            coste_eur=float(f["coste_eur"]),
        )
        for f in filas_mes
    )

    filas_tipo = base.execute(
        """
        SELECT
          tipo,
          COUNT(*) AS total,
          COALESCE(SUM(CASE WHEN resultado = 'ok' THEN 1 ELSE 0 END), 0) AS ok,
          COALESCE(SUM(CASE WHEN resultado = 'error' THEN 1 ELSE 0 END), 0) AS errores,
          COALESCE(SUM(CASE WHEN resultado = 'tope_alcanzado' THEN 1 ELSE 0 END), 0) AS topes,
          COALESCE(SUM(coste_estimado_eur), 0.0) AS coste_eur
        FROM ejecuciones
        GROUP BY tipo
        ORDER BY total DESC, tipo ASC
        """
    ).fetchall()
    por_tipo = tuple(
        ResumenTipo(
            tipo=str(f["tipo"]),
            total=int(f["total"]),
            ok=int(f["ok"]),
            errores=int(f["errores"]),
            topes=int(f["topes"]),
            coste_eur=float(f["coste_eur"]),
        )
        for f in filas_tipo
    )

    # Agrupamos en Python tras leer los mensajes no-ok para normalizar espacios
    # y recortar mensajes largos antes de contar frecuencias.
    filas_err = base.execute(
        """
        SELECT error
        FROM ejecuciones
        WHERE resultado IN ('error', 'tope_alcanzado')
        """
    ).fetchall()
    conteo_errores: dict[str, int] = {}
    for f in filas_err:
        clave = _normalizar_error(f["error"])
        conteo_errores[clave] = conteo_errores.get(clave, 0) + 1
    errores_ordenados = sorted(
        conteo_errores.items(), key=lambda item: (-item[1], item[0])
    )[:8]
    errores_frecuentes = tuple(
        ErrorFrecuente(mensaje=msg, cantidad=cant) for msg, cant in errores_ordenados
    )

    clausulas: list[str] = []
    params: list[object] = []
    if tipo_limpio is not None:
        clausulas.append("ej.tipo = ?")
        params.append(tipo_limpio)
    if res_limpio is not None:
        clausulas.append("ej.resultado = ?")
        params.append(res_limpio)
    donde = f"WHERE {' AND '.join(clausulas)}" if clausulas else ""
    params.append(max(1, limite))

    filas_rec = base.execute(
        f"""
        SELECT
          ej.id,
          ej.inicio,
          ej.tipo,
          ej.empresa_id,
          e.nombre AS empresa_nombre,
          ej.modelo,
          ej.tokens_entrada,
          ej.tokens_salida,
          ej.paginas_leidas,
          ej.coste_estimado_eur,
          ej.resultado,
          ej.error
        FROM ejecuciones AS ej
        LEFT JOIN empresas AS e ON e.id = ej.empresa_id
        {donde}
        ORDER BY ej.inicio DESC, ej.id DESC
        LIMIT ?
        """,
        params,
    ).fetchall()
    recientes = tuple(
        FilaEjecucion(
            id=int(f["id"]),
            inicio=str(f["inicio"]),
            tipo=str(f["tipo"]),
            empresa_id=int(f["empresa_id"]) if f["empresa_id"] is not None else None,
            empresa_nombre=(
                str(f["empresa_nombre"]) if f["empresa_nombre"] is not None else None
            ),
            modelo=str(f["modelo"]) if f["modelo"] is not None else None,
            tokens_entrada=(
                int(f["tokens_entrada"]) if f["tokens_entrada"] is not None else None
            ),
            tokens_salida=(
                int(f["tokens_salida"]) if f["tokens_salida"] is not None else None
            ),
            paginas_leidas=(
                int(f["paginas_leidas"]) if f["paginas_leidas"] is not None else None
            ),
            coste_eur=(
                float(f["coste_estimado_eur"])
                if f["coste_estimado_eur"] is not None
                else None
            ),
            resultado=str(f["resultado"]) if f["resultado"] is not None else None,
            error=str(f["error"]) if f["error"] is not None else None,
        )
        for f in filas_rec
    )

    return VistaEjecuciones(
        mes_actual=mes_actual,
        total=total,
        ok=ok,
        errores=errores,
        topes=topes,
        coste_total_eur=coste_total,
        gasto_mes_eur=gasto_mes,
        limite_mensual_eur=limite_eur,
        aviso_gasto=aviso,
        por_mes=por_mes,
        por_tipo=por_tipo,
        errores_frecuentes=errores_frecuentes,
        recientes=recientes,
        filtro_tipo=tipo_limpio,
        filtro_resultado=res_limpio,
        resumen=_construir_resumen(
            total=total,
            ok=ok,
            errores=errores,
            topes=topes,
            gasto_mes=gasto_mes,
            coste_total=coste_total,
            mes_actual=mes_actual,
        ),
    )
