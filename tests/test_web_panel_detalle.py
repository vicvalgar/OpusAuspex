"""Pruebas del panel de detalle del ranking (dirección 04 de `design/ranking`).

El ranking ya se agrupa por banda; lo que añade esta pieza es que una fila abra
su ficha en un panel al lado, sin salir de la tabla. El panel pide el cuerpo de
la ficha a `GET /empresa/{id}/panel`, que reutiliza el mismo contexto que la
página completa (`detalle_mod.leer_detalle`): si las dos vistas se separan,
estas pruebas lo dicen.

Ninguna prueba toca `data/agente.sqlite` ni arranca un servidor real: el
`TestClient` habla con la app en memoria.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opus_auspex.datos.db import preparar
from opus_auspex.web import app as web_app

# --- Datos de ejemplo -------------------------------------------------------

#: Cita literal de un dato confirmado: el panel tiene que enseñarla tal cual.
CITA_SECTOR = "Consultoría tecnológica especializada en datos e inteligencia artificial"
CITA_MODALIDAD = "Modelo de trabajo presencial en la oficina de Sevilla"

URL_EMPRESA = "https://panel.example/sobre-nosotros"
URL_EMPLEO = "https://panel.example/empleo"

#: Los 8 campos del MVP, en el orden de `docs/02_ESQUEMA_DATOS.md`.
CAMPOS = (
    "sector",
    "n_empleados",
    "sede_local",
    "modalidad",
    "distancia_min_coche",
    "madurez_datos",
    "practicas_programa",
    "titulo_puesto",
)


def dato(
    valor: object,
    tipo: str,
    confianza: str,
    fuentes: list[dict] | None = None,
) -> dict:
    """Un campo de la ficha con la forma del schema v2."""
    return {
        "valor": valor,
        "tipo": tipo,
        "confianza": confianza,
        "fuentes": fuentes or [],
    }


def fuente(url: str, fecha: str, cita: str) -> dict:
    """Una fuente de la ficha: URL, fecha y cita literal."""
    return {"url": url, "fecha": fecha, "cita": cita}


#: Ficha con dos datos respaldados y el resto sin verificar: es la forma real.
FICHA_CON_DATOS = {
    "empresa": "Alfa Datos",
    "fecha_consulta": "2026-11-06",
    "tipo_objetivo": "oferta",
    "excluida": False,
    "datos": {
        "sector": dato(
            "Tecnología",
            "confirmado",
            "Alta",
            [fuente(URL_EMPRESA, "2026-11-05", CITA_SECTOR)],
        ),
        "n_empleados": dato("No verificado", "no_verificado", "Baja"),
        "sede_local": dato("No verificado", "no_verificado", "Baja"),
        "modalidad": dato(
            "Presencial",
            "confirmado",
            "Alta",
            [fuente(URL_EMPLEO, "2026-11-04", CITA_MODALIDAD)],
        ),
        "distancia_min_coche": dato("No verificado", "no_verificado", "Baja"),
        "madurez_datos": dato("No verificado", "no_verificado", "Baja"),
        "practicas_programa": dato("No verificado", "no_verificado", "Baja"),
        "titulo_puesto": dato("No verificado", "no_verificado", "Baja"),
    },
    "subnotas": {
        "madurez_datos_y_stack": {"nota": 8.0, "evidencia": "Usa SQL y Power BI"},
    },
    "justificacion_nota": "Buena madurez de datos y un desplazamiento asumible.",
}

#: Ficha sin un solo dato respaldado: el panel no puede inventar ninguno.
FICHA_SIN_DATOS = {
    "empresa": "Beta Sin Ficha",
    "fecha_consulta": "2026-11-06",
    "tipo_objetivo": "prospeccion",
    "excluida": False,
    "datos": {
        campo: dato("No verificado", "no_verificado", "Baja") for campo in CAMPOS
    },
    "subnotas": {},
}


def crear_empresa(
    conexion: sqlite3.Connection, nombre: str, *, tipo: str = "oferta"
) -> int:
    """Empresa mínima: nombre, clave normalizada y track."""
    cursor = conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, tipo_objetivo, creada_en)"
        " VALUES (?, ?, ?, '2026-11-06')",
        (nombre, nombre.casefold(), tipo),
    )
    return int(cursor.lastrowid)


def crear_evaluacion(
    conexion: sqlite3.Connection,
    empresa_id: int,
    *,
    nota: float,
    cobertura: float,
    banda: str,
    ficha: dict,
) -> int:
    """Evaluación mínima: lo que la vista de detalle necesita leer."""
    cursor = conexion.execute(
        "INSERT INTO evaluaciones"
        " (empresa_id, fecha_consulta, version_criterios, ficha_json, nota_encaje,"
        "  cobertura, confianza_global, banda)"
        " VALUES (?, '2026-11-06', 3, ?, ?, ?, 'Media', ?)",
        (empresa_id, json.dumps(ficha, ensure_ascii=False), nota, cobertura, banda),
    )
    return int(cursor.lastrowid)


def crear_fuente(
    conexion: sqlite3.Connection,
    evaluacion_id: int,
    campo: str,
    *,
    url: str,
    fecha: str,
    cita: str,
) -> None:
    """Una fila de `fuentes`: la cita literal y el resultado de comprobarla."""
    conexion.execute(
        "INSERT INTO fuentes"
        " (evaluacion_id, campo, url, fecha, cita, http_status, cita_encontrada,"
        "  verificada) VALUES (?, ?, ?, ?, ?, 200, 1, 1)",
        (evaluacion_id, campo, url, fecha, cita),
    )


@pytest.fixture()
def ruta_db(tmp_path: Path) -> Path:
    """Base temporal con tres empresas, una por banda, y sus fichas.

    Alfa tiene datos con cita; Beta no tiene ni un dato respaldado; Gamma existe
    para que haya una tercera banda y el ranking siga agrupando.
    """
    ruta = tmp_path / "panel.sqlite"
    conexion = preparar(ruta)
    try:
        alfa = crear_empresa(conexion, "Alfa Datos")
        evaluacion_alfa = crear_evaluacion(
            conexion,
            alfa,
            nota=8.5,
            cobertura=0.5,
            banda="Prioridad alta",
            ficha=FICHA_CON_DATOS,
        )
        crear_fuente(
            conexion,
            evaluacion_alfa,
            "sector",
            url=URL_EMPRESA,
            fecha="2026-11-05",
            cita=CITA_SECTOR,
        )
        crear_fuente(
            conexion,
            evaluacion_alfa,
            "modalidad",
            url=URL_EMPLEO,
            fecha="2026-11-04",
            cita=CITA_MODALIDAD,
        )

        beta = crear_empresa(conexion, "Beta Sin Ficha", tipo="prospeccion")
        crear_evaluacion(
            conexion,
            beta,
            nota=7.0,
            cobertura=0.9,
            banda="Candidatar",
            ficha=FICHA_SIN_DATOS,
        )

        gamma = crear_empresa(conexion, "Gamma Reserva")
        crear_evaluacion(
            conexion,
            gamma,
            nota=5.5,
            cobertura=0.6,
            banda="Reserva",
            ficha=FICHA_SIN_DATOS,
        )
    finally:
        conexion.commit()
        conexion.close()
    return ruta


@pytest.fixture()
def cliente(ruta_db: Path) -> TestClient:
    """Cliente en memoria sobre la base temporal: no abre ningún puerto."""
    return TestClient(web_app.crear_app(ruta_db))


def _id_empresa(ruta: Path, nombre: str) -> int:
    """Id de una empresa por su nombre, para no fijarlo a mano."""
    conexion = preparar(ruta)
    try:
        fila = conexion.execute(
            "SELECT id FROM empresas WHERE nombre = ?", (nombre,)
        ).fetchone()
    finally:
        conexion.close()
    assert fila is not None, f"la base de la prueba no tiene {nombre!r}"
    return int(fila["id"])


def _fila_html(texto: str, etiqueta: str) -> str:
    """El HTML completo de la fila de un campo de la ficha, `<tr>` incluido."""
    posicion = texto.index(etiqueta)
    inicio = texto.rindex("<tr", 0, posicion)
    fin = texto.index("</tr>", posicion)
    return texto[inicio:fin]


def _grupos_banda(texto: str) -> list[tuple[str, str]]:
    """Título y HTML de cada sección de banda del ranking, en orden.

    Las secciones de banda no se anidan entre sí, así que el primer `</section>`
    que aparece después de la apertura cierra la que se busca.
    """
    grupos: list[tuple[str, str]] = []
    for trozo in re.split(r'<section class="seccion-banda[^"]*"', texto)[1:]:
        seccion = trozo.split("</section>")[0]
        titulo = re.search(r"<h2[^>]*>([^<]+)</h2>", seccion)
        assert titulo is not None, "la sección de banda no tiene título"
        grupos.append((titulo.group(1).strip(), seccion))
    return grupos


# --- El fragmento que pide el panel ----------------------------------------


def test_el_fragmento_devuelve_el_cuerpo_del_detalle_sin_pagina(
    cliente: TestClient, ruta_db: Path
) -> None:
    """El panel pide un trozo de HTML: ni `<!DOCTYPE>`, ni `<html>`, ni `<body>`."""
    alfa = _id_empresa(ruta_db, "Alfa Datos")

    respuesta = cliente.get(f"/empresa/{alfa}/panel")

    assert respuesta.status_code == 200
    assert respuesta.headers["content-type"].startswith("text/html")

    texto = respuesta.text
    # El cuerpo de la ficha, con sus datos y sus citas.
    assert "Datos de la ficha" in texto
    assert "Sector" in texto
    assert CITA_SECTOR in texto
    assert CITA_MODALIDAD in texto
    assert f'<a href="{URL_EMPRESA}" target="_blank" rel="noopener noreferrer">' in texto
    assert "consultada el 2026-11-05" in texto
    # Lo que el JavaScript del ranking necesita encontrar dentro del panel: el
    # título que recibe el foco y el botón de cerrar.
    assert 'id="detalle-titulo"' in texto
    assert "data-cerrar-panel" in texto
    # Y sin nada de la página que lo envuelve.
    for etiqueta in ("<!DOCTYPE", "<html", "<head", "<body"):
        assert etiqueta not in texto, etiqueta


def test_el_fragmento_de_una_empresa_inexistente_devuelve_404(
    cliente: TestClient,
) -> None:
    respuesta = cliente.get("/empresa/9999/panel")

    assert respuesta.status_code == 404
    assert "no encontrada" in respuesta.text.casefold()
    assert "<html" not in respuesta.text


def test_el_panel_y_la_pagina_completa_pintan_el_mismo_cuerpo(
    cliente: TestClient, ruta_db: Path
) -> None:
    """Las dos vistas incluyen la misma plantilla: no pueden contar cosas distintas."""
    alfa = _id_empresa(ruta_db, "Alfa Datos")

    completo = cliente.get(f"/empresa/{alfa}").text
    fragmento = cliente.get(f"/empresa/{alfa}/panel").text

    for etiqueta in ("Sector", "Modalidad", "Sede en zona objetivo"):
        assert _fila_html(completo, etiqueta) == _fila_html(fragmento, etiqueta), etiqueta
    assert "Desglose de la nota" in fragmento
    assert "Desglose de la nota" in completo


# --- La regla de la evidencia también dentro del panel ---------------------


def test_una_empresa_sin_datos_verificados_dice_no_verificado_en_el_panel(
    cliente: TestClient, ruta_db: Path
) -> None:
    """Sin dato no hay valor ni cita: `No verificado` y ninguna fuente inventada."""
    beta = _id_empresa(ruta_db, "Beta Sin Ficha")

    texto = cliente.get(f"/empresa/{beta}/panel").text
    fila = _fila_html(texto, "Sede en zona objetivo")

    assert "No verificado" in fila
    assert "Sin fuente" in fila
    # Ni una URL ni una cita: el dato no tiene respaldo y no se le inventa uno.
    assert "https://" not in fila
    assert "blockquote" not in fila
    assert "dato-no-verificado" in fila
    # Y el resto de la ficha tampoco se rellena con suposiciones.
    assert "No verificado" in texto
    assert "Tecnología" not in texto


# --- El ranking sigue igual, con el panel al lado --------------------------


def test_el_ranking_sigue_agrupado_por_banda_y_conserva_sus_columnas(
    cliente: TestClient,
) -> None:
    """El panel no toca la agrupación, las columnas ni el orden de las bandas."""
    texto = cliente.get("/").text

    grupos = _grupos_banda(texto)
    assert [titulo.rpartition("(")[0].strip() for titulo, _ in grupos] == [
        "Prioridad alta",
        "Candidatar",
        "Reserva",
    ]
    cabecera = grupos[0][1].split("<tbody>")[0]
    for columna in (
        "Empresa",
        "Sector",
        "Mejor oferta",
        "Nota",
        "Cobertura",
    ):
        assert f">{columna}<" in cabecera, columna
    for eliminada in ("Banda", "Agencia", "Confianza", "Ofertas", "Track"):
        assert f">{eliminada}<" not in cabecera, eliminada


def test_el_ranking_tiene_el_panel_y_el_estado_anunciado(
    cliente: TestClient, ruta_db: Path
) -> None:
    """El contenedor del drawer lateral, el anuncio accesible y el control de cada fila."""
    alfa = _id_empresa(ruta_db, "Alfa Datos")

    texto = cliente.get("/").text

    assert 'id="contenedor-ranking"' in texto
    assert 'role="status"' in texto
    assert 'aria-controls="detalle-drawer"' in texto
    assert 'aria-expanded="false"' in texto
    # La empresa sigue siendo un enlace real: sin JavaScript lleva a su ficha.
    assert f'href="/empresa/{alfa}"' in texto
    assert 'id="velo-drawer"' in texto
    assert 'id="detalle-drawer"' in texto


def test_el_ranking_conserva_el_enlace_y_el_nombre_una_sola_vez(
    cliente: TestClient, ruta_db: Path
) -> None:
    """El nombre no se duplica en la fila: un solo sitio donde pulsar."""
    beta = _id_empresa(ruta_db, "Beta Sin Ficha")

    texto = cliente.get("/").text

    assert f'href="/empresa/{beta}"' in texto
    assert texto.count("Beta Sin Ficha") == 1


# --- Barra de cobertura ----------------------------------------------------


def test_el_ranking_v2_no_muestra_monograma(cliente: TestClient) -> None:
    """El rediseño v2 elimina el monograma de las filas del ranking."""
    texto = cliente.get("/").text

    assert 'class="monograma"' not in texto


def test_la_barra_mide_la_cobertura_y_marca_el_umbral_del_40(
    cliente: TestClient,
) -> None:
    """La barra va en la cobertura, que es lo que decide la banda.

    La marca vertical es el umbral de `criterios.yaml`: lo que queda a su
    izquierda fuerza la banda a Reserva.
    """
    fila_alfa = _fila_html(cliente.get("/").text, "Alfa Datos")

    assert 'class="barra-cobertura"' in fila_alfa
    assert 'style="width: 50%"' in fila_alfa
    assert 'class="umbral"' in fila_alfa
    assert "50 %" in fila_alfa


def test_la_nota_ya_no_lleva_barra(cliente: TestClient) -> None:
    """La barra se fue de la nota: el número se lee solo.

    La nota ya se muestra con su cifra, y la banda no la decide ella. Una barra
    en la nota repetía el número con otra forma.
    """
    fila_alfa = _fila_html(cliente.get("/").text, "Alfa Datos")

    assert 'class="barra"' not in fila_alfa
    assert "barra-relleno" not in fila_alfa
