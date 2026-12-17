"""Pruebas del adaptador de Arbeitnow (S8, T11).

Todo con `respx`: ninguna prueba toca la red real. El fixture
`tests/fixtures/arbeitnow_ofertas.json` es un recorte de la respuesta real del
2026-11-06 (`https://www.arbeitnow.com/api/job-board-api`), con los campos tal y
como los devuelve. Las descripciones están recortadas y las dos últimas entradas
son copias de las reales a las que se les ha quitado un campo (el título y la
URL), para probar el descarte sin inventar datos.

Arbeitnow no es un tablón solo de remoto: de las 300 ofertas de la primera
página, 17 traían `remote: true` y 283 `remote: false`. Por eso la modalidad se
lee del campo `remote` y no se da por remota.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.tools.fuentes import ErrorFuente, descubrir
from opus_auspex.tools.fuentes import arbeitnow

URL_OFERTAS = "https://www.arbeitnow.com/api/job-board-api"

#: Respuesta real recortada: dos ofertas completas (una remota y otra no) y dos
#: copias de esas ofertas sin título y sin URL.
RUTA_FIXTURE = Path(__file__).parent / "fixtures" / "arbeitnow_ofertas.json"


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


@pytest.fixture()
def datos() -> dict:
    return json.loads(RUTA_FIXTURE.read_text(encoding="utf-8"))


def test_arbeitnow_normaliza_las_ofertas(politica: Politica, datos: dict) -> None:
    """Los campos reales de la API se mapean a la forma que espera la ingesta."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(return_value=httpx.Response(200, json=datos))

        ofertas = arbeitnow.run(politica=politica, esperar=lambda _segundos: None)

    assert [oferta["titulo"] for oferta in ofertas] == [
        "Senior Network Engineer (m/w/d)",
        "Forward Deployed Engineer – SAP (m/f/d)",
    ]

    remota = ofertas[0]
    assert remota["empresa"] == "virtual7 GmbH"
    assert remota["ubicacion"] == "Homeoffice"
    assert remota["url"] == (
        "https://www.arbeitnow.com/jobs/companies/virtual7-gmbh/"
        "remote-senior-network-engineer-bonn-109175"
    )
    # `created_at` es un entero de segundos: se convierte a fecha ISO, que es lo
    # que entiende `leer_fecha`, en vez de dejar un número ilegible.
    assert remota["fecha_publicacion"] == "2026-11-06"
    assert remota["fuente"] == "arbeitnow"
    assert remota["modalidad"] == "Remoto"
    assert "<p" not in remota["descripcion"]
    assert "virtual7" in remota["descripcion"]


def test_arbeitnow_no_marca_remota_una_oferta_que_la_fuente_dice_presencial(
    politica: Politica, datos: dict
) -> None:
    """`remote: false` es la fuente diciendo que no es remota: no se da por remota."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(return_value=httpx.Response(200, json=datos))

        ofertas = arbeitnow.run(politica=politica, esperar=lambda _segundos: None)

    presencial = ofertas[1]
    assert presencial["ubicacion"] == "Berlin, with travel across DACH"
    assert presencial["modalidad"] == "Presencial"


def test_arbeitnow_descarta_las_ofertas_sin_url_o_sin_titulo(
    politica: Politica, datos: dict
) -> None:
    """Sin URL o sin título no hay oferta: se descarta y se cuenta.

    El fixture trae cuatro entradas: dos ofertas completas y dos copias a las
    que les falta el título o la URL. Quedan dos, así que el descarte se
    comprueba contando.
    """
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(return_value=httpx.Response(200, json=datos))

        ofertas = arbeitnow.run(politica=politica, esperar=lambda _segundos: None)

    assert len(ofertas) == 2
    assert len(datos["data"]) - len(ofertas) == 2
    assert all(oferta["url"] and oferta["titulo"] for oferta in ofertas)


def test_arbeitnow_con_forma_inesperada_lanza_error_fuente(
    politica: Politica,
) -> None:
    """Sin la clave `data` con una lista no hay ofertas que leer: se dice."""
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(
            return_value=httpx.Response(200, json={"ofertas": []})
        )

        with pytest.raises(ErrorFuente, match="arbeitnow"):
            arbeitnow.run(politica=politica, esperar=lambda _segundos: None)


def test_arbeitnow_con_un_estado_de_error_lanza_error_fuente(
    politica: Politica,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(URL_OFERTAS).mock(return_value=httpx.Response(500))

        with pytest.raises(ErrorFuente, match="arbeitnow"):
            arbeitnow.run(politica=politica, esperar=lambda _segundos: None)


def test_el_registro_descubre_arbeitnow() -> None:
    registro = descubrir()

    assert "arbeitnow" in registro
    spec = registro["arbeitnow"]
    assert spec.modo == "json"
    assert "arbeitnow.com" in spec.dominios
    assert callable(spec.run)
    # config/fuentes.yaml no exige atribución para Arbeitnow (solo Remotive y
    # RemoteOK la exigen); su API pide enlazar de vuelta, pero no como condición.
    assert not spec.atribucion.obligatoria
