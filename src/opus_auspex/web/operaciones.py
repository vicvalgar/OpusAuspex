"""Operaciones locales en segundo plano desde la web (Fase 3).

Permite ejecutar limpieza (>14d) y evaluaciones locales (0 EUR con
`extractor_rapido` + verificación + puntuación determinista) directamente
desde la interfaz web sin tener que abrir una terminal.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .. import config
from ..agente.desplazamiento_oferta import contexto_oferta_para_evaluacion
from ..agente.extractor_rapido import (
    investigar_rapido,
    preparar_paginas_empresa,
    resolver_geo_si_procede,
)
from ..agente.guardar import guardar_evaluacion, guardar_ficha, registrar_fallo
from ..agente.modelo import ClienteModelo, ErrorModelo
from ..agente.puntuacion import calcular_evaluacion
from ..agente.segundo_pase import aplicar_a_ficha, segundo_pase
from ..agente.verificador import verificar_ficha
from ..datos import db
from ..entorno import leer_env
from ..tools.http import crear_cliente_http
from ..tools.limite import limitador_desde_politica
from ..tools.urls import dominio_empresa

__all__ = [
    "EstadoMotorLocal",
    "GestorOperaciones",
    "contar_aprobadas_agotadas",
    "estado_motor_local",
    "leer_aprobadas_sin_candidatura",
    "leer_aprobadas_sin_evaluar",
]


@dataclass(frozen=True)
class EstadoMotorLocal:
    """Disponibilidad rápida del servidor OpenAI-compatible local en `.env`."""

    activo: bool
    base_url: str
    modelo: str
    detalle: str


_CACHE_MOTOR_TTL_SEG = 15.0
_CACHE_MOTOR_LOCK = threading.Lock()
_CACHE_MOTOR: tuple[tuple[str, str, int], float, EstadoMotorLocal] | None = None


def estado_motor_local(*, timeout_seg: float = 0.6) -> EstadoMotorLocal:
    """Comprueba de forma rápida y no bloqueante si el motor local responde."""
    global _CACHE_MOTOR
    env = leer_env()
    base_url = (env.get("LLM_BASE_URL") or "").strip().rstrip("/")
    modelo = (env.get("LLM_MODEL_EXTRACCION") or "").strip() or "sin configurar"
    if not base_url:
        return EstadoMotorLocal(
            activo=False,
            base_url="",
            modelo=modelo,
            detalle="Configura LLM_BASE_URL en .env",
        )
    clave = (base_url, modelo, id(httpx.get))
    ahora = time.monotonic()
    with _CACHE_MOTOR_LOCK:
        if _CACHE_MOTOR is not None and _CACHE_MOTOR[0] == clave and ahora - _CACHE_MOTOR[1] < _CACHE_MOTOR_TTL_SEG:
            return _CACHE_MOTOR[2]

    sonda = f"{base_url}/models"
    try:
        r = httpx.get(sonda, timeout=timeout_seg)
        if r.status_code < 500:
            res = EstadoMotorLocal(
                activo=True,
                base_url=base_url,
                modelo=modelo,
                detalle="Motor listo (0 €)",
            )
        else:
            res = EstadoMotorLocal(
                activo=False,
                base_url=base_url,
                modelo=modelo,
                detalle=f"HTTP {r.status_code}",
            )
    except Exception:
        res = EstadoMotorLocal(
            activo=False,
            base_url=base_url,
            modelo=modelo,
            detalle="Apagado",
        )
    with _CACHE_MOTOR_LOCK:
        _CACHE_MOTOR = (clave, time.monotonic(), res)
    return res


@dataclass
class EstadoTarea:
    """Progreso de la última tarea lanzada desde la barra de Operaciones."""

    en_curso: bool = False
    tipo: str = ""
    actual: int = 0
    total: int = 0
    mensaje: str = ""
    errores: list[str] = field(default_factory=list)
    actualizado_en: str = ""

    def como_dict(self) -> dict[str, Any]:
        return {
            "en_curso": self.en_curso,
            "tipo": self.tipo,
            "actual": self.actual,
            "total": self.total,
            "mensaje": self.mensaje,
            "errores": list(self.errores[-5:]),
            "actualizado_en": self.actualizado_en,
        }


class GestorOperaciones:
    """Serializa tareas de evaluación local en un único hilo de fondo."""

    def __init__(self, ruta_db: Path) -> None:
        self._ruta_db = Path(ruta_db)
        self._lock = threading.Lock()
        self._estado = EstadoTarea()

    def estado(self) -> dict[str, Any]:
        with self._lock:
            return self._estado.como_dict()

    def _actualizar(
        self,
        *,
        en_curso: bool | None = None,
        tipo: str | None = None,
        actual: int | None = None,
        total: int | None = None,
        mensaje: str | None = None,
        error: str | None = None,
    ) -> None:
        with self._lock:
            if en_curso is not None:
                self._estado.en_curso = en_curso
            if tipo is not None:
                self._estado.tipo = tipo
            if actual is not None:
                self._estado.actual = actual
            if total is not None:
                self._estado.total = total
            if mensaje is not None:
                self._estado.mensaje = mensaje
            if error:
                self._estado.errores.append(error)
            self._estado.actualizado_en = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def iniciar_evaluacion_lista(
        self,
        nombres: list[str],
        *,
        tipo: str = "evaluar_cola",
        comprobar_motor: bool = True,
    ) -> tuple[bool, str]:
        """Arranca la evaluación local en segundo plano si el motor está activo."""
        limpios = [n.strip() for n in nombres if n and n.strip()]
        if not limpios:
            return False, "No hay empresas pendientes para evaluar."
        if comprobar_motor:
            motor = estado_motor_local()
            if not motor.activo:
                destino = motor.base_url or "sin LLM_BASE_URL"
                msg = (
                    f"Motor local apagado ({destino} · {motor.detalle}). "
                    "Enciéndelo antes de evaluar para no gastar intentos."
                )
                self._actualizar(en_curso=False, tipo=tipo, mensaje=msg)
                return False, msg
        with self._lock:
            if self._estado.en_curso:
                return False, f"Ya hay una tarea en curso: {self._estado.mensaje}"
            self._estado = EstadoTarea(
                en_curso=True,
                tipo=tipo,
                actual=0,
                total=len(limpios),
                mensaje=f"Preparando {len(limpios)} empresa(s)…",
                actualizado_en=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )

        hilo = threading.Thread(
            target=self._ejecutar_lote, args=(limpios,), daemon=True
        )
        hilo.start()
        return True, f"Evaluación local iniciada ({len(limpios)} empresa(s))."

    def _ejecutar_lote(self, nombres: list[str]) -> None:
        try:
            cliente = ClienteModelo.desde_entorno(rol="extraccion")
        except ErrorModelo as exc:
            self._actualizar(
                en_curso=False,
                mensaje=f"Error de configuración del modelo local: {exc}",
                error=str(exc),
            )
            return

        cliente_respaldo: ClienteModelo | None = None
        if (cliente.reasoning_effort or "").strip().lower() in ("none", "off"):
            try:
                cliente_respaldo = ClienteModelo.desde_entorno(rol="extraccion")
                cliente_respaldo.reasoning_effort = "low"
            except ErrorModelo:
                cliente_respaldo = None

        try:
            verif_cfg = ClienteModelo.desde_entorno(rol="verificacion")
            mismo_modelo = (
                verif_cfg.modelo == cliente.modelo and verif_cfg.base_url == cliente.base_url
            )
        except ErrorModelo:
            mismo_modelo = False

        criterios = config.cargar_criterios()
        politica = config.cargar_fuentes()
        precios = config.cargar_precios()
        fecha = date.today().isoformat()
        evaluadas = 0
        fallos = 0

        limitador = limitador_desde_politica(politica)
        sesion_http = crear_cliente_http(
            timeout=politica.timeout_seg,
            headers={"User-Agent": politica.user_agent},
            follow_redirects=True,
        )

        def _leer_meta(con_local: sqlite3.Connection, nombre: str) -> tuple[int | None, str | None, dict[str, Any] | None, tuple[str, ...]]:
            fila_emp = con_local.execute(
                """
                SELECT e.id, e.web, p.web AS web_padre
                FROM empresas AS e
                LEFT JOIN empresas AS p ON p.id = e.empresa_padre_id
                WHERE LOWER(e.nombre) = LOWER(?)
                LIMIT 1
                """,
                (nombre,),
            ).fetchone()
            if fila_emp is None:
                return None, None, None, ()
            emp_id = int(fila_emp["id"])
            web_conocida = (
                str(fila_emp["web"]) if fila_emp["web"] else (str(fila_emp["web_padre"]) if fila_emp["web_padre"] else None)
            )
            of = con_local.execute(
                """
                SELECT titulo, ciudad, modalidad, retribucion_texto, url, distancia_min, descripcion, fuente
                FROM ofertas
                WHERE empresa_id = ? AND estado = 'Activa' AND COALESCE(archivada, 0) = 0
                ORDER BY id DESC LIMIT 1
                """,
                (emp_id,),
            ).fetchone()
            oferta_row = dict(of) if of is not None else None
            if oferta_row is None:
                of_arch = con_local.execute(
                    """
                    SELECT titulo, ciudad, modalidad, retribucion_texto, url, distancia_min, descripcion, fuente
                    FROM ofertas
                    WHERE empresa_id = ? AND url IS NOT NULL AND TRIM(url) <> ''
                    ORDER BY id DESC LIMIT 1
                    """,
                    (emp_id,),
                ).fetchone()
                oferta_row = dict(of_arch) if of_arch is not None else None
            tipos_rows = con_local.execute(
                """
                SELECT DISTINCT tipo_titulo
                FROM ofertas
                WHERE empresa_id = ? AND estado = 'Activa' AND COALESCE(archivada, 0) = 0
                  AND tipo_titulo IS NOT NULL
                """,
                (emp_id,),
            ).fetchall()
            tipos_activos = tuple(str(r["tipo_titulo"]) for r in tipos_rows if r["tipo_titulo"])
            return emp_id, web_conocida, oferta_row, tipos_activos

        def _prefetch(nombre: str) -> tuple[str, int | None, dict[str, Any] | None, tuple[str, ...], float | None, tuple[str | None, list[Any], list[str]], int]:
            # SQLite usa WAL + busy_timeout=5000 (db.py), así que las 4 hebras
            # hacen I/O de red en paralelo sin serializar por lock global.
            con_p = db.preparar(self._ruta_db)
            try:
                emp_id, web_conocida, oferta_row, tipos_activos = _leer_meta(con_p, nombre)
                stats_io: dict[str, int] = {}
                preparado = preparar_paginas_empresa(
                    nombre,
                    conexion=con_p,
                    web_conocida=web_conocida,
                    oferta=oferta_row,
                    buscar_externo=True,
                    usar_sitemap=True,
                    politica=politica,
                    limitador=limitador,
                    cliente_http=sesion_http,
                    stats=stats_io,
                )
                minutos_osm = resolver_geo_si_procede(
                    con_p,
                    empresa_id=emp_id,
                    empresa_nombre=nombre,
                    oferta=oferta_row,
                    criterios=criterios,
                    politica=politica,
                    cliente=sesion_http,
                    limitador=limitador,
                )
                return nombre, emp_id, oferta_row, tipos_activos, minutos_osm, preparado, stats_io.get("busquedas", 0)
            finally:
                con_p.close()

        conexion = db.preparar(self._ruta_db)
        try:
            n_workers = min(4, max(1, len(nombres)))
            with ThreadPoolExecutor(max_workers=n_workers) as pool:
                futuros = [pool.submit(_prefetch, nombre) for nombre in nombres]
                for idx, futuro in enumerate(futuros, start=1):
                    nombre, emp_id, oferta_row, tipos_activos, minutos_osm, preparado, busq_prefetch = futuro.result()
                    self._actualizar(
                        actual=idx - 1,
                        mensaje=f"Evaluando ({idx}/{len(nombres)}): {nombre}…",
                    )
                    try:
                        res = investigar_rapido(
                            nombre,
                            cliente=cliente,
                            cliente_respaldo=cliente_respaldo,
                            conexion=conexion,
                            oferta=oferta_row,
                            preparado=preparado,
                            politica=politica,
                            precios=precios,
                        )
                        if busq_prefetch and res.consumo.busquedas == 0:
                            from dataclasses import replace as dc_replace
                            res = dc_replace(
                                res,
                                consumo=dc_replace(res.consumo, busquedas=busq_prefetch),
                            )
                        if emp_id is not None and res.web:
                            _persistir_web_si_falta(conexion, emp_id, res.web)
                        if res.ficha is None:
                            fallos += 1
                            motivo_base = res.motivo or "Sin ficha válida"
                            motivo = _formatear_motivo_con_avisos(motivo_base, res.avisos)
                            if _es_pausa_ddg(motivo_base, res.avisos):
                                self._actualizar(actual=idx, error=f"{nombre}: {motivo}")
                                continue
                            # Registrar SIEMPRE el fallo (también con 0 páginas)
                            # para que la empresa sume intento y no vuelva en
                            # bucle infinito a la cola de `tanda`.
                            registrar_fallo(
                                conexion=conexion,
                                empresa=nombre,
                                motivo=motivo,
                                modelo=res.modelo,
                                consumo=res.consumo,
                                coste=0.0,
                                inicio=res.inicio,
                                fin=res.fin,
                            )
                            self._actualizar(actual=idx, error=f"{nombre}: {motivo}")
                            continue

                        if minutos_osm is None:
                            minutos_osm = resolver_geo_si_procede(
                                conexion,
                                empresa_id=emp_id,
                                empresa_nombre=nombre,
                                oferta=oferta_row,
                                ficha=res.ficha,
                                criterios=criterios,
                                politica=politica,
                                cliente=sesion_http,
                                limitador=limitador,
                            )

                        guardar_ficha(res, conexion=conexion, precios=precios)
                        doms = frozenset([dominio_empresa(res.web)]) if res.web else frozenset()
                        inf = verificar_ficha(
                            res.ficha,
                            politica=politica,
                            conexion=conexion,
                            textos_por_url=res.textos_por_url or None,
                            dominios_empresa=doms,
                        )
                        dist_min, min_osm_db, tipos_db, mod_oferta = contexto_oferta_para_evaluacion(
                            conexion, nombre
                        )
                        if minutos_osm is None:
                            minutos_osm = min_osm_db
                        if not tipos_activos:
                            tipos_activos = tipos_db
                        pre = calcular_evaluacion(
                            inf.ficha,
                            criterios,
                            distancia_oferta_min=dist_min,
                            minutos_geo_osm=minutos_osm,
                            tipos_oferta_activa=tipos_activos,
                            modalidad_oferta=mod_oferta,
                        )
                        seg = segundo_pase(
                            inf.ficha,
                            conexion=conexion,
                            precios=precios,
                            textos_por_url=res.textos_por_url or None,
                            condicional=True,
                            mismo_modelo=mismo_modelo,
                            cobertura_provisional=pre.cobertura,
                            nota_provisional=pre.nota_encaje,
                        )
                        ficha_final = aplicar_a_ficha(inf.ficha, seg)
                        evaluacion = calcular_evaluacion(
                            ficha_final,
                            criterios,
                            distancia_oferta_min=dist_min,
                            minutos_geo_osm=minutos_osm,
                            tipos_oferta_activa=tipos_activos,
                            modalidad_oferta=mod_oferta,
                        )
                        tiene_datos_con_fuente = any(
                            isinstance(d, dict) and d.get("tipo") != "no_verificado" and bool(d.get("fuentes"))
                            for d in (ficha_final.get("datos") or {}).values()
                        )
                        ficha_tiene_respaldo = (
                            bool(ficha_final.get("excluida"))
                            or tiene_datos_con_fuente
                            or any(
                                isinstance(s, dict) and not s.get("no_verificado")
                                for s in (ficha_final.get("subnotas") or {}).values()
                            )
                        )
                        if evaluacion.cobertura > 0 and ficha_tiene_respaldo:
                            guardar_evaluacion(
                                ficha_final,
                                evaluacion,
                                conexion=conexion,
                                criterios=criterios,
                                web=res.web,
                                fecha_consulta=fecha,
                                nombre_objetivo=nombre,
                            )
                            evaluadas += 1
                        else:
                            fallos += 1
                            if evaluacion.cobertura == 0 and tiene_datos_con_fuente:
                                motivo_cob = (
                                    "sin subnotas verificables (sí hubo datos citados, cobertura 0.00)"
                                )
                            else:
                                motivo_cob = (
                                    f"sin citas verificables en la ficha (cobertura {evaluacion.cobertura:.2f})"
                                )
                            _marcar_ultima_ejecucion_error(
                                conexion, emp_id=emp_id, motivo=motivo_cob
                            )
                            self._actualizar(actual=idx, error=f"{nombre}: {motivo_cob}")
                    except Exception as exc:
                        fallos += 1
                        self._actualizar(actual=idx, error=f"{nombre}: {exc}")
                    self._actualizar(actual=idx)
        finally:
            sesion_http.close()
            conexion.close()

        self._actualizar(
            en_curso=False,
            mensaje=f"Completado: {evaluadas} evaluada(s), {fallos} fallo(s).",
        )


def _persistir_web_si_falta(
    conexion: sqlite3.Connection, empresa_id: int, web: str
) -> bool:
    """Guarda `empresas.web` si estaba vacío y la URL no colisiona por UNIQUE."""
    limpia = (web or "").strip()
    if not limpia:
        return False
    fila = conexion.execute(
        "SELECT web FROM empresas WHERE id = ?", (empresa_id,)
    ).fetchone()
    if fila is None or (fila["web"] and str(fila["web"]).strip()):
        return False
    try:
        with conexion:
            conexion.execute(
                "UPDATE empresas SET web = ? WHERE id = ?", (limpia, empresa_id)
            )
        return True
    except sqlite3.IntegrityError:
        return False


def _marcar_ultima_ejecucion_error(
    conexion: sqlite3.Connection, *, emp_id: int | None, motivo: str
) -> None:
    """Actualiza la última fila `investigacion` recién guardada si acabó sin cobertura."""
    if emp_id is None:
        return
    with conexion:
        conexion.execute(
            """
            UPDATE ejecuciones
            SET resultado = 'error', error = ?
            WHERE id = (
                SELECT MAX(id) FROM ejecuciones
                WHERE empresa_id = ? AND tipo = 'investigacion'
            )
            """,
            (motivo, emp_id),
        )


def _formatear_motivo_con_avisos(motivo: str, avisos: tuple[str, ...] | list[str]) -> str:
    """Añade un resumen conciso de los primeros avisos al motivo de error."""
    if not avisos:
        return motivo
    recortados = [
        " ".join(str(a).split())[:240] for a in avisos[:3] if str(a).strip()
    ]
    if not recortados:
        return motivo
    return f"{motivo} | {' ; '.join(recortados)}"


def _es_pausa_ddg(motivo: str, avisos: tuple[str, ...] | list[str]) -> bool:
    """Detecta si el fallo se debe al cooldown temporal anti-bot de DuckDuckGo."""
    texto = " ".join([motivo, *(str(a) for a in avisos)]).casefold()
    return "duckduckgo en pausa" in texto


def contar_aprobadas_agotadas(
    conexion: sqlite3.Connection, *, max_intentos: int = 3
) -> int:
    """Cuenta empresas aprobadas sin evaluación que ya alcanzaron `max_intentos`."""
    if max_intentos < 1:
        return 0
    fila = conexion.execute(
        """
        SELECT COUNT(*)
        FROM triaje_empresas AS te
        JOIN empresas AS e ON e.id = te.empresa_id
        WHERE te.voto IN ('superlike', 'like')
          AND e.descartada = 0
          AND NOT EXISTS (
            SELECT 1 FROM evaluaciones AS ev WHERE ev.empresa_id = e.id
          )
          AND (
            SELECT COUNT(*) FROM ejecuciones AS ej
            WHERE ej.empresa_id = e.id AND ej.tipo <> 'sector'
          ) >= ?
        """,
        (max_intentos,),
    ).fetchone()
    return int(fila[0]) if fila else 0


def leer_aprobadas_sin_evaluar(
    conexion: sqlite3.Connection,
    *,
    limite: int = 20,
    max_intentos: int | None = None,
) -> list[str]:
    """Nombres de empresas votadas `superlike` o `like` sin evaluación aún.

    Si se indica `max_intentos`, excluye las empresas que ya alcanzaron ese
    número de intentos en `ejecuciones` (excluyendo `tipo = 'sector'`) para no
    re-evaluarlas en bucle.
    """
    filtro_intentos = ""
    params: list[Any] = []
    if max_intentos is not None and max_intentos >= 1:
        filtro_intentos = """
          AND (
            SELECT COUNT(*) FROM ejecuciones AS ej
            WHERE ej.empresa_id = e.id AND ej.tipo <> 'sector'
          ) < ?
        """
        params.append(max_intentos)
    params.append(limite)
    filas = conexion.execute(
        f"""
        SELECT e.nombre
        FROM triaje_empresas AS te
        JOIN empresas AS e ON e.id = te.empresa_id
        WHERE te.voto IN ('superlike', 'like')
          AND e.descartada = 0
          AND NOT EXISTS (
            SELECT 1 FROM evaluaciones AS ev WHERE ev.empresa_id = e.id
          )
          {filtro_intentos}
        ORDER BY
          CASE WHEN te.voto = 'superlike' THEN 0 ELSE 1 END,
          CASE WHEN e.web IS NOT NULL AND TRIM(e.web) <> '' THEN 0 ELSE 1 END,
          te.fecha DESC,
          e.nombre ASC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return [str(f["nombre"]) for f in filas if f["nombre"]]


def leer_aprobadas_sin_candidatura(
    conexion: sqlite3.Connection, *, limite: int = 20
) -> list[dict[str, Any]]:
    """Empresas votadas `superlike` o `like` en Triaje sin candidatura todavía."""
    filas = conexion.execute(
        """
        SELECT
          e.id AS empresa_id,
          e.nombre AS empresa,
          e.sector AS sector,
          e.tipo_objetivo AS tipo_objetivo,
          te.voto AS voto,
          te.fecha AS fecha,
          (
            SELECT v.nota_encaje FROM evaluaciones v
            WHERE v.empresa_id = e.id
            ORDER BY v.id DESC LIMIT 1
          ) AS nota_encaje,
          (
            SELECT o.id FROM ofertas o
            WHERE o.empresa_id = e.id AND COALESCE(o.archivada, 0) = 0
            ORDER BY CASE WHEN o.estado = 'Activa' THEN 0 ELSE 1 END, o.id DESC
            LIMIT 1
          ) AS oferta_id,
          (
            SELECT o.titulo FROM ofertas o
            WHERE o.empresa_id = e.id AND COALESCE(o.archivada, 0) = 0
            ORDER BY CASE WHEN o.estado = 'Activa' THEN 0 ELSE 1 END, o.id DESC
            LIMIT 1
          ) AS oferta_titulo
        FROM triaje_empresas AS te
        JOIN empresas AS e ON e.id = te.empresa_id
        WHERE te.voto IN ('superlike', 'like')
          AND e.descartada = 0
          AND NOT EXISTS (
            SELECT 1 FROM candidaturas AS c WHERE c.empresa_id = e.id
          )
        ORDER BY
          CASE WHEN te.voto = 'superlike' THEN 0 ELSE 1 END,
          te.fecha DESC,
          e.nombre ASC
        LIMIT ?
        """,
        (limite,),
    ).fetchall()
    return [dict(f) for f in filas]
