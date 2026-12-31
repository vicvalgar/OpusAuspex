"""Pruebas del enriquecedor SEC EDGAR (sin red, con respx)."""

from __future__ import annotations

from pathlib import Path

import httpx
import respx

from opus_auspex.config import cargar_fuentes
from opus_auspex.datos import db
from opus_auspex.tools.enriquecer_sec import enriquecer_desde_sec, normalizar_nombre_sec


def test_normalizar_nombre_sec() -> None:
    assert normalizar_nombre_sec("Appian Corporation") == "appian"
    assert normalizar_nombre_sec("APPIAN CORP") == "appian"
    assert normalizar_nombre_sec("EPAM Systems, Inc.") == "epam systems"


def test_sec_sin_correo_se_omite_en_silencio(tmp_path: Path) -> None:
    con = db.preparar(tmp_path / "sec_no_mail.sqlite")
    pag, aviso, multi = enriquecer_desde_sec(
        "Appian",
        conexion=con,
        politica=cargar_fuentes(),
        contacto_email="",
    )
    con.close()
    assert pag is None and aviso is None and multi is False


@respx.mock
def test_sec_extrae_serie_10k_y_evita_homonimos(tmp_path: Path) -> None:
    respx.get("https://www.sec.gov/files/company_tickers.json").mock(
        return_value=httpx.Response(
            200,
            json={
                "0": {"cik_str": 1441683, "ticker": "APPN", "title": "APPIAN CORP"},
            },
        )
    )
    ruta_facts = respx.get("https://data.sec.gov/api/xbrl/companyfacts/CIK0001441683.json").mock(
        return_value=httpx.Response(
            200,
            json={
                "facts": {
                    "us-gaap": {
                        "RevenueFromContractWithCustomerExcludingAssessedTax": {
                            "units": {
                                "USD": [
                                    {"form": "10-K", "fp": "FY", "fy": 2023, "val": 545000000, "end": "2023-12-31"},
                                    {"form": "10-K", "fp": "FY", "fy": 2024, "val": 617000000, "end": "2024-12-31"},
                                    {"form": "10-K", "fp": "FY", "fy": 2025, "val": 727000000, "end": "2025-12-31"},
                                ]
                            }
                        },
                        "NetIncomeLoss": {
                            "units": {
                                "USD": [
                                    {"form": "10-K", "fp": "FY", "fy": 2024, "val": -92000000, "end": "2024-12-31"},
                                    {"form": "10-K", "fp": "FY", "fy": 2025, "val": 1200000, "end": "2025-12-31"},
                                ]
                            }
                        },
                    }
                }
            },
        )
    )
    con = db.preparar(tmp_path / "sec_ok.sqlite")
    politica = cargar_fuentes()

    pag_no, _, multi_no = enriquecer_desde_sec(
        "Appian Iberia Consulting",
        conexion=con,
        politica=politica,
        contacto_email="test@example.com",
        esperar=lambda _: None,
    )
    assert pag_no is None and multi_no is False

    pag_ok, aviso, multi_ok = enriquecer_desde_sec(
        "Appian",
        conexion=con,
        politica=politica,
        contacto_email="test@example.com",
        esperar=lambda _: None,
    )
    pag_cache, _, _ = enriquecer_desde_sec(
        "Appian",
        conexion=con,
        politica=politica,
        contacto_email="test@example.com",
        esperar=lambda _: None,
    )
    con.close()

    assert aviso is None
    assert multi_ok is True
    assert ruta_facts.call_count == 1
    assert pag_ok is not None and pag_cache is not None
    assert "2025: $727.0M" in pag_ok.texto
    assert "Beneficio neto anual" in pag_ok.texto
