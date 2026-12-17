"""Pruebas de extracción de dominio y allowlist de fuentes."""

from __future__ import annotations

import pytest

from opus_auspex.tools.urls import (
    UrlInvalida,
    dominio,
    dominio_permitido,
    variantes_dominio,
)

PERMITIDOS = frozenset({"boe.es", "cnmc.es", "tecnoempleo.com"})
PROHIBIDOS = frozenset({"linkedin.com", "indeed.com"})


def test_dominio_extrae_host_en_minusculas_sin_puerto() -> None:
    assert dominio("https://WWW.BOE.es:443/boe/dias/2026") == "www.boe.es"
    assert dominio("http://cnmc.es/sanciones") == "cnmc.es"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://boe.es/fichero",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "mailto:alguien@boe.es",
    ],
)
def test_dominio_rechaza_esquemas_no_http(url: str) -> None:
    with pytest.raises(UrlInvalida):
        dominio(url)


def test_dominio_rechaza_url_sin_host() -> None:
    with pytest.raises(UrlInvalida):
        dominio("https:///solo/ruta")


def test_variantes_dominio_cubre_con_y_sin_www() -> None:
    assert variantes_dominio("boe.es") == frozenset({"boe.es", "www.boe.es"})
    assert variantes_dominio("www.boe.es") == frozenset({"boe.es", "www.boe.es"})


def test_permite_dominio_de_la_allowlist() -> None:
    assert dominio_permitido(
        "https://boe.es/boe/dias/2026", permitidos=PERMITIDOS, prohibidos=PROHIBIDOS
    )


def test_permite_variante_con_www_sin_declararla() -> None:
    assert dominio_permitido(
        "https://www.boe.es/boe/dias/2026", permitidos=PERMITIDOS, prohibidos=PROHIBIDOS
    )


def test_deniega_subdominio_no_declarado() -> None:
    """La allowlist es estricta: `blog.boe.es` no está declarado, no se permite."""
    assert not dominio_permitido(
        "https://blog.boe.es/noticia", permitidos=PERMITIDOS, prohibidos=PROHIBIDOS
    )


def test_deniega_dominio_desconocido() -> None:
    assert not dominio_permitido(
        "https://sitio-inventado.example/oferta",
        permitidos=PERMITIDOS,
        prohibidos=PROHIBIDOS,
    )


def test_prohibido_gana_sobre_permitido() -> None:
    permitidos = PERMITIDOS | {"linkedin.com"}
    assert not dominio_permitido(
        "https://www.linkedin.com/jobs/123", permitidos=permitidos, prohibidos=PROHIBIDOS
    )


def test_permite_dominio_de_la_empresa_investigada() -> None:
    """Memorias y webs corporativas no pueden estar en una lista fija."""
    assert dominio_permitido(
        "https://www.empresa-ficticia.example/memoria-2025",
        permitidos=PERMITIDOS,
        prohibidos=PROHIBIDOS,
        dominios_empresa=frozenset({"empresa-ficticia.example"}),
    )


def test_prohibido_gana_sobre_dominio_de_empresa() -> None:
    assert not dominio_permitido(
        "https://linkedin.com/company/x",
        permitidos=PERMITIDOS,
        prohibidos=PROHIBIDOS,
        dominios_empresa=frozenset({"linkedin.com"}),
    )


EMPRESA_INDRA = frozenset({"indragroup.com"})


def test_permite_subdominios_del_dominio_de_la_empresa() -> None:
    """La página de empleo vive en `careers.indragroup.com`: es del mismo dueño."""
    for url in (
        "https://careers.indragroup.com/ofertas",
        "https://empleo.indragroup.com/",
    ):
        assert dominio_permitido(
            url,
            permitidos=PERMITIDOS,
            prohibidos=PROHIBIDOS,
            dominios_empresa=EMPRESA_INDRA,
        )


def test_deniega_dominio_que_solo_termina_en_el_texto_del_permitido() -> None:
    """`noindragroup.com` no es un subdominio: falta la etiqueta completa."""
    assert not dominio_permitido(
        "https://noindragroup.com/ofertas",
        permitidos=PERMITIDOS,
        prohibidos=PROHIBIDOS,
        dominios_empresa=EMPRESA_INDRA,
    )


def test_deniega_dominio_permitido_usado_como_sufijo_de_otro() -> None:
    """`indragroup.com.evil.io` es de otro dueño, no un subdominio."""
    assert not dominio_permitido(
        "https://indragroup.com.evil.io/ofertas",
        permitidos=PERMITIDOS,
        prohibidos=PROHIBIDOS,
        dominios_empresa=EMPRESA_INDRA,
    )


def test_prohibido_gana_sobre_subdominio_del_dominio_de_empresa() -> None:
    assert not dominio_permitido(
        "https://es.linkedin.com/company/x",
        permitidos=PERMITIDOS,
        prohibidos=PROHIBIDOS,
        dominios_empresa=frozenset({"linkedin.com"}),
    )


def test_sin_allowlist_deniega_todo() -> None:
    """Fail-closed: sin dominios permitidos, no se descarga nada."""
    assert not dominio_permitido(
        "https://boe.es/boe/dias/2026", permitidos=frozenset(), prohibidos=frozenset()
    )
