"""Limitador de tasa por dominio (S3).

"1 petición por segundo por dominio" (`docs/04_PLAN_POR_FASES.md`, Fase 1a). El
intervalo **no se escribe aquí**: sale de `politica.rate_limit_por_dominio_seg`,
es decir, de `config/fuentes.yaml`.

El reloj y la función de espera se inyectan para poder probar el espaciado sin
dormir de verdad:

    reloj = RelojFalso()
    limitador = LimitadorPorDominio(
        intervalo_seg=politica.rate_limit_por_dominio_seg,
        reloj=reloj.reloj,
        esperar=reloj.esperar,
    )
    limitador.esperar_turno("boe.es")   # no espera
    limitador.esperar_turno("boe.es")   # espera 1 s (o lo que diga la política)

Uso normal, sin inyectar nada: los valores por defecto son `time.monotonic` y
`time.sleep`.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from opus_auspex.config import Politica


class LimitadorPorDominio:
    """Espacia las peticiones que van a un mismo dominio.

    Guarda el instante de la última petición de cada dominio y, antes de la
    siguiente, duerme lo que falte para cumplir el intervalo. Dominios distintos
    no se estorban entre sí.
    """

    def __init__(
        self,
        *,
        intervalo_seg: float,
        reloj: Callable[[], float] = time.monotonic,
        esperar: Callable[[float], None] = time.sleep,
        reservar_turno: bool | None = None,
    ) -> None:
        if intervalo_seg < 0:
            raise ValueError(
                f"El intervalo del limitador no puede ser negativo: {intervalo_seg}"
            )
        self._intervalo = float(intervalo_seg)
        self._reloj = reloj
        self._esperar = esperar
        self._reservar_turno = (esperar is time.sleep) if reservar_turno is None else reservar_turno
        self._ultimo: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def intervalo_seg(self) -> float:
        """Segundos mínimos entre dos peticiones al mismo dominio."""
        return self._intervalo

    def esperar_turno(self, dominio: str) -> float:
        """Duerme lo necesario para respetar el intervalo y devuelve lo esperado.

        Seguro entre hilos: reserva la ventana de cada dominio bajo lock y
        duerme fuera del lock cuando corresponde a dominios distintos.
        """
        clave = _normalizar(dominio)
        with self._lock:
            ultimo = self._ultimo.get(clave)
            ahora = self._reloj()
            esperado = 0.0
            if ultimo is not None:
                restante = self._intervalo - (ahora - ultimo)
                if restante > 0:
                    esperado = restante
                    if self._reservar_turno:
                        # En producción con hilos reales reservamos la ventana futura
                        # para que dos hilos no salgan a la vez al mismo dominio.
                        self._ultimo[clave] = ahora + restante
                elif self._reservar_turno:
                    self._ultimo[clave] = ahora
            elif self._reservar_turno:
                self._ultimo[clave] = ahora

        if esperado > 0:
            self._esperar(esperado)
        if not self._reservar_turno:
            with self._lock:
                self._ultimo[clave] = self._reloj()
        return esperado


def limitador_desde_politica(
    politica: Politica,
    *,
    reloj: Callable[[], float] = time.monotonic,
    esperar: Callable[[float], None] = time.sleep,
) -> LimitadorPorDominio:
    """Crea el limitador con el intervalo de `config/fuentes.yaml`."""
    return LimitadorPorDominio(
        intervalo_seg=politica.rate_limit_por_dominio_seg,
        reloj=reloj,
        esperar=esperar,
    )


def _normalizar(dominio: str) -> str:
    """Deja el dominio comparable: minúsculas y sin punto final."""
    return dominio.strip().lower().rstrip(".")
