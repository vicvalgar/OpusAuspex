"""Pruebas de fiabilidad del extractor rápido local (dedup, dossier 24k, reintento y pausa DDG)."""

from __future__ import annotations

import json
from pathlib import Path

from opus_auspex.agente.contexto import Pagina
from opus_auspex.agente.extractor_rapido import (
    _clave_url_canonica,
    _es_bloqueo_de_dominio,
    _host_redirigido_de_empresa,
    investigar_rapido,
    preparar_paginas_empresa,
    seleccionar_parrafos_relevantes,
)
from opus_auspex.agente.modelo import Respuesta, Uso
from opus_auspex.config import cargar_fuentes, cargar_precios
from opus_auspex.datos import db
from opus_auspex.tools.leer_url import DescargaFallida
from opus_auspex.tools.resolver_web_empresa import ErrorBusqueda


def _fallar_lectura() -> None:
    raise DescargaFallida("HTTP 403")


def test_no_dispara_busquedas_externas_si_ddg_esta_en_pausa(tmp_path: Path) -> None:
    politica = cargar_fuentes()
    llamadas_externas = 0

    def resolver_pausa(*_, **__):
        raise ErrorBusqueda("DuckDuckGo en pausa tras bloqueo/reto anti-bot (reintento en ~90s)")

    def buscar_externa(*_, **__):
        nonlocal llamadas_externas
        llamadas_externas += 1
        return []

    con = db.preparar(tmp_path / "pausa.sqlite")
    web, paginas, avisos = preparar_paginas_empresa(
        "Pausa SA",
        conexion=con,
        buscar_externo=True,
        politica=politica,
        resolver=resolver_pausa,
        buscar_urls=buscar_externa,
    )
    con.close()
    assert web is None
    assert paginas == []
    assert llamadas_externas == 0
    assert any("DuckDuckGo en pausa" in a for a in avisos)


def test_respaldo_descripcion_oferta_solo_en_dominios_permitidos(tmp_path: Path) -> None:
    politica = cargar_fuentes()
    desc_larga = (
        "Buscamos un analista de datos junior con conocimientos de SQL, Power BI y Python "
        "para incorporarse al equipo de Business Intelligence en modalidad remota desde España. "
        "Se ofrece convenio de prácticas remuneradas, mentoría técnica y posibilidad de contrato "
        "indefinido al finalizar el programa de formación en proyectos reales de analítica."
    )
    con = db.preparar(tmp_path / "respaldo_of.sqlite")
    _, pags_ok, _ = preparar_paginas_empresa(
        "Millibar Demo",
        conexion=con,
        oferta={"url": "https://www.arbeitnow.com/jobs/millibar-data", "descripcion": desc_larga},
        politica=politica,
        resolver=lambda *_, **__: None,
        leer=lambda *_, **__: _fallar_lectura(),
    )
    _, pags_prohibida, _ = preparar_paginas_empresa(
        "Linkedin Demo",
        conexion=con,
        oferta={"url": "https://www.linkedin.com/jobs/view/123", "descripcion": desc_larga},
        politica=politica,
        resolver=lambda *_, **__: None,
    )
    con.close()
    assert len(pags_ok) == 1
    assert pags_ok[0].url == "https://www.arbeitnow.com/jobs/millibar-data"
    assert "SQL, Power BI y Python" in pags_ok[0].texto
    assert pags_prohibida == []


def test_extractor_rapido_reintenta_con_respaldo_si_3_subnotas_no_verificadas(
    tmp_path: Path,
) -> None:
    assert cargar_precios().presupuesto.max_caracteres_dossier_rapido >= 20000

    ficha_vacia = json.loads(
        (Path(__file__).resolve().parents[1] / "data" / "ejemplo_ficha_FICTICIA.json").read_text(
            encoding="utf-8"
        )
    )
    for sub in ficha_vacia["subnotas"].values():
        sub["nota"] = 0
        sub["no_verificado"] = True

    ficha_mejor = json.loads(json.dumps(ficha_vacia))
    ficha_mejor["subnotas"]["madurez_datos_y_stack"] = {
        "nota": 7,
        "evidencia": "Equipo de datos con SQL y Power BI.",
        "no_verificado": False,
    }

    class _ClienteFalso:
        def __init__(self, ficha: dict, tok_in: int) -> None:
            self.modelo = "qwen-test"
            self.prompt_sistema = "Solo JSON."
            self._ficha = ficha
            self._tok_in = tok_in
            self.llamadas = 0

        def pedir_ficha(self, dossier: str, *, textos_por_url=None) -> Respuesta:
            self.llamadas += 1
            return Respuesta(
                datos=self._ficha,
                cruda=json.dumps(self._ficha),
                uso=Uso(tokens_entrada=self._tok_in, tokens_salida=100),
                reintentos=0,
            )

    primario = _ClienteFalso(ficha_vacia, 1000)
    respaldo = _ClienteFalso(ficha_mejor, 1200)
    con = db.preparar(tmp_path / "fallback_nv.sqlite")
    res = investigar_rapido(
        "Demo Fallback",
        cliente=primario,  # type: ignore[arg-type]
        cliente_respaldo=respaldo,  # type: ignore[arg-type]
        conexion=con,
        preparado=(
            "https://demo.example",
            [
                Pagina(url="https://demo.example", texto="Texto uno " * 40),
                Pagina(url="https://demo.example/about", texto="Texto dos " * 40),
            ],
            [],
        ),
    )
    con.close()
    assert primario.llamadas == 1
    assert respaldo.llamadas == 1
    assert res.ficha is not None
    assert res.ficha["subnotas"]["madurez_datos_y_stack"]["nota"] == 7
    assert res.consumo.tokens_entrada == 2200
    assert res.consumo.iteraciones == 2


def test_helpers_dedup_y_redireccion_marca() -> None:
    politica = cargar_fuentes()
    assert _clave_url_canonica("https://www.acme.com/about/") == _clave_url_canonica(
        "https://acme.com/about"
    )
    assert _es_bloqueo_de_dominio("https://x.com: La página respondió HTTP 403") is True
    assert _es_bloqueo_de_dominio("https://x.com: robots.txt respondió HTTP 429") is True
    assert _es_bloqueo_de_dominio("https://x.com: respondió HTTP 404") is False

    aviso_redir = (
        "https://teameiffel.nl: La descarga de "
        "https://www.eiffel.nl/robots.txt?utm_source=teameiffel.nl sale de la allowlist"
    )
    assert _host_redirigido_de_empresa([aviso_redir], "Team EIFFEL", politica) == "https://eiffel.nl"
    assert (
        _host_redirigido_de_empresa(
            ["https://onorca.dev: https://onorca.dev acabó en https://orca.dev/, fuera de la allowlist; no se usa el contenido"],
            "ORCA Consulting",
            politica,
        )
        == "https://orca.dev"
    )
    assert (
        _host_redirigido_de_empresa(
            ["https://svachat.com: https://svachat.com acabó en https://bima-bet-cakep-pol.com/, fuera de la allowlist"],
            "Svachat Technologies",
            politica,
        )
        is None
    )
    assert (
        _host_redirigido_de_empresa(
            ["La descarga de https://www.linkedin.com/jobs sale de la allowlist"],
            "LinkedIn",
            politica,
        )
        is None
    )

    texto = "\n".join(
        [
            "Primera línea de contexto inicial sobre la empresa.",
            "Texto de relleno sin palabras clave de ningún tipo.",
            "Texto adicional de adorno neutro que no aporta datos.",
            "Tenemos 500 empleados en España usando SQL y Power BI.",
        ]
    )
    resumen = seleccionar_parrafos_relevantes(texto, 120)
    assert "[...]" in resumen


def test_reintento_respaldo_una_pagina_rutas_alta_senal_y_ddg_unico(
    tmp_path: Path,
) -> None:
    from opus_auspex.tools.leer_url import Lectura

    ficha_vacia = json.loads(
        (Path(__file__).resolve().parents[1] / "data" / "ejemplo_ficha_FICTICIA.json").read_text(
            encoding="utf-8"
        )
    )
    for sub in ficha_vacia["subnotas"].values():
        sub["nota"] = 0
        sub["no_verificado"] = True

    ficha_mejor = json.loads(json.dumps(ficha_vacia))
    ficha_mejor["subnotas"]["madurez_datos_y_stack"] = {
        "nota": 6,
        "evidencia": "Descripción de servicios de datos.",
        "no_verificado": False,
    }

    class _ClienteFalso:
        def __init__(self, ficha: dict) -> None:
            self.modelo = "qwen-test"
            self.prompt_sistema = "Solo JSON."
            self._ficha = ficha
            self.llamadas = 0

        def pedir_ficha(self, dossier: str, *, textos_por_url=None) -> Respuesta:
            self.llamadas += 1
            return Respuesta(
                datos=self._ficha,
                cruda=json.dumps(self._ficha),
                uso=Uso(tokens_entrada=500, tokens_salida=100),
                reintentos=0,
            )

    primario = _ClienteFalso(ficha_vacia)
    respaldo = _ClienteFalso(ficha_mejor)
    con = db.preparar(tmp_path / "p0p1.sqlite")
    res = investigar_rapido(
        "Demo Una Pagina",
        cliente=primario,  # type: ignore[arg-type]
        cliente_respaldo=respaldo,  # type: ignore[arg-type]
        conexion=con,
        preparado=(
            "https://demo1.example",
            [Pagina(url="https://demo1.example", texto="Texto suficiente " * 30)],
            [],
        ),
    )
    assert primario.llamadas == 1
    assert respaldo.llamadas == 1
    assert res.ficha is not None
    assert res.ficha["subnotas"]["madurez_datos_y_stack"]["nota"] == 6

    urls_vistas: list[str] = []

    def leer_rutas(url: str, **_) -> Lectura:
        urls_vistas.append(url)
        if url.endswith("/about"):
            txt = "About Demo company data analytics engineering team in Spain. " * 12
            return Lectura(url=url, texto=txt, http_status=200, content_type="text/html", bytes=len(txt), desde_cache=False, paginas_candidatas=())
        if url == "https://demo1.example":
            txt = "Portada simple de Demo con información corporativa suficiente. " * 12
            return Lectura(url=url, texto=txt, http_status=200, content_type="text/html", bytes=len(txt), desde_cache=False, paginas_candidatas=())
        raise DescargaFallida(f"HTTP 404 en {url}")

    stats: dict[str, int] = {}
    _, pags, _ = preparar_paginas_empresa(
        "Demo Rutas",
        conexion=con,
        web_conocida="https://demo1.example",
        max_paginas=2,
        buscar_externo=True,
        politica=cargar_fuentes(),
        buscar_urls=lambda *_, **__: [],
        leer=leer_rutas,
        stats=stats,
    )
    con.close()
    assert any(u.endswith("/about") for u in urls_vistas)
    assert len(pags) == 2
    assert stats["busquedas"] == 1
