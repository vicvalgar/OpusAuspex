"""Pruebas del adaptador de Lever (S4, T4).

Todo con `respx`: ninguna prueba toca la red real. El fixture
`tests/fixtures/lever_postings.json` reproduce la forma real de
`https://api.lever.co/v0/postings/<token>?mode=json`: una **lista** de
publicaciones, cada una con `id`, `text`, `hostedUrl`, `categories.location`,
`categories.commitment`, `createdAt` (milisegundos desde la época) y
`descriptionPlain`. El tablón y la empresa son **ficticios a propósito**: lo que
se prueba es la forma de la respuesta, y rellenar el fixture con ofertas de una
empresa real sería fabricar datos. Las dos últimas entradas son copias de las
anteriores a las que se les ha quitado un campo (la URL y el título), para
probar el descarte.

Igual que Greenhouse, el adaptador es de **una empresa**: el `token` del tablón
lo pone quien llama y la URL se construye desde él, así que el token no puede
traer un host.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.tools.fuentes import ErrorFuente, descubrir
from opus_auspex.tools.fuentes import lever

#: Tablón ficticio: el token es un identificador, no un dominio.
TOKEN = "ejemplo"
URL_TABLON = f"https://api.lever.co/v0/postings/{TOKEN}?mode=json"

#: Respuesta real recortada: dos publicaciones completas y dos copias sin URL y
#: sin título.
RUTA_FIXTURE = Path(__file__).parent / "fixtures" / "lever_postings.json"


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


@pytest.fixture()
def datos() -> list[dict]:
    return json.loads(RUTA_FIXTURE.read_text(encoding="utf-8"))


def test_lever_normaliza_las_ofertas(politica: Politica, datos: list[dict]) -> None:
    """Los campos reales de la API se mapean a la forma que espera la ingesta."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=datos))

        ofertas = lever.run(
            politica=politica,
            token=TOKEN,
            empresa="Empresa de ejemplo",
            esperar=lambda _segundos: None,
        )

    assert [oferta["titulo"] for oferta in ofertas] == [
        "Analista de datos junior",
        "Prácticas de Business Intelligence",
    ]

    analista = ofertas[0]
    assert analista["empresa"] == "Empresa de ejemplo"
    assert analista["ubicacion"] == "Sevilla"
    assert analista["url"] == (
        "https://jobs.lever.co/ejemplo/3f2a1b4c-5d6e-4f70-8a9b-1c2d3e4f5a6b"
    )
    # `createdAt` viene en milisegundos: se convierte a fecha ISO, que es lo que
    # entiende `leer_fecha`, en vez de dejar un número ilegible.
    assert analista["fecha_publicacion"] == "2026-11-06"
    assert analista["fuente"] == "lever"
    assert "SQL y Power BI" in analista["descripcion"]
    assert analista["salario_texto"] == ""


def test_lever_deja_la_primera_ubicacion_y_anota_las_demas(
    politica: Politica, datos: list[dict]
) -> None:
    """`categories.allLocations` puede traer varias sedes: no se tiran."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=datos))

        ofertas = lever.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    por_titulo = {oferta["titulo"]: oferta for oferta in ofertas}
    assert por_titulo["Analista de datos junior"]["ubicaciones_adicionales"] == ""
    assert (
        por_titulo["Prácticas de Business Intelligence"]["ubicacion"] == "Madrid"
    )
    assert (
        por_titulo["Prácticas de Business Intelligence"]["ubicaciones_adicionales"]
        == "Barcelona"
    )


def test_lever_no_inventa_la_modalidad_ni_la_empresa(
    politica: Politica, datos: list[dict]
) -> None:
    """`categories.commitment` es jornada, no modalidad: no se usa como tal.

    El tablón no dice si la oferta es presencial, híbrida o remota, y el nombre
    de la empresa no viene en la respuesta: los dos datos van vacíos («no se
    sabe») en vez de deducirlos de la jornada o del token.
    """
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=datos))

        ofertas = lever.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    assert all(oferta["modalidad"] == "" for oferta in ofertas)
    assert all(oferta["empresa"] == "" for oferta in ofertas)


def test_lever_descarta_las_ofertas_sin_url_o_sin_titulo(
    politica: Politica, datos: list[dict]
) -> None:
    """Sin URL o sin título no hay oferta: se descarta y se cuenta.

    El fixture trae cuatro entradas: dos publicaciones completas y dos copias a
    las que les falta la URL o el título. Quedan dos, así que el descarte se
    comprueba contando.
    """
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=datos))

        ofertas = lever.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    assert len(ofertas) == 2
    assert len(datos) - len(ofertas) == 2
    assert all(oferta["url"] and oferta["titulo"] for oferta in ofertas)


def test_lever_con_un_tablon_vacio_no_lanza_y_no_devuelve_ofertas(
    politica: Politica,
) -> None:
    """Una empresa sin vacantes responde `[]`: es normal, no es un error."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=[]))

        ofertas = lever.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    assert ofertas == []


def test_lever_con_entradas_mal_formadas_no_lanza_y_las_salta(
    politica: Politica,
) -> None:
    """Entradas que no son publicaciones se saltan: no tiran el tablón entero."""
    cuerpo = [
        "no es un objeto",
        42,
        {"id": "a", "text": None, "hostedUrl": "https://x.example/1"},
        {"id": "b", "text": "Sin URL", "hostedUrl": 12},
        {"id": "c", "text": "Buena", "hostedUrl": "https://x.example/3"},
    ]

    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=cuerpo))

        ofertas = lever.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    assert [oferta["titulo"] for oferta in ofertas] == ["Buena"]


def test_lever_lee_la_ubicacion_aunque_las_categorias_no_sean_un_objeto(
    politica: Politica,
) -> None:
    """Mapeo defensivo: sin `categories` legibles la ubicación queda vacía."""
    cuerpo = [
        {
            "id": "a",
            "text": "Analista",
            "hostedUrl": "https://x.example/1",
            "categories": "Sevilla",
        }
    ]

    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=cuerpo))

        ofertas = lever.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    assert ofertas[0]["ubicacion"] == ""
    assert ofertas[0]["ubicaciones_adicionales"] == ""


def test_lever_construye_la_url_desde_el_token(
    politica: Politica, datos: list[dict]
) -> None:
    """La petición va al host del API, al tablón del token y con `mode=json`."""
    with respx.mock(assert_all_called=False) as router:
        ruta = router.get(URL_TABLON).mock(
            return_value=httpx.Response(200, json=datos)
        )

        lever.run(politica=politica, token=TOKEN, esperar=lambda _segundos: None)

        # Las aserciones van dentro del `with`: al salir, respx limpia las
        # llamadas registradas.
        assert len(router.calls) == 1
        assert len(ruta.calls) == 1
        peticion = ruta.calls[0].request
        assert str(peticion.url) == URL_TABLON
        assert peticion.url.params["mode"] == "json"
        # El User-Agent es el del proyecto: la fuente no se disfraza.
        assert peticion.headers["user-agent"] == politica.user_agent


@pytest.mark.parametrize(
    "token",
    [
        "ejemplo/../otro",
        "ejemplo:8080",
        "evil.example.com",
        "ejemplo?mode=json",
        "ejemplo con espacio",
        "ejemplo#frag",
    ],
)
def test_lever_rechaza_un_token_que_no_es_un_identificador(
    politica: Politica, token: str
) -> None:
    """El token no puede cambiar el host ni la ruta: si lo intenta, no se pide."""
    with respx.mock(assert_all_called=False) as router:
        # Una ruta que casa con cualquier petición: si el adaptador pidiera algo,
        # quedaría registrado aquí y la prueba fallaría.
        cualquiera = router.route().mock(return_value=httpx.Response(200, json=[]))

        with pytest.raises(ErrorFuente, match="token"):
            lever.run(politica=politica, token=token, esperar=lambda _segundos: None)

        assert not cualquiera.called


def test_lever_sin_token_lanza_error_fuente_sin_pedir_nada(
    politica: Politica,
) -> None:
    """Sin token no hay tablón que leer: se dice, no se pide una URL rota."""
    with respx.mock(assert_all_called=False) as router:
        cualquiera = router.route().mock(return_value=httpx.Response(200, json=[]))

        with pytest.raises(ErrorFuente, match="token"):
            lever.run(politica=politica, esperar=lambda _segundos: None)

        assert not cualquiera.called


def test_lever_con_forma_inesperada_lanza_error_fuente(
    politica: Politica,
) -> None:
    """Si la respuesta no es una lista de publicaciones, se dice."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(
            return_value=httpx.Response(200, json={"postings": []})
        )

        with pytest.raises(ErrorFuente, match="lever"):
            lever.run(politica=politica, token=TOKEN, esperar=lambda _segundos: None)


def test_lever_con_un_estado_de_error_lanza_error_fuente(
    politica: Politica,
) -> None:
    """Un token que no existe responde 404: se dice, no se devuelve vacío."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(404))

        with pytest.raises(ErrorFuente, match="lever"):
            lever.run(politica=politica, token=TOKEN, esperar=lambda _segundos: None)


def test_lever_filtra_por_palabras_y_ubicacion(
    politica: Politica, datos: list[dict]
) -> None:
    """`palabras` casa por cualquiera de los términos y `ubicacion` por ciudad."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=datos))

        por_palabra = lever.run(
            politica=politica,
            token=TOKEN,
            palabras=["business intelligence"],
            esperar=lambda _segundos: None,
        )
        por_ubicacion = lever.run(
            politica=politica,
            token=TOKEN,
            ubicacion="sevilla",
            esperar=lambda _segundos: None,
        )

    assert [oferta["titulo"] for oferta in por_palabra] == [
        "Prácticas de Business Intelligence"
    ]
    assert [oferta["titulo"] for oferta in por_ubicacion] == [
        "Analista de datos junior"
    ]


def test_el_registro_descubre_lever() -> None:
    registro = descubrir()

    assert "lever" in registro
    spec = registro["lever"]
    assert spec.modo == "json"
    assert "api.lever.co" in spec.dominios
    assert callable(spec.run)
    # El tablón es público y no pide atribución en config/fuentes.yaml.
    assert not spec.atribucion.obligatoria
