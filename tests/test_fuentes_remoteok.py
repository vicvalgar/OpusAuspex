"""Pruebas del adaptador de RemoteOK (S8, T11).

Todo con `respx`: ninguna prueba toca la red real. El fixture
`tests/fixtures/remoteok_ofertas.json` es un recorte de la respuesta real del
2026-11-06 (`https://remoteok.com/api`): el primer elemento es el **aviso legal**
de la API —no una oferta— y los demás son ofertas con los campos tal y como los
devuelve. Las descripciones están recortadas y las dos últimas entradas son
copias de las reales a las que se les ha quitado un campo (el título y la URL),
para probar el descarte sin inventar datos.

El `robots.txt` de RemoteOK se comprobó con el User-Agent del proyecto antes de
conectar la fuente: el grupo `User-agent: *` lleva `Allow: /` y no prohíbe
`/api`. Los grupos con `Disallow: /` son de rastreadores con nombre propio
(AhrefsBot, SemrushBot, GPTBot, ClaudeBot...), que no es nuestro caso.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.tools.fuentes import ErrorFuente, descubrir
from opus_auspex.tools.fuentes import remoteok

URL_OFERTAS = "https://remoteok.com/api"

#: Respuesta real recortada: aviso legal + dos ofertas completas + dos copias
#: de esas ofertas sin título y sin URL.
RUTA_FIXTURE = Path(__file__).parent / "fixtures" / "remoteok_ofertas.json"


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


@pytest.fixture()
def datos() -> list[dict]:
    return json.loads(RUTA_FIXTURE.read_text(encoding="utf-8"))


def test_remoteok_normaliza_las_ofertas(politica: Politica, datos: list[dict]) -> None:
    """Los campos reales de la API se mapean a la forma que espera la ingesta."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(return_value=httpx.Response(200, json=datos))

        ofertas = remoteok.run(politica=politica, esperar=lambda _segundos: None)

    assert [oferta["titulo"] for oferta in ofertas] == [
        "Accountant",
        "Agile Program Manager",
    ]

    contable = ofertas[0]
    assert contable["empresa"] == "Serve Robotics"
    assert contable["ubicacion"] == "los angeles"
    assert contable["url"] == (
        "https://remoteOK.com/remote-jobs/remote-accountant-serve-robotics-1137694"
    )
    assert contable["fecha_publicacion"] == "2026-11-06T00:00:11+00:00"
    assert contable["salario_texto"] == "90000 - 110000"
    assert contable["fuente"] == "remoteok"
    # RemoteOK solo publica ofertas en remoto: la modalidad no se inventa, la
    # dice la fuente por el hecho de estar en su tablón.
    assert contable["modalidad"] == "Remoto"
    # La descripción llega en HTML y se guarda como texto: el marcado gastaría
    # tokens y ensuciaría las citas que se comprueban contra ese mismo texto.
    assert "<p" not in contable["descripcion"]
    assert "Serve Robotics" in contable["descripcion"]


def test_remoteok_no_inventa_salario_cuando_la_fuente_no_lo_da(
    politica: Politica, datos: list[dict]
) -> None:
    """`salary_min` y `salary_max` a 0 son «no indicado», no un salario de cero."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(return_value=httpx.Response(200, json=datos))

        ofertas = remoteok.run(politica=politica, esperar=lambda _segundos: None)

    assert ofertas[1]["salario_texto"] == ""


def test_remoteok_descarta_las_ofertas_sin_url_o_sin_titulo(
    politica: Politica, datos: list[dict]
) -> None:
    """Sin URL o sin título no hay oferta: se descarta y se cuenta.

    De las cinco entradas del fixture, una es el aviso legal de la API (no es
    una oferta) y dos son ofertas a las que les falta la URL o el título. Solo
    quedan las dos completas, así que el descarte se comprueba contando.
    """
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(return_value=httpx.Response(200, json=datos))

        ofertas = remoteok.run(politica=politica, esperar=lambda _segundos: None)

    assert len(ofertas) == 2
    assert len(datos) - len(ofertas) == 3
    assert all(oferta["url"] and oferta["titulo"] for oferta in ofertas)
    assert "remote-agile-program-manager-toptal-1137692" not in [
        oferta["url"] for oferta in ofertas
    ]


def test_remoteok_con_forma_inesperada_lanza_error_fuente(politica: Politica) -> None:
    """Si la respuesta no es una lista de ofertas, se dice y no se inventa nada."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(
            return_value=httpx.Response(200, json={"ofertas": []})
        )

        with pytest.raises(ErrorFuente, match="remoteok"):
            remoteok.run(politica=politica, esperar=lambda _segundos: None)


def test_remoteok_con_un_estado_de_error_lanza_error_fuente(
    politica: Politica,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(return_value=httpx.Response(503))

        with pytest.raises(ErrorFuente, match="remoteok"):
            remoteok.run(politica=politica, esperar=lambda _segundos: None)


def test_el_registro_descubre_remoteok() -> None:
    registro = descubrir()

    assert "remoteok" in registro
    spec = registro["remoteok"]
    assert spec.modo == "json"
    assert "remoteok.com" in spec.dominios
    assert callable(spec.run)
    # RemoteOK exige atribución en config/fuentes.yaml: la oferta no se publica
    # sin decir que viene de aquí.
    assert spec.atribucion.obligatoria
    assert "remoteok.com" in spec.atribucion.url
