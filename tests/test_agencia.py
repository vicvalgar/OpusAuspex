"""Pruebas de la detección de ofertas publicadas por una agencia de selección.

Una oferta de agencia **sigue siendo válida para postularse**: el puesto y el
lugar son reales. Lo único que cambia es que no se gasta la extracción del
empleador en ella, porque la agencia oculta el nombre del cliente por diseño
(«Contratación directamente en cliente final»).

Las agencias salen de `config/fuentes.yaml` (bloque `agencias`) y las señales de
ocultamiento del texto, de `opus_auspex.ofertas.agencia.SENALES_OCULTAMIENTO`. Se
prueban con el archivo real de configuración, como el resto de pruebas del
filtro: lo que se comprueba es que la lista del repositorio detecta lo que dice
detectar.
"""

from __future__ import annotations

import pytest

from opus_auspex.config import Agencia, cargar_agencias
from opus_auspex.ofertas.agencia import SENALES_OCULTAMIENTO, detectar_agencia

#: Texto de una oferta normal de una empresa final: no oculta nada.
TEXTO_NORMAL = (
    "Buscamos una persona en prácticas para el equipo de datos de Acme. "
    "Trabajarás con SQL y Power BI construyendo dashboards para el negocio."
)


@pytest.fixture(scope="module")
def agencias() -> tuple[Agencia, ...]:
    """Las agencias de `config/fuentes.yaml`, que es la lista de verdad."""
    return cargar_agencias()


# --- Detección por el nombre de quien publica -------------------------------


def test_una_empresa_de_la_lista_de_agencias_se_marca(agencias: tuple[Agencia, ...]) -> None:
    """Michael Page publica la oferta: el empleador no está en los datos."""
    deteccion = detectar_agencia("Michael Page", TEXTO_NORMAL, agencias=agencias)

    assert deteccion.publicada_por_agencia is True
    assert deteccion.agencia == "Michael Page"
    assert "Michael Page" in deteccion.motivo


def test_un_nombre_que_contiene_el_de_una_agencia_se_marca(
    agencias: tuple[Agencia, ...],
) -> None:
    """«Michael Page España» no está en la lista, pero es la misma agencia."""
    deteccion = detectar_agencia("Michael Page España", TEXTO_NORMAL, agencias=agencias)

    assert deteccion.publicada_por_agencia is True
    assert deteccion.agencia == "Michael Page"


def test_el_nombre_se_compara_sin_tildes_ni_mayusculas(
    agencias: tuple[Agencia, ...],
) -> None:
    deteccion = detectar_agencia("RANDSTAD ESPAÑA, S.A.", TEXTO_NORMAL, agencias=agencias)

    assert deteccion.publicada_por_agencia is True
    assert deteccion.agencia == "Randstad"


def test_una_empresa_final_con_texto_normal_no_se_marca(
    agencias: tuple[Agencia, ...],
) -> None:
    """El caso que importa: no marcar de más sería peor que no marcar nada."""
    deteccion = detectar_agencia("Acme Analítica, S.L.", TEXTO_NORMAL, agencias=agencias)

    assert deteccion.publicada_por_agencia is False
    assert deteccion.agencia is None
    assert deteccion.senal is None
    assert deteccion.motivo


def test_una_empresa_final_cuyo_nombre_contiene_una_palabra_cualquiera_no_se_marca(
    agencias: tuple[Agencia, ...],
) -> None:
    """La comparación es por palabras completas, no por trozos de palabra."""
    deteccion = detectar_agencia("Hayssen Maquinaria", TEXTO_NORMAL, agencias=agencias)

    assert deteccion.publicada_por_agencia is False


def test_sin_nombre_ni_texto_no_se_marca(agencias: tuple[Agencia, ...]) -> None:
    deteccion = detectar_agencia("", "", agencias=agencias)

    assert deteccion.publicada_por_agencia is False


# --- Detección por el texto de la oferta ------------------------------------


def test_cliente_final_en_el_texto_se_marca(agencias: tuple[Agencia, ...]) -> None:
    """El caso medido: «Contratación directamente en cliente final»."""
    texto = (
        "Buscamos un Junior Data Analyst para nuestro equipo de datos. "
        "Contratación directamente en cliente final."
    )

    deteccion = detectar_agencia("Acme Analítica, S.L.", texto, agencias=agencias)

    assert deteccion.publicada_por_agencia is True
    assert deteccion.senal == "cliente final"
    assert deteccion.agencia is None


@pytest.mark.parametrize("senal", SENALES_OCULTAMIENTO)
def test_cada_senal_documentada_marca_la_oferta(
    agencias: tuple[Agencia, ...], senal: str
) -> None:
    """Cada señal de la lista tiene que dispararse: si no, no sirve de nada.

    La señal va rodeada de puntuación, que es como llega en las ofertas de
    verdad: la comparación no puede depender de que no haya comas alrededor.
    """
    texto = f"Buscamos una persona en prácticas: {senal}, con contrato de un año."

    deteccion = detectar_agencia("Acme Analítica, S.L.", texto, agencias=agencias)

    assert deteccion.publicada_por_agencia is True
    assert deteccion.senal == senal


def test_una_empresa_final_que_atiende_a_sus_clientes_no_se_marca(
    agencias: tuple[Agencia, ...],
) -> None:
    """«Nuestros clientes» en plural son los clientes de la empresa final.

    Es la razón de que la señal sea el singular «nuestro cliente»: el plural
    aparece en cualquier oferta comercial y marcaría empresas finales.
    """
    texto = (
        "Darás soporte a nuestros clientes resolviendo sus dudas sobre el "
        "cuadro de mando en Power BI."
    )

    deteccion = detectar_agencia("Acme Analítica, S.L.", texto, agencias=agencias)

    assert deteccion.publicada_por_agencia is False


def test_la_senal_se_reconoce_con_puntuacion_y_sin_tildes(
    agencias: tuple[Agencia, ...],
) -> None:
    texto = "La publica una CONSULTORA DE SELECCION, S.L. para su cliente."

    deteccion = detectar_agencia("Acme Analítica, S.L.", texto, agencias=agencias)

    assert deteccion.publicada_por_agencia is True
    assert deteccion.senal == "consultora de selección"
