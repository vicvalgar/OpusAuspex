"""Pruebas de `opus_auspex.empresas.descubrir` (T1-T3), sin red real.

`respx` intercepta `robots.txt`, las páginas del directorio y el buscador. La
base SQLite es temporal (`tmp_path`) y la espera del limitador se sustituye por
una función que no duerme.

Lo que se comprueba aquí es lo que la spec exige y se puede observar desde
fuera: que cada candidata lleva su URL de origen, que los parques que quedan en
el ámbito dan sus empresas con la provincia que declaran, que el ámbito
descarta solo cuando la provincia se conoce, que no se duplica lo que ya está en
`empresas`, que el tope se respeta, que no se lee ningún dominio fuera de la
allowlist y que una fuente caída no arrastra a las demás.

El HTML de los parques está en `tests/fixtures/`: es el de las páginas reales,
recortado (la tabla de Cartuja con cinco filas y cuatro fichas de Aerópolis). La
respuesta AJAX del PTA sigue en `tests/fixtures/` porque es el único listado
paginado real que hay: se usa para medir el bucle de paginación, no la fuente.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
import respx

from opus_auspex.config import Criterios, Politica, Precios, cargar_criterios, cargar_fuentes
from opus_auspex.config import cargar_precios
from opus_auspex.datos.db import preparar
from opus_auspex.empresas import descubrir as descubrir_mod
from opus_auspex.empresas.descubrir import (
    CONSULTAS_BUSCADOR,
    DIRECTORIO_BASE,
    FUENTE_BUSCADOR,
    FUENTE_DIRECTORIO,
    FUENTE_PARQUE_AEROPOLIS,
    FUENTE_PARQUE_PTA,
    FUENTE_PARQUE_SEVILLA,
    PARQUES,
    REGION_DIRECTORIO,
    RUTAS_DIRECTORIO,
    URL_PARQUE_AEROPOLIS,
    URL_PARQUE_SEVILLA,
    Candidata,
    Parque,
    alta_candidatas,
    descubrir,
    dominios_de_busqueda,
    filtrar_por_ambito,
    nombre_desde_dominio,
    nombres_del_directorio,
    repartir_por_turnos,
    nombres_del_parque_aeropolis,
    nombres_del_parque_pta,
    nombres_del_parque_sevilla,
)

AHORA = datetime(2026, 11, 7, 12, 0, tzinfo=timezone.utc)
PAGINA_DIRECTORIO = DIRECTORIO_BASE + RUTAS_DIRECTORIO[0]
ROBOTS_DIRECTORIO = DIRECTORIO_BASE + "/robots.txt"
BUSCADOR = "https://html.duckduckgo.com/html/"
ROBOTS_BUSCADOR = "https://html.duckduckgo.com/robots.txt"

#: Los parques: su `robots.txt` y su listado. El PTA ya no está: su dominio
#: salió de la allowlist el 2026-11-07, cuando Málaga salió del ámbito.
ROBOTS_SEVILLA = "https://sevillatechpark.es/robots.txt"
ROBOTS_AEROPOLIS = "https://www.aeropolis.es/robots.txt"

#: Página vacía con la que un listado paginado dice que se ha acabado: es la
#: respuesta real del AJAX del PTA (`{"view":"","num_companies":0}`).
JSON_PTA_VACIO = '{"view":"","num_companies":0}'

FIXTURES = Path(__file__).parent / "fixtures"

#: Las empresas de los fixtures de los parques, en el orden en que salen.
EMPRESAS_SEVILLA = (
    "Solonuba",
    "DXC",
    "Cartuja Producciones. Sociedad Patrimonial",
    "EIG Educación",
    "The FintechLaboratory, S.L.U.",
)
EMPRESAS_AEROPOLIS = ("3JI&T", "Aciturri", "Aeroserv", "AeroSM")

#: Tabla real del directorio: cabecera `| Empresa |` y una fila por compañía.
#: El párrafo de arriba no es decorativo: `extraer_texto` descarta la página si
#: no llega a `extraer.MINIMO_CARACTERES`.
HTML_DIRECTORIO = """<html><body><main><article>
<h1>Salario de programador en Andalucía</h1>
<p>Un programador cobra en Andalucía 48.000 euros brutos al año de sueldo base
mediano, con 339 salarios reales de la plataforma. La tabla de abajo reparte ese
sueldo por empresa y experiencia.</p>
<table><thead><tr><th>Experiencia</th><th>Base mediana</th><th>Salarios</th></tr></thead>
<tbody><tr><td>0-1 años</td><td>21.000</td><td>32</td></tr></tbody></table>
<table><thead><tr><th>Empresa</th><th>Base mediana</th><th>Salarios</th></tr></thead>
<tbody>
<tr><td>Intellias</td><td>78.000</td><td>7</td></tr>
<tr><td>EPAM Systems</td><td>53.000</td><td>121</td></tr>
<tr><td>Indra</td><td>40.000</td><td>9</td></tr>
</tbody></table>
<p>Texto final de relleno para que la página tenga contenido suficiente.</p>
</article></main></body></html>"""


def _resultado(url: str) -> str:
    """Enlace de resultado tal y como lo devuelve el HTML de DuckDuckGo."""
    return "//duckduckgo.com/l/?uddg=" + quote(url, safe="") + "&amp;rut=abc"


def _html_buscador(*urls: str) -> str:
    filas = "".join(
        f'<a class="result__a" href="{_resultado(url)}">resultado</a>' for url in urls
    )
    return f"<html><body>{filas}</body></html>"


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


@pytest.fixture()
def criterios() -> Criterios:
    return cargar_criterios()


@pytest.fixture()
def precios() -> Precios:
    return cargar_precios()


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


def _fixture(nombre: str) -> str:
    """HTML (o JSON) real guardado en `tests/fixtures/`."""
    return (FIXTURES / nombre).read_text(encoding="utf-8")


def _mock_directorio(router: respx.MockRouter, html: str = HTML_DIRECTORIO) -> None:
    router.get(ROBOTS_DIRECTORIO).mock(
        return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
    )
    for ruta in RUTAS_DIRECTORIO:
        router.get(DIRECTORIO_BASE + ruta).mock(
            return_value=httpx.Response(200, text=html)
        )


def _mock_parques(
    router: respx.MockRouter,
    *,
    sevilla: str | None = None,
    aeropolis: str | None = None,
) -> None:
    """Los parques que quedan en el ámbito, con su listado real y su `robots.txt`.

    El PTA no se mockea: su dominio salió de `directorios_de_partida` y
    `leer_url` ni siquiera lo pide.
    """
    router.get(ROBOTS_SEVILLA).mock(
        return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
    )
    router.get(ROBOTS_AEROPOLIS).mock(
        return_value=httpx.Response(200, text="User-agent: *\nDisallow:\n")
    )
    router.get(URL_PARQUE_SEVILLA).mock(
        return_value=httpx.Response(
            200, text=sevilla if sevilla is not None else _fixture("parque_sevilla.html")
        )
    )
    router.get(URL_PARQUE_AEROPOLIS).mock(
        return_value=httpx.Response(
            200,
            text=aeropolis if aeropolis is not None else _fixture("parque_aeropolis.html"),
        )
    )


def _mock_buscador(router: respx.MockRouter, *urls: str) -> None:
    router.get(ROBOTS_BUSCADOR).mock(
        return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
    )
    router.get(BUSCADOR).mock(
        return_value=httpx.Response(200, text=_html_buscador(*urls))
    )


def _descubrir(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
    *,
    tope: int | None = None,
    momento: datetime = AHORA,
):
    return descubrir(
        politica=politica,
        criterios=criterios,
        precios=precios,
        conexion=conexion,
        esperar=lambda _segundos: None,
        ahora=lambda: momento,
        tope=tope,
    )


# --- T1: candidatas con nombre, URL de origen y fuente -----------------------


def test_una_candidata_lleva_su_nombre_su_url_de_origen_y_su_fuente(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

    primera = informe.candidatas[0]
    assert primera.nombre == "Intellias"
    assert primera.url_origen == PAGINA_DIRECTORIO
    assert primera.fuente == FUENTE_DIRECTORIO
    assert primera.web is None
    assert primera.provincia == REGION_DIRECTORIO


def test_el_buscador_propone_el_dominio_como_nombre_y_como_web(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router, "https://www.ayesa.com/sobre-nosotros")

        informe = _descubrir(conexion, politica, criterios, precios)

    del_buscador = [c for c in informe.candidatas if c.fuente == FUENTE_BUSCADOR]
    assert [c.nombre for c in del_buscador] == ["Ayesa"]
    assert del_buscador[0].web == "https://ayesa.com"
    assert del_buscador[0].url_origen.startswith(BUSCADOR)


def test_la_url_de_origen_del_buscador_es_la_consulta_que_lo_encontro(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router, "https://ayesa.com/")

        informe = _descubrir(conexion, politica, criterios, precios)

    candidata = next(c for c in informe.candidatas if c.fuente == FUENTE_BUSCADOR)
    assert "q=" in candidata.url_origen
    assert CONSULTAS_BUSCADOR[0].split()[0].lower() in candidata.url_origen.lower()


def test_el_directorio_no_inventa_nombres_de_la_tabla_de_experiencia() -> None:
    """Solo la tabla con cabecera `Empresa` da compañías; la de años, no."""
    texto = (
        "| Experiencia | Base mediana | Salarios | \n|---|---|---|\n"
        "| 0-1 años | 21.000 | 32 | \n"
        "| Empresa | Base mediana | Salarios | \n|---|---|---|\n"
        "| Intellias | 78.000 | 7 | \n"
        "| EPAM Systems | 53.000 | 121 | \n"
    )

    assert nombres_del_directorio(texto) == ["Intellias", "EPAM Systems"]


def test_la_tabla_de_roles_de_la_pagina_de_la_comunidad_no_da_empresas() -> None:
    """`/es/salarios/andalucia/` lista roles, no empresas: no puede colarse."""
    texto = (
        "| Rol | Base mediana | Salarios | \n|---|---|---|\n"
        "| Programador | 48.000 | 339 | \n"
        "| Analista de datos | 38.000 | 5 | \n"
    )

    assert nombres_del_directorio(texto) == []


def test_una_fila_sin_nombre_no_es_una_candidata() -> None:
    texto = "| Empresa | Base mediana |\n|---|---|\n|  | 1 |\n| Acme | 2 |\n"

    assert nombres_del_directorio(texto) == ["Acme"]


# --- Los tres parques tecnológicos ------------------------------------------


@pytest.mark.parametrize(
    ("fuente", "esperadas"),
    [
        (FUENTE_PARQUE_SEVILLA, EMPRESAS_SEVILLA),
        (FUENTE_PARQUE_AEROPOLIS, EMPRESAS_AEROPOLIS),
    ],
)
def test_cada_parque_da_sus_empresas_con_su_url_de_origen(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
    fuente: str,
    esperadas: tuple[str, ...],
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

    del_parque = [c for c in informe.candidatas if c.fuente == fuente]
    assert [c.nombre for c in del_parque] == list(esperadas)
    assert all(c.url_origen.startswith("https://") for c in del_parque)


def test_cada_parque_lleva_la_provincia_que_declara(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    """La provincia viene con la fuente: no se adivina ni se deduce del nombre."""
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

    provincia = {c.fuente: c.provincia for c in informe.candidatas}
    assert provincia[FUENTE_PARQUE_SEVILLA] == "Sevilla"
    assert provincia[FUENTE_PARQUE_AEROPOLIS] == "Sevilla"
    # Los dos están en `desplazamiento.ambito`, así que entran sin descartes.
    assert informe.descartadas_ambito == ()


def test_el_pta_ya_no_se_lee_porque_su_dominio_salio_de_la_allowlist(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    """Decisión del usuario (2026-11-07): Málaga sale del ámbito y el PTA con ella.

    El parque ya **no está en `PARQUES`**: consultarlo solo gastaría peticiones
    para descartar después todas sus empresas por estar en Málaga. Su parser y
    sus constantes siguen en el módulo por si Málaga vuelve, pero no se lee.
    """
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

        hosts = {llamada.request.url.host for llamada in router.calls}

    assert FUENTE_PARQUE_PTA not in {f.nombre for f in informe.fuentes}
    assert "www.pta.es" not in hosts


def test_el_parser_de_cartuja_lee_la_columna_empresa_y_no_el_sector() -> None:
    texto = (
        "| Sector | Empresa | Dirección | Web | Localización | \n|---|---|---|---|---|\n"
        "| Ingeniería | Solonuba | calle 1 | (Sin web) |  | \n"
        "| Telecomunicaciones | DXC | calle 2 | Visitar sitio |  | \n"
        "|  |  |  |  |  | \n"
    )

    assert nombres_del_parque_sevilla(texto) == ["Solonuba", "DXC"]


def test_el_parser_de_aeropolis_no_toma_los_metadatos_por_empresas() -> None:
    texto = (
        "Empresas instaladas en el Parque\n"
        "Acme Aero\n"
        "Webmaster2024-04-26T09:35:49+02:00Categories: Montajes|Tags: Espacio|\n"
        "Otra Ficha\n"
        "Parque Tecnológico Aeroespacial de Andalucía2023-07-21T09:47:59+02:00Categories: Servicios|\n"
    )

    assert nombres_del_parque_aeropolis(texto) == ["Acme Aero", "Otra Ficha"]


def test_el_parser_del_pta_deshace_los_escapes_del_json() -> None:
    """El JSON del PTA llega como texto y con los acentos escapados."""
    texto = (
        '{"view":" Acci\\u00f3n Viajes < \\/div> < \\/div> < \\/a> < \\/div>'
        ' < \\/div> < \\/div>","num_companies":1}'
    )

    assert nombres_del_parque_pta(texto) == ["Acción Viajes"]


def test_un_listado_paginado_se_lee_pagina_a_pagina_hasta_que_una_viene_vacia(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El listado del PTA no estaba en la página: eran 12 empresas por AJAX.

    El PTA salió del ámbito (2026-11-07), así que su dominio ya no está en la
    allowlist. Lo que se mide aquí es el bucle de paginación, no la fuente: un
    parque de prueba en un dominio permitido sirve el mismo listado paginado.
    """
    base = "https://sevillatechpark.es/listado-paginado/"
    paginas = [f"{base}?pg={pagina}" for pagina in (1, 2, 3)]
    paginado = Parque(
        fuente="parque_paginado",
        provincia="Sevilla",
        url=paginas[0],
        parser=nombres_del_parque_pta,
        url_pagina=lambda pagina: f"{base}?pg={pagina}",
    )
    monkeypatch.setattr(descubrir_mod, "PARQUES", (paginado,))
    segunda = _fixture("parque_pta_pagina1.json").replace("A.P.T.E", "Otra Empresa PTA")

    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        router.get(paginas[0]).mock(
            return_value=httpx.Response(
                200, text=_fixture("parque_pta_pagina1.json")
            )
        )
        router.get(paginas[1]).mock(return_value=httpx.Response(200, text=segunda))
        router.get(paginas[2]).mock(
            return_value=httpx.Response(200, text=JSON_PTA_VACIO)
        )
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

        pedidas = [
            str(llamada.request.url)
            for llamada in router.calls
            if "listado-paginado" in str(llamada.request.url)
        ]

    parque = next(f for f in informe.fuentes if f.nombre == "parque_paginado")
    assert len(parque.candidatas) == 6
    assert parque.error is None
    assert parque.avisos == ()
    assert pedidas == paginas


def test_el_filtro_de_ambito_descarta_un_parque_de_otra_provincia(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un parque de una provincia fuera del ámbito se descarta solo.

    El parque de prueba se cuelga de un dominio que sí está en la allowlist y su
    listado es el real de Cartuja con la primera empresa renombrada: lo que se
    prueba es el filtro, no el parser.
    """
    de_prueba = Parque(
        fuente="parque_de_prueba",
        provincia="Almería",
        url="https://sevillatechpark.es/empresas-de-prueba/",
        parser=nombres_del_parque_sevilla,
    )
    monkeypatch.setattr(descubrir_mod, "PARQUES", (*PARQUES, de_prueba))
    listado = _fixture("parque_sevilla.html").replace("Solonuba", "Madrid Data")

    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        router.get(de_prueba.url).mock(
            return_value=httpx.Response(200, text=listado)
        )
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

    descartadas = [c for c in informe.descartadas_ambito if c.fuente == de_prueba.fuente]
    # Las demás filas del listado son las mismas empresas que el parque de
    # Cartuja, que se consulta antes: se quedan con la provincia de Cartuja.
    assert [c.nombre for c in descartadas] == ["Madrid Data"]
    assert {c.provincia for c in descartadas} == {"Almería"}
    assert not [c for c in informe.candidatas if c.fuente == de_prueba.fuente]


def test_un_parque_fuera_de_la_allowlist_no_se_lee(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fuera = Parque(
        fuente="parque_fuera",
        provincia="Sevilla",
        url="https://parque-inventado.example/empresas/",
        parser=nombres_del_parque_sevilla,
    )
    monkeypatch.setattr(descubrir_mod, "PARQUES", (fuera,))

    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

        hosts = {llamada.request.url.host for llamada in router.calls}

    parque = next(f for f in informe.fuentes if f.nombre == "parque_fuera")
    assert parque.error is not None
    assert "allowlist" in parque.error
    assert "parque-inventado.example" not in hosts


# --- T2: ámbito geográfico ---------------------------------------------------


def test_descarta_una_candidata_cuya_provincia_esta_fuera_del_ambito(
    criterios: Criterios,
) -> None:
    candidatas = (
        Candidata("Madrid Data", "https://a.example", FUENTE_DIRECTORIO, provincia="Almería"),
        Candidata("Sevilla Data", "https://b.example", FUENTE_DIRECTORIO, provincia="Sevilla"),
    )

    dentro, fuera = filtrar_por_ambito(candidatas, criterios=criterios)

    assert [c.nombre for c in fuera] == ["Madrid Data"]
    assert [c.nombre for c in dentro] == ["Sevilla Data"]


def test_una_candidata_sin_provincia_conocida_no_se_descarta(
    criterios: Criterios,
) -> None:
    candidatas = (
        Candidata("Sin Provincia", "https://a.example", FUENTE_BUSCADOR),
        Candidata("Region", "https://b.example", FUENTE_DIRECTORIO, provincia="Andalucía"),
    )

    dentro, fuera = filtrar_por_ambito(candidatas, criterios=criterios)

    assert fuera == ()
    assert [c.nombre for c in dentro] == ["Sin Provincia", "Region"]


def test_el_informe_dice_cuantas_candidatas_quedan_sin_provincia(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    """La provincia «Andalucía» no es una provincia: se queda, pero se dice.

    Los parques no cuentan: declaran Sevilla, que es una provincia conocida y
    está en el ámbito.
    """
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

    del_directorio = [c for c in informe.candidatas if c.fuente == FUENTE_DIRECTORIO]
    assert informe.descartadas_ambito == ()
    assert informe.sin_provincia == len(del_directorio) == 3


# --- T3: alta sin duplicar ---------------------------------------------------


def test_el_alta_guarda_la_empresa_como_prospeccion_con_su_web(
    conexion: sqlite3.Connection,
) -> None:
    candidatas = (
        Candidata("Ayesa", "https://busqueda.example", FUENTE_BUSCADOR, web="https://ayesa.com"),
    )

    resultado = alta_candidatas(candidatas, conexion=conexion, ahora=AHORA)

    fila = conexion.execute(
        "SELECT nombre, nombre_normalizado, web, tipo_objetivo FROM empresas"
    ).fetchone()
    assert resultado.creadas == ("Ayesa",)
    assert fila["nombre"] == "Ayesa"
    assert fila["nombre_normalizado"] == "ayesa"
    assert fila["web"] == "https://ayesa.com"
    assert fila["tipo_objetivo"] == "prospeccion"


def test_no_duplica_una_empresa_que_ya_existe(conexion: sqlite3.Connection) -> None:
    conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, tipo_objetivo, creada_en)"
        " VALUES ('Indra Sistemas', 'indra sistemas', 'oferta', '2026-11-01T00:00:00+00:00')"
    )
    conexion.commit()
    candidatas = (
        Candidata("Indra Sistemas, S.A.", "https://a.example", FUENTE_DIRECTORIO),
        Candidata("Ayesa", "https://b.example", FUENTE_BUSCADOR, web="https://ayesa.com"),
    )

    resultado = alta_candidatas(candidatas, conexion=conexion, ahora=AHORA)

    assert resultado.creadas == ("Ayesa",)
    assert resultado.ya_existian == ("Indra Sistemas, S.A.",)
    total = conexion.execute("SELECT COUNT(*) FROM empresas").fetchone()[0]
    assert total == 2


def test_sin_guardar_no_escribe_nada_pero_cuenta_lo_que_haria(
    conexion: sqlite3.Connection,
) -> None:
    candidatas = (Candidata("Ayesa", "https://b.example", FUENTE_BUSCADOR),)

    resultado = alta_candidatas(candidatas, conexion=conexion, escribir=False, ahora=AHORA)

    assert resultado.creadas == ("Ayesa",)
    assert conexion.execute("SELECT COUNT(*) FROM empresas").fetchone()[0] == 0


def test_una_web_ya_usada_por_otra_empresa_no_se_repite(
    conexion: sqlite3.Connection,
) -> None:
    """`empresas.web` es UNIQUE: pisarla reventaría el alta de la candidata."""
    conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, web, tipo_objetivo, creada_en)"
        " VALUES ('Otra', 'otra', 'https://ayesa.com', 'oferta', '2026-11-01T00:00:00+00:00')"
    )
    conexion.commit()
    candidatas = (
        Candidata("Ayesa", "https://b.example", FUENTE_BUSCADOR, web="https://ayesa.com"),
    )

    resultado = alta_candidatas(candidatas, conexion=conexion, ahora=AHORA)

    fila = conexion.execute(
        "SELECT web FROM empresas WHERE nombre_normalizado = 'ayesa'"
    ).fetchone()
    assert resultado.creadas == ("Ayesa",)
    assert fila["web"] is None
    assert resultado.avisos


# --- T4: tope por pasada -----------------------------------------------------


def test_el_reparto_por_turnos_da_una_candidata_a_cada_fuente_por_vuelta() -> None:
    candidatas = (
        Candidata("A1", "https://a.example", "fuente_a"),
        Candidata("A2", "https://a.example", "fuente_a"),
        Candidata("A3", "https://a.example", "fuente_a"),
        Candidata("B1", "https://b.example", "fuente_b"),
    )

    propuestas, truncadas = repartir_por_turnos(candidatas, 3)

    assert [c.nombre for c in propuestas] == ["A1", "B1", "A2"]
    assert [c.nombre for c in truncadas] == ["A3"]


def test_el_reparto_por_turnos_no_pierde_ni_inventa_candidatas() -> None:
    candidatas = tuple(
        Candidata(f"{fuente} {numero}", "https://a.example", fuente)
        for fuente, cuantas in (("a", 7), ("b", 2), ("c", 4))
        for numero in range(cuantas)
    )

    propuestas, truncadas = repartir_por_turnos(candidatas, 5)

    assert len(propuestas) == 5
    assert len(propuestas) + len(truncadas) == len(candidatas)
    assert {c.nombre for c in (*propuestas, *truncadas)} == {
        c.nombre for c in candidatas
    }


def test_ninguna_fuente_se_queda_en_cero_cuando_aporta_candidatas(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    """El tope se reparte por turnos: con tope 5, entra al menos una de cada."""
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router, "https://ayesa.com/")

        informe = _descubrir(conexion, politica, criterios, precios, tope=5)

    con_candidatas = {f.nombre for f in informe.fuentes if f.candidatas}
    assert len(informe.candidatas) == 5
    assert set(informe.propuestas_por_fuente) == con_candidatas
    assert all(cantidad >= 1 for cantidad in informe.propuestas_por_fuente.values())


def test_una_fuente_enorme_no_deja_en_cero_a_una_pequena(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El caso real: 120 candidatas de una fuente y 3 de otra, con tope 10."""
    enorme = Parque(
        fuente="parque_enorme",
        provincia="Sevilla",
        url=URL_PARQUE_SEVILLA,
        parser=lambda _texto: [f"Empresa {numero}" for numero in range(120)],
    )
    monkeypatch.setattr(descubrir_mod, "PARQUES", (enorme,))

    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios, tope=10)

    propuestas = informe.propuestas_por_fuente
    assert len(informe.candidatas) == 10
    assert propuestas[FUENTE_DIRECTORIO] >= 1
    assert propuestas["parque_enorme"] >= 1
    assert len(informe.truncadas) == 113


def test_el_tope_nuevo_es_cien_y_se_respeta(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El tope de la pasada es 100 y corta en 100, no en 25.

    El parque de prueba devuelve 120 nombres sin pasar por un parser de HTML: lo
    que se mide aquí es el tope, no la lectura.
    """
    muchas = Parque(
        fuente="parque_muchas",
        provincia="Sevilla",
        url=URL_PARQUE_SEVILLA,
        parser=lambda _texto: [f"Empresa {numero}" for numero in range(120)],
    )
    monkeypatch.setattr(descubrir_mod, "PARQUES", (muchas,))

    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

    # 120 empresas del parque y 3 del directorio, sin repetidas: caben 100 y
    # quedan 23 fuera. Con el tope viejo (25) se habrían propuesto 25.
    assert informe.tope == 100
    assert len(informe.candidatas) == 100
    assert len(informe.truncadas) == 23


def test_respeta_el_tope_de_candidatas_por_pasada(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios, tope=2)

    assert informe.tope == 2
    assert len(informe.candidatas) == 2
    assert informe.truncadas


def test_el_tope_por_defecto_sale_de_config(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

    assert informe.tope == precios.presupuesto.max_candidatas_por_pasada == 100


def test_no_repite_la_misma_empresa_dos_veces_en_la_misma_pasada(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    """Las siete páginas del directorio repiten empresas: una sola candidata."""
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

    nombres = [c.nombre for c in informe.candidatas]
    assert len(nombres) == len(set(nombres))
    assert nombres.count("Intellias") == 1


# --- Allowlist y tolerancia a fallos ----------------------------------------


def test_no_se_lee_ningun_dominio_fuera_de_la_allowlist(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    """El buscador es la única excepción, y está documentada.

    Los enlaces que aparecen en el texto de una fuente no se descargan: se lee
    la página de la fuente, no lo que enlaza.
    """
    html = HTML_DIRECTORIO.replace(
        "</article>",
        '<p>Fuente: <a href="https://sitio-inventado.example/empresas">lista</a></p>'
        "</article>",
    )
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router, html)
        _mock_parques(router)
        _mock_buscador(router, "https://sitio-inventado.example/empresas")

        _descubrir(conexion, politica, criterios, precios)

        hosts = {llamada.request.url.host for llamada in router.calls}

    assert "sitio-inventado.example" not in hosts
    assert hosts == {
        "spanishtoptechcompanies.com",
        "sevillatechpark.es",
        "www.aeropolis.es",
        "html.duckduckgo.com",
    }
    # Todo lo que no es el buscador tiene que estar en la allowlist.
    assert hosts - {"html.duckduckgo.com"} <= politica.dominios_permitidos


def test_una_fuente_que_falla_no_rompe_las_demas(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        router.get(ROBOTS_BUSCADOR).mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        )

        informe = _descubrir(conexion, politica, criterios, precios)

    # El orden es el del reparto por turnos; lo que importa aquí es que las vías
    # que responden siguen aportando aunque el buscador se caiga. El PTA ya no
    # se consulta (Málaga salió del ámbito), así que la única fuente caída es el
    # buscador.
    assert {c.nombre for c in informe.candidatas} == {
        "Intellias",
        "EPAM Systems",
        "Indra",
        *EMPRESAS_SEVILLA,
        *EMPRESAS_AEROPOLIS,
    }
    caidas = [fuente.nombre for fuente in informe.fuentes if fuente.error]
    assert caidas == [FUENTE_BUSCADOR]
    assert informe.errores


def test_una_pagina_del_directorio_que_falla_no_tumba_el_directorio(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_DIRECTORIO).mock(
            return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
        )
        router.get(PAGINA_DIRECTORIO).mock(
            return_value=httpx.Response(200, text=HTML_DIRECTORIO)
        )
        for ruta in RUTAS_DIRECTORIO[1:]:
            router.get(DIRECTORIO_BASE + ruta).mock(
                return_value=httpx.Response(500, text="error")
            )
        _mock_parques(router)
        _mock_buscador(router)

        informe = _descubrir(conexion, politica, criterios, precios)

    directorio = informe.fuentes[0]
    assert directorio.error is None
    assert directorio.avisos
    del_directorio = [
        c.nombre for c in informe.candidatas if c.fuente == FUENTE_DIRECTORIO
    ]
    assert del_directorio == ["Intellias", "EPAM Systems", "Indra"]


def test_la_cache_evita_repetir_las_consultas_al_buscador(
    conexion: sqlite3.Connection,
    politica: Politica,
    criterios: Criterios,
    precios: Precios,
) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_directorio(router)
        _mock_parques(router)
        _mock_buscador(router, "https://ayesa.com/")
        primera = _descubrir(conexion, politica, criterios, precios)

        segunda = _descubrir(conexion, politica, criterios, precios)

        assert {c.nombre for c in segunda.candidatas} == {
            "Intellias",
            "EPAM Systems",
            "Indra",
            *EMPRESAS_SEVILLA,
            *EMPRESAS_AEROPOLIS,
            "Ayesa",
        }
        assert [c.nombre for c in segunda.candidatas] == [
            c.nombre for c in primera.candidatas
        ]
        # La segunda pasada no vuelve a pedir lo que ya está en caché. Las
        # peticiones son las de `robots.txt` (directorio, buscador y los dos
        # parques que quedan en el ámbito), las siete páginas del directorio,
        # una página de cada parque y las seis consultas de la primera pasada.
        # El PTA ya no se pide: su dominio salió de la allowlist.
        assert router.calls.call_count == (
            2  # robots.txt del directorio y del buscador
            + 2  # robots.txt de los dos parques
            + len(RUTAS_DIRECTORIO)
            + 2  # una página de cada parque
            + len(CONSULTAS_BUSCADOR)
        )


# --- Buscador: de dominios a nombres ---------------------------------------


def test_el_nombre_de_la_empresa_sale_del_dominio() -> None:
    assert nombre_desde_dominio("www.ayesa.com") == "Ayesa"
    assert nombre_desde_dominio("the-workshop.com") == "The Workshop"
    assert nombre_desde_dominio("nttdata.com") == "Nttdata"


def test_la_busqueda_descarta_agregadores_y_fuentes(
    politica: Politica,
) -> None:
    html = _html_buscador(
        "https://www.linkedin.com/company/acme",
        "https://www.tecnoempleo.com/ofertas",
        "https://www.diariodesevilla.es/economia/",
        "https://ayesa.com/",
        "https://ayesa.com/otra-pagina",
    )

    assert dominios_de_busqueda(html, politica=politica) == ["ayesa.com"]


def test_la_busqueda_no_devuelve_dominios_de_una_sola_etiqueta(
    politica: Politica,
) -> None:
    html = _html_buscador("https://localhost/", "https://ayesa.com/")

    assert dominios_de_busqueda(html, politica=politica) == ["ayesa.com"]
