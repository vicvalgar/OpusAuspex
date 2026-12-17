"""Pruebas del adaptador de Greenhouse (S4, T4).

Todo con `respx`: ninguna prueba toca la red real. El fixture
`tests/fixtures/greenhouse_tablon.json` reproduce la forma real de
`https://boards-api.greenhouse.io/v1/boards/<token>/jobs`: un objeto con `jobs`
y `meta`, y cada oferta con `id`, `title`, `absolute_url`, `location.name` y
`updated_at`. El tablón y la empresa son **ficticios a propósito**: lo que se
prueba es la forma de la respuesta, y rellenar el fixture con ofertas de una
empresa real sería fabricar datos. Las dos últimas entradas son copias de las
anteriores a las que se les ha quitado un campo (la URL y el título), para
probar el descarte.

El adaptador es de **una empresa**, no de un tablón general: el `token` del
tablón lo pone quien llama (la segunda mitad de S4, que lo descubre en la web de
la empresa), y la URL se construye desde ese token. Por eso la prueba de que no
se acepta un host arbitrario es central: el token no puede traer ni `/`, ni `:`,
ni un punto.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.tools.fuentes import ErrorFuente, descubrir
from opus_auspex.tools.fuentes import greenhouse

#: Tablón ficticio: el token es un identificador, no un dominio.
TOKEN = "ejemplo"
URL_TABLON = f"https://boards-api.greenhouse.io/v1/boards/{TOKEN}/jobs"

#: Respuesta real recortada: dos ofertas completas y dos copias sin URL y sin
#: título.
RUTA_FIXTURE = Path(__file__).parent / "fixtures" / "greenhouse_tablon.json"


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


@pytest.fixture()
def datos() -> dict:
    return json.loads(RUTA_FIXTURE.read_text(encoding="utf-8"))


def test_greenhouse_normaliza_las_ofertas(politica: Politica, datos: dict) -> None:
    """Los campos reales de la API se mapean a la forma que espera la ingesta."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=datos))

        ofertas = greenhouse.run(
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
    assert analista["ubicacion"] == "Sevilla, Spain"
    assert analista["url"] == "https://boards.greenhouse.io/ejemplo/jobs/4001234"
    assert analista["fecha_publicacion"] == "2026-11-04T09:12:33-05:00"
    assert analista["fuente"] == "greenhouse"
    # El listado del tablón no trae `content`: la descripción llega vacía y no
    # se rellena con el título ni con la ubicación.
    assert analista["descripcion"] == ""
    assert analista["salario_texto"] == ""


def test_greenhouse_no_inventa_la_modalidad_ni_la_empresa(
    politica: Politica, datos: dict
) -> None:
    """Sin campo de modalidad y sin empresa declarada, los dos datos van vacíos.

    El tablón no dice si la oferta es presencial, híbrida o remota, y el nombre
    de la empresa no está en la respuesta: se deja vacío («no se sabe») en vez
    de deducirlo de la ubicación o del token.
    """
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=datos))

        ofertas = greenhouse.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    assert all(oferta["modalidad"] == "" for oferta in ofertas)
    assert all(oferta["empresa"] == "" for oferta in ofertas)


def test_greenhouse_descarta_las_ofertas_sin_url_o_sin_titulo(
    politica: Politica, datos: dict
) -> None:
    """Sin URL o sin título no hay oferta: se descarta y se cuenta.

    El fixture trae cuatro entradas: dos ofertas completas y dos copias a las
    que les falta la URL o el título. Quedan dos, así que el descarte se
    comprueba contando.
    """
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=datos))

        ofertas = greenhouse.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    assert len(ofertas) == 2
    assert len(datos["jobs"]) - len(ofertas) == 2
    assert all(oferta["url"] and oferta["titulo"] for oferta in ofertas)


def test_greenhouse_con_un_tablon_vacio_no_lanza_y_no_devuelve_ofertas(
    politica: Politica,
) -> None:
    """Una empresa sin vacantes responde `jobs: []`: es normal, no es un error."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(
            return_value=httpx.Response(200, json={"jobs": [], "meta": {"total": 0}})
        )

        ofertas = greenhouse.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    assert ofertas == []


def test_greenhouse_con_entradas_mal_formadas_no_lanza_y_las_salta(
    politica: Politica,
) -> None:
    """Entradas que no son ofertas se saltan: no tiran el tablón entero.

    Un elemento que no es un objeto, un título que no es texto y una URL
    numérica no son ofertas legibles. Se descartan sin lanzar, porque una
    entrada mala no debe dejar sin ofertas a la empresa entera.
    """
    cuerpo = {
        "jobs": [
            "no es un objeto",
            42,
            {"id": 1, "title": None, "absolute_url": "https://x.example/1"},
            {"id": 2, "title": "Sin URL", "absolute_url": 12},
            {"id": 3, "title": "Buena", "absolute_url": "https://x.example/3"},
        ],
        "meta": {"total": 5},
    }

    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=cuerpo))

        ofertas = greenhouse.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    assert [oferta["titulo"] for oferta in ofertas] == ["Buena"]


def test_greenhouse_lee_la_ubicacion_aunque_llegue_como_texto(
    politica: Politica,
) -> None:
    """Mapeo defensivo: `location.name` es un objeto, pero un texto se lee igual.

    La API confirmada devuelve `{"name": ...}`; esto solo evita que un cambio de
    forma deje la ubicación vacía sin que nadie se entere.
    """
    cuerpo = {
        "jobs": [
            {
                "id": 1,
                "title": "Analista",
                "absolute_url": "https://x.example/1",
                "location": "Sevilla, Spain",
            }
        ]
    }

    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=cuerpo))

        ofertas = greenhouse.run(
            politica=politica, token=TOKEN, esperar=lambda _segundos: None
        )

    assert ofertas[0]["ubicacion"] == "Sevilla, Spain"


def test_greenhouse_construye_la_url_desde_el_token(
    politica: Politica, datos: dict
) -> None:
    """La petición va al host del API y al tablón del token, y a ningún otro."""
    with respx.mock(assert_all_called=False) as router:
        ruta = router.get(URL_TABLON).mock(
            return_value=httpx.Response(200, json=datos)
        )

        greenhouse.run(politica=politica, token=TOKEN, esperar=lambda _segundos: None)

        # Las aserciones van dentro del `with`: al salir, respx limpia las
        # llamadas registradas.
        assert len(router.calls) == 1
        assert len(ruta.calls) == 1
        peticion = ruta.calls[0].request
        assert str(peticion.url) == URL_TABLON
        # El User-Agent es el del proyecto: la fuente no se disfraza.
        assert peticion.headers["user-agent"] == politica.user_agent


@pytest.mark.parametrize(
    "token",
    [
        "ejemplo/../otro",
        "ejemplo:8080",
        "evil.example.com",
        "ejemplo?x=1",
        "ejemplo con espacio",
        "ejemplo#frag",
    ],
)
def test_greenhouse_rechaza_un_token_que_no_es_un_identificador(
    politica: Politica, token: str
) -> None:
    """El token no puede cambiar el host ni la ruta: si lo intenta, no se pide.

    Un token con `/`, `:`, `.` o `?` dejaría de ser un identificador y podría
    apuntar a otro host. Se rechaza antes de tocar la red, así que no sale
    ninguna petición.
    """
    with respx.mock(assert_all_called=False) as router:
        # Una ruta que casa con cualquier petición: si el adaptador pidiera algo,
        # quedaría registrado aquí y la prueba fallaría.
        cualquiera = router.route().mock(return_value=httpx.Response(200, json={}))

        with pytest.raises(ErrorFuente, match="token"):
            greenhouse.run(
                politica=politica, token=token, esperar=lambda _segundos: None
            )

        assert not cualquiera.called


def test_greenhouse_sin_token_lanza_error_fuente_sin_pedir_nada(
    politica: Politica,
) -> None:
    """Sin token no hay tablón que leer: se dice, no se pide una URL rota.

    El registro llama a `run` sin token (no conoce la empresa), así que este es
    el camino que se ve cuando alguien pide la fuente por su nombre.
    """
    with respx.mock(assert_all_called=False) as router:
        cualquiera = router.route().mock(return_value=httpx.Response(200, json={}))

        with pytest.raises(ErrorFuente, match="token"):
            greenhouse.run(politica=politica, esperar=lambda _segundos: None)

        assert not cualquiera.called


def test_greenhouse_con_forma_inesperada_lanza_error_fuente(
    politica: Politica,
) -> None:
    """Sin la clave `jobs` con una lista no hay ofertas que leer: se dice."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(
            return_value=httpx.Response(200, json={"ofertas": []})
        )

        with pytest.raises(ErrorFuente, match="greenhouse"):
            greenhouse.run(
                politica=politica, token=TOKEN, esperar=lambda _segundos: None
            )


def test_greenhouse_con_un_estado_de_error_lanza_error_fuente(
    politica: Politica,
) -> None:
    """Un token que no existe responde 404: se dice, no se devuelve vacío."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(404))

        with pytest.raises(ErrorFuente, match="greenhouse"):
            greenhouse.run(
                politica=politica, token=TOKEN, esperar=lambda _segundos: None
            )


def test_greenhouse_filtra_por_palabras_y_ubicacion(
    politica: Politica, datos: dict
) -> None:
    """`palabras` casa por cualquiera de los términos y `ubicacion` por ciudad."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_TABLON).mock(return_value=httpx.Response(200, json=datos))

        por_palabra = greenhouse.run(
            politica=politica,
            token=TOKEN,
            palabras=["business intelligence"],
            esperar=lambda _segundos: None,
        )
        por_ubicacion = greenhouse.run(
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


def test_el_registro_descubre_greenhouse() -> None:
    registro = descubrir()

    assert "greenhouse" in registro
    spec = registro["greenhouse"]
    assert spec.modo == "json"
    assert "boards-api.greenhouse.io" in spec.dominios
    assert callable(spec.run)
    # El tablón es público y no pide atribución en config/fuentes.yaml.
    assert not spec.atribucion.obligatoria
