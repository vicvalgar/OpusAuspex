"""Pruebas del registro de fuentes y del adaptador de Manfred (S8).

Todo con `respx`: ninguna prueba toca la red real. El JSON de fixture reproduce
la forma real de la API confirmada el 2026-11-06 (`position`, `company.name`,
`locations`, `id`+`slug`, `updatedAt`, `highlights`, `salaryFrom`/`salaryTo`).
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.tools.fuentes import (
    Atribucion,
    ErrorFuente,
    ErrorRegistroFuente,
    FuenteSpec,
    buscar_en_fuente,
    descubrir,
)
from opus_auspex.tools.fuentes import manfred

URL_OFERTAS = "https://www.getmanfred.com/api/v2/public/offers"

#: Tres ofertas: una completa, una sin `slug` (no se puede construir la URL) y
#: una sin `position` (no hay título). Solo la primera sobrevive.
OFERTAS = [
    {
        "id": 8522,
        "slug": "acme-practicas-datos",
        "position": "Prácticas de datos",
        "company": {"name": "Acme"},
        "locations": ["Sevilla, España"],
        "updatedAt": "2026-11-01T10:00:00.000Z",
        "highlights": ["SQL", "Power BI"],
        "salaryFrom": 900,
        "salaryTo": 1000,
        "currency": "€",
    },
    {
        "id": 3,
        "position": "Oferta sin slug ni URL",
        "company": {"name": "Beta"},
        "locations": ["Madrid, España"],
    },
    {
        "id": 4,
        "slug": "sin-titulo",
        "company": {"name": "Gamma"},
        "locations": [],
    },
]


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


def _spec(fuente_id: str) -> FuenteSpec:
    """SPEC mínimo válido, para probar el registro sin crear archivos."""
    return FuenteSpec(
        id=fuente_id,
        etiqueta="Fuente falsa",
        modo="json",
        dominios=("example.com",),
        atribucion=Atribucion(
            nombre="Fuente falsa", url="https://example.com", obligatoria=False
        ),
        run=lambda **_kwargs: [],
    )


def test_el_registro_descubre_la_fuente_manfred() -> None:
    registro = descubrir()

    assert "manfred" in registro
    spec = registro["manfred"]
    assert spec.modo == "json"
    assert "getmanfred.com" in spec.dominios
    assert spec.atribucion.nombre == "Manfred"
    assert callable(spec.run)


def test_el_registro_rechaza_un_id_repetido() -> None:
    modulos = [
        SimpleNamespace(SPEC=_spec("repetida")),
        SimpleNamespace(SPEC=_spec("repetida")),
    ]

    with pytest.raises(ErrorRegistroFuente, match="repetida"):
        descubrir(modulos)


def test_un_modulo_sin_spec_es_un_error_de_registro() -> None:
    with pytest.raises(ErrorRegistroFuente, match="SPEC"):
        descubrir([SimpleNamespace(__name__="sin_spec")])


def test_manfred_normaliza_y_descarta_las_ofertas_sin_url_o_sin_titulo(
    politica: Politica,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        ruta = router.get(URL_OFERTAS).mock(
            return_value=httpx.Response(200, json=OFERTAS)
        )

        ofertas = manfred.run(politica=politica, esperar=lambda _segundos: None)

    assert [oferta["titulo"] for oferta in ofertas] == ["Prácticas de datos"]
    oferta = ofertas[0]
    assert oferta["empresa"] == "Acme"
    assert oferta["ubicacion"] == "Sevilla, España"
    assert oferta["url"] == (
        "https://www.getmanfred.com/ofertas-empleo/8522/acme-practicas-datos"
    )
    assert oferta["fecha_publicacion"] == "2026-11-01T10:00:00.000Z"
    assert oferta["descripcion"] == "SQL, Power BI"
    assert oferta["salario_texto"] == "900 - 1000 €"
    assert oferta["fuente"] == "manfred"

    # `lang=ES` es obligatorio: sin él la API responde 400. Y el UA es el propio.
    peticion = ruta.calls[0].request
    assert peticion.url.params["lang"] == "ES"
    assert peticion.headers["user-agent"] == politica.user_agent


def test_manfred_con_http_500_lanza_error_fuente_nombrando_la_fuente(
    politica: Politica,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(return_value=httpx.Response(500))

        with pytest.raises(ErrorFuente, match="manfred"):
            manfred.run(politica=politica, esperar=lambda _segundos: None)


def test_manfred_con_una_forma_inesperada_lanza_error_fuente(
    politica: Politica,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(
            return_value=httpx.Response(200, json={"algo": "que no es una lista"})
        )

        with pytest.raises(ErrorFuente, match="manfred"):
            manfred.run(politica=politica, esperar=lambda _segundos: None)


def test_buscar_en_fuente_filtra_por_palabras_y_ubicacion(
    politica: Politica,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(
            return_value=httpx.Response(200, json=OFERTAS)
        )

        ofertas = buscar_en_fuente(
            "manfred",
            ["power bi"],
            "sevilla",
            politica=politica,
            esperar=lambda _segundos: None,
        )

    assert [oferta["titulo"] for oferta in ofertas] == ["Prácticas de datos"]


def test_buscar_en_fuente_desconocida_lanza_error_fuente(
    politica: Politica,
) -> None:
    with pytest.raises(ErrorFuente, match="no-existe"):
        buscar_en_fuente("no-existe", politica=politica)


# --- Modalidad y ubicación: lo que el track A necesita para el gate ---------

#: Ofertas con `remotePercentage` y `locations` **como los devuelve la API**,
#: confirmado el 2026-11-06 sobre las 1687 ofertas del listado:
#:
#: - `remotePercentage` es siempre un entero de 0 a 100 (nunca `null` en esa
#:   comprobación, pero se cubre el caso porque la API puede cambiarlo).
#: - `locations` es siempre una lista de cadenas con la forma "Ciudad, País".
#:   Puede venir vacía (955 de las 1687) y 44 ofertas traen más de una.
OFERTAS_CON_MODALIDAD = [
    {
        "id": 1,
        "slug": "presencial-sevilla",
        "position": "Presencial en Sevilla",
        "company": {"name": "Acme"},
        "locations": ["Sevilla, España"],
        "remotePercentage": 0,
    },
    {
        "id": 2,
        "slug": "remoto-total",
        "position": "Remoto total",
        "company": {"name": "Beta"},
        "locations": ["Madrid, España"],
        "remotePercentage": 100,
    },
    {
        "id": 3,
        "slug": "hibrido-dos-dias",
        "position": "Híbrido dos días",
        "company": {"name": "Gamma"},
        "locations": ["Valencia, España", "Madrid, España"],
        "remotePercentage": 50,
    },
    {
        "id": 4,
        "slug": "sin-modalidad",
        "position": "Sin modalidad",
        "company": {"name": "Delta"},
        "locations": [],
        "remotePercentage": None,
    },
]


def test_manfred_mapea_remote_percentage_a_la_modalidad_canonica(
    politica: Politica,
) -> None:
    """0, 100 e intermedio dan los valores canónicos de `ofertas.modalidad`.

    `null` (o la clave ausente) es «no se sabe»: la modalidad queda vacía para
    que `carga_desplazamiento` no puntúe, en vez de inventar un valor neutro.
    """
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(
            return_value=httpx.Response(200, json=OFERTAS_CON_MODALIDAD)
        )

        ofertas = manfred.run(politica=politica, esperar=lambda _segundos: None)

    modalidades = {oferta["titulo"]: oferta["modalidad"] for oferta in ofertas}
    assert modalidades == {
        "Presencial en Sevilla": "Presencial",
        "Remoto total": "Remoto",
        "Híbrido dos días": "Híbrido",
        "Sin modalidad": "",
    }


def test_manfred_deja_la_primera_ubicacion_y_anota_las_demas(
    politica: Politica,
) -> None:
    """`locations` se lee como texto legible; con varias, la primera manda."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(
            return_value=httpx.Response(200, json=OFERTAS_CON_MODALIDAD)
        )

        ofertas = manfred.run(politica=politica, esperar=lambda _segundos: None)

    por_titulo = {oferta["titulo"]: oferta for oferta in ofertas}
    assert por_titulo["Presencial en Sevilla"]["ubicacion"] == "Sevilla, España"
    assert por_titulo["Presencial en Sevilla"]["ubicaciones_adicionales"] == ""
    # Con varias ubicaciones se queda la primera y las demás no se pierden.
    assert por_titulo["Híbrido dos días"]["ubicacion"] == "Valencia, España"
    assert (
        por_titulo["Híbrido dos días"]["ubicaciones_adicionales"]
        == "Madrid, España"
    )
    # Sin ubicaciones no se inventa ninguna.
    assert por_titulo["Sin modalidad"]["ubicacion"] == ""
    assert por_titulo["Sin modalidad"]["ubicaciones_adicionales"] == ""


def test_manfred_mapea_status_a_la_columna_estado(politica: Politica) -> None:
    """`ACTIVE` → Activa, `CLOSED` → Caducada y lo demás → Posible caducada.

    Las cerradas **no se descartan** en el adaptador: se marcan. Descartarlas
    aquí escondería el dato y la aceptación mediría sobre una lista que ya nadie
    puede auditar; marcadas, deciden el filtro y la persona.
    """
    ofertas_brutas = [
        {
            "id": 1,
            "slug": "abierta",
            "position": "Oferta abierta",
            "company": {"name": "Acme"},
            "status": "ACTIVE",
        },
        {
            "id": 2,
            "slug": "cerrada",
            "position": "Oferta cerrada",
            "company": {"name": "Beta"},
            "status": "CLOSED",
        },
        {
            "id": 3,
            "slug": "rara",
            "position": "Oferta con estado raro",
            "company": {"name": "Gamma"},
            "status": "PAUSED",
        },
        {
            "id": 4,
            "slug": "sin-estado",
            "position": "Oferta sin estado",
            "company": {"name": "Delta"},
        },
    ]

    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(
            return_value=httpx.Response(200, json=ofertas_brutas)
        )

        ofertas = manfred.run(politica=politica, esperar=lambda _segundos: None)

    assert {oferta["titulo"]: oferta["estado"] for oferta in ofertas} == {
        "Oferta abierta": "Activa",
        "Oferta cerrada": "Caducada",
        "Oferta con estado raro": "Posible caducada",
        # Sin `status` tampoco se inventa que sigue viva.
        "Oferta sin estado": "Posible caducada",
    }
    # Ninguna se descarta: las cuatro llegan a la ingesta.
    assert len(ofertas) == 4


def test_manfred_entiende_una_ubicacion_con_objeto(politica: Politica) -> None:
    """Mapeo defensivo: si `locations` pasa a traer objetos, se lee igual.

    La API confirmada devuelve cadenas; esto solo evita que un cambio de forma
    deje la ubicación vacía sin que nadie se entere.
    """
    ofertas_brutas = [
        {
            "id": 9,
            "slug": "analista-datos",
            "position": "Analista de datos",
            "company": {"name": "Acme"},
            "locations": [
                {"city": "Sevilla", "province": "Sevilla", "country": "España"}
            ],
            "remotePercentage": 20,
        }
    ]

    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(
            return_value=httpx.Response(200, json=ofertas_brutas)
        )

        ofertas = manfred.run(politica=politica, esperar=lambda _segundos: None)

    assert ofertas[0]["ubicacion"] == "Sevilla, España"
    assert ofertas[0]["modalidad"] == "Híbrido"
