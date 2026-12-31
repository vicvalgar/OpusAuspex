"""Pruebas del enriquecedor Wikidata (sin red, con respx)."""

from __future__ import annotations

from pathlib import Path

import httpx
import respx

from opus_auspex.config import cargar_fuentes
from opus_auspex.datos import db
from opus_auspex.tools.enriquecer_wikidata import enriquecer_desde_wikidata


@respx.mock
def test_wikidata_extrae_plantilla_ingresos_y_web_con_filtro_anti_homonimos(
    tmp_path: Path,
) -> None:
    respx.get("https://www.wikidata.org/w/api.php").mock(
        return_value=httpx.Response(
            200,
            json={
                "search": [
                    {"id": "Q111", "label": "Bolt (film)"},
                    {"id": "Q20529164", "label": "Bolt Technology"},
                ]
            },
        )
    )
    respx.get("https://www.wikidata.org/wiki/Special:EntityData/Q111.json").mock(
        return_value=httpx.Response(
            200,
            json={"entities": {"Q111": {"claims": {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}]}}}},
        )
    )
    respx.get("https://www.wikidata.org/wiki/Special:EntityData/Q20529164.json").mock(
        return_value=httpx.Response(
            200,
            json={
                "entities": {
                    "Q20529164": {
                        "labels": {"en": {"value": "Bolt Technology"}},
                        "aliases": {"en": [{"value": "Bolt"}]},
                        "claims": {
                            "P856": [{"mainsnak": {"datavalue": {"value": "https://bolt.eu/"}}}],
                            "P1128": [
                                {
                                    "mainsnak": {"datavalue": {"value": {"amount": "+4206"}}},
                                    "qualifiers": {"P585": [{"datavalue": {"value": {"time": "+2024-00-00T00:00:00Z"}}}]},
                                }
                            ],
                            "P2139": [
                                {
                                    "mainsnak": {"datavalue": {"value": {"amount": "+1704000000", "unit": "http://www.wikidata.org/entity/Q4916"}}},
                                    "qualifiers": {"P585": [{"datavalue": {"value": {"time": "+2023-00-00T00:00:00Z"}}}]},
                                },
                                {
                                    "mainsnak": {"datavalue": {"value": {"amount": "+1992054000", "unit": "http://www.wikidata.org/entity/Q4916"}}},
                                    "qualifiers": {"P585": [{"datavalue": {"value": {"time": "+2024-00-00T00:00:00Z"}}}]},
                                },
                            ],
                        },
                    }
                }
            },
        )
    )
    con = db.preparar(tmp_path / "wiki.sqlite")
    pag, web, multi, aviso = enriquecer_desde_wikidata(
        "Bolt",
        web_conocida=None,
        conexion=con,
        politica=cargar_fuentes(),
        esperar=lambda _: None,
    )
    con.close()

    assert aviso is None
    assert web == "https://bolt.eu"
    assert multi is True
    assert pag is not None
    assert pag.url == "https://www.wikidata.org/wiki/Q20529164"
    assert "4.206 empleados" in pag.texto
    assert "1.99B EUR" in pag.texto


@respx.mock
def test_wikidata_rechaza_dominio_distinto_a_web_conocida(tmp_path: Path) -> None:
    respx.get("https://www.wikidata.org/w/api.php").mock(
        return_value=httpx.Response(200, json={"search": [{"id": "Q999", "label": "Acme"}]})
    )
    respx.get("https://www.wikidata.org/wiki/Special:EntityData/Q999.json").mock(
        return_value=httpx.Response(
            200,
            json={
                "entities": {
                    "Q999": {
                        "labels": {"en": {"value": "Acme"}},
                        "claims": {
                            "P856": [{"mainsnak": {"datavalue": {"value": "https://otra-acme.com/"}}}],
                            "P1128": [{"mainsnak": {"datavalue": {"value": {"amount": "+500"}}}}],
                        },
                    }
                }
            },
        )
    )
    con = db.preparar(tmp_path / "wiki_diff.sqlite")
    pag, web, multi, _ = enriquecer_desde_wikidata(
        "Acme",
        web_conocida="https://mi-acme.es",
        conexion=con,
        politica=cargar_fuentes(),
        esperar=lambda _: None,
    )
    con.close()
    assert pag is None and web is None and multi is False
