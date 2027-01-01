"""Comparador lado a lado de 2 a 4 empresas evaluadas (`/comparar`).

Fase 7 de `docs/04_PLAN_POR_FASES.md`. Reutiliza la lectura de detalle
(`detalle.leer_detalle`) y el orden del ranking (`ranking.leer_ranking`) para
no duplicar reglas de desempate, evidencia ni formato de notas.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from . import detalle as detalle_mod
from . import ranking as ranking_mod

#: Máximo de empresas que caben lado a lado en la tabla de portátil (1280 px).
MAX_EMPRESAS = 4


@dataclass(frozen=True, slots=True)
class OpcionEmpresa:
    """Una empresa evaluada disponible en los desplegables del comparador."""

    empresa_id: int
    nombre: str
    banda: str | None
    nota_texto: str

    @property
    def etiqueta(self) -> str:
        """Texto compacto para `<option>` con nombre, banda y nota."""
        if self.banda:
            return f"{self.nombre} ({self.banda} · {self.nota_texto})"
        return f"{self.nombre} ({self.nota_texto})"


@dataclass(frozen=True, slots=True)
class EmpresaComparada:
    """Columna de empresa en el comparador, con sus ofertas activas resumidas."""

    detalle: detalle_mod.DetalleEmpresa
    ofertas_activas: int
    mejor_oferta: detalle_mod.OfertaDetalle | None

    @property
    def resumen_ofertas(self) -> str:
        """Número de ofertas activas y total registradas."""
        total = len(self.detalle.ofertas)
        if total == 0:
            if self.detalle.es_prospeccion:
                return "Sin oferta (prospección)"
            return "Sin ofertas registradas"
        if self.ofertas_activas == 0:
            return f"0 activas ({total} registradas)"
        palabra = "activa" if self.ofertas_activas == 1 else "activas"
        return f"{self.ofertas_activas} {palabra} ({total} total)"


@dataclass(frozen=True, slots=True)
class FilaSubnota:
    """Una fila de la sección de desglose de nota para las empresas elegidas."""

    criterio: str
    etiqueta: str
    celdas: tuple[detalle_mod.SubnotaDetalle | None, ...]
    nota_max: float | None = None

    def es_mejor(self, sub: detalle_mod.SubnotaDetalle | None) -> bool:
        """`True` si esta subnota iguala la mejor puntuación comparable de la fila."""
        return (
            self.nota_max is not None
            and sub is not None
            and sub.cuenta
            and sub.nota is not None
            and sub.nota == self.nota_max
        )


@dataclass(frozen=True, slots=True)
class FilaCampo:
    """Una fila de los 8 campos verificados de la ficha."""

    campo: str
    etiqueta: str
    celdas: tuple[detalle_mod.DatoDetalle | None, ...]


@dataclass(frozen=True, slots=True)
class VistaComparacion:
    """Estado completo de `/comparar` listo para pintar en plantilla."""

    opciones: tuple[OpcionEmpresa, ...]
    seleccionados: tuple[int, ...]
    empresas: tuple[EmpresaComparada, ...]
    filas_subnotas: tuple[FilaSubnota, ...]
    filas_campos: tuple[FilaCampo, ...]
    seleccion_automatica: bool
    resumen: str
    nota_max: float | None = None

    @property
    def suficientes_evaluadas(self) -> bool:
        """Hacen falta al menos 2 empresas evaluadas en la base para comparar."""
        return len(self.opciones) >= 2

    def es_mejor_nota(self, emp: EmpresaComparada) -> bool:
        """`True` si esta empresa tiene la nota global más alta de la comparativa."""
        return (
            self.nota_max is not None
            and emp.detalle.nota_encaje is not None
            and emp.detalle.nota_encaje == self.nota_max
        )

    def id_en_posicion(self, indice: int) -> int | None:
        """Devuelve el ID seleccionado en el desplegable `indice` (0..3)."""
        if 0 <= indice < len(self.seleccionados):
            return self.seleccionados[indice]
        return None


def _entero_positivo(valor: str | None) -> int | None:
    """Convierte un parámetro de query a entero positivo, o `None` si no vale."""
    if valor is None:
        return None
    limpio = valor.strip()
    if not limpio or not limpio.isdigit():
        return None
    numero = int(limpio)
    return numero if numero > 0 else None


def parsear_ids(params: Mapping[str, str]) -> list[int]:
    """Extrae hasta 4 IDs únicos desde `ids=1,2,3` o `id1=1&id2=2&...`.

    Ignora vacíos o valores no numéricos y conserva el orden de aparición.
    """
    crudos: list[str] = []
    if "ids" in params and params.get("ids"):
        crudos.extend(params["ids"].split(","))
    for clave in ("id1", "id2", "id3", "id4"):
        if clave in params and params.get(clave):
            crudos.append(params[clave])

    vistos: set[int] = set()
    resultado: list[int] = []
    for item in crudos:
        numero = _entero_positivo(item)
        if numero is None or numero in vistos:
            continue
        vistos.add(numero)
        resultado.append(numero)
        if len(resultado) >= MAX_EMPRESAS:
            break
    return resultado


def _ofertas_activas(ofertas: Sequence[detalle_mod.OfertaDetalle]) -> int:
    """Cuenta las ofertas en estado `Activa`."""
    return sum(1 for o in ofertas if o.estado == "Activa")


def _mejor_oferta(
    ofertas: Sequence[detalle_mod.OfertaDetalle],
) -> detalle_mod.OfertaDetalle | None:
    """`detalle.leer_detalle` ya devuelve las ofertas ordenadas por prioridad."""
    return ofertas[0] if ofertas else None


def leer_comparacion(
    base: sqlite3.Connection,
    ids_solicitados: Sequence[int],
    *,
    margen: float,
) -> VistaComparacion:
    """Construye la comparación para `ids_solicitados` o las mejores del ranking."""
    ranking_filas = ranking_mod.leer_ranking(
        base, margen=margen, incluir_ficha=False
    )
    evaluadas = [
        f
        for f in ranking_filas
        if f.nota_encaje is not None or f.banda is not None
    ]
    opciones = tuple(
        OpcionEmpresa(
            empresa_id=f.empresa_id,
            nombre=f.empresa,
            banda=f.banda,
            nota_texto=f.nota_texto,
        )
        for f in evaluadas
    )

    seleccion_automatica = len(ids_solicitados) == 0
    if seleccion_automatica:
        ids_objetivo = [op.empresa_id for op in opciones[:MAX_EMPRESAS]]
    else:
        ids_objetivo = list(ids_solicitados[:MAX_EMPRESAS])

    detalles_por_id = detalle_mod.leer_detalles(base, ids_objetivo)
    empresas_cargadas: list[EmpresaComparada] = []
    seleccionados_validos: list[int] = []
    for eid in ids_objetivo:
        det = detalles_por_id.get(eid)
        if det is None:
            continue
        seleccionados_validos.append(eid)
        empresas_cargadas.append(
            EmpresaComparada(
                detalle=det,
                ofertas_activas=_ofertas_activas(det.ofertas),
                mejor_oferta=_mejor_oferta(det.ofertas),
            )
        )

    empresas = tuple(empresas_cargadas)

    # Subnotas en el orden canónico de `detalle.CRITERIOS_TEXTO`.
    filas_subnotas: list[FilaSubnota] = []
    for criterio, etiqueta in detalle_mod.CRITERIOS_TEXTO.items():
        celdas_sub: list[detalle_mod.SubnotaDetalle | None] = []
        for emp in empresas:
            por_criterio = {s.criterio: s for s in emp.detalle.subnotas}
            celdas_sub.append(por_criterio.get(criterio))
        notas_sub = [
            s.nota for s in celdas_sub if s is not None and s.cuenta and s.nota is not None
        ]
        sub_max = (
            max(notas_sub)
            if len(notas_sub) >= 2 and max(notas_sub) > min(notas_sub)
            else None
        )
        filas_subnotas.append(
            FilaSubnota(
                criterio=criterio,
                etiqueta=etiqueta,
                celdas=tuple(celdas_sub),
                nota_max=sub_max,
            )
        )

    notas_globales = [
        emp.detalle.nota_encaje
        for emp in empresas
        if emp.detalle.nota_encaje is not None
    ]
    nota_max_global = (
        max(notas_globales)
        if len(notas_globales) >= 2 and max(notas_globales) > min(notas_globales)
        else None
    )

    # Los 8 campos de la ficha en el orden canónico de `detalle.CAMPOS`.
    filas_campos: list[FilaCampo] = []
    for campo, etiqueta in detalle_mod.CAMPOS:
        celdas_campo: list[detalle_mod.DatoDetalle | None] = []
        for emp in empresas:
            por_campo = {d.campo: d for d in emp.detalle.datos}
            celdas_campo.append(por_campo.get(campo))
        filas_campos.append(
            FilaCampo(campo=campo, etiqueta=etiqueta, celdas=tuple(celdas_campo))
        )

    if len(opciones) < 2 and len(empresas) < 2:
        resumen = (
            "Hacen falta al menos dos empresas evaluadas para compararlas lado a lado."
        )
    elif not empresas:
        resumen = (
            "Ninguna de las empresas indicadas existe en la base. "
            "Elige entre las evaluadas de los desplegables."
        )
    elif seleccion_automatica:
        resumen = (
            f"Comparando automáticamente las {len(empresas)} mejores empresas del ranking. "
            "Cambia cualquier desplegable para comparar otras."
        )
    else:
        nombres = ", ".join(emp.detalle.empresa for emp in empresas)
        resumen = f"Comparando {len(empresas)} empresas: {nombres}."

    return VistaComparacion(
        opciones=opciones,
        seleccionados=tuple(seleccionados_validos),
        empresas=empresas,
        filas_subnotas=tuple(filas_subnotas),
        filas_campos=tuple(filas_campos),
        seleccion_automatica=seleccion_automatica,
        resumen=resumen,
        nota_max=nota_max_global,
    )
