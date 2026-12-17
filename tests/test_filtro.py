"""Pruebas del filtro determinista de ofertas (S2).

El filtro **no usa el modelo**: es una función pura sobre el texto de la oferta
y la configuración. Mismas ofertas, misma clasificación y mismo motivo, hoy y
mañana (por eso la fecha de referencia se pasa a mano con `hoy=`).

Las reglas salen de `knowledge/01_perfil_y_criterios.md` (§2.1, §2.2, §2.3 y
§5.1) y de `knowledge/02_reglas_de_evaluacion.md` (§4.2 y la ubicación). Las
palabras clave y los patrones viven en `config/criterios.yaml`, en el bloque
`puesto`: aquí no hay ninguna regla de negocio escrita en el código.
"""

from __future__ import annotations

import dataclasses
from datetime import date

import pytest

from opus_auspex.config import Criterios, Perfil, cargar_criterios, cargar_perfil
from opus_auspex.ofertas.distancia import (
    MARCA_DENTRO,
    MARCA_EXTRANJERO,
    MARCA_FUERA_DE_RANGO,
    MARCA_LIMITE,
    MARCA_SIN_VERIFICAR,
)
from opus_auspex.ofertas.filtro import (
    ETIQUETAS_REGLA,
    Clasificacion,
    clasificar,
    nivel_de_titulo,
)

#: Fecha de referencia de las pruebas: el "hoy" del filtro, nunca el del reloj.
HOY = date(2026, 11, 10)


@pytest.fixture()
def criterios() -> Criterios:
    return cargar_criterios()


@pytest.fixture()
def perfil() -> Perfil:
    return cargar_perfil()


def oferta(
    titulo: str,
    *,
    descripcion: str = "",
    ubicacion: str = "Sevilla",
    modalidad: str = "Presencial",
    fecha_limite: str | None = None,
    estado: str = "",
) -> dict[str, str]:
    """Oferta normalizada con la forma que devuelven los adaptadores de fuentes."""
    return {
        "titulo": titulo,
        "empresa": "EMPRESA FICTICIA S.A. (ejemplo, no es real)",
        "ubicacion": ubicacion,
        "url": "https://ejemplo.invalid/oferta-de-prueba",
        "fecha_publicacion": "2026-11-01",
        "descripcion": descripcion,
        "salario_texto": "",
        "fuente": "prueba",
        "modalidad": modalidad,
        "fecha_limite": fecha_limite or "",
        "estado": estado,
    }


# --- Válido (knowledge/01 §2.1) ---------------------------------------------


@pytest.mark.parametrize(
    "titulo",
    [
        "Becario/a de Datos",
        "Data Analyst Junior",
        "Analista de Datos",
        "BI Analyst",
        "Power BI Developer",
        "Analytics Intern",
    ],
)
def test_un_titulo_de_practicas_de_datos_es_valido(
    titulo: str, criterios: Criterios, perfil: Perfil
) -> None:
    clasificacion = clasificar(oferta(titulo), criterios=criterios, perfil=perfil, hoy=HOY)

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert clasificacion.motivo
    assert not clasificacion.descartada


def test_un_titulo_de_practicas_con_sql_y_power_bi_es_valido(
    criterios: Criterios, perfil: Perfil
) -> None:
    """No hace falta que el título esté literalmente en la lista 2.1."""
    clasificacion = clasificar(
        oferta("Prácticas en SQL y Power BI"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert clasificacion.senales


def test_el_motivo_dice_por_que_es_valido(criterios: Criterios, perfil: Perfil) -> None:
    clasificacion = clasificar(
        oferta("Analista de Datos"), criterios=criterios, perfil=perfil, hoy=HOY
    )

    assert "Analista de Datos" in clasificacion.motivo
    assert clasificacion.titulo_coincidente == "Analista de Datos"


# --- Relacionado (knowledge/01 §2.2) ----------------------------------------


def test_un_puesto_que_no_es_de_datos_pero_pide_sql_y_power_bi_es_relacionado(
    criterios: Criterios, perfil: Perfil
) -> None:
    """§2.2: hay que justificarlo con 1-2 funciones concretas, y se citan."""
    clasificacion = clasificar(
        oferta(
            "Técnico de Mantenimiento",
            descripcion=(
                "Buscamos una persona para el equipo de mantenimiento. "
                "Requisitos: SQL y Power BI para construir dashboards de averías."
            ),
        ),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Relacionado", clasificacion.motivo
    assert "SQL" in clasificacion.motivo
    assert "Power BI" in clasificacion.motivo


def test_un_perfil_tecnico_de_datos_es_relacionado(
    criterios: Criterios, perfil: Perfil
) -> None:
    """§2.2: Data Engineer y compañía valen, con menos peso."""
    clasificacion = clasificar(
        oferta("Data Engineer"), criterios=criterios, perfil=perfil, hoy=HOY
    )

    assert clasificacion.tipo_titulo == "Relacionado", clasificacion.motivo
    assert "Data Engineer" in clasificacion.motivo


def test_un_relacionado_sin_funciones_de_datos_no_se_inventa(
    criterios: Criterios, perfil: Perfil
) -> None:
    """Un título relacionado sin funciones de datos sigue siendo Relacionado,
    pero el motivo no cita funciones que la oferta no trae."""
    clasificacion = clasificar(
        oferta("Business Analyst", descripcion="Análisis de procesos internos."),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Relacionado", clasificacion.motivo
    assert "SQL" not in clasificacion.motivo


# --- Puestos adyacentes (ampliación del objetivo de rol) --------------------
#
# El mercado junior de datos en Sevilla resultó mínimo, así que el objetivo se
# amplió a los puestos adyacentes que usan las mismas herramientas. La regla no
# cambia: sigue habiendo tres resultados y lo que no toca datos se descarta.


@pytest.mark.parametrize(
    "titulo",
    [
        "Analista BI",
        "Técnico de Datos",
        "ETL Developer",
        "Desarrollador ETL",
        "Integrador de Datos",
        "Consultor BI",
        "Analista de Business Intelligence",
    ],
)
def test_un_puesto_adyacente_de_datos_es_valido(
    titulo: str, criterios: Criterios, perfil: Perfil
) -> None:
    """Los adyacentes claros (BI, ETL, integración, técnico de datos) son Válido."""
    clasificacion = clasificar(oferta(titulo), criterios=criterios, perfil=perfil, hoy=HOY)

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert clasificacion.regla == "valido_lista"
    assert clasificacion.titulo_coincidente


def test_un_analista_funcional_que_pide_sql_es_relacionado(
    criterios: Criterios, perfil: Perfil
) -> None:
    """§2.2: no es el puesto, pero pide funciones de datos y hay que citarlas."""
    clasificacion = clasificar(
        oferta(
            "Analista Funcional",
            descripcion=(
                "Analista funcional para el área de clientes. Se pide SQL para "
                "consultar la base de datos y Power BI para los informes."
            ),
        ),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Relacionado", clasificacion.motivo
    assert "SQL" in clasificacion.motivo


def test_un_analista_de_negocio_con_power_bi_es_relacionado(
    criterios: Criterios, perfil: Perfil
) -> None:
    """El analista de negocio ya era relacionado; ahora se justifica con funciones."""
    clasificacion = clasificar(
        oferta(
            "Analista de Negocio",
            descripcion="Informes mensuales de ventas en Power BI y seguimiento de KPI.",
        ),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Relacionado", clasificacion.motivo
    assert "Power BI" in clasificacion.motivo


def test_un_puesto_tecnico_sin_datos_sigue_descartado(
    criterios: Criterios, perfil: Perfil
) -> None:
    """Ampliar la lista no puede convertir en Válido lo que no toca datos."""
    clasificacion = clasificar(
        oferta(
            "Técnico de Sistemas",
            descripcion="Administración de servidores, redes y copias de seguridad.",
        ),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Descartado", clasificacion.motivo
    assert clasificacion.descartada


# --- Descartado (knowledge/01 §2.3) -----------------------------------------


def test_un_titulo_sin_relacion_es_descartado(
    criterios: Criterios, perfil: Perfil
) -> None:
    clasificacion = clasificar(
        oferta("Camarero de sala", descripcion="Atención al cliente en barra."),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Descartado", clasificacion.motivo
    assert clasificacion.descartada
    assert "Camarero de sala" in clasificacion.motivo


def test_data_entry_se_descarta_aunque_lleve_data_en_el_titulo(
    criterios: Criterios, perfil: Perfil
) -> None:
    """§2.3: un puesto de grabación de datos no es un puesto de datos."""
    clasificacion = clasificar(
        oferta("Data Entry", descripcion="Grabación de datos en hoja de cálculo."),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Descartado", clasificacion.motivo


def test_un_puesto_comercial_se_descarta_aunque_pida_sql(
    criterios: Criterios, perfil: Perfil
) -> None:
    """§2.3: los roles puramente comerciales se descartan."""
    clasificacion = clasificar(
        oferta("Comercial", descripcion="Se valoran conocimientos de SQL."),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Descartado", clasificacion.motivo


def test_una_oferta_sin_titulo_se_descarta_diciendolo(
    criterios: Criterios, perfil: Perfil
) -> None:
    clasificacion = clasificar(
        oferta(""), criterios=criterios, perfil=perfil, hoy=HOY
    )

    assert clasificacion.tipo_titulo == "Descartado"
    assert "título" in clasificacion.motivo.lower()


# --- Estado de la fuente -----------------------------------------------------


def test_una_oferta_cerrada_en_la_fuente_se_descarta_por_su_estado(
    criterios: Criterios, perfil: Perfil
) -> None:
    """`estado = "Caducada"` descarta aunque el título sea de los válidos.

    Manfred marca 1662 de sus 1687 ofertas como `CLOSED` y no da `fecha_limite`
    en ninguna, así que sin esta regla las cerradas se colaban como Válido o
    Relacionado: el filtro no tenía con qué saber que estaban muertas.
    """
    clasificacion = clasificar(
        oferta("Data Analyst Junior", estado="Caducada"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Descartado", clasificacion.motivo
    assert clasificacion.regla == "caducada_por_estado"
    assert 'estado "Caducada"' in clasificacion.motivo
    # El resumen de descartes agrupa por la clave de la regla: tiene etiqueta.
    assert ETIQUETAS_REGLA["caducada_por_estado"]


def test_una_oferta_posiblemente_caducada_no_se_descarta_por_eso(
    criterios: Criterios, perfil: Perfil
) -> None:
    """`Posible caducada` es «no se sabe»: no descarta, decide el resto."""
    clasificacion = clasificar(
        oferta("Data Analyst Junior", estado="Posible caducada"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert clasificacion.regla == "valido_lista"


# --- Fechas ------------------------------------------------------------------


def test_una_oferta_caducada_se_descarta(criterios: Criterios, perfil: Perfil) -> None:
    clasificacion = clasificar(
        oferta("Analista de Datos", fecha_limite="2026-11-09"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Descartado", clasificacion.motivo
    assert "2026-11-09" in clasificacion.motivo


def test_una_oferta_con_fecha_limite_hoy_todavia_vale(
    criterios: Criterios, perfil: Perfil
) -> None:
    """El último día de candidatura la oferta sigue viva."""
    clasificacion = clasificar(
        oferta("Analista de Datos", fecha_limite="2026-11-10"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo


def test_una_fecha_limite_ilegible_no_descarta(criterios: Criterios, perfil: Perfil) -> None:
    """Sin dato legible no se descarta: se queda sin verificar."""
    clasificacion = clasificar(
        oferta("Analista de Datos", fecha_limite="cuando antes"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert any("fecha" in senal.lower() for senal in clasificacion.senales)


# --- Ubicación (S3 y S4) -----------------------------------------------------


def test_una_oferta_fuera_de_rango_se_marca_pero_no_se_descarta(
    criterios: Criterios, perfil: Perfil
) -> None:
    """knowledge/02 §4: la marca de distancia es información, no un descarte.

    Huelva está en el ámbito y a 60 min: se mide, se marca «Fuera de rango» y
    se queda. Descartarla era una decisión que no le toca al filtro.
    """
    clasificacion = clasificar(
        oferta("Analista de Datos", ubicacion="Aranjuez"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert not clasificacion.descartada
    assert clasificacion.marca_distancia == MARCA_FUERA_DE_RANGO
    assert clasificacion.distancia_min == 55
    assert "55 min" in clasificacion.motivo


def test_una_oferta_en_el_limite_no_se_descarta(criterios: Criterios, perfil: Perfil) -> None:
    clasificacion = clasificar(
        oferta("Analista de Datos", ubicacion="Alcalá de Henares"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert clasificacion.marca_distancia == MARCA_LIMITE
    assert clasificacion.distancia_min == 45


def test_una_oferta_de_sevilla_capital_se_mide_y_no_se_descarta(
    criterios: Criterios, perfil: Perfil
) -> None:
    clasificacion = clasificar(
        oferta("Analista de Datos", ubicacion="Sevilla"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert clasificacion.distancia_min == 20
    assert clasificacion.marca_distancia == MARCA_DENTRO


def test_una_oferta_sin_localidad_reconocible_no_se_descarta_y_lo_dice(
    criterios: Criterios, perfil: Perfil
) -> None:
    """Sin dato de distancia no se descarta: queda sin verificar y se explica."""
    clasificacion = clasificar(
        oferta("Analista de Datos", ubicacion="Narnia"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert clasificacion.distancia_min is None
    assert clasificacion.marca_distancia == MARCA_SIN_VERIFICAR
    assert "sin verificar" in clasificacion.motivo.lower()


def test_una_oferta_en_el_extranjero_no_mide_distancia(
    criterios: Criterios, perfil: Perfil
) -> None:
    clasificacion = clasificar(
        oferta("Analytics Intern", ubicacion="Lisboa", modalidad="Extranjero"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert clasificacion.distancia_min is None
    assert clasificacion.marca_distancia == MARCA_EXTRANJERO


def test_una_oferta_dentro_de_rango_lo_dice(criterios: Criterios, perfil: Perfil) -> None:
    clasificacion = clasificar(
        oferta("Analista de Datos", ubicacion="Madrid"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert clasificacion.marca_distancia == MARCA_DENTRO
    assert clasificacion.distancia_min == 20


# --- Alcance geográfico (S5) -------------------------------------------------
#
# Saber que una localidad está en Almería no es lo mismo que no saber dónde
# está: lo primero permite descartar con motivo, lo segundo no. La marca de
# distancia (Límite / Fuera de rango) se marca siempre y no descarta nunca.


def test_una_provincia_fuera_del_ambito_se_descarta_nombrandola(
    criterios: Criterios, perfil: Perfil
) -> None:
    clasificacion = clasificar(
        oferta("Analista de Datos", ubicacion="Almería"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Descartado", clasificacion.motivo
    assert clasificacion.descartada
    assert clasificacion.regla == "fuera_de_alcance"
    assert "fuera de alcance geográfico" in clasificacion.motivo
    assert "Almería" in clasificacion.motivo
    # El resumen de descartes agrupa por la clave de la regla: tiene etiqueta.
    assert ETIQUETAS_REGLA["fuera_de_alcance"]


def test_una_oferta_en_malaga_se_descarta_por_alcance_geografico(
    criterios: Criterios, perfil: Perfil
) -> None:
    """Decisión del usuario (2026-11-07): Málaga sale del ámbito por lejos.

    Antes esta prueba medía la distancia de Málaga y comprobaba que no se
    descartara, porque estaba en el ámbito. Ya no lo está: Sevilla (hay
    prospección), Huelva y Cádiz se mantienen, y Málaga se descarta por
    alcance geográfico. Que una provincia DEL ámbito salga «Fuera de rango» y
    se quede con su marca lo sigue midiendo la prueba de Huelva de arriba.
    """
    clasificacion = clasificar(
        oferta("Analista de Datos", ubicacion="Cáceres"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Descartado", clasificacion.motivo
    assert clasificacion.descartada
    assert clasificacion.regla == "fuera_de_alcance"
    assert "fuera de alcance geográfico" in clasificacion.motivo
    assert "Cáceres" in clasificacion.motivo


def test_una_provincia_del_ambito_sin_tiempo_queda_sin_verificar(
    criterios: Criterios, perfil: Perfil
) -> None:
    """Estar en el ámbito y tener minutos son dos cosas: sin minutos, no se inventa."""
    sin_cordoba = dataclasses.replace(
        criterios,
        desplazamiento_tiempos=tuple(
            zona for zona in criterios.desplazamiento_tiempos if zona.zona != "Zaragoza"
        ),
    )

    clasificacion = clasificar(
        oferta("Analista de Datos", ubicacion="Zaragoza"),
        criterios=sin_cordoba,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert not clasificacion.descartada
    assert clasificacion.distancia_min is None
    assert clasificacion.marca_distancia == MARCA_SIN_VERIFICAR


def test_una_oferta_remota_no_se_descarta_por_ubicacion(
    criterios: Criterios, perfil: Perfil
) -> None:
    """Un remoto desde Barcelona se queda: la ubicación no descarta nada."""
    clasificacion = clasificar(
        oferta("Analista de Datos", ubicacion="Barcelona", modalidad="Remoto"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert not clasificacion.descartada
    assert clasificacion.regla == "valido_lista"


def test_una_oferta_remota_de_una_provincia_fuera_del_ambito_se_queda(
    criterios: Criterios, perfil: Perfil
) -> None:
    """El remoto manda sobre el alcance: Almería en remoto no descarta."""
    clasificacion = clasificar(
        oferta("Analista de Datos", ubicacion="Almería", modalidad="Remoto"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert not clasificacion.descartada
    assert clasificacion.regla == "valido_lista"


def test_una_oferta_en_el_extranjero_no_se_descarta_por_la_localidad(
    criterios: Criterios, perfil: Perfil
) -> None:
    """En el extranjero la distancia no aplica: una provincia en el campo de
    localidad no puede descartar una oferta de verano fuera de España."""
    clasificacion = clasificar(
        oferta("Analytics Intern", ubicacion="Almería", modalidad="Extranjero"),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )

    assert clasificacion.tipo_titulo == "Válido", clasificacion.motivo
    assert not clasificacion.descartada
    assert clasificacion.marca_distancia == MARCA_EXTRANJERO


def test_el_alcance_geografico_es_determinista(criterios: Criterios, perfil: Perfil) -> None:
    """La misma oferta dos veces: misma clasificación, misma regla y mismo motivo."""
    ejemplo = oferta("Analista de Datos", ubicacion="Roquetas de Mar, Almería")

    primera = clasificar(ejemplo, criterios=criterios, perfil=perfil, hoy=HOY)
    segunda = clasificar(ejemplo, criterios=criterios, perfil=perfil, hoy=HOY)

    assert primera == segunda
    assert primera.regla == "fuera_de_alcance"
    assert primera.motivo == segunda.motivo


# --- Determinismo ------------------------------------------------------------


def test_la_misma_oferta_dos_veces_da_la_misma_clasificacion_y_el_mismo_motivo(
    criterios: Criterios, perfil: Perfil
) -> None:
    ejemplo = oferta(
        "Técnico de Mantenimiento",
        descripcion="Requisitos: SQL y Power BI para dashboards.",
        ubicacion="Dos Hermanas, Sevilla",
    )

    primera = clasificar(ejemplo, criterios=criterios, perfil=perfil, hoy=HOY)
    segunda = clasificar(ejemplo, criterios=criterios, perfil=perfil, hoy=HOY)

    assert primera == segunda
    assert isinstance(primera, Clasificacion)
    assert primera.motivo == segunda.motivo


def test_el_filtro_no_modifica_la_oferta(criterios: Criterios, perfil: Perfil) -> None:
    """El texto de la oferta es dato: el filtro lo lee, no lo toca."""
    ejemplo = oferta("Analista de Datos")
    copia = dict(ejemplo)

    clasificar(ejemplo, criterios=criterios, perfil=perfil, hoy=HOY)

    assert ejemplo == copia


# --- Nivel de la oferta (S2) -------------------------------------------------


@pytest.mark.parametrize(
    ("titulo", "nivel"),
    [
        ("Data Analyst Junior", "junior"),
        ("Becario de Datos", "becario"),
        ("Beca de datos", "becario"),
        ("Prácticas en SQL y Power BI", "practicas"),
        ("Practicas de datos", "practicas"),
        ("Analytics Intern", "trainee"),
        ("Internship de datos", "trainee"),
        ("Trainee de BI", "trainee"),
        ("Graduate Data Programme", "trainee"),
    ],
)
def test_el_nivel_se_lee_del_titulo(titulo: str, nivel: str) -> None:
    """S2: el nivel sale del título y de nada más."""
    assert nivel_de_titulo(titulo) == nivel


def test_un_titulo_sin_marcador_de_nivel_no_tiene_nivel() -> None:
    """Sin palabra de nivel no se inventa uno: queda `None`."""
    assert nivel_de_titulo("Analista de Datos") is None


def test_el_nivel_no_casa_dentro_de_otra_palabra() -> None:
    """«Intern» no está dentro de «International»: se compara palabra a palabra."""
    assert nivel_de_titulo("International Business Analyst") is None


def test_becario_gana_a_junior_porque_es_el_contrato_mas_especifico() -> None:
    """Un título que dice las dos cosas es una beca, no un junior."""
    assert nivel_de_titulo("Becario junior de datos") == "becario"


def test_el_nivel_se_lee_igual_en_mayusculas_sin_tildes_y_en_plural() -> None:
    assert nivel_de_titulo("PRACTICAS DE DATOS") == "practicas"
    assert nivel_de_titulo("Prácticas de datos") == "practicas"
    assert nivel_de_titulo("Becas de datos") == "becario"


def test_el_nivel_no_cambia_la_clasificacion_de_rol(
    criterios: Criterios, perfil: Perfil
) -> None:
    """S2: una oferta puede ser de datos y de prácticas a la vez."""
    clasificacion = clasificar(
        oferta("Becario/a de Datos"), criterios=criterios, perfil=perfil, hoy=HOY
    )

    assert clasificacion.tipo_titulo == "Válido"
    assert nivel_de_titulo("Becario/a de Datos") == "becario"


# --- Nivel: lo que el título dice y lo que no -------------------------------


def test_el_femenino_y_el_singular_del_nivel_cuentan() -> None:
    """«Becaria» y «práctica» son el mismo nivel que «becario» y «prácticas»."""
    assert nivel_de_titulo("Becaria de datos") == "becario"
    assert nivel_de_titulo("Práctica en análisis de datos") == "practicas"


def test_buenas_practicas_no_es_un_nivel() -> None:
    """«Developer con buenas prácticas» es una oferta de desarrollo, no una beca.

    Medido sobre la base real: dos de las cuatro ofertas marcadas como
    `practicas` venían de esa frase.
    """
    assert nivel_de_titulo("Developer con buenas prácticas") is None
    assert nivel_de_titulo("Senior Developer con Buenas Prácticas") is None


def test_una_oferta_de_budapest_se_descarta_por_alcance_geografico(
    criterios: Criterios, perfil: Perfil
) -> None:
    """S2: fuera de España descarta aunque la tabla de tiempos no la traiga.

    «Budapest» no tiene minutos porque está a 2.500 km, no porque falte el dato.
    Sin `localidades_fuera_de_alcance` la oferta salía «Válido» con la distancia
    sin verificar: así pasaron 4 de 4 válidas el 2026-11-11. La primera mitad de
    la prueba fija ese «antes» para que no vuelva.
    """
    sin_lista = dataclasses.replace(criterios, desplazamiento_fuera_de_alcance=())
    de_budapest = oferta(
        "Data Analyst Quality Management Specialist", ubicacion="Budapest"
    )

    antes = clasificar(de_budapest, criterios=sin_lista, perfil=perfil)
    assert antes.tipo_titulo == "Válido", antes.motivo

    clasificacion = clasificar(de_budapest, criterios=criterios, perfil=perfil)

    assert clasificacion.tipo_titulo == "Descartado", clasificacion.motivo
    assert clasificacion.descartada
    assert clasificacion.regla == "fuera_de_alcance"
    assert "fuera de alcance geográfico" in clasificacion.motivo
    assert "Budapest" in clasificacion.motivo


def test_una_oferta_remota_del_extranjero_no_se_descarta_por_ubicacion(
    criterios: Criterios, perfil: Perfil
) -> None:
    """La exención del alcance sigue en pie: remoto y extranjero no se descartan."""
    remota = oferta("Data Analyst", ubicacion="London", modalidad="Remoto")

    clasificacion = clasificar(remota, criterios=criterios, perfil=perfil)

    assert clasificacion.regla != "fuera_de_alcance", clasificacion.motivo


@pytest.mark.parametrize(
    ("titulo", "nivel"),
    [
        ("Apprentice Business Analyst", "trainee"),
        ("Aprendiz de Datos", "practicas"),
        ("FP Dual Analítica BI", "practicas"),
    ],
)
def test_nuevos_marcadores_de_practicas_y_aprendiz(
    titulo: str, nivel: str, criterios: Criterios, perfil: Perfil
) -> None:
    """Reconoce aprendiz, apprentice y FP dual como prácticas/trainee en nivel y clasificación."""
    assert nivel_de_titulo(titulo) == nivel
    clasificacion = clasificar(oferta(titulo), criterios=criterios, perfil=perfil, hoy=HOY)
    assert not clasificacion.descartada


def test_cumple_primer_empleo_acepta_extranjero_y_rechaza_phd_o_buenas_practicas() -> None:
    """La puerta de entrada admite verano en Extranjero y evita PhD o 'buenas prácticas'."""
    from opus_auspex.ofertas.filtro import cumple_primer_empleo_sevilla_o_remoto

    ok_ext, motivo_ext = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Data Analyst Intern", "ciudad": "Stockholm", "modalidad": "Extranjero"}
    )
    assert ok_ext is True
    assert "Extranjero" in motivo_ext

    ok_app, _ = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Apprentice Business Analyst", "ciudad": "Sevilla", "modalidad": "Híbrido"}
    )
    assert ok_app is True

    ok_phd, _ = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Applied Scientist Internship - PhD", "ciudad": "Sevilla", "modalidad": "Remoto"}
    )
    assert ok_phd is False

    ok_bp, _ = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Python Developer con buenas prácticas", "ciudad": "Sevilla", "modalidad": "Híbrido"}
    )
    assert ok_bp is False


def test_multisede_con_sevilla_y_funcion_bi_no_se_descartan(
    criterios: Criterios, perfil: Perfil
) -> None:
    """Una oferta con varias ciudades que incluye Sevilla o menciona 'BI' pasa el filtro."""
    multisede = clasificar(
        oferta(
            "Prácticas Data & Analytics",
            ubicacion="A Coruna, Spain; Madrid, Spain; Sevilla, Spain",
            modalidad="",
        ),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )
    assert not multisede.descartada, multisede.motivo
    assert multisede.distancia_min == 20

    con_bi = clasificar(
        oferta(
            "Tech Program - Prácticas Consultoría",
            descripcion="Stack y palabras clave: BI, Excel, GovTech.",
            ubicacion="Sevilla, Spain",
            modalidad="",
        ),
        criterios=criterios,
        perfil=perfil,
        hoy=HOY,
    )
    assert con_bi.tipo_titulo == "Relacionado", con_bi.motivo
    assert "BI" in con_bi.motivo


def test_cumple_primer_empleo_detecta_remoto_en_titulo_sin_modalidad() -> None:
    """Si modalidad viene vacía pero el título indica Remote, cuenta como 100% Remoto."""
    from opus_auspex.ofertas.filtro import cumple_primer_empleo_sevilla_o_remoto

    ok, motivo = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Junior Data Analyst (Remote)", "ciudad": "Spain", "modalidad": ""}
    )
    assert ok is True
    assert "Remoto" in motivo
