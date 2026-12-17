"""Pruebas de la ingesta de ofertas (S1).

Todo con `respx` y una base SQLite temporal: ninguna prueba toca la red real ni
`data/`. Lo que se comprueba, en el orden en que importa:

- Una línea con solo la URL se descarga con `leer_url`.
- Una línea `URL<TAB>TEXTO` **no hace ninguna petición de red** y usa el texto
  pegado. Es lo que permite procesar una oferta de un dominio prohibido sin
  consultarlo: la allowlist no se relaja, simplemente no se pide nada.
- Una URL de un dominio prohibido **sin** texto pegado se rechaza y se informa;
  **con** texto pegado se acepta.
- Los comentarios y las líneas vacías se ignoran.
- Una oferta sin título o sin URL se descarta y se cuenta con su motivo.
- Una fuente sin adaptador se salta y se dice; un fallo de una fuente no tumba
  la ingesta.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx
import trafilatura

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.datos.db import preparar
from opus_auspex.ofertas import ingesta

#: Dominio permitido en `config/fuentes.yaml` (plataforma Tecnoempleo).
URL_PAGINA = "https://www.tecnoempleo.com/ofertas/analista-datos"
ROBOTS_PAGINA = "https://www.tecnoempleo.com/robots.txt"

#: Dominio prohibido en `config/fuentes.yaml`: el agente no lo consulta nunca.
URL_PROHIBIDA = "https://www.linkedin.com/jobs/view/1234567890"

#: Endpoint JSON del único adaptador que existe hoy.
URL_MANFRED = "https://www.getmanfred.com/api/v2/public/offers"

#: Fecha de referencia de las pruebas: el "hoy" de la ingesta, nunca el reloj.
HOY = date(2026, 11, 10)

#: Texto de la página de fixture, con la forma que documenta el módulo: primera
#: línea = título y líneas `Clave: valor` para los campos.
TEXTO_PAGINA = (
    "Prácticas de datos en SQL y Power BI\n"
    "Empresa: Acme Analítica (ficticia)\n"
    "Ubicación: Sevilla\n"
    "Modalidad: Presencial\n"
    "Salario: 900 EUR/mes\n"
    "Fecha límite: 2026-12-31\n"
    "Buscamos una persona en prácticas para construir dashboards en Power BI y "
    "consultas SQL sobre el almacén de datos."
)

HTML_PAGINA = f"<html><body><article><p>{TEXTO_PAGINA}</p></article></body></html>"


@pytest.fixture()
def politica() -> Politica:
    return cargar_fuentes()


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


@pytest.fixture()
def extraccion(monkeypatch: pytest.MonkeyPatch) -> str:
    """Fija la extracción de trafilatura: la prueba no depende de su heurística."""
    monkeypatch.setattr(trafilatura, "extract", lambda *args, **kwargs: TEXTO_PAGINA)
    return TEXTO_PAGINA


def bandeja(tmp_path: Path, *lineas: str) -> Path:
    """Escribe una bandeja manual temporal con esas líneas."""
    ruta = tmp_path / "entrada_urls.txt"
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    return ruta


def pegado(url: str, texto: str) -> list[str]:
    """Líneas de una entrada con el texto pegado: la primera tras el tabulador
    y las demás con sangría, que es como se pega un texto de varias líneas."""
    lineas = texto.splitlines()
    return [f"{url}\t{lineas[0]}", *(f"\t{linea}" for linea in lineas[1:])]


def _robots(router: respx.MockRouter) -> respx.Route:
    return router.get(ROBOTS_PAGINA).mock(
        return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
    )


# --- Bandeja manual: las dos formas -----------------------------------------


def test_una_linea_con_solo_la_url_se_descarga(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
    extraccion: str,
) -> None:
    ruta = bandeja(tmp_path, URL_PAGINA)

    with respx.mock(assert_all_called=False) as router:
        _robots(router)
        pagina = router.get(URL_PAGINA).mock(
            return_value=httpx.Response(200, text=HTML_PAGINA)
        )

        informe = ingesta.ingerir(
            politica=politica,
            conexion=conexion,
            ruta_bandeja=ruta,
            solo_bandeja=True,
            hoy=HOY,
            esperar=lambda _segundos: None,
        )

    assert pagina.called
    assert len(informe.ofertas) == 1
    oferta = informe.ofertas[0]
    assert oferta["url"] == URL_PAGINA
    assert oferta["titulo"] == "Prácticas de datos en SQL y Power BI"
    assert oferta["empresa"] == "Acme Analítica (ficticia)"
    assert oferta["ciudad"] == "Sevilla"
    assert oferta["modalidad"] == "Presencial"
    assert oferta["retribucion_texto"] == "900 EUR/mes"
    assert oferta["fecha_limite"] == "2026-12-31"
    assert oferta["estado"] == "Activa"
    assert oferta["compatible_200h"] == "No verificado"


def test_una_linea_con_texto_pegado_no_hace_ninguna_peticion(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """La segunda forma de la bandeja es la que sirve para dominios prohibidos."""
    ruta = bandeja(tmp_path, *pegado(URL_PROHIBIDA, TEXTO_PAGINA))

    with respx.mock(assert_all_called=False) as router:
        cualquiera = router.route(url__regex=".*").mock(
            return_value=httpx.Response(200, text="no se debería pedir nada")
        )

        informe = ingesta.ingerir(
            politica=politica,
            conexion=conexion,
            ruta_bandeja=ruta,
            solo_bandeja=True,
            hoy=HOY,
            esperar=lambda _segundos: None,
        )

    assert not cualquiera.called
    assert informe.descartes == ()
    assert len(informe.ofertas) == 1
    assert informe.ofertas[0]["url"] == URL_PROHIBIDA
    assert informe.ofertas[0]["titulo"] == "Prácticas de datos en SQL y Power BI"


def test_una_url_prohibida_sin_texto_pegado_se_rechaza_y_se_informa(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    ruta = bandeja(tmp_path, URL_PROHIBIDA)

    with respx.mock(assert_all_called=False) as router:
        cualquiera = router.route(url__regex=".*").mock(
            return_value=httpx.Response(200, text="no se debería pedir nada")
        )

        informe = ingesta.ingerir(
            politica=politica,
            conexion=conexion,
            ruta_bandeja=ruta,
            solo_bandeja=True,
            hoy=HOY,
            esperar=lambda _segundos: None,
        )

    assert not cualquiera.called
    assert informe.ofertas == ()
    assert len(informe.descartes) == 1
    descarte = informe.descartes[0]
    assert descarte.url == URL_PROHIBIDA
    assert "dominio no permitido" in descarte.motivo
    # El motivo dice cómo resolverlo: pegando el texto en la misma línea.
    assert "tabulador" in descarte.motivo


def test_los_comentarios_y_las_lineas_vacias_se_ignoran(tmp_path: Path) -> None:
    ruta = bandeja(
        tmp_path,
        "# Comentario de cabecera",
        "",
        "   ",
        URL_PAGINA,
        *pegado(URL_PROHIBIDA, TEXTO_PAGINA),
    )

    entradas = ingesta.leer_bandeja(ruta)

    assert [entrada.url for entrada in entradas] == [URL_PAGINA, URL_PROHIBIDA]
    assert entradas[0].texto is None
    assert entradas[1].texto == TEXTO_PAGINA
    assert [entrada.linea for entrada in entradas] == [4, 5]


def test_una_bandeja_que_no_existe_no_es_un_error(
    politica: Politica, conexion: sqlite3.Connection, tmp_path: Path
) -> None:
    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=tmp_path / "no-existe.txt",
        solo_bandeja=True,
        hoy=HOY,
    )

    assert informe.ofertas == ()
    assert informe.entradas_bandeja == 0
    assert any("no existe" in aviso.lower() for aviso in informe.avisos)


# --- Descartes de la ingesta ------------------------------------------------


def test_un_texto_sin_titulo_se_descarta_y_se_cuenta(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    ruta = bandeja(tmp_path, *pegado(URL_PAGINA, "Empresa: Acme\nModalidad: Remoto"))

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=ruta,
        solo_bandeja=True,
        hoy=HOY,
    )

    assert informe.ofertas == ()
    assert len(informe.descartes) == 1
    assert "título" in informe.descartes[0].motivo


def test_una_oferta_de_fuente_sin_url_o_sin_titulo_se_descarta_y_se_cuenta(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La ingesta no se fía del adaptador: comprueba y cuenta lo que descarta."""
    brutas = [
        {
            "titulo": "Prácticas de datos",
            "empresa": "Acme",
            "ubicacion": "Sevilla, España",
            "url": "https://www.getmanfred.com/ofertas-empleo/1/practicas",
            "fecha_publicacion": "2026-11-01T10:00:00.000Z",
            "descripcion": "SQL, Power BI",
            "salario_texto": "900 - 1000 €",
            "fuente": "manfred",
        },
        {
            "titulo": "",
            "empresa": "Beta",
            "ubicacion": "Madrid",
            "url": "https://www.getmanfred.com/ofertas-empleo/2/sin-titulo",
            "fecha_publicacion": "",
            "descripcion": "",
            "salario_texto": "",
            "fuente": "manfred",
        },
        {
            "titulo": "Oferta sin URL",
            "empresa": "Gamma",
            "ubicacion": "Huelva",
            "url": "",
            "fecha_publicacion": "",
            "descripcion": "",
            "salario_texto": "",
            "fuente": "manfred",
        },
    ]
    monkeypatch.setattr(ingesta, "buscar_en_fuente", lambda *_, **__: brutas)

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=tmp_path / "vacia.txt",
        fuentes=["Manfred"],
        hoy=HOY,
        esperar=lambda _segundos: None,
    )

    assert len(informe.ofertas) == 1
    assert informe.ofertas[0]["titulo"] == "Prácticas de datos"
    assert informe.ofertas[0]["retribucion_texto"] == "900 - 1000 €"
    assert len(informe.descartes) == 2
    motivos = " ".join(descarte.motivo for descarte in informe.descartes)
    assert "no trae título" in motivos
    assert "no trae URL" in motivos


def test_un_texto_sin_modalidad_no_inventa_modalidad(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """Sin modalidad el filtro deja `carga_desplazamiento` sin puntuar."""
    ruta = bandeja(
        tmp_path,
        *pegado(URL_PAGINA, "Prácticas de datos\nEmpresa: Acme\nUbicación: Sevilla"),
    )

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=ruta,
        solo_bandeja=True,
        hoy=HOY,
    )

    assert informe.ofertas[0]["modalidad"] == ""


def test_una_oferta_de_fuente_conserva_la_modalidad_y_el_estado(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lo que ya calculó el adaptador no se pierde al normalizar la fila.

    Antes se perdía: la oferta se guardaba con `modalidad = NULL` (y por eso
    `carga_desplazamiento` no puntuaba nunca en el track A) y con el `estado`
    por defecto de la fecha, así que una oferta cerrada en origen contaba como
    abierta.
    """
    brutas = [
        {
            "titulo": "Prácticas de datos",
            "empresa": "Acme",
            "ubicacion": "Sevilla, España",
            "ubicaciones_adicionales": "",
            "modalidad": "Remoto",
            "estado": "Caducada",
            "url": "https://www.getmanfred.com/ofertas-empleo/1/practicas",
            "fecha_publicacion": "2026-11-01T10:00:00.000Z",
            "descripcion": "SQL, Power BI",
            "salario_texto": "900 - 1000 €",
            "fuente": "manfred",
        }
    ]
    monkeypatch.setattr(ingesta, "buscar_en_fuente", lambda *_, **__: brutas)

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=tmp_path / "vacia.txt",
        fuentes=["Manfred"],
        hoy=HOY,
        esperar=lambda _segundos: None,
    )

    oferta = informe.ofertas[0]
    assert oferta["modalidad"] == "Remoto"
    assert oferta["estado"] == "Caducada"
    assert oferta["ciudad"] == "Sevilla, España"


def test_una_oferta_de_fuente_conserva_la_fecha_limite_y_la_duracion(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """El adaptador de Tecnoempleo extrae los dos datos: no se tiran al normalizar."""
    brutas = [
        {
            "titulo": "Prácticas de datos",
            "empresa": "Acme",
            "ubicacion": "Sevilla, España",
            "url": "https://www.tecnoempleo.com/practicas-datos/1",
            "fecha_publicacion": "2026-11-01",
            "fecha_limite": "2026-12-31",
            "duracion_texto": "6 meses",
            "descripcion": "SQL, Power BI",
            "salario_texto": "900 - 1000 €",
            "fuente": "tecnoempleo",
        }
    ]
    monkeypatch.setattr(ingesta, "buscar_en_fuente", lambda *_, **__: brutas)

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=tmp_path / "vacia.txt",
        fuentes=["Tecnoempleo"],
        hoy=HOY,
        esperar=lambda _segundos: None,
    )

    oferta = informe.ofertas[0]
    assert oferta["fecha_limite"] == "2026-12-31"
    assert oferta["duracion_texto"] == "6 meses"
    # La fecha límite llega con la misma normalización que el resto: si ya pasó,
    # la oferta no puede quedar como activa.
    assert oferta["estado"] == "Activa"


def test_una_oferta_con_la_ficha_incompleta_se_cuenta(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La ficha que falló no esconde la oferta ni el hecho de que está a medias."""
    brutas = [
        {
            "titulo": "Prácticas de datos",
            "empresa": "Acme",
            "ubicacion": "Sevilla, España",
            "url": "https://www.tecnoempleo.com/practicas-datos/1",
            "fecha_publicacion": "2026-11-01",
            "descripcion": "SQL, Power BI",
            "salario_texto": "",
            "ficha_error": "la ficha devolvió un 500",
            "fuente": "tecnoempleo",
        },
        {
            "titulo": "Analista BI junior",
            "empresa": "Beta",
            "ubicacion": "Dos Hermanas",
            "url": "https://www.tecnoempleo.com/analista-bi/2",
            "fecha_publicacion": "2026-11-01",
            "descripcion": "SQL, Power BI",
            "salario_texto": "",
            "fuente": "tecnoempleo",
        },
    ]
    monkeypatch.setattr(ingesta, "buscar_en_fuente", lambda *_, **__: brutas)

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=tmp_path / "vacia.txt",
        fuentes=["Tecnoempleo"],
        hoy=HOY,
        esperar=lambda _segundos: None,
    )

    assert len(informe.ofertas) == 2
    assert informe.fichas_incompletas == 1


def test_una_fecha_limite_vencida_deja_la_oferta_caducada(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    ruta = bandeja(
        tmp_path,
        *pegado(URL_PAGINA, "Prácticas de datos\nEmpresa: Acme\nFecha límite: 2026-01-31"),
    )

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=ruta,
        solo_bandeja=True,
        hoy=HOY,
    )

    assert informe.ofertas[0]["estado"] == "Caducada"


# --- Fuentes ----------------------------------------------------------------


def test_una_fuente_sin_adaptador_se_salta_y_se_dice(
    politica: Politica, conexion: sqlite3.Connection, tmp_path: Path
) -> None:
    """Glassdoor y los ATS públicos no tienen adaptador y no se consultan.

    Se usan esas dos plataformas de `config/fuentes.yaml` porque no van a tener
    adaptador (Glassdoor es solo lectura manual por la persona), así que la
    prueba no se rompe cada vez que se conecta una fuente nueva ni toca la red.
    """
    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=tmp_path / "vacia.txt",
        fuentes=["Glassdoor", "ATS públicos de empresas"],
        hoy=HOY,
    )

    assert informe.ofertas == ()
    assert [fuente.id for fuente in informe.fuentes] == [
        "Glassdoor",
        "ATS públicos de empresas",
    ]
    for fuente in informe.fuentes:
        assert fuente.saltada is not None
        assert "adaptador" in fuente.saltada
        assert not fuente.consultada


def test_una_fuente_caida_no_tumba_la_ingesta(
    politica: Politica, conexion: sqlite3.Connection, tmp_path: Path
) -> None:
    """Un 500 de una fuente se anota y la ingesta sigue con la bandeja."""
    ruta = bandeja(tmp_path, *pegado(URL_PAGINA, "Prácticas de datos\nEmpresa: Acme"))

    with respx.mock(assert_all_called=False) as router:
        router.get(URL_MANFRED).mock(return_value=httpx.Response(500))

        informe = ingesta.ingerir(
            politica=politica,
            conexion=conexion,
            ruta_bandeja=ruta,
            fuentes=["Manfred"],
            hoy=HOY,
            esperar=lambda _segundos: None,
        )

    assert len(informe.ofertas) == 1
    assert informe.fuentes[0].error is not None
    assert any("Manfred" in aviso for aviso in informe.avisos)


def test_solo_bandeja_no_consulta_ninguna_fuente(
    politica: Politica, conexion: sqlite3.Connection, tmp_path: Path
) -> None:
    ruta = bandeja(tmp_path, *pegado(URL_PAGINA, "Prácticas de datos\nEmpresa: Acme"))

    with respx.mock(assert_all_called=False) as router:
        cualquiera = router.route(url__regex=".*").mock(
            return_value=httpx.Response(200, json=[])
        )

        informe = ingesta.ingerir(
            politica=politica,
            conexion=conexion,
            ruta_bandeja=ruta,
            solo_bandeja=True,
            hoy=HOY,
            esperar=lambda _segundos: None,
        )

    assert not cualquiera.called
    assert informe.fuentes == ()
    assert len(informe.ofertas) == 1


def test_las_plataformas_de_la_configuracion_se_leen_por_nombre() -> None:
    nombres = ingesta.fuentes_de_config()

    assert "Manfred" in nombres
    # Las que no tienen adaptador también aparecen: el informe las nombra.
    assert "Remotive" in nombres


def test_las_ofertas_repetidas_por_url_se_quedan_en_una(
    politica: Politica, conexion: sqlite3.Connection, tmp_path: Path
) -> None:
    ruta = bandeja(
        tmp_path,
        *pegado(URL_PAGINA, "Prácticas de datos\nEmpresa: Acme"),
        *pegado(URL_PAGINA, "Prácticas de datos\nEmpresa: Acme"),
    )

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=ruta,
        solo_bandeja=True,
        hoy=HOY,
    )

    assert len(informe.ofertas) == 1
    assert any("repetidas" in aviso for aviso in informe.avisos)


def test_el_texto_de_la_fuente_llega_a_la_fila_recortado_a_un_tope(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S1: la descripción se guarda, con un tope documentado (T2).

    El tope no es un capricho: el texto guardado es el que se le manda al modelo
    para sacar el empleador, así que lo que no se guarda no se puede citar. Se
    recorta a `MAX_CARACTERES_DESCRIPCION` para que una oferta enorme no se coma
    el presupuesto de entrada de una llamada.
    """
    larga = "Buscamos una persona en prácticas. " * 500
    brutas = [
        {
            "titulo": "Prácticas de datos",
            "empresa": "Acme",
            "ubicacion": "Sevilla, España",
            "url": "https://www.getmanfred.com/ofertas-empleo/1/practicas",
            "fecha_publicacion": "2026-11-01T10:00:00.000Z",
            "descripcion": larga,
            "salario_texto": "900 - 1000 €",
            "fuente": "manfred",
        }
    ]
    monkeypatch.setattr(ingesta, "buscar_en_fuente", lambda *_, **__: brutas)

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=tmp_path / "vacia.txt",
        fuentes=["Manfred"],
        hoy=HOY,
        esperar=lambda _segundos: None,
    )

    descripcion = informe.ofertas[0]["descripcion"]
    assert len(descripcion) <= ingesta.MAX_CARACTERES_DESCRIPCION
    assert larga.startswith(descripcion)
    # El tope es holgado: una oferta normal no se recorta.
    assert ingesta.MAX_CARACTERES_DESCRIPCION >= 4000


def test_el_texto_pegado_a_mano_tambien_se_guarda_en_la_fila(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """La bandeja manual es la otra puerta: su texto también es la descripción."""
    ruta = bandeja(
        tmp_path,
        *pegado(
            URL_PAGINA,
            "Prácticas de datos\nEmpresa: Acme\nUbicación: Sevilla\n"
            "Buscamos una persona para hacer dashboards en Power BI.",
        ),
    )

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=ruta,
        solo_bandeja=True,
        hoy=HOY,
    )

    assert informe.ofertas[0]["descripcion"] == (
        "Buscamos una persona para hacer dashboards en Power BI."
    )


def test_modalidad_remota_se_infiere_del_titulo_si_falta_etiqueta(
    politica: Politica,
    conexion: sqlite3.Connection,
    tmp_path: Path,
) -> None:
    """En alertas de correo sin etiqueta Modalidad:, 'Remote' en el título marca Remoto."""
    ruta = bandeja(
        tmp_path,
        *pegado(
            URL_PAGINA,
            "Data Analyst - Remote from Spain or Portugal\nEmpresa: Acme\nUbicación: Spain",
        ),
    )

    informe = ingesta.ingerir(
        politica=politica,
        conexion=conexion,
        ruta_bandeja=ruta,
        solo_bandeja=True,
        hoy=HOY,
    )

    assert informe.ofertas[0]["modalidad"] == "Remoto"
