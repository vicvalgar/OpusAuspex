"""Pruebas de `config/precios.yaml`: precios por modelo, moneda y topes de gasto."""

from __future__ import annotations

import textwrap

import pytest

from opus_auspex.config import ErrorConfiguracion, cargar_precios

MINIMO = """
version: 2
moneda_facturacion: USD
moneda_informe: EUR
usd_por_eur: 0.5
modelos:
  - id: "modelo-prueba"
    proveedor: mistral
    rol: extraccion
    usd_por_millon_entrada: 1.0
    usd_por_millon_salida: 2.0
busqueda:
  proveedor: ninguno
  coste_usd_por_consulta: 0.0
presupuesto:
  max_tokens_entrada_por_empresa: 30000
  max_tokens_salida_por_empresa: 4000
  max_busquedas_por_empresa: 8
  max_paginas_leidas_por_empresa: 8
  max_iteraciones_agente: 8
  max_empresas_por_lote: 7
  max_intentos_por_empresa: 3
  max_caracteres_contexto: 12000
  max_ofertas_por_pasada_empleador: 20
  max_candidatas_por_pasada: 25
  aviso_gasto_mensual_eur: 10
"""


def _escribir(tmp_path, contenido: str):
    archivo = tmp_path / "precios.yaml"
    archivo.write_text(textwrap.dedent(contenido), encoding="utf-8")
    return archivo


def test_carga_el_archivo_real_del_repositorio():
    precios = cargar_precios()

    assert precios.version == 2
    assert precios.moneda_facturacion == "USD"
    assert precios.moneda_informe == "EUR"
    assert precios.proveedor_busqueda == "ninguno"
    assert "mistral-small-latest" in precios.modelos
    assert precios.presupuesto.max_iteraciones_agente == 10
    # El tope de contexto no se escribe en el código: se lee de aquí.
    assert precios.presupuesto.max_caracteres_contexto == 12000


def test_coste_usd_usa_el_precio_por_millon_de_tokens(tmp_path):
    precios = cargar_precios(_escribir(tmp_path, MINIMO))

    coste = precios.modelo("modelo-prueba").coste_usd(1_000_000, 500_000)

    assert coste == pytest.approx(1.0 + 1.0)


def test_coste_eur_convierte_con_el_tipo_del_archivo(tmp_path):
    precios = cargar_precios(_escribir(tmp_path, MINIMO))

    # 2 USD de coste con usd_por_eur = 0.5 -> 1 EUR
    assert precios.coste_eur("modelo-prueba", 1_000_000, 500_000) == pytest.approx(1.0)


def test_tipo_de_cambio_cero_es_error(tmp_path):
    sin_tipo = MINIMO.replace("usd_por_eur: 0.5", "usd_por_eur: 0")

    with pytest.raises(ErrorConfiguracion, match="usd_por_eur"):
        cargar_precios(_escribir(tmp_path, sin_tipo))


def test_modelo_desconocido_falla_nombrandolo(tmp_path):
    precios = cargar_precios(_escribir(tmp_path, MINIMO))

    with pytest.raises(ErrorConfiguracion, match="modelo-fantasma"):
        precios.modelo("modelo-fantasma")


def test_modelo_repetido_es_error(tmp_path):
    repetido = MINIMO.replace(
        "busqueda:",
        """  - id: "modelo-prueba"
    proveedor: mistral
    rol: verificacion
    usd_por_millon_entrada: 1.0
    usd_por_millon_salida: 2.0
busqueda:""",
    )

    with pytest.raises(ErrorConfiguracion, match="repetido"):
        cargar_precios(_escribir(tmp_path, repetido))


def test_falta_un_tope_de_presupuesto_es_error(tmp_path):
    sin_tope = MINIMO.replace("  max_iteraciones_agente: 8\n", "")

    with pytest.raises(ErrorConfiguracion, match="max_iteraciones_agente"):
        cargar_precios(_escribir(tmp_path, sin_tope))


def test_el_tope_de_empresas_por_lote_se_lee_del_archivo():
    """El tope del comando `lote` sale de configuración, no del código.

    No se fija el número: es una decisión de gasto que la persona cambia en
    `config/precios.yaml` (el 2026-11-08 pasó de 7 a 20), y fijarlo convertía
    cada ajuste de gasto en un test rojo. Lo que sí se fija es que el archivo
    real trae un tope utilizable; que el valor salga del archivo y no del código
    lo prueba `test_un_tope_de_lote_que_no_deja_evaluar_nada_es_error`.
    """
    tope = cargar_precios().presupuesto.max_empresas_por_lote

    assert isinstance(tope, int) and tope >= 1


def test_un_tope_de_lote_que_no_deja_evaluar_nada_es_error(tmp_path):
    sin_tope = MINIMO.replace("  max_empresas_por_lote: 7\n", "  max_empresas_por_lote: 0\n")

    with pytest.raises(ErrorConfiguracion, match="max_empresas_por_lote"):
        cargar_precios(_escribir(tmp_path, sin_tope))


def test_cero_intentos_por_empresa_es_error(tmp_path):
    """Con 0 intentos no se evaluaría ninguna empresa de la cola."""
    sin_intentos = MINIMO.replace(
        "  max_intentos_por_empresa: 3\n", "  max_intentos_por_empresa: 0\n"
    )

    with pytest.raises(ErrorConfiguracion, match="max_intentos_por_empresa"):
        cargar_precios(_escribir(tmp_path, sin_intentos))


def test_falta_el_tope_de_contexto_es_error(tmp_path):
    """El tope de contexto es obligatorio: sin él la política de S6 no tiene tope."""
    sin_tope = MINIMO.replace("  max_caracteres_contexto: 12000\n", "")

    with pytest.raises(ErrorConfiguracion, match="max_caracteres_contexto"):
        cargar_precios(_escribir(tmp_path, sin_tope))


def test_el_tope_de_ofertas_por_pasada_del_empleador_se_lee_del_archivo():
    """El tope de `opus-auspex empleador` sale de configuración, no del código."""
    tope = cargar_precios().presupuesto.max_ofertas_por_pasada_empleador

    assert tope > 0


def test_falta_el_tope_de_ofertas_del_empleador_es_error(tmp_path):
    sin_tope = MINIMO.replace("  max_ofertas_por_pasada_empleador: 20\n", "")

    with pytest.raises(ErrorConfiguracion, match="max_ofertas_por_pasada_empleador"):
        cargar_precios(_escribir(tmp_path, sin_tope))


def test_un_tope_de_ofertas_del_empleador_que_no_deja_extraer_nada_es_error(tmp_path):
    sin_tope = MINIMO.replace(
        "  max_ofertas_por_pasada_empleador: 20\n",
        "  max_ofertas_por_pasada_empleador: 0\n",
    )

    with pytest.raises(ErrorConfiguracion, match="max_ofertas_por_pasada_empleador"):
        cargar_precios(_escribir(tmp_path, sin_tope))


def test_el_tope_de_candidatas_por_pasada_se_lee_del_archivo():
    """El tope de `opus-auspex descubrir` sale de configuración, no del código."""
    assert cargar_precios().presupuesto.max_candidatas_por_pasada == 100


def test_falta_el_tope_de_candidatas_es_error(tmp_path):
    sin_tope = MINIMO.replace("  max_candidatas_por_pasada: 25\n", "")

    with pytest.raises(ErrorConfiguracion, match="max_candidatas_por_pasada"):
        cargar_precios(_escribir(tmp_path, sin_tope))


def test_un_tope_de_candidatas_que_no_propone_nada_es_error(tmp_path):
    sin_tope = MINIMO.replace(
        "  max_candidatas_por_pasada: 25\n",
        "  max_candidatas_por_pasada: 0\n",
    )

    with pytest.raises(ErrorConfiguracion, match="max_candidatas_por_pasada"):
        cargar_precios(_escribir(tmp_path, sin_tope))
