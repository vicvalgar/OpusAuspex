"""Pruebas del adaptador de Himalayas (con respx, sin red)."""

from __future__ import annotations

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.tools.fuentes import ErrorFuente, descubrir, himalayas


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


def test_himalayas_se_autodescubre() -> None:
    """El registro autodescubierto incluye `himalayas`."""
    registro = descubrir()
    assert "himalayas" in registro
    assert registro["himalayas"].modo == "json"


def test_himalayas_normaliza_y_deduplica_ofertas(politica: Politica) -> None:
    """Mapea los campos reales de Himalayas, convierte epoch a ISO y deduplica."""
    payload = {
        "jobs": [
            {
                "title": "Data Analyst Intern",
                "companyName": "Clera",
                "guid": "https://himalayas.app/companies/clera/jobs/data-analyst-intern",
                "applicationLink": "https://himalayas.app/companies/clera/jobs/data-analyst-intern?utm=api",
                "pubDate": 1795835728,
                "locationRestrictions": ["Spain", "Portugal"],
                "minSalary": 20000,
                "maxSalary": 25000,
                "currency": "EUR",
                "description": "<p>Análisis con <b>SQL</b> y Power BI.</p>",
            },
            {
                "title": "Sin enlace",
                "companyName": "Descartada",
            },
        ]
    }
    with respx.mock(assert_all_called=False) as router:
        router.get(himalayas.URL_API).mock(return_value=httpx.Response(200, json=payload))
        ofertas = himalayas.run(politica=politica, esperar=lambda _s: None)

    assert len(ofertas) == 1
    oferta = ofertas[0]
    assert oferta["titulo"] == "Data Analyst Intern"
    assert oferta["empresa"] == "Clera"
    assert oferta["ubicacion"] == "Spain"
    assert oferta["ubicaciones_adicionales"] == "Portugal"
    assert oferta["modalidad"] == "Remoto"
    assert oferta["salario_texto"] == "20000-25000 EUR"
    assert oferta["fuente"] == "himalayas"
    assert "<p>" not in oferta["descripcion"]


def test_himalayas_error_http_lanza_error_fuente(politica: Politica) -> None:
    """Un HTTP distinto de 200 lanza ErrorFuente."""
    with respx.mock(assert_all_called=False) as router:
        router.get(himalayas.URL_API).mock(return_value=httpx.Response(503, json={}))
        with pytest.raises(ErrorFuente, match="503"):
            himalayas.run(politica=politica, esperar=lambda _s: None)
