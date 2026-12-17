"""Pruebas del adaptador de Jobicy (con respx, sin red)."""

from __future__ import annotations

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.tools.fuentes import ErrorFuente, descubrir, jobicy


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


def test_jobicy_se_autodescubre() -> None:
    """El registro autodescubierto incluye `jobicy`."""
    registro = descubrir()
    assert "jobicy" in registro
    assert registro["jobicy"].modo == "json"


def test_jobicy_normaliza_y_deduplica_ofertas(politica: Politica) -> None:
    """Mapea los campos reales de Jobicy y deduplica entre geos."""
    payload = {
        "jobs": [
            {
                "jobTitle": "Junior BI Analyst",
                "companyName": "DataSur",
                "url": "https://jobicy.com/jobs/164605-junior-bi-analyst",
                "jobGeo": "Spain",
                "pubDate": "2026-11-28T04:08:16+00:00",
                "salaryMin": 22000,
                "salaryMax": 28000,
                "salaryCurrency": "EUR",
                "jobDescription": "<p>Dashboards en <b>Power BI</b>.</p>",
            },
            {
                "jobTitle": "Sin URL",
                "companyName": "Ignorada",
            },
        ]
    }
    with respx.mock(assert_all_called=False) as router:
        router.get(jobicy.URL_API).mock(return_value=httpx.Response(200, json=payload))
        ofertas = jobicy.run(politica=politica, esperar=lambda _s: None)

    assert len(ofertas) == 1
    oferta = ofertas[0]
    assert oferta["titulo"] == "Junior BI Analyst"
    assert oferta["empresa"] == "DataSur"
    assert oferta["ubicacion"] == "Spain"
    assert oferta["modalidad"] == "Remoto"
    assert oferta["fecha_publicacion"] == "2026-11-28"
    assert oferta["salario_texto"] == "22000-28000 EUR"
    assert oferta["fuente"] == "jobicy"
    assert "<p>" not in oferta["descripcion"]


def test_jobicy_error_http_lanza_error_fuente(politica: Politica) -> None:
    """Un HTTP distinto de 200 lanza ErrorFuente."""
    with respx.mock(assert_all_called=False) as router:
        router.get(jobicy.URL_API).mock(return_value=httpx.Response(500, json={}))
        with pytest.raises(ErrorFuente, match="500"):
            jobicy.run(politica=politica, esperar=lambda _s: None)
