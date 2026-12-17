"""Pruebas de `robots.txt`: comodines, precedencia, caché y fallo (S2).

La regla que se prueba: si `robots.txt` no se puede leer, no se descarga.
Se usa `respx` (sin red) y una base SQLite temporal (nunca la del proyecto).

Los casos de comodines y precedencia salen de RFC 9309 y de `robots.txt`
reales: `urllib.robotparser` no aplica `*`, así que con el parser de la
biblioteca estándar `Disallow: /api/*` (Remotive) no denegaba nada.
"""

from __future__ import annotations

import dataclasses
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx

from opus_auspex.config import Politica, cargar_fuentes
from opus_auspex.datos.db import preparar
from opus_auspex.tools import robots

URL = "https://boe.es/boe/dias/2026/11/06/"
ROBOTS_URL = "https://boe.es/robots.txt"
AHORA = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def politica() -> Politica:
    """Política real de `config/fuentes.yaml`: ningún límite se inventa."""
    return cargar_fuentes()


@pytest.fixture()
def conexion(tmp_path: Path) -> sqlite3.Connection:
    base = preparar(tmp_path / "test.sqlite")
    yield base
    base.close()


def _decidir(
    conexion: sqlite3.Connection,
    politica: Politica,
    url: str = URL,
    *,
    momento: datetime = AHORA,
) -> robots.DecisionRobots:
    with httpx.Client(
        timeout=politica.timeout_seg,
        headers={"User-Agent": politica.user_agent},
    ) as cliente:
        return robots.decidir(
            conexion, url, politica=politica, cliente=cliente, ahora=lambda: momento
        )


def test_robots_que_permite_la_ruta_deja_pasar(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /privado\n")
        )
        decision = _decidir(conexion, politica)

    assert decision.permitido


def test_robots_que_deniega_la_ruta_la_deniega(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        )
        decision = _decidir(conexion, politica)

    assert not decision.permitido
    assert "robots.txt" in decision.motivo


def test_robots_que_nos_deniega_por_nombre_usa_el_ua_propio(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """El robots.txt puede bloquearnos por nombre: se decide con nuestro UA."""
    with respx.mock(assert_all_called=False) as router:
        ruta = router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text="User-agent: opus-auspex\nDisallow: /\n")
        )
        decision = _decidir(conexion, politica)

    assert not decision.permitido
    assert ruta.calls[0].request.headers["user-agent"] == politica.user_agent


@pytest.mark.parametrize("estado", [404, 410])
def test_sin_robots_se_permite(
    conexion: sqlite3.Connection, politica: Politica, estado: int
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(return_value=httpx.Response(estado))
        decision = _decidir(conexion, politica)

    assert decision.permitido


@pytest.mark.parametrize("estado", [401, 403, 500, 502, 503])
def test_si_robots_no_se_puede_leer_se_deniega(
    conexion: sqlite3.Connection, politica: Politica, estado: int
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(return_value=httpx.Response(estado))
        decision = _decidir(conexion, politica)

    assert not decision.permitido


def test_un_timeout_deniega(conexion: sqlite3.Connection, politica: Politica) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(side_effect=httpx.ConnectTimeout("sin respuesta"))
        decision = _decidir(conexion, politica)

    assert not decision.permitido


def test_un_error_de_red_deniega(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(side_effect=httpx.ConnectError("sin ruta"))
        decision = _decidir(conexion, politica)

    assert not decision.permitido


def test_contenido_ilegible_deniega(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, content=b"\xff\xfe\x00basura")
        )
        decision = _decidir(conexion, politica)

    assert not decision.permitido


def test_robots_vacio_deniega(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """Un 200 sin directivas no es una autorización legible: se deniega."""
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(return_value=httpx.Response(200, text="   \n\n"))
        decision = _decidir(conexion, politica)

    assert not decision.permitido


def test_la_politica_puede_permitir_si_robots_falla(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """`robots_si_falla` sale de config/fuentes.yaml, no del código."""
    permisiva = dataclasses.replace(politica, robots_si_falla="permitir")
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(return_value=httpx.Response(503))
        decision = _decidir(conexion, permisiva)

    assert decision.permitido


def test_la_cache_evita_la_segunda_peticion(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    with respx.mock(assert_all_called=False) as router:
        ruta = router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        )
        _decidir(conexion, politica)
        _decidir(conexion, politica)

    assert ruta.call_count == 1


def test_la_cache_caduca_a_las_24_horas(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    caducado = AHORA - timedelta(hours=politica.robots_cache_horas + 1)
    conexion.execute(
        "INSERT INTO cache_robots (dominio, descargado_en, http_status, contenido)"
        " VALUES (?, ?, ?, ?)",
        ("boe.es", caducado.isoformat(), 200, "User-agent: *\nDisallow: /\n"),
    )
    conexion.commit()

    with respx.mock(assert_all_called=False) as router:
        ruta = router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
        )
        decision = _decidir(conexion, politica)

    assert ruta.call_count == 1
    assert decision.permitido


# --- Comodines, `$` y precedencia de reglas (RFC 9309) ---------------------

#: `robots.txt` de Remotive tal y como se midió: comodín de prefijo y de query.
REMOTIVE = "User-agent: *\nDisallow: /api/*\nDisallow: /jobs/*\nDisallow: /*search=\n"


def test_un_comodin_de_prefijo_deniega_la_ruta(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """El caso medido en Remotive: `Disallow: /api/*` deniega `/api/...`."""
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(return_value=httpx.Response(200, text=REMOTIVE))
        decision = _decidir(conexion, politica, "https://boe.es/api/remote-jobs")

    assert not decision.permitido


def test_un_comodin_de_query_deniega_solo_la_url_con_query(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """`Disallow: /*search=` deniega `/jobs?search=datos` y no `/jobs`."""
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(return_value=httpx.Response(200, text=REMOTIVE))
        con_query = _decidir(conexion, politica, "https://boe.es/jobs?search=datos")
        sin_query = _decidir(conexion, politica, "https://boe.es/jobs")

    assert not con_query.permitido
    assert sin_query.permitido


def test_un_comodin_de_subruta_deniega_la_subruta(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """`Disallow: /jobs/*` deniega `/jobs/123`."""
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(return_value=httpx.Response(200, text=REMOTIVE))
        decision = _decidir(conexion, politica, "https://boe.es/jobs/123")

    assert not decision.permitido


def test_el_dolar_ancla_el_final_de_la_ruta(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """`Disallow: /*.pdf$` deniega `/informe.pdf` y no `/informe.pdf?x=1`."""
    robots_txt = "User-agent: *\nDisallow: /*.pdf$\n"
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=robots_txt)
        )
        con_pdf = _decidir(conexion, politica, "https://boe.es/informe.pdf")
        con_query = _decidir(conexion, politica, "https://boe.es/informe.pdf?x=1")

    assert not con_pdf.permitido
    assert con_query.permitido


def test_un_allow_mas_especifico_se_salta_el_disallow_raiz(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """`Allow: /publico/` + `Disallow: /`: `/publico/x` pasa y `/privado` no."""
    robots_txt = "User-agent: *\nAllow: /publico/\nDisallow: /\n"
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=robots_txt)
        )
        publico = _decidir(conexion, politica, "https://boe.es/publico/x")
        privado = _decidir(conexion, politica, "https://boe.es/privado")

    assert publico.permitido
    assert not privado.permitido


@pytest.mark.parametrize(
    ("robots_txt", "url", "permitido"),
    [
        pytest.param(
            "User-agent: *\nAllow: /\nDisallow: /privado/\n",
            "https://boe.es/privado/x",
            False,
            id="disallow-mas-largo-gana",
        ),
        pytest.param(
            "User-agent: *\nAllow: /publico/\nDisallow: /\n",
            "https://boe.es/publico/x",
            True,
            id="allow-mas-largo-gana",
        ),
        pytest.param(
            "User-agent: *\nAllow: /pagina\nDisallow: /pagina\n",
            "https://boe.es/pagina",
            True,
            id="empate-gana-allow",
        ),
        pytest.param(
            "User-agent: *\nDisallow: /pagina\nAllow: /pagina\n",
            "https://boe.es/pagina",
            True,
            id="empate-gana-allow-sin-importar-el-orden",
        ),
    ],
)
def test_la_regla_mas_larga_gana_y_el_empate_es_allow(
    conexion: sqlite3.Connection,
    politica: Politica,
    robots_txt: str,
    url: str,
    permitido: bool,
) -> None:
    """RFC 9309: gana la regla más específica; a igual longitud, `Allow`."""
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=robots_txt)
        )
        decision = _decidir(conexion, politica, url)

    assert decision.permitido is permitido


def test_el_grupo_por_nombre_gana_sobre_el_comodin(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """`OpusAuspex` gana sobre `*`: el grupo `*` no se suma al grupo propio."""
    robots_txt = "User-agent: *\nDisallow: /\n\nUser-agent: opus-auspex\nAllow: /\n"
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=robots_txt)
        )
        decision = _decidir(conexion, politica)

    assert decision.permitido


def test_los_grupos_repetidos_del_mismo_agente_se_suman(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """RFC 9309: dos bloques con el mismo `User-agent` se combinan.

    `urllib.robotparser` se quedaba con el primero y aprobaba `/empleo/1`.
    """
    robots_txt = "User-agent: *\nDisallow: /jobs\n\nUser-agent: *\nDisallow: /empleo\n"
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=robots_txt)
        )
        del_segundo = _decidir(conexion, politica, "https://boe.es/empleo/1")
        del_primero = _decidir(conexion, politica, "https://boe.es/jobs")

    assert not del_segundo.permitido
    assert not del_primero.permitido


def test_un_grupo_de_otro_agente_no_nos_aplica(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """Las reglas de otro `User-agent` no nos afectan: solo las nuestras o `*`."""
    robots_txt = "User-agent: otro-bot\nDisallow: /\n"
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=robots_txt)
        )
        decision = _decidir(conexion, politica)

    assert decision.permitido


def test_crawl_delay_se_ignora(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """`Crawl-delay` no cambia la decisión: el ritmo lo pone nuestro limitador."""
    robots_txt = "User-agent: *\nCrawl-delay: 30\nDisallow: /privado\n"
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text=robots_txt)
        )
        permitida = _decidir(conexion, politica)
        denegada = _decidir(conexion, politica, "https://boe.es/privado")

    assert permitida.permitido
    assert not denegada.permitido


def test_el_parser_sin_reglas_permite_todo(politica: Politica) -> None:
    """RFC 9309: sin reglas no hay prohibición, aunque el archivo esté vacío.

    Nota: `decidir` sigue aplicando la política de fallo a un cuerpo en blanco
    (`test_robots_vacio_deniega`); esto prueba el parser, que es lo que el RFC
    define.
    """
    for texto in ("", "\n\n", "# solo un comentario\n", "User-agent: *\n"):
        reglas = robots.ReglasRobots.desde_texto(texto)
        assert reglas.permite("https://boe.es/lo/que/sea?a=1", politica.user_agent)


def test_robots_solo_con_comentarios_permite(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """Un `robots.txt` con comentarios y ninguna regla permite todo."""
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text="# nada que prohibir\n\n")
        )
        decision = _decidir(conexion, politica)

    assert decision.permitido


def test_robots_no_acaba_en_cache_paginas(
    conexion: sqlite3.Connection, politica: Politica
) -> None:
    """Un robots.txt no es una fuente citable: vive en su propia tabla."""
    with respx.mock(assert_all_called=False) as router:
        router.get(ROBOTS_URL).mock(
            return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
        )
        _decidir(conexion, politica)

    assert conexion.execute("SELECT COUNT(*) FROM cache_paginas").fetchone()[0] == 0
    fila = conexion.execute("SELECT dominio, http_status FROM cache_robots").fetchone()
    assert (fila["dominio"], fila["http_status"]) == ("boe.es", 200)
