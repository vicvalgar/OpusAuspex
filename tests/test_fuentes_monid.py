"""Pruebas del adaptador opcional de Monid (LinkedIn Jobs) con respx, sin red."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.tools.fuentes import ErrorFuente, descubrir, monid


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


def test_monid_se_autodescubre() -> None:
    """El registro autodescubierto incluye `monid`."""
    registro = descubrir()
    assert "monid" in registro
    assert registro["monid"].modo == "json"
    assert registro["monid"].dominios == ("api.monid.ai",)


def test_monid_sin_clave_devuelve_vacio_sin_red(
    politica: Politica, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sin MONID_API_KEY el adaptador no hace ninguna llamada HTTP."""
    monkeypatch.delenv("MONID_API_KEY", raising=False)
    monkeypatch.setattr(monid, "leer_env", lambda: {})
    with respx.mock(assert_all_called=False) as router:
        ofertas = monid.run(politica=politica, esperar=lambda _s: None)
    assert ofertas == []
    assert len(router.calls) == 0


def test_monid_respeta_cuatro_consultas_por_defecto_y_location_propia(
    politica: Politica,
) -> None:
    """Sin `ubicacion` explícita usa la `location` de cada consulta en CONSULTAS_DEFECTO."""
    respuestas = [
        httpx.Response(
            200,
            json={
                "output": {
                    "jobs": [
                        {
                            "job_id": "10",
                            "title": "Data Analyst Intern",
                            "company": "Acme Spain",
                            "location": "Madrid, Spain",
                            "link": "https://www.linkedin.com/jobs/view/10/",
                            "posted_at": "2026-12-15",
                        }
                    ]
                }
            },
        ),
        httpx.Response(200, json={"output": {"jobs": []}}),
        httpx.Response(
            200,
            json={
                "output": {
                    "jobs": [
                        {
                            "job_id": "20",
                            "title": "Junior Data Analyst",
                            "company": "Sevilla Tech",
                            "location": "Seville, Andalusia, Spain",
                            "link": "https://www.linkedin.com/jobs/view/20/",
                            "posted_at": "2026-12-16",
                        }
                    ]
                }
            },
        ),
        httpx.Response(
            200,
            json={
                "output": {
                    "jobs": [
                        {
                            "job_id": "30",
                            "title": "Junior Data Analyst (Remote)",
                            "company": "Cloud Iberia",
                            "location": "Spain",
                            "link": "https://www.linkedin.com/jobs/view/30/",
                            "posted_at": "2026-12-16",
                        }
                    ]
                }
            },
        ),
    ]
    with respx.mock(assert_all_called=False) as router:
        ruta = router.post(monid.URL_RUN).mock(side_effect=respuestas)
        ofertas = monid.run(
            politica=politica,
            api_key="monid_live_prueba",
            esperar=lambda _s: None,
        )

    assert ruta.call_count == 4
    enviados = [json.loads(c.request.content)["input"]["queryParams"] for c in ruta.calls]
    assert enviados == [
        {"q": "Data Analyst Intern", "location": "Spain", "page": 1},
        {"q": "Becario Datos", "location": "Seville, Andalusia, Spain", "page": 1},
        {"q": "Junior Data Analyst", "location": "Seville, Andalusia, Spain", "page": 1},
        {
            "q": "Junior Data Analyst",
            "location": "Spain",
            "page": 1,
            "remote": "remote",
        },
    ]
    assert len(ofertas) == 3
    assert ofertas[0]["modalidad"] == ""
    assert ofertas[2]["modalidad"] == "Remoto"


def test_monid_respuesta_sincrona_con_ubicacion_explicita_deduplica_y_filtra(
    politica: Politica,
) -> None:
    """Con `ubicacion` explícita sobrescribe `location`, deduplica por URL y filtra."""
    primera = {
        "output": {
            "jobs": [
                {
                    "job_id": "1001",
                    "title": "Junior Data Analyst",
                    "company": "Sevilla Analytics",
                    "location": "Sevilla, Spain",
                    "workplace_type": "Hybrid",
                    "link": "https://www.linkedin.com/jobs/view/1001/",
                    "posted_at": "2026-12-10",
                    "salary": "22.000 EUR",
                    "description": "<p>Buscamos perfil con <b>SQL</b> y Power BI.</p>",
                },
                {
                    "job_id": "1001-dup",
                    "title": "Junior Data Analyst",
                    "company": "Sevilla Analytics",
                    "location": "Sevilla, Spain",
                    "link": "https://www.linkedin.com/jobs/view/1001/",
                },
                {
                    "job_id": "1002",
                    "title": "Senior Java Architect",
                    "company": "Otra Corp",
                    "location": "Sevilla, Spain",
                    "link": "https://www.linkedin.com/jobs/view/1002/",
                    "description": "Microservicios Java y Kubernetes.",
                },
                {
                    "title": "Sin URL",
                    "company": "Descartada",
                },
            ]
        }
    }
    vacia = {"output": {"jobs": []}}
    ultima = {
        "output": {
            "jobs": [
                {
                    "job_id": "1003",
                    "title": "Data Analyst (Remoto)",
                    "company": "Nube Sur",
                    "location": "Madrid, Spain",
                    "link": "https://www.linkedin.com/jobs/view/1003/",
                    "posted_at": "2026-12-12",
                    "description": "SQL y cuadros de mando.",
                },
                {
                    "job_id": "1001-dup-2",
                    "title": "Junior Data Analyst",
                    "company": "Sevilla Analytics",
                    "location": "Sevilla, Spain",
                    "link": "https://www.linkedin.com/jobs/view/1001/",
                },
            ]
        }
    }
    with respx.mock(assert_all_called=False) as router:
        ruta = router.post(monid.URL_RUN).mock(
            side_effect=[
                httpx.Response(200, json=primera),
                httpx.Response(200, json=vacia),
                httpx.Response(200, json=vacia),
                httpx.Response(200, json=ultima),
            ]
        )
        ofertas = monid.run(
            politica=politica,
            api_key="monid_live_prueba",
            palabras=("sql", "power bi"),
            ubicacion="Sevilla",
            esperar=lambda _s: None,
        )

    assert ruta.call_count == 4
    p1 = ruta.calls[0].request
    assert p1.headers["authorization"] == "Bearer monid_live_prueba"
    cuerpo1 = json.loads(p1.content)
    assert cuerpo1["provider"] == "litescrape"
    assert cuerpo1["endpoint"] == "/linkedin/jobs"
    assert cuerpo1["input"] == {
        "queryParams": {"q": "Data Analyst Intern", "page": 1, "location": "Sevilla"}
    }

    assert len(ofertas) == 2
    assert ofertas[0]["titulo"] == "Junior Data Analyst"
    assert ofertas[0]["modalidad"] == "Híbrido"
    assert ofertas[0]["salario_texto"] == "22.000 EUR"
    assert ofertas[0]["fuente"] == "monid"
    assert "<p>" not in ofertas[0]["descripcion"]
    assert ofertas[1]["titulo"] == "Data Analyst (Remoto)"
    assert ofertas[1]["modalidad"] == "Remoto"


def test_monid_respuesta_asincrona_202_hace_sondeo(politica: Politica) -> None:
    """Con HTTP 202 sondea `/v1/runs/{runId}` hasta `COMPLETED`."""
    with respx.mock(assert_all_called=False) as router:
        router.post(monid.URL_RUN).mock(
            side_effect=[
                httpx.Response(202, json={"runId": "run_abc123"}),
                httpx.Response(200, json={"output": {"jobs": []}}),
                httpx.Response(200, json={"output": {"jobs": []}}),
                httpx.Response(200, json={"output": {"jobs": []}}),
            ]
        )
        sondeo = router.get(f"{monid.URL_RUNS}/run_abc123").mock(
            side_effect=[
                httpx.Response(200, json={"status": "RUNNING"}),
                httpx.Response(
                    200,
                    json={
                        "status": "COMPLETED",
                        "output": [
                            {
                                "title": "BI Intern",
                                "companyName": "Datos Sur",
                                "location": "Spain",
                                "remote": True,
                                "url": "https://www.linkedin.com/jobs/view/2001",
                                "description": "Cuadros de mando en Power BI.",
                            }
                        ],
                    },
                ),
            ]
        )
        ofertas = monid.run(
            politica=politica,
            api_key="monid_live_prueba",
            esperar=lambda _s: None,
        )

    assert sondeo.call_count == 2
    assert len(ofertas) == 1
    assert ofertas[0]["titulo"] == "BI Intern"
    assert ofertas[0]["empresa"] == "Datos Sur"
    assert ofertas[0]["modalidad"] == "Remoto"


def test_monid_error_http_o_estado_fallido_lanza_error_fuente(
    politica: Politica,
) -> None:
    """HTTP 401/500 o estado final FAILED lanza ErrorFuente."""
    with respx.mock(assert_all_called=False) as router:
        router.post(monid.URL_RUN).mock(return_value=httpx.Response(401, json={}))
        with pytest.raises(ErrorFuente, match="401"):
            monid.run(
                politica=politica,
                api_key="monid_live_invalida",
                esperar=lambda _s: None,
            )

    with respx.mock(assert_all_called=False) as router:
        router.post(monid.URL_RUN).mock(
            return_value=httpx.Response(202, json={"runId": "run_fail"})
        )
        router.get(f"{monid.URL_RUNS}/run_fail").mock(
            return_value=httpx.Response(200, json={"status": "FAILED"})
        )
        with pytest.raises(ErrorFuente, match="FAILED"):
            monid.run(
                politica=politica,
                api_key="monid_live_prueba",
                esperar=lambda _s: None,
            )


def test_monid_dominio_fuera_de_allowlist_lanza_error_fuente(
    politica: Politica,
) -> None:
    """Si `api.monid.ai` no está en allowlist, falla antes de abrir red."""
    restringida = replace(
        politica,
        dominios_permitidos=frozenset({"getmanfred.com"}),
    )
    with pytest.raises(ErrorFuente, match="allowlist"):
        monid.run(
            politica=restringida,
            api_key="monid_live_prueba",
            esperar=lambda _s: None,
        )
