"""Pruebas del limitador de tasa por dominio (S3).

El reloj y la función de espera son falsos: la prueba mide el espaciado sin
dormir de verdad. El intervalo no se escribe aquí: sale de `config/fuentes.yaml`
a través de `cargar_fuentes()`.
"""

from __future__ import annotations

import pytest

from opus_auspex.config import cargar_fuentes
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica

INTERVALO = cargar_fuentes().rate_limit_por_dominio_seg


class RelojFalso:
    """Reloj monotónico falso: dormir avanza el tiempo en vez de bloquear."""

    def __init__(self) -> None:
        self.instante = 0.0
        self.esperas: list[float] = []

    def reloj(self) -> float:
        return self.instante

    def esperar(self, segundos: float) -> None:
        self.esperas.append(segundos)
        self.instante += segundos


def _limitador(reloj: RelojFalso) -> LimitadorPorDominio:
    return LimitadorPorDominio(
        intervalo_seg=INTERVALO, reloj=reloj.reloj, esperar=reloj.esperar
    )


def test_la_primera_peticion_no_espera() -> None:
    reloj = RelojFalso()

    _limitador(reloj).esperar_turno("boe.es")

    assert reloj.esperas == []


def test_dos_peticiones_al_mismo_dominio_se_espacian() -> None:
    reloj = RelojFalso()
    limitador = _limitador(reloj)

    limitador.esperar_turno("boe.es")
    limitador.esperar_turno("boe.es")

    assert reloj.esperas == pytest.approx([INTERVALO])


def test_peticiones_a_dominios_distintos_no_se_espacian() -> None:
    reloj = RelojFalso()
    limitador = _limitador(reloj)

    limitador.esperar_turno("boe.es")
    limitador.esperar_turno("cnmc.es")
    limitador.esperar_turno("aepd.es")

    assert reloj.esperas == []


def test_si_ya_paso_parte_del_intervalo_espera_solo_lo_que_falta() -> None:
    reloj = RelojFalso()
    limitador = _limitador(reloj)

    limitador.esperar_turno("boe.es")
    reloj.instante += INTERVALO * 0.25
    limitador.esperar_turno("boe.es")

    assert reloj.esperas == pytest.approx([INTERVALO * 0.75])


def test_si_ya_paso_el_intervalo_no_espera() -> None:
    reloj = RelojFalso()
    limitador = _limitador(reloj)

    limitador.esperar_turno("boe.es")
    reloj.instante += INTERVALO + 5
    limitador.esperar_turno("boe.es")

    assert reloj.esperas == []


def test_el_dominio_se_normaliza_antes_de_comparar() -> None:
    """`BOE.es.` y `boe.es` son el mismo dominio y comparten turno."""
    reloj = RelojFalso()
    limitador = _limitador(reloj)

    limitador.esperar_turno("boe.es")
    limitador.esperar_turno("BOE.es.")

    assert reloj.esperas == pytest.approx([INTERVALO])


def test_el_intervalo_sale_de_la_politica() -> None:
    reloj = RelojFalso()

    limitador = limitador_desde_politica(
        cargar_fuentes(), reloj=reloj.reloj, esperar=reloj.esperar
    )

    assert limitador.intervalo_seg == INTERVALO


def test_un_intervalo_negativo_es_un_error() -> None:
    with pytest.raises(ValueError):
        LimitadorPorDominio(intervalo_seg=-1)
