"""Pruebas del presupuesto por ejecución (S1 de `odd/tasks/fase-1b-bucle-investigador.md`).

El objeto se consulta **antes** de cada llamada a herramienta, así que lo que se
prueba es la decisión: si la siguiente llamada cabe y, cuando no cabe, **qué**
tope se agotó. Un booleano pelado no sirve: el bucle tiene que poder decir en la
ficha y en `ejecuciones` por qué se cortó.

Los topes de las pruebas se cambian con `dataclasses.replace` sobre los reales de
`config/precios.yaml`, nunca con un número escrito en el código de producción.
"""

from __future__ import annotations

import dataclasses

import pytest

from opus_auspex.agente.presupuesto import (
    RECURSO_BUSQUEDAS,
    RECURSO_ITERACIONES,
    RECURSO_PAGINAS,
    RECURSO_TOKENS_ENTRADA,
    RECURSO_TOKENS_SALIDA,
    Presupuesto,
)
from opus_auspex.config import Presupuesto as TopesPresupuesto
from opus_auspex.config import cargar_precios


def topes(**cambios: int) -> TopesPresupuesto:
    """Topes reales del proyecto con los cambios que pida cada prueba."""
    return dataclasses.replace(cargar_precios().presupuesto, **cambios)


def test_corta_la_pagina_siguiente_y_dice_que_se_agoto() -> None:
    presupuesto = Presupuesto(topes(max_paginas_leidas_por_empresa=2))

    assert presupuesto.puede_leer_pagina().permitido is True
    presupuesto.registrar_pagina()
    presupuesto.registrar_pagina()

    decision = presupuesto.puede_leer_pagina()
    assert decision.permitido is False
    assert decision.recurso == RECURSO_PAGINAS
    assert "páginas" in decision.motivo
    assert "2" in decision.motivo


def test_corta_la_busqueda_siguiente_y_dice_que_se_agoto() -> None:
    presupuesto = Presupuesto(topes(max_busquedas_por_empresa=1))
    presupuesto.registrar_busqueda()

    decision = presupuesto.puede_buscar()
    assert decision.permitido is False
    assert decision.recurso == RECURSO_BUSQUEDAS
    assert "búsquedas" in decision.motivo


def test_corta_la_iteracion_siguiente_y_dice_que_se_agoto() -> None:
    presupuesto = Presupuesto(topes(max_iteraciones_agente=3))
    for _ in range(3):
        presupuesto.registrar_iteracion()

    decision = presupuesto.puede_iterar()
    assert decision.permitido is False
    assert decision.recurso == RECURSO_ITERACIONES
    assert "iteraciones" in decision.motivo


def test_corta_los_tokens_antes_de_gastarlos() -> None:
    presupuesto = Presupuesto(
        topes(max_tokens_entrada_por_empresa=1000, max_tokens_salida_por_empresa=100)
    )

    # Justo en el tope cabe: el límite es "exceder", no "alcanzar".
    assert presupuesto.puede_gastar_tokens(1000).permitido is True

    presupuesto.registrar_tokens(entrada=900, salida=50)

    de_entrada = presupuesto.puede_gastar_tokens(101)
    assert de_entrada.permitido is False
    assert de_entrada.recurso == RECURSO_TOKENS_ENTRADA
    assert "entrada" in de_entrada.motivo

    de_salida = presupuesto.puede_gastar_tokens(entrada=0, salida=51)
    assert de_salida.permitido is False
    assert de_salida.recurso == RECURSO_TOKENS_SALIDA
    assert "salida" in de_salida.motivo

    assert presupuesto.puede_gastar_tokens(entrada=100, salida=50).permitido is True


def test_la_decision_se_puede_usar_como_condicion() -> None:
    presupuesto = Presupuesto(topes(max_paginas_leidas_por_empresa=1))

    assert presupuesto.puede_leer_pagina()
    presupuesto.registrar_pagina()
    assert not presupuesto.puede_leer_pagina()


def test_los_topes_salen_de_config_y_no_del_codigo() -> None:
    reales = cargar_precios().presupuesto
    presupuesto = Presupuesto.desde_config()

    assert presupuesto.topes == reales
    for _ in range(reales.max_iteraciones_agente):
        presupuesto.registrar_iteracion()
    assert presupuesto.puede_iterar().permitido is False


def test_desde_precios_acepta_los_precios_ya_cargados() -> None:
    precios = cargar_precios()

    assert Presupuesto.desde_precios(precios).topes == precios.presupuesto


def test_el_acumulado_refleja_el_consumo_real() -> None:
    presupuesto = Presupuesto.desde_config()
    presupuesto.registrar_tokens(entrada=120, salida=30)
    presupuesto.registrar_busqueda()
    presupuesto.registrar_pagina()
    presupuesto.registrar_iteracion()

    consumo = presupuesto.consumo
    assert consumo.tokens_entrada == 120
    assert consumo.tokens_salida == 30
    assert consumo.busquedas == 1
    assert consumo.paginas_leidas == 1
    assert consumo.iteraciones == 1
    assert "120" in presupuesto.resumen()


def test_agotados_nombra_todos_los_recursos_que_ya_no_caben() -> None:
    presupuesto = Presupuesto(
        topes(max_busquedas_por_empresa=1, max_paginas_leidas_por_empresa=1)
    )
    assert presupuesto.agotados() == ()

    presupuesto.registrar_busqueda()
    presupuesto.registrar_pagina()

    assert set(presupuesto.agotados()) == {RECURSO_BUSQUEDAS, RECURSO_PAGINAS}


def test_no_se_puede_registrar_consumo_negativo() -> None:
    presupuesto = Presupuesto.desde_config()

    with pytest.raises(ValueError):
        presupuesto.registrar_tokens(entrada=-1)
    with pytest.raises(ValueError):
        presupuesto.registrar_tokens(entrada=0, salida=-5)
    assert presupuesto.consumo.tokens_entrada == 0
