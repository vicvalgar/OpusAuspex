"""Pruebas de la Fase 5a: ranking y exportación CSV (`docs/03_WEB_LOCAL.md`).

Lo que se prueba es la interfaz servida por FastAPI sobre una base temporal:
que el ranking lee de `v_resumen`, que ordena por nota con el desempate del
proyecto, que una empresa de prospección sin ofertas no rompe la página y que el
CSV sale con las 12 columnas de `docs/02_ESQUEMA_DATOS.md`, con `;`, BOM y
escapado correcto.

Ninguna prueba toca `data/agente.sqlite` ni arranca un servidor real: el
`TestClient` habla con la app en memoria y `uvicorn.run` se sustituye.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx
import uvicorn
from fastapi.testclient import TestClient

from opus_auspex.datos.db import conectar, preparar
from opus_auspex.web import app as web_app
from opus_auspex.web.exportacion import COLUMNAS

# --- Datos de ejemplo -------------------------------------------------------

#: Ficha mínima con la forma de `schemas/ficha_empresa.schema.json`: el CSV lee
#: de aquí los campos que no viven en `v_resumen`.
FICHA_ACME = {
    "sector": {"valor": "Tecnología", "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
    "n_empleados": {"valor": "120", "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
    "sede_local": {"valor": "Sí", "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
    "modalidad": {"valor": "Presencial", "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
    "distancia_min_coche": {
        "valor": 25,
        "tipo": "confirmado",
        "confianza": "Alta",
        "fuentes": [],
    },
    "madurez_datos": {"valor": "Alta", "tipo": "confirmado", "confianza": "Media", "fuentes": []},
    "practicas_programa": {"valor": "Sí", "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
    "titulo_puesto": {"valor": "Válido", "tipo": "confirmado", "confianza": "Alta", "fuentes": []},
}


def crear_empresa(
    conexion: sqlite3.Connection,
    nombre: str,
    *,
    tipo: str = "oferta",
    sector: str | None = None,
    subsector: str | None = None,
) -> int:
    """Empresa mínima: nombre, clave normalizada, track y sector."""
    cursor = conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, sector, subsector,"
        " tipo_objetivo, creada_en) VALUES (?, ?, ?, ?, ?, '2026-11-06')",
        (nombre, nombre.casefold(), sector, subsector, tipo),
    )
    return int(cursor.lastrowid)


def crear_evaluacion(
    conexion: sqlite3.Connection,
    empresa_id: int,
    *,
    nota: float | None = 6.5,
    cobertura: float = 0.75,
    confianza: str = "Media",
    banda: str = "Candidatar",
    ficha: dict | None = None,
    fecha: str = "2026-11-06",
    version: int = 3,
) -> int:
    """Evaluación mínima: lo que la vista y el CSV necesitan leer."""
    cursor = conexion.execute(
        "INSERT INTO evaluaciones"
        " (empresa_id, fecha_consulta, version_criterios, ficha_json, nota_encaje,"
        "  cobertura, confianza_global, banda)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            empresa_id,
            fecha,
            version,
            json.dumps(ficha or {}, ensure_ascii=False),
            nota,
            cobertura,
            confianza,
            banda,
        ),
    )
    return int(cursor.lastrowid)


def crear_oferta(
    conexion: sqlite3.Connection,
    empresa_id: int,
    *,
    url: str,
    titulo: str,
    estado: str = "Activa",
    fecha_limite: str | None = None,
    ciudad: str | None = None,
    modalidad: str | None = None,
    distancia_min: int | None = None,
    tipo_titulo: str | None = None,
    empleador: str | None = None,
    empleador_cita: str | None = None,
    publicada_por_agencia: int = 0,
    nivel: str | None = None,
) -> int:
    """Oferta mínima con título legible, que es lo que pinta el ranking.

    `empleador` y `empleador_cita` son las columnas de la migración `004`,
    `publicada_por_agencia` la de la `005` y `nivel` la de la `007`. Se dejan en
    `None` / `0` por defecto para que las pruebas que no hablan de agencias ni
    de niveles sigan escribiendo lo mismo que antes.
    """
    cursor = conexion.execute(
        "INSERT INTO ofertas"
        " (empresa_id, titulo, url, estado, fecha_limite, ciudad, modalidad,"
        "  distancia_min, tipo_titulo, empleador, empleador_cita,"
        "  publicada_por_agencia, nivel, visto_primera_vez, visto_ultima_vez)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '2026-11-06', '2026-11-06')",
        (
            empresa_id,
            titulo,
            url,
            estado,
            fecha_limite,
            ciudad,
            modalidad,
            distancia_min,
            tipo_titulo,
            empleador,
            empleador_cita,
            publicada_por_agencia,
            nivel,
        ),
    )
    return int(cursor.lastrowid)


def crear_subnota(
    conexion: sqlite3.Connection,
    evaluacion_id: int,
    criterio: str,
    *,
    nota: float,
    peso: float,
    evidencia: str | None = None,
    no_verificado: int = 0,
) -> None:
    """Una fila de `subnotas`: un criterio con su nota, su peso y su evidencia."""
    conexion.execute(
        "INSERT INTO subnotas"
        " (evaluacion_id, criterio, nota, peso, evidencia, no_verificado)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (evaluacion_id, criterio, nota, peso, evidencia, no_verificado),
    )


def crear_fuente(
    conexion: sqlite3.Connection,
    evaluacion_id: int,
    campo: str,
    *,
    url: str,
    fecha: str,
    cita: str,
    cita_encontrada: int = 1,
    verificada: int = 1,
) -> None:
    """Una fila de `fuentes`: la cita literal y el resultado de comprobarla."""
    conexion.execute(
        "INSERT INTO fuentes"
        " (evaluacion_id, campo, url, fecha, cita, http_status, cita_encontrada,"
        "  verificada) VALUES (?, ?, ?, ?, ?, 200, ?, ?)",
        (evaluacion_id, campo, url, fecha, cita, cita_encontrada, verificada),
    )


@pytest.fixture()
def ruta_db(tmp_path: Path) -> Path:
    """Base temporal con el esquema aplicado y cuatro empresas sembradas.

    Las notas están separadas a propósito: 8,5 / 7,0 / 7,0 / 6,0. Las dos de 7,0
    solo se distinguen por la cobertura, que es el desempate del proyecto.
    """
    ruta = tmp_path / "test.sqlite"
    conexion = preparar(ruta)
    try:
        acme = crear_empresa(conexion, "Acme Analítica", sector="Tecnología", subsector="Datos")
        crear_evaluacion(
            conexion,
            acme,
            nota=8.5,
            cobertura=0.5,
            banda="Prioridad alta",
            ficha=FICHA_ACME,
        )
        crear_oferta(
            conexion,
            acme,
            url="https://acme.example/oferta-1",
            titulo="Prácticas de datos",
            fecha_limite="2099-01-01",
        )

        beta = crear_empresa(conexion, "Beta Datos", sector="Consultoría")
        crear_evaluacion(conexion, beta, nota=7.0, cobertura=0.9, banda="Candidatar")
        crear_oferta(
            conexion,
            beta,
            url="https://beta.example/oferta-1",
            titulo="Analista junior",
            fecha_limite="2099-02-01",
        )

        gamma = crear_empresa(conexion, "Gamma Insights", sector="Consultoría")
        crear_evaluacion(conexion, gamma, nota=7.0, cobertura=0.4, banda="Candidatar")
        crear_oferta(
            conexion,
            gamma,
            url="https://gamma.example/oferta-1",
            titulo="Becario de BI",
            estado="Caducada",
        )

        # Track B: sin oferta publicada y sin campos de oferta en la vista.
        delta = crear_empresa(conexion, "Delta Prospección", tipo="prospeccion", sector="Salud")
        crear_evaluacion(conexion, delta, nota=6.0, cobertura=0.6, banda="Reserva")
    finally:
        conexion.commit()
        conexion.close()
    return ruta


@pytest.fixture()
def cliente(ruta_db: Path) -> TestClient:
    """Cliente en memoria sobre la base temporal: no abre ningún puerto."""
    return TestClient(web_app.crear_app(ruta_db))


@pytest.fixture()
def ruta_db_pendientes(tmp_path: Path) -> Path:
    """Base con dos empresas evaluadas y tres pendientes, como la real.

    La base de verdad tiene 10 evaluadas entre 653 empresas: el resto son
    nombres que la ingesta creó al vuelo y que todavía no dicen nada. Esta base
    reproduce esa proporción a escala para poder afirmar qué se pinta.
    """
    ruta = tmp_path / "pendientes.sqlite"
    conexion = preparar(ruta)
    try:
        alfa = crear_empresa(conexion, "Alfa Evaluada", sector="Tecnología")
        crear_evaluacion(conexion, alfa, nota=8.0, cobertura=0.7, banda="Prioridad alta")
        crear_oferta(
            conexion,
            alfa,
            url="https://alfa.example/oferta-1",
            titulo="Prácticas de datos",
        )

        beta = crear_empresa(conexion, "Beta Evaluada", tipo="prospeccion", sector="Salud")
        crear_evaluacion(conexion, beta, nota=6.0, cobertura=0.6, banda="Reserva")

        # Pendientes: las crea la ingesta al ver su nombre en una oferta.
        crear_empresa(conexion, "Gamma Pendiente", sector="Tecnología")
        crear_empresa(conexion, "Delta Pendiente", tipo="prospeccion", sector="Salud")
        crear_empresa(conexion, "Epsilon Pendiente", sector="Consultoría")
    finally:
        conexion.commit()
        conexion.close()
    return ruta


@pytest.fixture()
def cliente_pendientes(ruta_db_pendientes: Path) -> TestClient:
    """Cliente sobre la base con pendientes: no abre ningún puerto."""
    return TestClient(web_app.crear_app(ruta_db_pendientes))


# --- Ranking ----------------------------------------------------------------


def test_el_ranking_responde_y_lista_las_empresas_de_la_vista(
    cliente: TestClient, ruta_db: Path
) -> None:
    respuesta = cliente.get("/")

    assert respuesta.status_code == 200
    assert respuesta.headers["content-type"].startswith("text/html")

    conexion = conectar(ruta_db)
    try:
        en_la_vista = [fila["empresa"] for fila in conexion.execute("SELECT empresa FROM v_resumen")]
    finally:
        conexion.commit()
        conexion.close()

    assert len(en_la_vista) == 4
    for nombre in en_la_vista:
        assert nombre in respuesta.text


def test_el_ranking_ordena_por_nota_y_desempata_por_cobertura(cliente: TestClient) -> None:
    texto = cliente.get("/").text

    posiciones = [
        texto.index("Acme Analítica"),
        texto.index("Beta Datos"),
        texto.index("Gamma Insights"),
        texto.index("Delta Prospección"),
    ]

    # 8,5 > 7,0 > 6,0; y entre las dos de 7,0 gana la de cobertura 0,90.
    assert posiciones == sorted(posiciones)


def test_el_desempate_del_proyecto_agrupa_las_notas_a_menos_de_margen(
    tmp_path: Path,
) -> None:
    """Dentro del margen de `criterios.yaml` (0,3) manda la cobertura.

    Es la regla que documenta `ordenar_evaluaciones`: dos notas a menos de 0,3
    se consideran empatadas y gana la que está mejor respaldada. Se fija aquí
    porque es la que aplica el ranking, y no un orden estrictamente numérico.
    Las dos empresas van en la misma banda a propósito: la página agrupa por
    banda, así que el desempate solo se puede leer dentro de una sección.
    """
    ruta = tmp_path / "margen.sqlite"
    conexion = preparar(ruta)
    try:
        alta = crear_empresa(conexion, "Alfa Poco Fiable")
        crear_evaluacion(conexion, alta, nota=8.0, cobertura=0.3, banda="Candidatar")
        solida = crear_empresa(conexion, "Zeta Muy Fiable")
        crear_evaluacion(conexion, solida, nota=7.9, cobertura=0.9, banda="Candidatar")
    finally:
        conexion.commit()
        conexion.close()

    texto = TestClient(web_app.crear_app(ruta)).get("/").text

    assert texto.index("Zeta Muy Fiable") < texto.index("Alfa Poco Fiable")


def test_una_empresa_de_prospeccion_sin_ofertas_aparece_sin_romper(
    cliente: TestClient,
) -> None:
    respuesta = cliente.get("/")

    assert respuesta.status_code == 200
    assert "Delta Prospección" in respuesta.text
    # Sin oferta se dice con texto, no con una celda vacía.
    assert "Sin oferta publicada" in respuesta.text
    assert "Prospección" in respuesta.text


def test_una_empresa_sin_evaluar_aparece_al_final_si_se_pide(tmp_path: Path) -> None:
    """Con `sin_evaluar=1` la empresa pendiente sale, y sale la última."""
    ruta = tmp_path / "sin_evaluar.sqlite"
    conexion = preparar(ruta)
    try:
        evaluada = crear_empresa(conexion, "Alfa Evaluada")
        crear_evaluacion(conexion, evaluada, nota=6.0, cobertura=0.6, banda="Reserva")
        crear_empresa(conexion, "Zeta Sin Evaluar", tipo="prospeccion")
    finally:
        conexion.commit()
        conexion.close()

    respuesta = TestClient(web_app.crear_app(ruta)).get("/?sin_evaluar=1")

    assert respuesta.status_code == 200
    assert "Zeta Sin Evaluar" in respuesta.text
    assert respuesta.text.index("Alfa Evaluada") < respuesta.text.index("Zeta Sin Evaluar")


def test_la_base_vacia_muestra_el_estado_vacio_que_pide_la_guia(tmp_path: Path) -> None:
    ruta = tmp_path / "vacia.sqlite"
    preparar(ruta).close()

    respuesta = TestClient(web_app.crear_app(ruta)).get("/")

    assert respuesta.status_code == 200
    assert "Aún no hay empresas evaluadas" in respuesta.text


def test_los_filtros_de_la_url_se_combinan(cliente: TestClient) -> None:
    solo_prospeccion = cliente.get("/?track=prospeccion").text
    assert "Delta Prospección" in solo_prospeccion
    assert "Acme Analítica" not in solo_prospeccion

    prospeccion_prioridad = cliente.get(
        "/?track=prospeccion&banda=Prioridad+alta"
    ).text
    assert "Delta Prospección" not in prospeccion_prioridad
    assert "Ninguna empresa cumple los filtros" in prospeccion_prioridad

    por_cobertura = cliente.get("/?cobertura_min=60").text
    assert "Beta Datos" in por_cobertura
    assert "Gamma Insights" not in por_cobertura

    # Con filtros activos se ofrece exportar la vista y exportar todo.
    assert "/exportar.csv?track=prospeccion" in solo_prospeccion
    assert "Exportar todo, sin filtros" in solo_prospeccion


# --- Ranking agrupado por banda y barra de filtros --------------------------


def _grupos_banda(texto: str) -> list[tuple[str, str]]:
    """Título y HTML de cada sección de banda del ranking, en el orden pintado.

    Las secciones de banda no se anidan entre sí, así que el primer `</section>`
    que aparece después de la apertura cierra la que se busca.
    """
    grupos: list[tuple[str, str]] = []
    # La sección lleva además la clase de su banda (`banda-prioridad-alta`, …),
    # que es la que le da el color: por eso se parte por la apertura sin cerrar
    # el atributo.
    for trozo in re.split(r'<section class="seccion-banda[^"]*"', texto)[1:]:
        seccion = trozo.split("</section>")[0]
        titulo = re.search(r"<h2[^>]*>([^<]+)</h2>", seccion)
        assert titulo is not None, "la sección de banda no tiene título"
        grupos.append((titulo.group(1).strip(), seccion))
    return grupos


def _cuenta_del_titulo(titulo: str) -> tuple[str, int]:
    """`Prioridad alta (2)` -> `("Prioridad alta", 2)`."""
    nombre, _, cuenta = titulo.rpartition("(")
    return nombre.strip(), int(cuenta.rstrip(")"))


def _filas_de_la_seccion(seccion: str) -> int:
    """Cuántas filas de datos pinta la tabla de una sección."""
    cuerpo = seccion.split("<tbody>")[1].split("</tbody>")[0]
    return cuerpo.count("<tr>")


def test_el_ranking_se_agrupa_por_banda_en_el_orden_del_proyecto(
    cliente: TestClient,
) -> None:
    """El orden de los grupos es `BANDAS`, no el orden en que lleguen las filas."""
    grupos = _grupos_banda(cliente.get("/").text)

    assert [_cuenta_del_titulo(titulo)[0] for titulo, _ in grupos] == [
        "Prioridad alta",
        "Candidatar",
        "Reserva",
    ]


def test_una_banda_sin_filas_no_pinta_su_seccion(cliente: TestClient) -> None:
    texto = cliente.get("/").text

    # Las bandas vacías siguen en el desplegable del filtro, pero no como tabla.
    assert 'id="banda-descartar"' not in texto
    assert 'id="banda-excluida"' not in texto
    assert 'id="banda-prioridad-alta"' in texto


def test_la_cuenta_del_titulo_es_el_numero_de_filas_de_su_tabla(
    cliente: TestClient,
) -> None:
    grupos = _grupos_banda(cliente.get("/").text)
    assert grupos, "el ranking no pinta ninguna sección de banda"

    for titulo, seccion in grupos:
        _, cuenta = _cuenta_del_titulo(titulo)
        assert cuenta == _filas_de_la_seccion(seccion), titulo


def test_cada_seccion_nombra_su_banda_en_el_titulo_y_lleva_caption(
    cliente: TestClient,
) -> None:
    """El color nunca viaja solo: el título de la sección nombra la banda.

    La pastilla se quitó a propósito: repetía junto al título exactamente
    las mismas palabras («Prioridad alta (66)» junto a «Prioridad alta»).
    El color de banda queda en el borde de 3 px de la cabecera y en las
    barras de cobertura, siempre con el texto del título al lado.
    """
    grupos = _grupos_banda(cliente.get("/").text)
    assert grupos, "el ranking no pinta ninguna sección de banda"

    for titulo, seccion in grupos:
        nombre, cuenta = _cuenta_del_titulo(titulo)
        assert nombre in titulo
        assert cuenta is not None
        assert 'class="seccion-cabecera"' in seccion
        assert '<caption class="visualmente-oculto">' in seccion


def test_la_columna_banda_desaparece_de_las_tablas_agrupadas(
    cliente: TestClient,
) -> None:
    """Regla de las 5 columnas (v2): ni Banda ni columnas redundantes."""
    texto = cliente.get("/").text

    assert '<th scope="col">Banda</th>' not in texto
    cabecera = _grupos_banda(texto)[0][1].split("<tbody>")[0]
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


def test_una_empresa_sin_banda_va_al_grupo_sin_evaluar_y_solo_ahi(
    cliente_pendientes: TestClient,
) -> None:
    texto = cliente_pendientes.get("/?sin_evaluar=1").text
    grupos = _grupos_banda(texto)

    assert _cuenta_del_titulo(grupos[-1][0])[0] == "Sin evaluar"
    ultimo = grupos[-1][1]
    for pendiente in ("Gamma Pendiente", "Delta Pendiente", "Epsilon Pendiente"):
        assert pendiente in ultimo
        assert texto.count(pendiente) == 1


def test_el_csv_no_cambia_al_agrupar_el_ranking(cliente: TestClient) -> None:
    """Agrupar es cosa de la página: el CSV sigue con las mismas filas y orden."""
    filas = list(
        csv.reader(
            io.StringIO(cliente.get("/exportar.csv").text.lstrip("\ufeff")),
            delimiter=";",
        )
    )

    assert [fila[0] for fila in filas[1:]] == [
        "Acme Analítica",
        "Beta Datos",
        "Gamma Insights",
        "Delta Prospección",
    ]


def test_los_filtros_son_una_barra_bajo_el_titulo_y_fuera_de_la_tabla(
    cliente: TestClient,
) -> None:
    texto = cliente.get("/").text

    inicio = texto.index('class="barra-filtros"')
    inicio_form = texto.rindex("<form", 0, inicio)
    etiqueta = texto[inicio_form : texto.index(">", inicio_form) + 1]
    assert 'method="get"' in etiqueta
    assert 'action="/"' in etiqueta
    # Bajo el título y fuera de `<main>`: la tabla se queda con todo el ancho.
    assert texto.index("</header>") < inicio < texto.index("<main")
    assert 'class="barra-filtros"' not in texto[texto.index("<main") :]


def test_la_barra_de_filtros_conserva_los_campos_y_los_enlaces(
    cliente: TestClient,
) -> None:
    texto = cliente.get("/").text
    inicio = texto.index('class="barra-filtros"')
    formulario = texto[inicio : texto.index("</form>", inicio)]

    for nombre in (
        "track",
        "sector",
        "banda",
        "modalidad",
        "nivel",
        "nota_min",
        "cobertura_min",
        "q",
        "sin_evaluar",
    ):
        assert f'name="{nombre}"' in formulario, nombre
    assert "Incluir las que están sin evaluar" in formulario
    assert 'href="/exportar.csv"' in formulario
    assert 'href="/exportar.xlsx"' in formulario


def test_la_barra_de_filtros_sigue_filtrando_y_recuerda_lo_elegido(
    cliente: TestClient,
) -> None:
    solo_reserva = cliente.get("/?banda=Reserva").text

    assert "Delta Prospección" in solo_reserva
    assert "Acme Analítica" not in solo_reserva
    assert "Beta Datos" not in solo_reserva
    assert 'value="Reserva" selected' in solo_reserva
    # Solo queda una sección: la de la banda filtrada.
    assert len(_grupos_banda(solo_reserva)) == 1


# --- Ranking: por defecto solo lo evaluado --------------------------------


def test_por_defecto_el_ranking_no_muestra_ninguna_empresa_sin_evaluar(
    cliente_pendientes: TestClient,
) -> None:
    """Una lista de 653 nombres sin nota no es un ranking: es un volcado."""
    respuesta = cliente_pendientes.get("/")

    assert respuesta.status_code == 200
    assert "Alfa Evaluada" in respuesta.text
    assert "Beta Evaluada" in respuesta.text
    for pendiente in ("Gamma Pendiente", "Delta Pendiente", "Epsilon Pendiente"):
        assert pendiente not in respuesta.text


def test_sin_evaluar_1_muestra_las_pendientes(cliente_pendientes: TestClient) -> None:
    respuesta = cliente_pendientes.get("/?sin_evaluar=1")

    assert respuesta.status_code == 200
    for nombre in (
        "Alfa Evaluada",
        "Beta Evaluada",
        "Gamma Pendiente",
        "Delta Pendiente",
        "Epsilon Pendiente",
    ):
        assert nombre in respuesta.text


def test_la_cabecera_dice_cuantas_empresas_quedan_fuera(
    cliente_pendientes: TestClient,
) -> None:
    """Sin ese dato la persona no sabe que su lista está filtrada."""
    texto = cliente_pendientes.get("/").text

    assert "2 empresas evaluadas" in texto
    assert "3 sin evaluar" in texto


def test_la_cabecera_enlaza_con_las_pendientes_y_vuelve(
    cliente_pendientes: TestClient,
) -> None:
    por_defecto = cliente_pendientes.get("/").text
    assert 'href="/?sin_evaluar=1"' in por_defecto
    assert "Ver las 3 sin evaluar" in por_defecto

    con_pendientes = cliente_pendientes.get("/?sin_evaluar=1").text
    assert 'href="/"' in con_pendientes
    assert "Ver solo las evaluadas" in con_pendientes


def test_sin_evaluadas_el_estado_vacio_lleva_a_las_pendientes(tmp_path: Path) -> None:
    """Una base solo con pendientes no dice «quita algún filtro»: no hay filtros."""
    ruta = tmp_path / "solo_pendientes.sqlite"
    conexion = preparar(ruta)
    try:
        crear_empresa(conexion, "Alfa Pendiente", sector="Tecnología")
    finally:
        conexion.commit()
        conexion.close()

    texto = TestClient(web_app.crear_app(ruta)).get("/").text

    assert "Todavía no hay ninguna empresa evaluada" in texto
    assert "Ninguna empresa cumple los filtros" not in texto
    assert "Ver las 1 sin evaluar" in texto


def test_sin_evaluar_se_combina_con_los_filtros_existentes(
    cliente_pendientes: TestClient,
) -> None:
    """El filtro nuevo se suma a los demás, no los sustituye."""
    solo_prospeccion = cliente_pendientes.get("/?track=prospeccion").text
    assert "Beta Evaluada" in solo_prospeccion
    assert "Delta Pendiente" not in solo_prospeccion
    # Y la cabecera cuenta las que quedan fuera con ese mismo filtro.
    assert "1 empresa evaluada" in solo_prospeccion
    assert "1 sin evaluar" in solo_prospeccion

    prospeccion_con_pendientes = cliente_pendientes.get(
        "/?track=prospeccion&sin_evaluar=1"
    ).text
    assert "Beta Evaluada" in prospeccion_con_pendientes
    assert "Delta Pendiente" in prospeccion_con_pendientes
    assert "Gamma Pendiente" not in prospeccion_con_pendientes

    tecnologia = cliente_pendientes.get("/?sector=Tecnolog%C3%ADa&sin_evaluar=1").text
    assert "Alfa Evaluada" in tecnologia
    assert "Gamma Pendiente" in tecnologia
    assert "Epsilon Pendiente" not in tecnologia

    # Y el enlace al CSV conserva los dos filtros a la vez.
    assert "/exportar.csv?track=prospeccion&amp;sin_evaluar=1" in prospeccion_con_pendientes


def test_el_css_se_sirve_como_estatico_con_los_colores_de_la_guia(
    cliente: TestClient,
) -> None:
    respuesta = cliente.get("/estatico/estilos.css")

    assert respuesta.status_code == 200
    assert respuesta.headers["content-type"].startswith("text/css")
    # Los tokens vigentes de docs/06_DISENO_UI.md (v3).
    for hex_ in ("#F7F8FA", "#0F172A", "#1D4ED8", "#15803D", "#B45309", "#B91C1C"):
        assert hex_ in respuesta.text
    # Y la página lo enlaza: un CSS que no se carga no arregla nada.
    assert "/estatico/estilos.css" in cliente.get("/").text


def test_el_css_declara_la_fuente_propia_servida_desde_el_proyecto(
    cliente: TestClient,
) -> None:
    """La guía pide una sans elegida con criterio: IBM Plex Sans, servida aquí."""
    css = cliente.get("/estatico/estilos.css").text

    assert "@font-face" in css
    assert 'font-family: "IBM Plex Sans"' in css
    assert 'url("/estatico/fuentes/ibm-plex-sans-latin.woff2") format("woff2")' in css
    assert "font-weight: 400 600" in css
    assert "font-display: swap" in css
    assert '--fuente: "IBM Plex Sans"' in css
    # Las cifras siguen siendo tabulares: es lo que alinea las columnas.
    assert "font-variant-numeric: tabular-nums" in css
    # Y el archivo se sirve: una @font-face que da 404 no arregla nada.
    assert cliente.get("/estatico/fuentes/ibm-plex-sans-latin.woff2").status_code == 200


def _fila_de(texto: str, empresa: str) -> str:
    """HTML de la fila de la tabla que es de esa empresa."""
    for trozo in texto.split("<tr>")[1:]:
        fila = trozo.split("</tr>")[0]
        if f">{empresa}</a>" in fila:
            return fila
    raise AssertionError(f"el ranking no pinta ninguna fila de {empresa!r}")


def test_el_ranking_muestra_el_nivel_junto_al_titulo_y_solo_si_lo_tiene(
    tmp_path: Path,
) -> None:
    """S2: la etiqueta del nivel va al lado del título, y sin nivel no se pinta."""
    ruta = tmp_path / "nivel.sqlite"
    conexion = preparar(ruta)
    try:
        con_nivel = crear_empresa(conexion, "Alfa Becas")
        crear_evaluacion(conexion, con_nivel, nota=7.0, cobertura=0.6, banda="Candidatar")
        crear_oferta(
            conexion,
            con_nivel,
            url="https://alfa.example/oferta-1",
            titulo="Becario de BI",
            nivel="becario",
        )

        sin_nivel = crear_empresa(conexion, "Beta Datos")
        crear_evaluacion(conexion, sin_nivel, nota=6.0, cobertura=0.6, banda="Reserva")
        crear_oferta(
            conexion,
            sin_nivel,
            url="https://beta.example/oferta-1",
            titulo="Analista de Datos",
        )
    finally:
        conexion.commit()
        conexion.close()

    texto = TestClient(web_app.crear_app(ruta)).get("/").text

    fila_con_nivel = _fila_de(texto, "Alfa Becas")
    assert '<span class="etiqueta">Becario</span>' in fila_con_nivel
    # La etiqueta va pegada al título, no en una columna propia.
    assert fila_con_nivel.index("Becario de BI</a>") < fila_con_nivel.index(
        '<span class="etiqueta">Becario</span>'
    )

    fila_sin_nivel = _fila_de(texto, "Beta Datos")
    for etiqueta in ("Junior", "Becario", "Prácticas", "Trainee"):
        assert f'<span class="etiqueta">{etiqueta}</span>' not in fila_sin_nivel, etiqueta


def test_el_filtro_de_nivel_deja_solo_las_ofertas_de_entrada(tmp_path: Path) -> None:
    """El filtro `nivel=entrada` agrupa los cuatro niveles en una opción.

    Pasa cualquier oferta con nivel declarado (junior, becario, prácticas o
    trainee) y no pasa ninguna sin nivel. Un valor que no sea `entrada` se
    ignora (misma regla que los demás filtros: una errata en la URL no deja la
    página en blanco) y el desplegable recuerda lo elegido.
    """
    ruta = tmp_path / "filtro-nivel.sqlite"
    conexion = preparar(ruta)
    try:
        junior = crear_empresa(conexion, "Alfa Junior")
        crear_evaluacion(conexion, junior, nota=7.0, cobertura=0.6, banda="Candidatar")
        crear_oferta(
            conexion,
            junior,
            url="https://alfa.example/oferta-1",
            titulo="Analista de datos junior",
            nivel="junior",
        )

        becaria = crear_empresa(conexion, "Beta Becas")
        crear_evaluacion(conexion, becaria, nota=6.5, cobertura=0.6, banda="Candidatar")
        crear_oferta(
            conexion,
            becaria,
            url="https://beta.example/oferta-1",
            titulo="Becario de BI",
            nivel="becario",
        )

        pasante = crear_empresa(conexion, "Gamma Intern")
        crear_evaluacion(conexion, pasante, nota=6.2, cobertura=0.6, banda="Candidatar")
        crear_oferta(
            conexion,
            pasante,
            url="https://gamma.example/oferta-1",
            titulo="Data Intern",
            nivel="trainee",
        )

        sin_nivel = crear_empresa(conexion, "Delta Sin Nivel")
        crear_evaluacion(conexion, sin_nivel, nota=6.0, cobertura=0.6, banda="Reserva")
        crear_oferta(
            conexion,
            sin_nivel,
            url="https://delta.example/oferta-1",
            titulo="Analista de Datos",
        )
    finally:
        conexion.commit()
        conexion.close()

    cliente = TestClient(web_app.crear_app(ruta))

    solo_entrada = cliente.get("/?nivel=entrada").text
    assert "Alfa Junior" in solo_entrada
    assert "Beta Becas" in solo_entrada
    assert "Gamma Intern" in solo_entrada
    # Sin nivel declarado no pasa: el filtro no adivina.
    assert "Delta Sin Nivel" not in solo_entrada
    # El desplegable recuerda la elección y el CSV lleva el filtro.
    assert 'value="entrada" selected' in solo_entrada
    assert "/exportar.csv?nivel=entrada" in solo_entrada

    # Un valor que no es `entrada` (ni «junior» a secas, que ya no existe como
    # opción) se ignora: se ven las cuatro empresas.
    con_errata = cliente.get("/?nivel=junior").text
    assert "Alfa Junior" in con_errata
    assert "Delta Sin Nivel" in con_errata

    # `nivel=practicas` excluye junior y sin nivel, dejando solo becario/practicas/trainee.
    solo_practicas = cliente.get("/?nivel=practicas").text
    assert "Beta Becas" in solo_practicas
    assert "Gamma Intern" in solo_practicas
    assert "Alfa Junior" not in solo_practicas
    assert "Delta Sin Nivel" not in solo_practicas
    assert 'value="practicas" selected' in solo_practicas
    assert "/exportar.csv?nivel=practicas" in solo_practicas


def test_el_ranking_filtra_solo_ofertas_activas(tmp_path: Path) -> None:
    """`solo_activas=1` oculta empresas cuyas ofertas están todas caducadas."""
    ruta = tmp_path / "activas.sqlite"
    conexion = preparar(ruta)
    try:
        activa = crear_empresa(conexion, "Empresa Activa")
        crear_evaluacion(conexion, activa, nota=7.5, cobertura=0.8, banda="Candidatar")
        crear_oferta(
            conexion,
            activa,
            url="https://activa.example/1",
            titulo="Prácticas BI",
            estado="Activa",
            nivel="practicas",
        )

        caducada = crear_empresa(conexion, "Empresa Caducada")
        crear_evaluacion(conexion, caducada, nota=8.0, cobertura=0.8, banda="Prioridad alta")
        crear_oferta(
            conexion,
            caducada,
            url="https://caducada.example/1",
            titulo="Beca Datos",
            estado="Caducada",
            nivel="becario",
        )
    finally:
        conexion.commit()
        conexion.close()

    cliente = TestClient(web_app.crear_app(ruta))
    html = cliente.get("/?solo_activas=1").text
    assert "Empresa Activa" in html
    assert "Empresa Caducada" not in html
    assert "/exportar.csv?solo_activas=1" in html


def test_el_ranking_avisa_si_hay_dos_versiones_de_criterios(tmp_path: Path) -> None:
    ruta = tmp_path / "versiones.sqlite"
    conexion = preparar(ruta)
    try:
        una = crear_empresa(conexion, "Alfa")
        crear_evaluacion(conexion, una, version=3)
        otra = crear_empresa(conexion, "Beta")
        crear_evaluacion(conexion, otra, version=4)
    finally:
        conexion.commit()
        conexion.close()

    texto = TestClient(web_app.crear_app(ruta)).get("/").text

    assert "versiones" in texto
    assert "no son comparables" in texto


# --- S18: el porqué de la nota, bajo el nombre en el ranking ----------------
#
# La justificación vive en `evaluaciones.ficha_json` y la lee también la vista de
# detalle. En el ranking se enseña recortada bajo el nombre, con el texto
# completo en el `title` de la celda de empresa: una banda «Descartar» sin
# explicación obliga a abrir empresa por empresa para saber qué pasó.

#: Justificación corta: cabe entera en la celda de empresa.
JUSTIFICACION_CORTA = "Buena madurez de datos y un desplazamiento asumible."

#: Justificación larga: pasa de los 180 caracteres que recorta el ranking.
JUSTIFICACION_LARGA = (
    "La empresa publica su stack de datos en la web y el equipo de analítica "
    "usa SQL y Power BI a diario, el centro de trabajo está a 25 minutos en "
    "coche del domicilio de origen y el convenio de prácticas está firmado con la "
    "universidad, aunque no hay cuentas publicadas para valorar la salud "
    "financiera ni la reputación del equipo directivo."
)

#: Motivo de descarte de la Fase 5c: la otra línea secundaria de esa celda.
MOTIVO_DESCARTE = "Sin ofertas junior de datos en su web"

#: Justificación de una evaluación vieja: la que NO tiene que salir.
MOTIVO_ANTIGUO = "Primera pasada: la web no decía nada del equipo de datos."

#: La de la evaluación más reciente: la misma que ya elige `v_resumen`.
MOTIVO_RECIENTE = "Segunda pasada: ya publica el stack de datos y el convenio."


@pytest.fixture()
def ruta_db_justificacion(tmp_path: Path) -> Path:
    """Base con las formas que tiene que tratar la justificación en el ranking.

    Una corta, una larga, una vacía, una empresa sin evaluar, una con dos
    evaluaciones (para comprobar que manda la última) y una descartada con su
    motivo, que es la otra línea secundaria de la misma celda.
    """
    ruta = tmp_path / "justificacion.sqlite"
    conexion = preparar(ruta)
    try:
        corta = crear_empresa(conexion, "Alfa Corta")
        crear_evaluacion(
            conexion,
            corta,
            nota=8.0,
            ficha={"justificacion_nota": JUSTIFICACION_CORTA},
        )

        larga = crear_empresa(conexion, "Beta Larga")
        crear_evaluacion(
            conexion,
            larga,
            nota=7.0,
            ficha={"justificacion_nota": JUSTIFICACION_LARGA},
        )

        # Evaluada y con el campo vacío: no hay nada que explicar.
        vacia = crear_empresa(conexion, "Gamma Sin Motivo")
        crear_evaluacion(
            conexion,
            vacia,
            nota=6.0,
            banda="Reserva",
            ficha={"justificacion_nota": "   "},
        )

        # Sin evaluación: la ficha no existe y no hay justificación que leer.
        crear_empresa(conexion, "Delta Pendiente")

        # Dos evaluaciones: la que manda es la última, como en `v_resumen`.
        doble = crear_empresa(conexion, "Épsilon Dos Veces")
        crear_evaluacion(
            conexion,
            doble,
            nota=4.0,
            banda="Descartar",
            fecha="2026-11-01",
            ficha={"justificacion_nota": MOTIVO_ANTIGUO},
        )
        crear_evaluacion(
            conexion,
            doble,
            nota=7.5,
            banda="Candidatar",
            fecha="2026-11-05",
            ficha={"justificacion_nota": MOTIVO_RECIENTE},
        )

        # Descartada a mano (Fase 5c): su motivo ya se pintaba en esta celda.
        zeta = crear_empresa(conexion, "Zeta Descartada")
        crear_evaluacion(
            conexion,
            zeta,
            nota=5.0,
            banda="Descartar",
            ficha={"justificacion_nota": JUSTIFICACION_CORTA},
        )
        conexion.execute(
            "UPDATE empresas SET descartada = 1, motivo_descarte = ? WHERE id = ?",
            (MOTIVO_DESCARTE, zeta),
        )
    finally:
        conexion.commit()
        conexion.close()
    return ruta


@pytest.fixture()
def cliente_justificacion(ruta_db_justificacion: Path) -> TestClient:
    """Cliente sobre la base de la justificación: no abre ningún puerto."""
    return TestClient(web_app.crear_app(ruta_db_justificacion))


def _celda_de_empresa(fila: str) -> str:
    """HTML de la celda `<th>` que lleva el nombre de la empresa y su porqué."""
    inicio = fila.index('class="empresa"')
    return fila[inicio : fila.index("</th>", inicio)]


def test_el_ranking_muestra_el_porque_de_la_nota_bajo_el_nombre(
    cliente_justificacion: TestClient,
) -> None:
    """S18: la justificación de la última evaluación, bajo el nombre."""
    celda = _celda_de_empresa(_fila_de(cliente_justificacion.get("/").text, "Alfa Corta"))

    resumen = f'<summary class="secundario justificacion">{JUSTIFICACION_CORTA}</summary>'
    assert resumen in celda
    # Va debajo del nombre, no al lado ni en una columna propia.
    assert celda.index(">Alfa Corta</a>") < celda.index(resumen)
    # Y el texto completo, sin recortar, en el cuerpo del desplegable.
    cuerpo = f'<p class="justificacion-completa">{JUSTIFICACION_CORTA}</p>'
    assert cuerpo in celda


def test_una_justificacion_larga_se_recorta_y_el_texto_completo_va_en_el_cuerpo(
    cliente_justificacion: TestClient,
) -> None:
    """Se recorta en Python (no solo con CSS) y el resto va en el desplegable."""
    celda = _celda_de_empresa(_fila_de(cliente_justificacion.get("/").text, "Beta Larga"))

    recorte = re.search(
        r'<summary class="secundario justificacion">([^<]+)</summary>', celda
    )
    assert recorte is not None, "la fila no pinta la justificación recortada"
    visible = recorte.group(1)
    assert visible.endswith("…")
    # «Alrededor de 180»: ni una línea suelta ni el texto entero de la ficha.
    assert 150 <= len(visible) <= 180
    # Lo que se ve es el principio del texto, no otra cosa.
    assert JUSTIFICACION_LARGA.startswith(visible[:-1])
    # Y el texto completo, con su final, está en el cuerpo del desplegable.
    assert f'<p class="justificacion-completa">{JUSTIFICACION_LARGA}</p>' in celda
    assert "reputación del equipo directivo" in celda


def test_una_empresa_sin_justificacion_no_pinta_nada_de_mas(
    cliente_justificacion: TestClient,
) -> None:
    """Sin evaluación o con el campo vacío: ni `span` vacío ni separador suelto."""
    texto = cliente_justificacion.get("/?sin_evaluar=1").text

    for empresa in ("Gamma Sin Motivo", "Delta Pendiente"):
        celda = _celda_de_empresa(_fila_de(texto, empresa))
        assert "justificacion" not in celda, empresa
        assert "title=" not in celda, empresa
        assert "…" not in celda, empresa
        # La celda se queda con el monograma y el nombre, y nada más: ni el
        # `span` de la justificación ni uno vacío.
        assert 'class="secundario' not in celda, empresa
        assert "<span></span>" not in celda, empresa


def test_el_ranking_usa_la_justificacion_de_la_ultima_evaluacion(
    cliente_justificacion: TestClient,
) -> None:
    """La misma «última» que ya elige `v_resumen`, no una segunda noción."""
    celda = _celda_de_empresa(
        _fila_de(cliente_justificacion.get("/").text, "Épsilon Dos Veces")
    )

    assert MOTIVO_RECIENTE in celda
    assert MOTIVO_ANTIGUO not in celda


def test_el_motivo_de_descarte_sigue_en_la_celda_junto_a_la_justificacion(
    cliente_justificacion: TestClient,
) -> None:
    """Lo que ya pintaba la celda (Fase 5c) sigue igual, con la línea nueva."""
    celda = _celda_de_empresa(
        _fila_de(cliente_justificacion.get("/").text, "Zeta Descartada")
    )

    assert '<span class="etiqueta">Descartada</span>' in celda
    assert f'<span class="secundario">{MOTIVO_DESCARTE}</span>' in celda
    assert JUSTIFICACION_CORTA in celda


def test_el_csv_no_gana_una_columna_con_la_justificacion(
    cliente_justificacion: TestClient,
) -> None:
    """S18 es cosa de la página: el CSV sigue con las 12 columnas de docs/02."""
    respuesta = cliente_justificacion.get("/exportar.csv")

    filas = list(csv.reader(io.StringIO(respuesta.text.lstrip("\ufeff")), delimiter=";"))
    assert filas[0] == list(COLUMNAS)
    assert all(len(fila) == len(COLUMNAS) for fila in filas)
    # Ni la justificación ni su recorte se cuelan en ninguna columna.
    assert JUSTIFICACION_CORTA not in respuesta.text
    assert JUSTIFICACION_LARGA not in respuesta.text


# --- Exportación CSV --------------------------------------------------------


def test_el_csv_devuelve_las_doce_columnas_y_una_fila_por_empresa(
    cliente: TestClient,
) -> None:
    respuesta = cliente.get("/exportar.csv")

    assert respuesta.status_code == 200
    assert respuesta.headers["content-type"].startswith("text/csv")
    assert "attachment" in respuesta.headers["content-disposition"]
    assert re.search(
        r'filename="empresas_\d{4}-\d{2}-\d{2}\.csv"',
        respuesta.headers["content-disposition"],
    )

    cuerpo = respuesta.text
    assert cuerpo.startswith("\ufeff"), "el CSV lleva BOM para que Excel abra los acentos"

    filas = list(csv.reader(io.StringIO(cuerpo.lstrip("\ufeff")), delimiter=";"))
    assert len(COLUMNAS) == 12
    assert filas[0] == list(COLUMNAS)
    assert len(filas) == 1 + 4
    assert all(len(fila) == 12 for fila in filas)


def test_el_csv_exporta_los_campos_de_la_ficha(cliente: TestClient) -> None:
    filas = list(
        csv.reader(
            io.StringIO(cliente.get("/exportar.csv").text.lstrip("\ufeff")),
            delimiter=";",
        )
    )
    cabecera, *datos = filas
    acme = next(fila for fila in datos if fila[0] == "Acme Analítica")
    registro = dict(zip(cabecera, acme))

    assert registro["Sector"] == "Tecnología / Datos"
    assert registro["Nº empleados (aprox.)"] == "120"
    assert registro["Sede en zona objetivo"] == "Sí"
    assert registro["Modalidad (Presencial/Híbrido/Remoto/Extranjero)"] == "Presencial"
    assert registro["Distancia estimada (min en coche)"] == "25"
    assert registro["Madurez de datos"] == "Alta"
    assert registro["Prácticas: oferta o programa (Sí/No/Desconocido)"] == "Sí"
    assert (
        registro["Título exacto del puesto (Válido/Relacionado/No aplica/No verificado)"]
        == "Válido"
    )
    assert registro["Puntuación de encaje"] == "8,50"
    assert registro["Cobertura de la nota (%)"] == "50"
    assert registro["Banda"] == "Prioridad alta"


def test_el_csv_marca_no_verificado_y_no_aplica_sin_inventar(
    cliente: TestClient,
) -> None:
    filas = list(
        csv.reader(
            io.StringIO(cliente.get("/exportar.csv").text.lstrip("\ufeff")),
            delimiter=";",
        )
    )
    cabecera, *datos = filas
    delta = next(fila for fila in datos if fila[0] == "Delta Prospección")
    registro = dict(zip(cabecera, delta))

    assert registro["Nº empleados (aprox.)"] == "No verificado"
    assert (
        registro["Título exacto del puesto (Válido/Relacionado/No aplica/No verificado)"]
        == "No aplica"
    )
    assert registro["Puntuación de encaje"] == "6,00"


def test_el_csv_lee_la_ficha_con_la_forma_del_schema(tmp_path: Path) -> None:
    """La ficha que guarda `guardar_evaluacion` lleva los 8 campos en `datos`.

    Si el CSV solo mirase la forma plana, una base real exportaría "No
    verificado" en las siete columnas de la ficha sin que nadie se enterara.
    """
    ruta = tmp_path / "anidada.sqlite"
    conexion = preparar(ruta)
    try:
        empresa = crear_empresa(conexion, "Anidada Datos", sector="Salud")
        crear_evaluacion(conexion, empresa, nota=7.0, cobertura=0.6, ficha=FICHA_DETALLE)
    finally:
        conexion.commit()
        conexion.close()

    filas = list(
        csv.reader(
            io.StringIO(
                TestClient(web_app.crear_app(ruta)).get("/exportar.csv").text.lstrip("﻿")
            ),
            delimiter=";",
        )
    )
    registro = dict(zip(filas[0], filas[1]))

    assert registro["Nº empleados (aprox.)"] == "120"
    assert registro["Modalidad (Presencial/Híbrido/Remoto/Extranjero)"] == "Presencial"
    assert registro["Distancia estimada (min en coche)"] == "25"
    assert registro["Prácticas: oferta o programa (Sí/No/Desconocido)"] == "Sí"
    assert registro["Sede en zona objetivo"] == "No verificado"


def test_el_csv_escapa_comas_y_comillas_dentro_de_un_campo(tmp_path: Path) -> None:
    ruta = tmp_path / "comillas.sqlite"
    conexion = preparar(ruta)
    try:
        rara = crear_empresa(conexion, 'Iniciativas "Sur", S.L.', sector="Tecnología")
        crear_evaluacion(conexion, rara, nota=6.5, cobertura=0.5, banda="Candidatar")
    finally:
        conexion.commit()
        conexion.close()

    respuesta = TestClient(web_app.crear_app(ruta)).get("/exportar.csv")
    filas = list(csv.reader(io.StringIO(respuesta.text.lstrip("\ufeff")), delimiter=";"))

    # El texto crudo va entrecomillado y las comillas dobladas...
    assert '"Iniciativas ""Sur"", S.L."' in respuesta.text
    # ...y al leerlo vuelve a ser el nombre original, con su coma dentro.
    assert filas[1][0] == 'Iniciativas "Sur", S.L.'
    assert len(filas[1]) == 12


def test_el_csv_por_defecto_trae_solo_las_empresas_evaluadas(
    cliente_pendientes: TestClient,
) -> None:
    filas = list(
        csv.reader(
            io.StringIO(cliente_pendientes.get("/exportar.csv").text.lstrip("\ufeff")),
            delimiter=";",
        )
    )

    assert [fila[0] for fila in filas[1:]] == ["Alfa Evaluada", "Beta Evaluada"]


def test_el_csv_con_sin_evaluar_trae_todas_las_empresas(
    cliente_pendientes: TestClient,
) -> None:
    filas = list(
        csv.reader(
            io.StringIO(
                cliente_pendientes.get("/exportar.csv?sin_evaluar=1").text.lstrip("\ufeff")
            ),
            delimiter=";",
        )
    )

    assert len(filas) == 1 + 5
    assert "Gamma Pendiente" in [fila[0] for fila in filas[1:]]


def test_el_csv_respeta_los_filtros_activos(cliente: TestClient) -> None:
    filas = list(
        csv.reader(
            io.StringIO(cliente.get("/exportar.csv?track=prospeccion").text.lstrip("\ufeff")),
            delimiter=";",
        )
    )

    assert [fila[0] for fila in filas[1:]] == ["Delta Prospección"]


# --- Filtro por ubicación de la oferta (S11) --------------------------------


@pytest.fixture()
def ruta_db_ubicacion(tmp_path: Path) -> Path:
    """Base con ofertas en ciudades distintas para el filtro por ubicación.

    `Acme` tiene dos ofertas y la **mejor** (la última que se crea, que es la
    que elige `v_resumen`) está en «United States»; la otra está en Sevilla. El
    filtro tiene que mirar todas las ofertas de la empresa y no solo la que
    pinta el ranking, así que buscar «sevilla» la tiene que encontrar.

    `Epsilon` está en «Usagre» para probar que un alias es **aditivo**: al
    escribir «usa» tienen que salir tanto la ciudad que lo dice literalmente
    como la que lo dice por su alias («United States»).
    """
    ruta = tmp_path / "ubicacion.sqlite"
    conexion = preparar(ruta)
    try:
        acme = crear_empresa(conexion, "Acme Analítica", sector="Tecnología")
        crear_evaluacion(conexion, acme, nota=8.5, cobertura=0.5, banda="Prioridad alta")
        crear_oferta(
            conexion,
            acme,
            url="https://acme.example/sevilla",
            titulo="Prácticas de datos",
            ciudad="Sevilla",
        )
        crear_oferta(
            conexion,
            acme,
            url="https://acme.example/usa",
            titulo="Data Analyst",
            ciudad="United States",
        )

        beta = crear_empresa(conexion, "Beta Datos", sector="Consultoría")
        crear_evaluacion(conexion, beta, nota=7.0, cobertura=0.9, banda="Candidatar")
        crear_oferta(
            conexion,
            beta,
            url="https://beta.example/oferta-1",
            titulo="Analista junior",
            ciudad="Madrid",
        )

        gamma = crear_empresa(conexion, "Gamma Insights", sector="Consultoría")
        crear_evaluacion(conexion, gamma, nota=7.0, cobertura=0.4, banda="Candidatar")
        crear_oferta(
            conexion,
            gamma,
            url="https://gamma.example/oferta-1",
            titulo="Becario de BI",
            ciudad="Málaga",
        )

        epsilon = crear_empresa(conexion, "Epsilon Local", sector="Retail")
        crear_evaluacion(conexion, epsilon, nota=6.5, cobertura=0.6, banda="Candidatar")
        crear_oferta(
            conexion,
            epsilon,
            url="https://epsilon.example/oferta-1",
            titulo="Analista de datos",
            ciudad="Usagre",
        )

        delta = crear_empresa(conexion, "Delta Prospección", tipo="prospeccion", sector="Salud")
        crear_evaluacion(conexion, delta, nota=6.0, cobertura=0.6, banda="Reserva")
    finally:
        conexion.commit()
        conexion.close()
    return ruta


@pytest.fixture()
def cliente_ubicacion(ruta_db_ubicacion: Path) -> TestClient:
    """Cliente sobre la base con ciudades: no abre ningún puerto."""
    return TestClient(web_app.crear_app(ruta_db_ubicacion))


def test_sin_ubicacion_el_ranking_sigue_mostrando_todas_las_empresas(
    cliente_ubicacion: TestClient,
) -> None:
    """El campo vacío no filtra: el filtro es opcional, como los demás."""
    texto = cliente_ubicacion.get("/").text

    for nombre in (
        "Acme Analítica",
        "Beta Datos",
        "Gamma Insights",
        "Epsilon Local",
        "Delta Prospección",
    ):
        assert nombre in texto, nombre


def test_el_filtro_de_ubicacion_deja_solo_las_empresas_con_esa_ciudad(
    cliente_ubicacion: TestClient,
) -> None:
    texto = cliente_ubicacion.get("/?ubicacion=sevilla").text

    # La mejor oferta de Acme está en «United States»: sale igual, porque tiene
    # otra en Sevilla. El filtro mira todas las ofertas, no solo la del ranking.
    assert "Acme Analítica" in texto
    assert "Beta Datos" not in texto
    assert "Gamma Insights" not in texto
    assert "Epsilon Local" not in texto
    # Una empresa sin ofertas no tiene ubicación que contenga nada.
    assert "Delta Prospección" not in texto


def test_el_filtro_de_ubicacion_no_distingue_mayusculas_ni_tildes(
    cliente_ubicacion: TestClient,
) -> None:
    """La persona escribe como habla: «malaga» tiene que encontrar «Málaga»."""
    for escrito in ("MALAGA", "málaga", "Malaga"):
        texto = cliente_ubicacion.get(f"/?ubicacion={escrito}").text
        assert "Gamma Insights" in texto, escrito
        assert "Beta Datos" not in texto, escrito


def test_un_alias_de_ubicacion_es_aditivo(cliente_ubicacion: TestClient) -> None:
    """Escribir «usa» encuentra «United States» y además lo que dice «usa»."""
    texto = cliente_ubicacion.get("/?ubicacion=usa").text

    assert "Acme Analítica" in texto  # por el alias «United States»
    assert "Epsilon Local" in texto  # por la ciudad literal «Usagre»
    assert "Beta Datos" not in texto
    assert "Gamma Insights" not in texto


def test_el_filtro_de_ubicacion_se_recuerda_y_el_csv_lo_respeta(
    cliente_ubicacion: TestClient,
) -> None:
    """El filtro va en la URL: la vista se enlaza y el CSV dice lo mismo."""
    texto = cliente_ubicacion.get("/?ubicacion=usa").text
    inicio = texto.index('class="barra-filtros"')
    formulario = texto[inicio : texto.index("</form>", inicio)]

    assert "Ubicación de la oferta" in formulario
    assert 'id="filtro-ubicacion"' in formulario
    assert 'name="ubicacion"' in formulario
    assert 'value="usa"' in formulario
    # El enlace de exportación arrastra el filtro, como los demás.
    assert "/exportar.csv?ubicacion=usa" in formulario

    filas = list(
        csv.reader(
            io.StringIO(
                cliente_ubicacion.get("/exportar.csv?ubicacion=usa").text.lstrip("\ufeff")
            ),
            delimiter=";",
        )
    )
    assert [fila[0] for fila in filas[1:]] == ["Acme Analítica", "Epsilon Local"]


def test_una_ubicacion_que_no_existe_deja_el_estado_vacio(
    cliente_ubicacion: TestClient,
) -> None:
    texto = cliente_ubicacion.get("/?ubicacion=zzz").text

    assert "Ninguna empresa cumple los filtros" in texto


# --- Arranque: solo en 127.0.0.1 -------------------------------------------


def test_la_web_escucha_solo_en_localhost(monkeypatch: pytest.MonkeyPatch, ruta_db: Path) -> None:
    llamada: dict[str, object] = {}

    def falso_run(app: object, **opciones: object) -> None:
        llamada["app"] = app
        llamada.update(opciones)

    monkeypatch.setattr(uvicorn, "run", falso_run)

    web_app.arrancar(puerto=8123, ruta_db=ruta_db)

    assert web_app.HOST_POR_DEFECTO == "127.0.0.1"
    assert llamada["host"] == "127.0.0.1"
    assert llamada["port"] == 8123


def test_el_puerto_por_defecto_es_el_de_la_guia(
    monkeypatch: pytest.MonkeyPatch, ruta_db: Path
) -> None:
    llamada: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **opciones: llamada.update(opciones))

    web_app.arrancar(ruta_db=ruta_db)

    assert llamada["port"] == 8000
    assert llamada["host"] == "127.0.0.1"


# --- Comando `opus-auspex web` ---------------------------------------------------


def test_el_comando_web_arranca_en_localhost(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from opus_auspex import cli

    llamada: dict[str, object] = {}
    monkeypatch.setattr(
        web_app, "arrancar", lambda **opciones: llamada.update(opciones)
    )

    codigo = cli.main(["web", "--puerto", "8123"])

    assert codigo == 0
    assert llamada["puerto"] == 8123
    assert llamada["abrir_navegador"] is True
    assert llamada["ruta_inicial"] == "/"
    assert "127.0.0.1:8123" in capsys.readouterr().out


def test_el_comando_web_acepta_ruta_y_sin_abrir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opus_auspex import cli

    llamada: dict[str, object] = {}
    monkeypatch.setattr(
        web_app, "arrancar", lambda **opciones: llamada.update(opciones)
    )

    codigo = cli.main(["web", "--ruta", "/triaje?datos=1", "--sin-abrir"])

    assert codigo == 0
    assert llamada["abrir_navegador"] is False
    assert llamada["ruta_inicial"] == "/triaje?datos=1"


def test_arrancar_con_abrir_navegador_reutiliza_servidor_si_ya_escucha(
    monkeypatch: pytest.MonkeyPatch, ruta_db: Path
) -> None:
    abiertas: list[str] = []
    uvicorn_llamado = False

    def falso_run(*args: object, **kwargs: object) -> None:
        nonlocal uvicorn_llamado
        uvicorn_llamado = True

    monkeypatch.setattr(web_app, "puerto_escuchando", lambda puerto, host="127.0.0.1": True)
    monkeypatch.setattr(web_app.webbrowser, "open", lambda url: abiertas.append(url) or True)
    monkeypatch.setattr(uvicorn, "run", falso_run)

    web_app.arrancar(
        puerto=8000,
        ruta_db=ruta_db,
        abrir_navegador=True,
        ruta_inicial="/triaje?datos=1&remoto=1",
    )

    assert not uvicorn_llamado
    assert abiertas == ["http://127.0.0.1:8000/triaje?datos=1&remoto=1"]


def test_arrancar_con_abrir_navegador_lanza_hilo_y_uvicorn(
    monkeypatch: pytest.MonkeyPatch, ruta_db: Path
) -> None:
    hilo_llamado: dict[str, object] = {}
    uvicorn_llamado: dict[str, object] = {}

    monkeypatch.setattr(web_app, "puerto_escuchando", lambda puerto, host="127.0.0.1": False)
    monkeypatch.setattr(
        web_app,
        "abrir_navegador_cuando_este_listo",
        lambda url, puerto, **kwargs: hilo_llamado.update(url=url, puerto=puerto),
    )
    monkeypatch.setattr(uvicorn, "run", lambda app, **opciones: uvicorn_llamado.update(opciones))

    web_app.arrancar(
        puerto=8005,
        ruta_db=ruta_db,
        abrir_navegador=True,
        ruta_inicial="triaje",
    )

    assert hilo_llamado == {"url": "http://127.0.0.1:8005/triaje", "puerto": 8005}
    assert uvicorn_llamado["port"] == 8005


def test_el_comando_web_rechaza_un_puerto_que_no_es_numero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from opus_auspex import cli

    codigo = cli.main(["web", "--puerto", "ochenta"])

    assert codigo == 2
    assert "puerto" in capsys.readouterr().err.casefold()


def test_la_ayuda_documenta_el_comando_web(capsys: pytest.CaptureFixture[str]) -> None:
    from opus_auspex import cli

    assert cli.main(["--help"]) == 0
    assert "opus-auspex web" in capsys.readouterr().out


def test_el_csv_nombra_el_archivo_con_la_fecha_de_hoy() -> None:
    from opus_auspex.web.exportacion import nombre_archivo

    assert nombre_archivo(date(2026, 11, 6)) == "empresas_2026-11-06.csv"


# --- Fase 5b: detalle con fuentes y citas ----------------------------------
#
# La ficha de esta base tiene la forma REAL de `schemas/ficha_empresa.schema.json`
# v2: los 8 campos dentro de `datos`, cada uno con su `tipo`, su `confianza` y
# sus fuentes. Las citas van sin comillas ni caracteres raros para poder
# buscarlas tal cual en el HTML.

CITA_SECTOR = "Consultoría tecnológica especializada en datos e inteligencia artificial"
CITA_EMPLEADOS = "La plantilla cerró 2025 con 120 personas en España"
CITA_MODALIDAD = "Modelo de trabajo presencial en la oficina de Sevilla"
CITA_DISTANCIA = "El centro de trabajo está a 25 minutos en coche del domicilio de origen"
CITA_PRACTICAS = "Programa de prácticas curriculares de 200 horas con convenio de la universidad"
CITA_TITULO = "Buscamos un Data Analyst junior para el equipo de analítica"
#: Cita que el verificador NO encontró en la página: la fuente se guarda con
#: `cita_encontrada = 0` y la vista tiene que marcarla, no esconderla.
CITA_NO_ENCONTRADA = "El equipo de datos usa SQL y Power BI desde 2019"

URL_EMPRESA = "https://optim.example/sobre-nosotros"
URL_EMPLEO = "https://optim.example/empleo"


def dato(
    valor: object,
    tipo: str,
    confianza: str,
    fuentes: list[dict] | None = None,
    nota: str | None = None,
) -> dict:
    """Un campo de la ficha con la forma del schema v2."""
    bruto: dict = {
        "valor": valor,
        "tipo": tipo,
        "confianza": confianza,
        "fuentes": fuentes or [],
    }
    if nota is not None:
        bruto["nota"] = nota
    return bruto


def fuente(url: str, fecha: str, cita: str) -> dict:
    """Una fuente de la ficha: URL, fecha y cita literal."""
    return {"url": url, "fecha": fecha, "cita": cita}


FICHA_DETALLE = {
    "empresa": "Óptima Analítica",
    "fecha_consulta": "2026-11-06",
    "tipo_objetivo": "oferta",
    "excluida": False,
    "datos": {
        "sector": dato(
            "Tecnología", "confirmado", "Alta", [fuente(URL_EMPRESA, "2026-11-05", CITA_SECTOR)]
        ),
        "n_empleados": dato(
            "120", "confirmado", "Media", [fuente(URL_EMPRESA, "2026-11-05", CITA_EMPLEADOS)]
        ),
        # Sin dato: "No verificado" y sin fuentes, como manda el schema.
        "sede_local": dato("No verificado", "no_verificado", "Baja"),
        "modalidad": dato(
            "Presencial", "confirmado", "Alta", [fuente(URL_EMPLEO, "2026-11-04", CITA_MODALIDAD)]
        ),
        "distancia_min_coche": dato(
            25, "confirmado", "Alta", [fuente(URL_EMPLEO, "2026-11-04", CITA_DISTANCIA)]
        ),
        # Degradado por el verificador: la cita no apareció en la página.
        "madurez_datos": dato("No verificado", "no_verificado", "Baja"),
        "practicas_programa": dato(
            "Sí",
            "estimacion",
            "Media",
            [fuente(URL_EMPLEO, "2026-11-04", CITA_PRACTICAS)],
            nota="Estimado por el convenio de la universidad, no por la web",
        ),
        "titulo_puesto": dato(
            "Válido", "confirmado", "Alta", [fuente(URL_EMPLEO, "2026-11-04", CITA_TITULO)]
        ),
    },
    "subnotas": {
        "madurez_datos_y_stack": {"nota": 8.0, "evidencia": "Usa SQL y Power BI en el equipo"},
        "reputacion_y_conflictos": {"nota": 7.0, "evidencia": "Sin conflictos en los últimos años"},
        "salud_financiera": {
            "nota": 0.0,
            "evidencia": "No hay cuentas publicadas",
            "no_verificado": True,
        },
    },
    "justificacion_nota": "Buena madurez de datos y un desplazamiento asumible.",
    "notas": ["La web no publica el número de empleados de 2026."],
    "datos_a_verificar_a_mano": ["Llamar para confirmar el convenio de prácticas"],
}


@pytest.fixture()
def ruta_db_detalle(tmp_path: Path) -> Path:
    """Base con una evaluación completa y una empresa sin evaluar.

    La evaluación tiene las cuatro piezas que pinta la vista de detalle: ficha
    con fuentes y citas, desglose por criterio, fuentes comprobadas (una con la
    cita NO encontrada) y ofertas.
    """
    ruta = tmp_path / "detalle.sqlite"
    conexion = preparar(ruta)
    try:
        optima = crear_empresa(
            conexion, "Óptima Analítica", sector="Tecnología", subsector="Datos"
        )
        evaluacion = crear_evaluacion(
            conexion,
            optima,
            nota=5.5,
            cobertura=0.55,
            confianza="Media",
            banda="Reserva",
            ficha=FICHA_DETALLE,
        )
        crear_subnota(
            conexion,
            evaluacion,
            "madurez_datos_y_stack",
            nota=8.0,
            peso=35,
            evidencia="Usa SQL y Power BI en el equipo",
        )
        crear_subnota(
            conexion,
            evaluacion,
            "reputacion_y_conflictos",
            nota=7.0,
            peso=25,
            evidencia="Sin conflictos en los últimos años",
        )
        crear_subnota(
            conexion,
            evaluacion,
            "salud_financiera",
            nota=0.0,
            peso=25,
            evidencia="No hay cuentas publicadas",
            no_verificado=1,
        )
        crear_subnota(
            conexion,
            evaluacion,
            "carga_desplazamiento",
            nota=7.0,
            peso=15,
            evidencia="calculada en código desde la matriz de config/criterios.yaml",
        )
        for campo, url, fecha, cita in (
            ("sector", URL_EMPRESA, "2026-11-05", CITA_SECTOR),
            ("n_empleados", URL_EMPRESA, "2026-11-05", CITA_EMPLEADOS),
            ("modalidad", URL_EMPLEO, "2026-11-04", CITA_MODALIDAD),
            ("distancia_min_coche", URL_EMPLEO, "2026-11-04", CITA_DISTANCIA),
            ("practicas_programa", URL_EMPLEO, "2026-11-04", CITA_PRACTICAS),
            ("titulo_puesto", URL_EMPLEO, "2026-11-04", CITA_TITULO),
        ):
            crear_fuente(conexion, evaluacion, campo, url=url, fecha=fecha, cita=cita)
        # La fuente de un dato que el verificador degradó: la cita no se encontró.
        crear_fuente(
            conexion,
            evaluacion,
            "madurez_datos",
            url=URL_EMPRESA,
            fecha="2026-11-05",
            cita=CITA_NO_ENCONTRADA,
            cita_encontrada=0,
            verificada=0,
        )
        crear_oferta(
            conexion,
            optima,
            url="https://optim.example/oferta-data-analyst",
            titulo="Data Analyst junior",
            fecha_limite="2099-01-15",
            ciudad="Sevilla",
            modalidad="Presencial",
            distancia_min=25,
            tipo_titulo="Válido",
        )
        crear_oferta(
            conexion,
            optima,
            url="https://optim.example/oferta-becario",
            titulo="Becario de BI",
            estado="Caducada",
            ciudad="Sevilla",
            modalidad="Híbrido",
            distancia_min=25,
            tipo_titulo="Relacionado",
        )

        # Empresa dada de alta y todavía sin pasar por el investigador.
        pendiente = crear_empresa(conexion, "Pendiente Sin Ficha", tipo="prospeccion")
        crear_oferta(
            conexion,
            pendiente,
            url="https://pendiente.example/oferta",
            titulo="Prácticas de datos",
        )
    finally:
        conexion.commit()
        conexion.close()
    return ruta


@pytest.fixture()
def cliente_detalle(ruta_db_detalle: Path) -> TestClient:
    """Cliente sobre la base del detalle: no abre ningún puerto."""
    return TestClient(web_app.crear_app(ruta_db_detalle))


def _id_empresa(ruta: Path, nombre: str) -> int:
    """Id de una empresa por su nombre, para no fijarlo a mano en las pruebas."""
    conexion = conectar(ruta)
    try:
        fila = conexion.execute(
            "SELECT id FROM empresas WHERE nombre = ?", (nombre,)
        ).fetchone()
    finally:
        conexion.commit()
        conexion.close()
    assert fila is not None, f"la base de la prueba no tiene {nombre!r}"
    return int(fila["id"])


def _fila_html(texto: str, etiqueta: str) -> str:
    """El HTML completo de la fila de un campo de la ficha, `<tr>` incluido."""
    posicion = texto.index(etiqueta)
    inicio = texto.rindex("<tr", 0, posicion)
    fin = texto.index("</tr>", posicion)
    return texto[inicio:fin]


def test_el_detalle_muestra_los_ocho_campos_con_su_cita(
    cliente_detalle: TestClient, ruta_db_detalle: Path
) -> None:
    optima = _id_empresa(ruta_db_detalle, "Óptima Analítica")

    respuesta = cliente_detalle.get(f"/empresa/{optima}")

    assert respuesta.status_code == 200
    assert respuesta.headers["content-type"].startswith("text/html")

    texto = respuesta.text
    for etiqueta in (
        "Sector",
        "Nº empleados (aprox.)",
        "Sede en zona objetivo",
        "Modalidad",
        "Distancia estimada (min en coche)",
        "Madurez de datos",
        "Prácticas: oferta o programa",
        "Título exacto del puesto",
    ):
        assert etiqueta in texto, f"falta el campo {etiqueta!r}"

    # Cada dato con valor lleva su cita literal, su URL y su fecha.
    for cita in (
        CITA_SECTOR,
        CITA_EMPLEADOS,
        CITA_MODALIDAD,
        CITA_DISTANCIA,
        CITA_PRACTICAS,
        CITA_TITULO,
    ):
        assert cita in texto, f"falta la cita {cita!r}"
    assert f'<a href="{URL_EMPRESA}" target="_blank" rel="noopener noreferrer">' in texto
    assert "consultada el 2026-11-05" in texto

    # El tipo y la confianza de cada dato, con palabras.
    assert "Confirmado" in texto
    assert "Estimación" in texto
    assert "Alta" in texto and "Media" in texto
    # Y la nota del dato estimado, que dice de dónde sale la estimación.
    assert "Estimado por el convenio de la universidad" in texto


def test_un_dato_no_verificado_se_muestra_como_tal_y_sin_cita_inventada(
    cliente_detalle: TestClient, ruta_db_detalle: Path
) -> None:
    optima = _id_empresa(ruta_db_detalle, "Óptima Analítica")

    texto = cliente_detalle.get(f"/empresa/{optima}").text
    fila = _fila_html(texto, "Sede en zona objetivo")

    assert "No verificado" in fila
    assert "Sin fuente" in fila
    # Ni una URL ni una cita: el dato no tiene respaldo y no se le inventa uno.
    assert "https://" not in fila
    assert "dato-no-verificado" in fila


def test_una_fuente_con_la_cita_no_encontrada_se_marca_distinta(
    cliente_detalle: TestClient, ruta_db_detalle: Path
) -> None:
    optima = _id_empresa(ruta_db_detalle, "Óptima Analítica")

    texto = cliente_detalle.get(f"/empresa/{optima}").text

    assert "fuente-sin-cita" in texto
    assert "La cita no aparece en la página descargada" in texto
    # La cita se sigue enseñando: es la prueba de lo que se intentó verificar.
    assert CITA_NO_ENCONTRADA in texto
    fila = _fila_html(texto, "Madurez de datos")
    assert "fuente-sin-cita" in fila


def test_el_detalle_muestra_las_tres_subnotas_con_su_peso_y_su_evidencia(
    cliente_detalle: TestClient, ruta_db_detalle: Path
) -> None:
    optima = _id_empresa(ruta_db_detalle, "Óptima Analítica")

    texto = cliente_detalle.get(f"/empresa/{optima}").text

    assert "Madurez de datos y stack" in texto
    assert "Reputación y conflictos" in texto
    assert "Salud financiera" in texto
    assert "35 %" in texto
    assert "25 %" in texto
    assert "Usa SQL y Power BI en el equipo" in texto
    # El criterio no verificado se ve como tal y dice que no cuenta.
    assert "No verificado: no cuenta" in texto
    # La nota va con la cobertura al lado, que es lo que evita que mienta.
    assert "5,50" in texto
    assert "cobertura 55 %" in texto
    assert "Reserva" in texto


def test_el_detalle_avisa_cuando_la_cobertura_es_baja(tmp_path: Path) -> None:
    """`8,50` con cobertura baja no significa lo mismo que con cobertura alta."""
    ruta = tmp_path / "cobertura.sqlite"
    conexion = preparar(ruta)
    try:
        empresa = crear_empresa(conexion, "Poco Respaldada")
        crear_evaluacion(
            conexion,
            empresa,
            nota=8.5,
            cobertura=0.3,
            banda="Reserva",
            ficha=FICHA_DETALLE,
        )
    finally:
        conexion.commit()
        conexion.close()

    texto = TestClient(web_app.crear_app(ruta)).get(f"/empresa/{empresa}").text

    assert "cobertura 30 %" in texto
    assert "Cobertura baja (30 %)" in texto
    assert "por debajo del 40 %" in texto


def test_el_detalle_lista_las_ofertas_de_la_empresa(
    cliente_detalle: TestClient, ruta_db_detalle: Path
) -> None:
    optima = _id_empresa(ruta_db_detalle, "Óptima Analítica")

    texto = cliente_detalle.get(f"/empresa/{optima}").text

    assert "Data Analyst junior" in texto
    assert "Becario de BI" in texto
    assert "Sevilla" in texto
    assert "25 min" in texto
    assert "2099-01-15" in texto
    assert (
        '<a href="https://optim.example/oferta-data-analyst" target="_blank" '
        'rel="noopener noreferrer">' in texto
    )


def test_el_detalle_de_una_empresa_inexistente_devuelve_404(
    cliente_detalle: TestClient,
) -> None:
    respuesta = cliente_detalle.get("/empresa/9999")

    assert respuesta.status_code == 404
    assert "Empresa no encontrada" in respuesta.text
    assert 'href="/"' in respuesta.text


def test_el_detalle_de_una_empresa_sin_evaluar_avisa_y_no_es_un_error(
    cliente_detalle: TestClient, ruta_db_detalle: Path
) -> None:
    pendiente = _id_empresa(ruta_db_detalle, "Pendiente Sin Ficha")

    respuesta = cliente_detalle.get(f"/empresa/{pendiente}")

    assert respuesta.status_code == 200
    assert "todavía no está evaluada" in respuesta.text
    assert "Sin desglose" in respuesta.text
    # Su oferta sí se ve: la empresa existe aunque no tenga ficha.
    assert "Prácticas de datos" in respuesta.text


def test_el_detalle_puede_mostrar_solo_los_datos_no_verificados(
    cliente_detalle: TestClient, ruta_db_detalle: Path
) -> None:
    """`docs/03_WEB_LOCAL.md` pide que lo no verificado se pueda filtrar."""
    optima = _id_empresa(ruta_db_detalle, "Óptima Analítica")

    completo = cliente_detalle.get(f"/empresa/{optima}").text
    filtrado = cliente_detalle.get(f"/empresa/{optima}?solo_no_verificado=1").text

    assert "Ver solo los no verificados" in completo
    assert f"/empresa/{optima}?solo_no_verificado=1" in completo
    assert "Sede en zona objetivo" in filtrado
    assert "Madurez de datos" in filtrado
    assert CITA_SECTOR not in filtrado
    assert "Ver todos los datos" in filtrado


def test_el_ranking_enlaza_al_detalle_de_cada_empresa(
    cliente: TestClient, ruta_db: Path
) -> None:
    acme = _id_empresa(ruta_db, "Acme Analítica")

    texto = cliente.get("/").text

    assert f'href="/empresa/{acme}"' in texto
    assert "Acme Analítica" in texto


# --- Fase 5b: exportación Excel --------------------------------------------


def test_el_excel_tiene_las_tres_hojas_y_una_fila_por_empresa(
    cliente: TestClient,
) -> None:
    from openpyxl import load_workbook

    from opus_auspex.web.exportacion import HOJA_DESGLOSE, HOJA_FUENTES, HOJA_RESUMEN

    respuesta = cliente.get("/exportar.xlsx")

    assert respuesta.status_code == 200
    assert respuesta.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "attachment" in respuesta.headers["content-disposition"]
    assert re.search(
        r'filename="opus-auspex_\d{4}-\d{2}-\d{2}\.xlsx"',
        respuesta.headers["content-disposition"],
    )

    libro = load_workbook(io.BytesIO(respuesta.content))
    assert libro.sheetnames == [HOJA_RESUMEN, HOJA_DESGLOSE, HOJA_FUENTES]

    hoja = libro[HOJA_RESUMEN]
    assert [celda.value for celda in hoja[1]] == list(COLUMNAS)
    assert hoja.max_row == 1 + 4
    assert hoja.freeze_panes == "A2"
    assert hoja.auto_filter.ref is not None


def test_el_excel_escribe_los_numeros_como_numeros(cliente: TestClient) -> None:
    """Una nota es un número, no el texto "8,50": Excel tiene que poder ordenarla."""
    from openpyxl import load_workbook

    libro = load_workbook(io.BytesIO(cliente.get("/exportar.xlsx").content))
    hoja = libro["Resumen"]

    cabecera = [celda.value for celda in hoja[1]]
    fila = next(
        fila for fila in hoja.iter_rows(min_row=2) if fila[0].value == "Acme Analítica"
    )
    registro = dict(zip(cabecera, fila))

    assert isinstance(registro["Puntuación de encaje"].value, float)
    assert registro["Puntuación de encaje"].value == 8.5
    assert registro["Cobertura de la nota (%)"].value == 50
    assert registro["Distancia estimada (min en coche)"].value == 25
    assert registro["Nº empleados (aprox.)"].value == 120
    assert registro["Banda"].value == "Prioridad alta"


def test_el_excel_enlaza_la_empresa_con_su_detalle(
    cliente: TestClient, ruta_db: Path
) -> None:
    from openpyxl import load_workbook

    acme = _id_empresa(ruta_db, "Acme Analítica")

    libro = load_workbook(io.BytesIO(cliente.get("/exportar.xlsx").content))
    hoja = libro["Resumen"]
    celda = next(
        fila[0] for fila in hoja.iter_rows(min_row=2) if fila[0].value == "Acme Analítica"
    )

    assert celda.hyperlink is not None
    assert celda.hyperlink.target == f"http://127.0.0.1:8000/empresa/{acme}"


def test_el_excel_lleva_las_fuentes_con_su_cita_y_su_enlace(
    cliente_detalle: TestClient,
) -> None:
    from openpyxl import load_workbook

    from opus_auspex.web.exportacion import COLUMNAS_FUENTES

    libro = load_workbook(io.BytesIO(cliente_detalle.get("/exportar.xlsx").content))
    hoja = libro["Fuentes"]

    assert [celda.value for celda in hoja[1]] == list(COLUMNAS_FUENTES)

    cabecera = [celda.value for celda in hoja[1]]
    filas = [dict(zip(cabecera, fila)) for fila in hoja.iter_rows(min_row=2)]
    sector = next(fila for fila in filas if fila["Campo"].value == "Sector")

    assert sector["Empresa"].value == "Óptima Analítica"
    assert sector["Cita"].value == CITA_SECTOR
    assert sector["Fecha"].value == "2026-11-05"
    assert sector["Cita encontrada"].value == "Sí"
    assert sector["Verificada"].value == "Sí"
    assert sector["URL"].hyperlink.target == URL_EMPRESA

    # Una cita no encontrada también llega al Excel, marcada como tal.
    perdida = next(fila for fila in filas if fila["Campo"].value == "Madurez de datos")
    assert perdida["Cita encontrada"].value == "No"
    assert perdida["Verificada"].value == "No"


def test_el_excel_desglosa_las_subnotas_con_su_peso(cliente_detalle: TestClient) -> None:
    from openpyxl import load_workbook

    from opus_auspex.web.exportacion import COLUMNAS_DESGLOSE

    libro = load_workbook(io.BytesIO(cliente_detalle.get("/exportar.xlsx").content))
    hoja = libro["Desglose"]

    assert [celda.value for celda in hoja[1]] == list(COLUMNAS_DESGLOSE)

    cabecera = [celda.value for celda in hoja[1]]
    filas = [dict(zip(cabecera, fila)) for fila in hoja.iter_rows(min_row=2)]
    madurez = next(
        fila for fila in filas if fila["Criterio"].value == "Madurez de datos y stack"
    )

    assert madurez["Nota"].value == 8.0
    assert madurez["Peso (%)"].value == 35
    assert madurez["Contribución"].value == pytest.approx(2.8)
    assert madurez["¿Cuenta en la nota?"].value == "Sí"
    assert madurez["Puntuación de encaje"].value == 5.5
    assert madurez["Cobertura de la nota (%)"].value == 55

    # El criterio no verificado aparece y dice que no cuenta.
    salud = next(fila for fila in filas if fila["Criterio"].value == "Salud financiera")
    assert salud["¿Cuenta en la nota?"].value == "No"


def test_el_excel_respeta_los_filtros_activos(cliente: TestClient) -> None:
    from openpyxl import load_workbook

    libro = load_workbook(
        io.BytesIO(cliente.get("/exportar.xlsx?track=prospeccion").content)
    )
    hoja = libro["Resumen"]

    nombres = [fila[0].value for fila in hoja.iter_rows(min_row=2)]

    assert nombres == ["Delta Prospección"]


def test_el_ranking_ofrece_el_enlace_al_excel_con_los_filtros(
    cliente: TestClient,
) -> None:
    assert 'href="/exportar.xlsx"' in cliente.get("/").text
    assert (
        'href="/exportar.xlsx?track=prospeccion"'
        in cliente.get("/?track=prospeccion").text
    )


def test_el_excel_nombra_el_archivo_con_la_fecha_de_hoy() -> None:
    from opus_auspex.web.exportacion import nombre_archivo_excel

    assert nombre_archivo_excel(date(2026, 11, 6)) == "opus-auspex_2026-11-06.xlsx"


# --- Fase 5c: favorita, descarte y candidaturas -----------------------------


def crear_candidatura(
    conexion: sqlite3.Connection,
    empresa_id: int,
    *,
    oferta_id: int | None = None,
    estado: str = "Pendiente",
    fecha_contacto: str | None = None,
    contacto: str | None = None,
    proximo_paso: str | None = None,
    fecha_proximo_paso: str | None = None,
    notas: str | None = None,
) -> int:
    """Una fila de `candidaturas`, con los seis estados que admite el `CHECK`."""
    cursor = conexion.execute(
        "INSERT INTO candidaturas"
        " (empresa_id, oferta_id, estado, fecha_contacto, contacto, proximo_paso,"
        "  fecha_proximo_paso, notas) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            empresa_id,
            oferta_id,
            estado,
            fecha_contacto,
            contacto,
            proximo_paso,
            fecha_proximo_paso,
            notas,
        ),
    )
    return int(cursor.lastrowid)


@pytest.fixture()
def ruta_db_candidaturas(tmp_path: Path) -> Path:
    """Base para la Fase 5c: dos empresas, tres ofertas y una candidatura.

    `Acme` tiene una oferta activa y otra caducada, para poder comprobar que una
    candidatura se asocia a la oferta concreta que se elige y que se rechaza la
    de otra empresa. `Delta` es de prospección y no tiene ofertas: es el caso de
    la candidatura espontánea.
    """
    ruta = tmp_path / "candidaturas.sqlite"
    conexion = preparar(ruta)
    try:
        acme = crear_empresa(
            conexion, "Acme Analítica", sector="Tecnología", subsector="Datos"
        )
        crear_evaluacion(conexion, acme, nota=8.5, cobertura=0.8, banda="Prioridad alta")
        crear_oferta(
            conexion,
            acme,
            url="https://acme.example/oferta-1",
            titulo="Prácticas de datos",
            fecha_limite="2099-01-01",
        )
        crear_oferta(
            conexion,
            acme,
            url="https://acme.example/oferta-2",
            titulo="Becario de BI",
            estado="Caducada",
        )
        crear_candidatura(
            conexion,
            acme,
            estado="Enviada",
            fecha_contacto="2026-11-02",
            contacto="rrhh@acme.example",
            proximo_paso="Llamada de filtro",
            fecha_proximo_paso="2026-11-20",
            notas="Enviada por el formulario de la web",
        )

        delta = crear_empresa(
            conexion, "Delta Prospección", tipo="prospeccion", sector="Salud"
        )
        crear_evaluacion(conexion, delta, nota=6.0, cobertura=0.6, banda="Reserva")
    finally:
        conexion.commit()
        conexion.close()
    return ruta


@pytest.fixture()
def cliente_candidaturas(ruta_db_candidaturas: Path) -> TestClient:
    """Cliente sobre la base de candidaturas: no abre ningún puerto."""
    return TestClient(web_app.crear_app(ruta_db_candidaturas))


def _empresa(ruta: Path, empresa_id: int) -> sqlite3.Row:
    """La fila de `empresas`, para comprobar qué se escribió de verdad."""
    conexion = conectar(ruta)
    try:
        fila = conexion.execute(
            "SELECT * FROM empresas WHERE id = ?", (empresa_id,)
        ).fetchone()
    finally:
        conexion.commit()
        conexion.close()
    assert fila is not None, f"la base de la prueba no tiene la empresa {empresa_id}"
    return fila


def _candidatura(ruta: Path, candidatura_id: int) -> sqlite3.Row | None:
    """La fila de `candidaturas`, o `None` si no existe."""
    conexion = conectar(ruta)
    try:
        return conexion.execute(
            "SELECT * FROM candidaturas WHERE id = ?", (candidatura_id,)
        ).fetchone()
    finally:
        conexion.commit()
        conexion.close()


def _id_candidatura(ruta: Path, empresa: str) -> int:
    """Id de la única candidatura de una empresa, para no fijarlo a mano."""
    conexion = conectar(ruta)
    try:
        fila = conexion.execute(
            "SELECT c.id FROM candidaturas AS c JOIN empresas AS e ON e.id = c.empresa_id"
            " WHERE e.nombre = ? ORDER BY c.id",
            (empresa,),
        ).fetchone()
    finally:
        conexion.commit()
        conexion.close()
    assert fila is not None, f"la base de la prueba no tiene candidaturas de {empresa!r}"
    return int(fila["id"])


def _id_oferta(ruta: Path, url: str) -> int:
    """Id de una oferta por su URL, que es única en la base."""
    conexion = conectar(ruta)
    try:
        fila = conexion.execute("SELECT id FROM ofertas WHERE url = ?", (url,)).fetchone()
    finally:
        conexion.commit()
        conexion.close()
    assert fila is not None, f"la base de la prueba no tiene la oferta {url!r}"
    return int(fila["id"])


def _cuenta_candidaturas(ruta: Path) -> int:
    """Cuántas candidaturas hay: lo que no debe cambiar cuando un POST falla."""
    conexion = conectar(ruta)
    try:
        return int(conexion.execute("SELECT COUNT(*) FROM candidaturas").fetchone()[0])
    finally:
        conexion.commit()
        conexion.close()


def test_marcar_favorita_cambia_el_valor_y_el_ranking_lo_refleja(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    acme = _id_empresa(ruta_db_candidaturas, "Acme Analítica")
    assert "Favorita" not in _fila_html(
        cliente_candidaturas.get("/").text, "Acme Analítica"
    )

    respuesta = cliente_candidaturas.post(
        f"/empresa/{acme}/favorita", data={}, follow_redirects=False
    )

    assert respuesta.status_code == 303
    assert respuesta.headers["location"] == f"/empresa/{acme}"
    assert _empresa(ruta_db_candidaturas, acme)["favorita"] == 1
    assert "Favorita" in _fila_html(
        cliente_candidaturas.get("/").text, "Acme Analítica"
    )

    # El mismo POST la desmarca: el botón es un interruptor, no una acción suelta.
    cliente_candidaturas.post(
        f"/empresa/{acme}/favorita", data={}, follow_redirects=False
    )
    assert _empresa(ruta_db_candidaturas, acme)["favorita"] == 0
    assert "Favorita" not in _fila_html(
        cliente_candidaturas.get("/").text, "Acme Analítica"
    )


def test_el_detalle_ofrece_favorita_descarte_y_crear_candidatura(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    acme = _id_empresa(ruta_db_candidaturas, "Acme Analítica")

    texto = cliente_candidaturas.get(f"/empresa/{acme}").text

    assert f'action="/empresa/{acme}/favorita"' in texto
    assert "Marcar como favorita" in texto
    assert f'action="/empresa/{acme}/descartar"' in texto
    assert "Motivo del descarte" in texto
    assert f'href="/candidaturas/nueva?empresa_id={acme}"' in texto
    # La candidatura que ya existe se ve en el propio detalle.
    assert "Llamada de filtro" in texto


def test_descartar_sin_motivo_no_escribe_y_devuelve_el_formulario_con_el_error(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    acme = _id_empresa(ruta_db_candidaturas, "Acme Analítica")

    respuesta = cliente_candidaturas.post(
        f"/empresa/{acme}/descartar", data={"motivo": "   "}, follow_redirects=False
    )

    assert respuesta.status_code == 200
    assert "El motivo del descarte es obligatorio" in respuesta.text
    # El formulario sigue ahí para poder corregirlo.
    assert f'action="/empresa/{acme}/descartar"' in respuesta.text
    # Y vuelve al detalle, no a la ruta del POST (que no acepta GET).
    assert f'name="volver" value="/empresa/{acme}"' in respuesta.text
    fila = _empresa(ruta_db_candidaturas, acme)
    assert fila["descartada"] == 0
    assert fila["motivo_descarte"] is None


def test_descartar_con_motivo_escribe_descartada_y_el_motivo(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    acme = _id_empresa(ruta_db_candidaturas, "Acme Analítica")

    respuesta = cliente_candidaturas.post(
        f"/empresa/{acme}/descartar",
        data={"motivo": "No tiene programa de prácticas"},
        follow_redirects=False,
    )

    assert respuesta.status_code == 303
    assert respuesta.headers["location"] == f"/empresa/{acme}"
    fila = _empresa(ruta_db_candidaturas, acme)
    assert fila["descartada"] == 1
    assert fila["motivo_descarte"] == "No tiene programa de prácticas"
    assert "No tiene programa de prácticas" in cliente_candidaturas.get(
        f"/empresa/{acme}"
    ).text


def test_los_post_de_edicion_no_aceptan_get(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    acme = _id_empresa(ruta_db_candidaturas, "Acme Analítica")

    assert cliente_candidaturas.get(f"/empresa/{acme}/favorita").status_code == 405
    assert cliente_candidaturas.get(f"/empresa/{acme}/descartar").status_code == 405


def test_el_post_ignora_un_destino_que_no_es_del_panel(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    """`volver` solo acepta rutas del panel: no es un redirector abierto."""
    acme = _id_empresa(ruta_db_candidaturas, "Acme Analítica")

    respuesta = cliente_candidaturas.post(
        f"/empresa/{acme}/favorita",
        data={"volver": "https://otro.sitio/x"},
        follow_redirects=False,
    )

    assert respuesta.status_code == 303
    assert respuesta.headers["location"] == f"/empresa/{acme}"


def test_el_post_ignora_un_destino_con_barra_invertida(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    """`/\\otro.sitio` no vale: los navegadores la normalizan a `//otro.sitio`.

    Con solo mirar el `//` inicial, `Location: /\\otro.sitio` salía del panel
    a un dominio externo sin salirse del guard.
    """
    acme = _id_empresa(ruta_db_candidaturas, "Acme Analítica")

    respuesta = cliente_candidaturas.post(
        f"/empresa/{acme}/favorita",
        data={"volver": "/\\otro.sitio/x"},
        follow_redirects=False,
    )

    assert respuesta.status_code == 303
    assert respuesta.headers["location"] == f"/empresa/{acme}"


def test_el_alta_de_una_candidatura_escribe_la_fila(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    delta = _id_empresa(ruta_db_candidaturas, "Delta Prospección")

    respuesta = cliente_candidaturas.post(
        "/candidaturas",
        data={
            "empresa_id": str(delta),
            "oferta_id": "",
            "estado": "Entrevista",
            "fecha_contacto": "2026-11-10",
            "contacto": "Talento Delta",
            "proximo_paso": "Entrevista técnica",
            "fecha_proximo_paso": "2026-11-25",
            "notas": "Candidatura espontánea",
        },
        follow_redirects=False,
    )

    assert respuesta.status_code == 303
    assert respuesta.headers["location"] == "/candidaturas"
    fila = _candidatura(
        ruta_db_candidaturas, _id_candidatura(ruta_db_candidaturas, "Delta Prospección")
    )
    assert fila is not None
    assert fila["empresa_id"] == delta
    assert fila["oferta_id"] is None
    assert fila["estado"] == "Entrevista"
    assert fila["fecha_contacto"] == "2026-11-10"
    assert fila["contacto"] == "Talento Delta"
    assert fila["proximo_paso"] == "Entrevista técnica"
    assert fila["fecha_proximo_paso"] == "2026-11-25"
    assert fila["notas"] == "Candidatura espontánea"


def test_el_alta_puede_asociarse_a_una_oferta_concreta(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    acme = _id_empresa(ruta_db_candidaturas, "Acme Analítica")
    oferta = _id_oferta(ruta_db_candidaturas, "https://acme.example/oferta-1")

    respuesta = cliente_candidaturas.post(
        "/candidaturas",
        data={"empresa_id": str(acme), "oferta_id": str(oferta), "estado": "Pendiente"},
        follow_redirects=False,
    )

    assert respuesta.status_code == 303
    conexion = conectar(ruta_db_candidaturas)
    try:
        filas = conexion.execute(
            "SELECT * FROM candidaturas WHERE oferta_id = ?", (oferta,)
        ).fetchall()
    finally:
        conexion.commit()
        conexion.close()
    assert len(filas) == 1
    assert filas[0]["empresa_id"] == acme


def test_el_alta_rechaza_una_oferta_de_otra_empresa(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    delta = _id_empresa(ruta_db_candidaturas, "Delta Prospección")
    oferta_de_acme = _id_oferta(ruta_db_candidaturas, "https://acme.example/oferta-1")
    antes = _cuenta_candidaturas(ruta_db_candidaturas)

    respuesta = cliente_candidaturas.post(
        "/candidaturas",
        data={
            "empresa_id": str(delta),
            "oferta_id": str(oferta_de_acme),
            "estado": "Pendiente",
        },
        follow_redirects=False,
    )

    assert respuesta.status_code == 200
    assert "La oferta elegida no es de esa empresa" in respuesta.text
    assert _cuenta_candidaturas(ruta_db_candidaturas) == antes


def test_un_estado_inventado_no_escribe_nada(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    delta = _id_empresa(ruta_db_candidaturas, "Delta Prospección")
    antes = _cuenta_candidaturas(ruta_db_candidaturas)

    respuesta = cliente_candidaturas.post(
        "/candidaturas",
        data={"empresa_id": str(delta), "estado": "Enviadísima"},
        follow_redirects=False,
    )

    assert respuesta.status_code == 200
    assert "El estado tiene que ser uno de estos" in respuesta.text
    assert _cuenta_candidaturas(ruta_db_candidaturas) == antes


def test_una_fecha_ilegible_no_escribe_nada(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    delta = _id_empresa(ruta_db_candidaturas, "Delta Prospección")
    antes = _cuenta_candidaturas(ruta_db_candidaturas)

    respuesta = cliente_candidaturas.post(
        "/candidaturas",
        data={
            "empresa_id": str(delta),
            "estado": "Pendiente",
            "fecha_contacto": "10/11/2026",
        },
        follow_redirects=False,
    )

    assert respuesta.status_code == 200
    assert (
        "La fecha de contacto tiene que ser una fecha con el formato AAAA-MM-DD"
        in respuesta.text
    )
    assert _cuenta_candidaturas(ruta_db_candidaturas) == antes


def test_editar_una_candidatura_actualiza_solo_lo_enviado(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    candidatura_id = _id_candidatura(ruta_db_candidaturas, "Acme Analítica")

    respuesta = cliente_candidaturas.post(
        f"/candidaturas/{candidatura_id}",
        data={"estado": "Entrevista"},
        follow_redirects=False,
    )

    assert respuesta.status_code == 303
    fila = _candidatura(ruta_db_candidaturas, candidatura_id)
    assert fila is not None
    assert fila["estado"] == "Entrevista"
    # Lo que no se envió sigue como estaba: el formulario rápido solo cambia el estado.
    assert fila["contacto"] == "rrhh@acme.example"
    assert fila["fecha_contacto"] == "2026-11-02"
    assert fila["proximo_paso"] == "Llamada de filtro"
    assert fila["fecha_proximo_paso"] == "2026-11-20"
    assert fila["notas"] == "Enviada por el formulario de la web"


def test_editar_con_un_campo_vacio_lo_deja_sin_valor(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    """Vaciar un campo sí lo borra: es una acción deliberada, no un descuido."""
    candidatura_id = _id_candidatura(ruta_db_candidaturas, "Acme Analítica")

    cliente_candidaturas.post(
        f"/candidaturas/{candidatura_id}",
        data={"notas": "", "proximo_paso": "Preparar la entrevista"},
        follow_redirects=False,
    )

    fila = _candidatura(ruta_db_candidaturas, candidatura_id)
    assert fila is not None
    assert fila["notas"] is None
    assert fila["proximo_paso"] == "Preparar la entrevista"
    assert fila["estado"] == "Enviada"


def test_editar_con_un_estado_inventado_no_escribe(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    candidatura_id = _id_candidatura(ruta_db_candidaturas, "Acme Analítica")

    respuesta = cliente_candidaturas.post(
        f"/candidaturas/{candidatura_id}",
        data={"estado": "En proceso"},
        follow_redirects=False,
    )

    assert respuesta.status_code == 200
    assert "El estado tiene que ser uno de estos" in respuesta.text
    fila = _candidatura(ruta_db_candidaturas, candidatura_id)
    assert fila is not None
    assert fila["estado"] == "Enviada"


def test_la_vista_de_candidaturas_lista_lo_que_hay(
    cliente_candidaturas: TestClient,
) -> None:
    respuesta = cliente_candidaturas.get("/candidaturas")

    assert respuesta.status_code == 200
    texto = respuesta.text
    assert "Acme Analítica" in texto
    assert "Enviada" in texto
    assert "rrhh@acme.example" in texto
    assert "Llamada de filtro" in texto
    assert "2026-11-20" in texto
    assert "Enviada por el formulario de la web" in texto
    # El cambio de estado se hace desde la propia fila, sin JavaScript.
    assert 'name="estado"' in texto
    assert "Guardar estado" in texto


def test_sin_candidaturas_la_vista_lo_dice(tmp_path: Path) -> None:
    ruta = tmp_path / "sin_candidaturas.sqlite"
    conexion = preparar(ruta)
    try:
        crear_empresa(conexion, "Acme Analítica", sector="Tecnología")
    finally:
        conexion.commit()
        conexion.close()

    texto = TestClient(web_app.crear_app(ruta)).get("/candidaturas").text

    assert "Todavía no hay candidaturas" in texto
    assert 'href="/candidaturas/nueva"' in texto


def test_el_formulario_de_alta_ofrece_solo_las_ofertas_de_esa_empresa(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    acme = _id_empresa(ruta_db_candidaturas, "Acme Analítica")
    delta = _id_empresa(ruta_db_candidaturas, "Delta Prospección")

    texto_acme = cliente_candidaturas.get(f"/candidaturas/nueva?empresa_id={acme}").text
    assert "Prácticas de datos" in texto_acme
    assert "Becario de BI" in texto_acme
    assert "Sin oferta: candidatura espontánea" in texto_acme

    texto_delta = cliente_candidaturas.get(f"/candidaturas/nueva?empresa_id={delta}").text
    assert "Prácticas de datos" not in texto_delta
    assert "Sin oferta: candidatura espontánea" in texto_delta


def test_sin_empresa_el_alta_pide_elegirla(cliente_candidaturas: TestClient) -> None:
    texto = cliente_candidaturas.get("/candidaturas/nueva").text

    assert "Elige una empresa" in texto
    assert 'name="empresa_id"' in texto
    assert "Acme Analítica" in texto


def test_el_formulario_de_edicion_trae_lo_que_hay(
    cliente_candidaturas: TestClient, ruta_db_candidaturas: Path
) -> None:
    candidatura_id = _id_candidatura(ruta_db_candidaturas, "Acme Analítica")

    texto = cliente_candidaturas.get(f"/candidaturas/{candidatura_id}").text

    assert f'action="/candidaturas/{candidatura_id}"' in texto
    assert 'value="rrhh@acme.example"' in texto
    assert 'value="Llamada de filtro"' in texto
    assert 'value="2026-11-20"' in texto
    assert '<option value="Enviada" selected>' in texto


def test_una_candidatura_que_no_existe_devuelve_404(
    cliente_candidaturas: TestClient,
) -> None:
    assert cliente_candidaturas.get("/candidaturas/9999").status_code == 404
    assert (
        cliente_candidaturas.post(
            "/candidaturas/9999", data={"estado": "Enviada"}, follow_redirects=False
        ).status_code
        == 404
    )


def test_el_ranking_enlaza_con_la_vista_de_candidaturas(cliente: TestClient) -> None:
    assert 'href="/candidaturas"' in cliente.get("/").text


# --- Fase 6a: seguimiento ---------------------------------------------------
#
# `docs/04_PLAN_POR_FASES.md` pide dos cosas: el aviso de próximos pasos
# vencidos y el informe semanal en la web y en Markdown. La aceptación es que
# el informe se genere sin intervención y refleje las fechas límite de los
# próximos 14 días.
#
# Todas las pruebas fijan el día con `crear_app(..., hoy=...)`: sin eso, una
# candidatura «vencida» lo estaría solo el día en que se ejecute la prueba.

#: El día del informe en estas pruebas. Ni hoy ni mañana: un viernes cualquiera.
HOY = date(2026, 11, 20)

#: Los títulos de las secciones del informe, en el orden en que se leen.
SECCIONES_INFORME = (
    "Próximos pasos vencidos",
    "Próximos pasos de las dos próximas semanas",
    "Ofertas que cierran en las dos próximas semanas",
    "Candidaturas pendientes",
    "Sin respuesta desde hace 21 días o más",
    "Candidaturas abiertas sin próximo paso",
)


@pytest.fixture()
def ruta_db_seguimiento(tmp_path: Path) -> Path:
    """Base con un caso de cada cosa que el seguimiento tiene que distinguir.

    - `Acme`: paso vencido ayer y enviada hace un mes, así que también está
      «sin respuesta». Tiene una oferta que cierra en cinco días.
    - `Beta`: paso futuro (mañana), no vencido. Su oferta cierra dentro de 40
      días, fuera de la ventana de 14.
    - `Gamma`: abierta y sin fecha de próximo paso: no puede romper nada.
    - `Delta`: descartada con el paso vencido: está cerrada, no se avisa.
    """
    ruta = tmp_path / "seguimiento.sqlite"
    conexion = preparar(ruta)
    try:
        acme = crear_empresa(
            conexion, "Acme Analítica", sector="Tecnología", subsector="Datos"
        )
        crear_evaluacion(conexion, acme, nota=8.5, cobertura=0.8, banda="Prioridad alta")
        crear_candidatura(
            conexion,
            acme,
            estado="Enviada",
            fecha_contacto="2026-10-20",
            contacto="rrhh@acme.example",
            proximo_paso="Llamar a Marta",
            fecha_proximo_paso="2026-11-19",
        )
        crear_oferta(
            conexion,
            acme,
            url="https://acme.example/cierra-pronto",
            titulo="Prácticas de datos",
            fecha_limite="2026-11-25",
        )

        beta = crear_empresa(conexion, "Beta Datos", sector="Tecnología")
        crear_evaluacion(conexion, beta, nota=7.0, cobertura=0.7, banda="Candidatar")
        crear_candidatura(
            conexion,
            beta,
            estado="Pendiente",
            proximo_paso="Enviar el CV",
            fecha_proximo_paso="2026-11-21",
        )
        crear_oferta(
            conexion,
            beta,
            url="https://beta.example/lejos",
            titulo="Becario de BI",
            fecha_limite="2026-12-30",
        )

        gamma = crear_empresa(conexion, "Gamma Salud", sector="Salud")
        crear_candidatura(
            conexion,
            gamma,
            estado="Entrevista",
            proximo_paso="Preparar la entrevista",
        )

        delta = crear_empresa(conexion, "Delta Prospección", tipo="prospeccion")
        crear_candidatura(
            conexion,
            delta,
            estado="Descartada",
            proximo_paso="Insistir",
            fecha_proximo_paso="2026-11-01",
        )
    finally:
        conexion.commit()
        conexion.close()
    return ruta


@pytest.fixture()
def cliente_seguimiento(ruta_db_seguimiento: Path) -> TestClient:
    """Cliente con el día fijado: las fechas de la prueba no dependen del calendario."""
    return TestClient(web_app.crear_app(ruta_db_seguimiento, hoy=HOY))


def _seccion(texto: str, identificador: str) -> str:
    """El HTML de una `<section id="...">`, sin arrastrar las demás.

    Las plantillas del panel no anidan secciones, así que el primer `</section>`
    que aparece después de la apertura cierra la que se busca.
    """
    inicio = texto.index(f'<section id="{identificador}"')
    fin = texto.index("</section>", inicio)
    return texto[inicio:fin]


# --- Aviso de próximos pasos vencidos --------------------------------------


def test_una_candidatura_con_el_paso_vencido_aparece_en_el_aviso(
    cliente_seguimiento: TestClient,
) -> None:
    texto = cliente_seguimiento.get("/candidaturas").text

    aviso = _seccion(texto, "aviso-vencidos")
    assert "Acme Analítica" in aviso
    assert "Llamar a Marta" in aviso
    assert "2026-11-19" in aviso
    # El paso era ayer: un día de retraso, no cero.
    assert "Vencido hace 1 día" in aviso


def test_una_candidatura_con_el_paso_futuro_no_aparece_en_el_aviso(
    cliente_seguimiento: TestClient,
) -> None:
    texto = cliente_seguimiento.get("/candidaturas").text

    aviso = _seccion(texto, "aviso-vencidos")
    assert "Beta Datos" not in aviso
    # Pero sí está en la tabla: el aviso no esconde la candidatura.
    assert "Beta Datos" in texto
    assert "Enviar el CV" in texto


def test_una_candidatura_sin_fecha_de_proximo_paso_no_rompe_ni_aparece(
    cliente_seguimiento: TestClient,
) -> None:
    respuesta = cliente_seguimiento.get("/candidaturas")

    assert respuesta.status_code == 200
    assert "Gamma Salud" not in _seccion(respuesta.text, "aviso-vencidos")
    assert "Gamma Salud" in respuesta.text


def test_una_candidatura_cerrada_no_se_avisa_aunque_el_paso_este_vencido(
    cliente_seguimiento: TestClient,
) -> None:
    aviso = _seccion(cliente_seguimiento.get("/candidaturas").text, "aviso-vencidos")

    assert "Delta Prospección" not in aviso


def test_sin_pasos_vencidos_la_vista_no_pinta_el_aviso(tmp_path: Path) -> None:
    ruta = tmp_path / "sin_vencidos.sqlite"
    conexion = preparar(ruta)
    try:
        empresa = crear_empresa(conexion, "Beta Datos", sector="Tecnología")
        crear_candidatura(
            conexion,
            empresa,
            estado="Pendiente",
            proximo_paso="Enviar el CV",
            fecha_proximo_paso="2026-11-21",
        )
    finally:
        conexion.commit()
        conexion.close()

    texto = TestClient(web_app.crear_app(ruta, hoy=HOY)).get("/candidaturas").text

    assert 'id="aviso-vencidos"' not in texto
    assert "Beta Datos" in texto


def test_la_vista_de_candidaturas_enlaza_con_el_informe(
    cliente_seguimiento: TestClient,
) -> None:
    assert 'href="/informe"' in cliente_seguimiento.get("/candidaturas").text


def test_el_aviso_no_cambia_el_cambio_rapido_de_estado(
    cliente_seguimiento: TestClient, ruta_db_seguimiento: Path
) -> None:
    """PRESERVE: el aviso es información; el formulario de la fila sigue igual."""
    candidatura_id = _id_candidatura(ruta_db_seguimiento, "Acme Analítica")

    respuesta = cliente_seguimiento.post(
        f"/candidaturas/{candidatura_id}",
        data={"estado": "Entrevista", "volver": "/candidaturas"},
        follow_redirects=False,
    )

    assert respuesta.status_code == 303
    assert _candidatura(ruta_db_seguimiento, candidatura_id)["estado"] == "Entrevista"


def test_el_ranking_avisa_de_los_pasos_vencidos(cliente_seguimiento: TestClient) -> None:
    texto = cliente_seguimiento.get("/").text

    assert "1 próximo paso vencido" in texto
    assert 'href="/candidaturas"' in texto


def test_el_ranking_sin_pasos_vencidos_no_dice_nada(tmp_path: Path) -> None:
    ruta = tmp_path / "ranking_sin_vencidos.sqlite"
    conexion = preparar(ruta)
    try:
        empresa = crear_empresa(conexion, "Beta Datos", sector="Tecnología")
        crear_evaluacion(conexion, empresa, nota=7.0, cobertura=0.7)
    finally:
        conexion.commit()
        conexion.close()

    texto = TestClient(web_app.crear_app(ruta, hoy=HOY)).get("/").text

    assert "próximo paso vencido" not in texto


# --- Informe semanal en la web ---------------------------------------------


def test_el_informe_semanal_lista_lo_que_corresponde_y_no_lo_que_no(
    cliente_seguimiento: TestClient,
) -> None:
    respuesta = cliente_seguimiento.get("/informe")

    assert respuesta.status_code == 200
    texto = respuesta.text

    vencidos = _seccion(texto, "vencidos")
    assert "Acme Analítica" in vencidos
    assert "Beta Datos" not in vencidos
    assert "Gamma Salud" not in vencidos

    proximos = _seccion(texto, "proximos-pasos")
    assert "Beta Datos" in proximos
    assert "Acme Analítica" not in proximos

    pendientes = _seccion(texto, "pendientes")
    assert "Acme Analítica" in pendientes
    assert "Beta Datos" in pendientes
    assert "Gamma Salud" in pendientes
    # Una candidatura descartada no está pendiente de nada.
    assert "Delta Prospección" not in pendientes

    sin_respuesta = _seccion(texto, "sin-respuesta")
    assert "Acme Analítica" in sin_respuesta
    assert "Beta Datos" not in sin_respuesta

    sin_paso = _seccion(texto, "sin-proximo-paso")
    assert "Gamma Salud" in sin_paso
    assert "Acme Analítica" not in sin_paso


def test_el_informe_refleja_las_fechas_limite_de_los_proximos_14_dias(
    cliente_seguimiento: TestClient,
) -> None:
    texto = cliente_seguimiento.get("/informe").text

    ofertas = _seccion(texto, "ofertas")
    # Cierra el 25 de noviembre: dentro de la ventana del 20 de noviembre al 4 de diciembre.
    assert "Prácticas de datos" in ofertas
    assert "2026-11-25" in ofertas
    assert "Faltan 5 días" in ofertas
    # El 30 de diciembre queda fuera de los 14 días.
    assert "Becario de BI" not in ofertas


def test_el_informe_dice_la_ventana_y_el_dia_en_la_cabecera(
    cliente_seguimiento: TestClient,
) -> None:
    texto = cliente_seguimiento.get("/informe").text

    assert "2026-11-20" in texto
    assert "2026-12-04" in texto


def test_el_informe_no_inventa_lo_que_no_hay(tmp_path: Path) -> None:
    ruta = tmp_path / "informe_vacio.sqlite"
    conexion = preparar(ruta)
    try:
        crear_empresa(conexion, "Acme Analítica", sector="Tecnología")
    finally:
        conexion.commit()
        conexion.close()

    texto = TestClient(web_app.crear_app(ruta, hoy=HOY)).get("/informe").text

    assert "Ninguna candidatura" in texto
    assert "Ninguna oferta" in texto


# --- Informe semanal en Markdown -------------------------------------------


def test_el_informe_en_markdown_tiene_la_forma_que_pide_la_guia(
    cliente_seguimiento: TestClient,
) -> None:
    respuesta = cliente_seguimiento.get("/informe.md")

    assert respuesta.status_code == 200
    assert respuesta.headers["content-type"].startswith("text/markdown")
    assert 'filename="informe_2026-11-20.md"' in respuesta.headers["content-disposition"]

    texto = respuesta.text
    assert texto.startswith("# Informe semanal de seguimiento")
    assert "Fecha del informe: 2026-11-20" in texto
    assert "Ventana de fechas límite: del 2026-11-20 al 2026-12-04" in texto

    # Las secciones van en el mismo orden que en la web.
    posiciones = [texto.index(f"## {titulo}") for titulo in SECCIONES_INFORME]
    assert posiciones == sorted(posiciones)

    # Cada sección es una tabla de Markdown con su cabecera.
    for titulo in SECCIONES_INFORME:
        bloque = texto[texto.index(f"## {titulo}") :]
        siguiente = bloque.find("\n## ", 1)
        bloque = bloque if siguiente == -1 else bloque[:siguiente]
        assert "| --- |" in bloque, f"la sección {titulo!r} no tiene tabla"


def test_el_markdown_lleva_las_candidaturas_y_las_fechas_limite(
    cliente_seguimiento: TestClient,
) -> None:
    texto = cliente_seguimiento.get("/informe.md").text

    assert "Acme Analítica" in texto
    assert "Llamar a Marta" in texto
    assert "2026-11-19" in texto
    assert "Prácticas de datos" in texto
    assert "2026-11-25" in texto
    assert "Becario de BI" not in texto


def test_el_markdown_escapa_las_barras_verticales_de_un_nombre(
    tmp_path: Path,
) -> None:
    ruta = tmp_path / "informe_barras.sqlite"
    conexion = preparar(ruta)
    try:
        empresa = crear_empresa(conexion, "Acme | Datos", sector="Tecnología")
        crear_candidatura(
            conexion,
            empresa,
            estado="Enviada",
            proximo_paso="Llamar | escribir",
            fecha_proximo_paso="2026-11-19",
        )
    finally:
        conexion.commit()
        conexion.close()

    texto = TestClient(web_app.crear_app(ruta, hoy=HOY)).get("/informe.md").text

    assert "Acme \\| Datos" in texto
    assert "Llamar \\| escribir" in texto


def test_el_markdown_se_sirve_como_descarga(cliente_seguimiento: TestClient) -> None:
    respuesta = cliente_seguimiento.get("/informe.md")

    # Es una descarga, no una página: el navegador no lo interpreta como HTML.
    assert respuesta.headers["content-disposition"].startswith("attachment;")


# --- Conteo de días --------------------------------------------------------


def test_el_conteo_de_dias_se_calcula_en_la_frontera() -> None:
    from opus_auspex.web import informe as informe_mod

    hoy = date(2026, 11, 20)

    # Días transcurridos: 0 es hoy, 1 es ayer y -1 es mañana.
    assert informe_mod.dias_desde("2026-11-20", hoy) == 0
    assert informe_mod.dias_desde("2026-11-19", hoy) == 1
    assert informe_mod.dias_desde("2026-11-21", hoy) == -1

    # Días que faltan: el espejo. 0 es hoy, 1 es mañana y -1 es ayer.
    assert informe_mod.dias_hasta("2026-11-20", hoy) == 0
    assert informe_mod.dias_hasta("2026-11-21", hoy) == 1
    assert informe_mod.dias_hasta("2026-11-19", hoy) == -1

    # Sin fecha no hay cuenta que hacer, y no se inventa un cero.
    assert informe_mod.dias_desde(None, hoy) is None
    assert informe_mod.dias_hasta(None, hoy) is None
    # Una fecha ilegible tampoco es un cero.
    assert informe_mod.dias_desde("2026-13-45", hoy) is None


def test_el_paso_que_vence_hoy_no_esta_vencido(ruta_db_seguimiento: Path) -> None:
    """La frontera que importa: el día del paso todavía no es un retraso."""
    from opus_auspex.web import informe as informe_mod

    conexion = conectar(ruta_db_seguimiento)
    try:
        # Acme tiene el paso el 19: con hoy = 19 vence hoy, no está vencido.
        assert informe_mod.vencidos(conexion, hoy=date(2026, 11, 19)) == []
        # Con hoy = 20 el paso es de ayer y ya es un retraso de un día.
        vencidos = informe_mod.vencidos(conexion, hoy=HOY)
    finally:
        conexion.close()

    assert [paso.candidatura.empresa for paso in vencidos] == ["Acme Analítica"]
    assert vencidos[0].dias == 1


# --- Comando `opus-auspex informe` ----------------------------------------------


def test_el_comando_informe_escribe_el_markdown(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    ruta_db_seguimiento: Path,
) -> None:
    from opus_auspex import cli

    monkeypatch.setattr(cli, "abrir_base", lambda: conectar(ruta_db_seguimiento))
    monkeypatch.setattr(cli, "DIR_INFORMES", tmp_path / "informes")

    codigo = cli.main(["informe", "--hoy", "2026-11-20"])

    assert codigo == 0
    destino = tmp_path / "informes" / "informe_2026-11-20.md"
    assert destino.exists()
    escrito = destino.read_text(encoding="utf-8")
    assert escrito.startswith("# Informe semanal de seguimiento")
    assert "Acme Analítica" in escrito
    assert str(destino) in capsys.readouterr().out


def test_el_comando_informe_admite_una_ruta_de_salida(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ruta_db_seguimiento: Path,
) -> None:
    from opus_auspex import cli

    monkeypatch.setattr(cli, "abrir_base", lambda: conectar(ruta_db_seguimiento))
    destino = tmp_path / "otro_sitio" / "semana.md"

    codigo = cli.main(["informe", "--hoy", "2026-11-20", "--salida", str(destino)])

    assert codigo == 0
    assert destino.exists()


def test_el_comando_informe_rechaza_una_fecha_ilegible(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    ruta_db_seguimiento: Path,
) -> None:
    from opus_auspex import cli

    monkeypatch.setattr(cli, "abrir_base", lambda: conectar(ruta_db_seguimiento))
    monkeypatch.setattr(cli, "DIR_INFORMES", tmp_path / "informes")

    codigo = cli.main(["informe", "--hoy", "20/11/2026"])

    assert codigo == 2
    assert "AAAA-MM-DD" in capsys.readouterr().err
    assert not (tmp_path / "informes").exists()


def test_el_comando_informe_rechaza_una_opcion_desconocida(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from opus_auspex import cli

    assert cli.main(["informe", "--enviar-por-correo"]) == 2
    assert "desconocida" in capsys.readouterr().err.casefold()


def test_la_ayuda_documenta_el_comando_informe(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from opus_auspex import cli

    assert cli.main(["--help"]) == 0
    assert "opus-auspex informe" in capsys.readouterr().out



# --- Empleador real y marca de agencia --------------------------------------
#
# Migraciones `004` y `005`: `ofertas` ganó `empleador`, `empleador_cita` y
# `publicada_por_agencia`, y la web no las mostraba. Lo que hay que comunicar
# bien es un hecho medido: en una oferta de agencia el empleador **no está en
# los datos** (la agencia lo oculta por diseño), y eso no es un fallo del
# sistema, es información.

#: Cita literal que respalda el empleador de una oferta directa.
CITA_EMPLEADOR = "La empresa contratante es Nortec Datos, S.L., con sede en Sevilla"

#: Lo que se guarda en `ofertas.empleador` cuando no se pudo afirmar quién
#: contrata: el mismo marcador del proyecto, no un texto nuevo.
SIN_EMPLEADOR = "No verificado"


@pytest.fixture()
def ruta_db_ofertas(tmp_path: Path) -> Path:
    """Base con las tres formas que tiene una oferta en `ofertas`.

    - Anunciante directo con empleador extraído y su cita literal.
    - Oferta de agencia: `publicada_por_agencia = 1` y sin empleador, porque el
      empleador no está en los datos.
    - Anunciante directo sin empleador: se intentó y no se pudo verificar.
    """
    ruta = tmp_path / "ofertas.sqlite"
    conexion = preparar(ruta)
    try:
        nortec = crear_empresa(conexion, "Nortec Datos", sector="Tecnología")
        crear_evaluacion(conexion, nortec, nota=7.5, cobertura=0.7, banda="Candidatar")
        crear_oferta(
            conexion,
            nortec,
            url="https://nortec.example/oferta-analista",
            titulo="Analista de datos junior",
            fecha_limite="2099-03-01",
            ciudad="Sevilla",
            modalidad="Presencial",
            distancia_min=25,
            tipo_titulo="Válido",
            empleador="Nortec Datos, S.L.",
            empleador_cita=CITA_EMPLEADOR,
        )

        agencia = crear_empresa(conexion, "Michael Page", sector="Consultoría")
        crear_evaluacion(conexion, agencia, nota=6.5, cobertura=0.6, banda="Candidatar")
        crear_oferta(
            conexion,
            agencia,
            url="https://michaelpage.example/oferta-junior-data-analyst",
            titulo="Junior Data Analyst",
            fecha_limite="2099-04-01",
            ciudad="Sevilla",
            modalidad="Híbrido",
            distancia_min=30,
            tipo_titulo="Válido",
            empleador=SIN_EMPLEADOR,
            publicada_por_agencia=1,
        )

        baoss = crear_empresa(conexion, "Baoss", sector="Tecnología")
        crear_evaluacion(conexion, baoss, nota=6.0, cobertura=0.5, banda="Reserva")
        crear_oferta(
            conexion,
            baoss,
            url="https://baoss.example/oferta-becario",
            titulo="Becario de datos",
            fecha_limite="2099-05-01",
            ciudad="Dos Hermanas",
            modalidad="Presencial",
            distancia_min=20,
            tipo_titulo="Relacionado",
            empleador=SIN_EMPLEADOR,
        )
    finally:
        conexion.commit()
        conexion.close()
    return ruta


@pytest.fixture()
def cliente_ofertas(ruta_db_ofertas: Path) -> TestClient:
    """Cliente sobre la base de las tres formas de oferta: sin abrir puerto."""
    return TestClient(web_app.crear_app(ruta_db_ofertas))


def test_el_detalle_muestra_el_empleador_real_con_su_cita(
    cliente_ofertas: TestClient, ruta_db_ofertas: Path
) -> None:
    """El empleador se muestra como un dato de la ficha: literal, con su cita."""
    nortec = _id_empresa(ruta_db_ofertas, "Nortec Datos")

    fila = _fila_html(
        cliente_ofertas.get(f"/empresa/{nortec}").text, "Analista de datos junior"
    )

    assert "Nortec Datos, S.L." in fila
    assert CITA_EMPLEADOR in fila
    assert '<blockquote class="cita">' in fila
    # La cita lleva su enlace: la página de la oferta de la que se copió.
    assert 'href="https://nortec.example/oferta-analista"' in fila
    # Y su estado de verificación, como las fuentes de la ficha.
    assert "Cita comprobada" in fila


def test_una_oferta_de_agencia_dice_que_el_empleador_no_se_publica(
    cliente_ofertas: TestClient, ruta_db_ofertas: Path
) -> None:
    """En una oferta de agencia el empleador no está: se explica, no se lamenta."""
    agencia = _id_empresa(ruta_db_ofertas, "Michael Page")

    fila = _fila_html(
        cliente_ofertas.get(f"/empresa/{agencia}").text, "Junior Data Analyst"
    )

    assert "agencia de selección" in fila
    assert "el empleador no se publica" in fila
    # «No verificado» a secas parece una avería del sistema, y aquí no lo es.
    assert "No verificado" not in fila


def test_una_oferta_sin_agencia_y_sin_empleador_dice_que_no_se_pudo_verificar(
    cliente_ofertas: TestClient, ruta_db_ofertas: Path
) -> None:
    """El caso directo sin empleador es distinto del caso de agencia."""
    baoss = _id_empresa(ruta_db_ofertas, "Baoss")

    fila = _fila_html(cliente_ofertas.get(f"/empresa/{baoss}").text, "Becario de datos")

    assert "No se pudo verificar el empleador" in fila
    assert "agencia" not in fila
    # Tampoco aquí se deja el marcador desnudo, que se lee como un fallo.
    assert "No verificado" not in fila


def test_la_marca_de_agencia_aparece_en_el_detalle_con_el_anunciante(
    cliente_ofertas: TestClient, ruta_db_ofertas: Path
) -> None:
    """La fila de la oferta de agencia lleva su marca visible y quién la publica."""
    agencia = _id_empresa(ruta_db_ofertas, "Michael Page")
    nortec = _id_empresa(ruta_db_ofertas, "Nortec Datos")

    fila_agencia = _fila_html(
        cliente_ofertas.get(f"/empresa/{agencia}").text, "Junior Data Analyst"
    )
    fila_directa = _fila_html(
        cliente_ofertas.get(f"/empresa/{nortec}").text, "Analista de datos junior"
    )

    assert 'class="etiqueta etiqueta-agencia"' in fila_agencia
    assert "Agencia: Michael Page" in fila_agencia
    assert "etiqueta-agencia" not in fila_directa


def test_el_ranking_marca_la_mejor_oferta_publicada_por_una_agencia(
    cliente_ofertas: TestClient,
) -> None:
    """El ranking gana la columna de agencia; el CSV no (docs/02 lo fija)."""
    texto = cliente_ofertas.get("/").text

    assert "Agencia: Michael Page" in _fila_html(texto, "Michael Page")
    assert "etiqueta-agencia" not in _fila_html(texto, "Nortec Datos")


def test_el_csv_sigue_teniendo_doce_columnas_aunque_haya_ofertas_de_agencia(
    cliente_ofertas: TestClient,
) -> None:
    """`docs/02` fija 12 columnas: la marca de agencia no entra en el CSV."""
    cuerpo = cliente_ofertas.get("/exportar.csv").text

    filas = list(csv.reader(io.StringIO(cuerpo.lstrip("\ufeff")), delimiter=";"))

    assert len(COLUMNAS) == 12
    assert filas[0] == list(COLUMNAS)
    assert all(len(fila) == 12 for fila in filas)
    assert not any("agencia" in columna.casefold() for columna in filas[0])


# --- Fase 5: la espina de evidencia del detalle ------------------------------


def test_cada_dato_declara_su_estado_de_evidencia() -> None:
    """La espina distingue tres estados, no dos: confirmado, estimación y nada."""
    from opus_auspex.web.detalle import DatoDetalle

    def dato(tipo: str) -> DatoDetalle:
        return DatoDetalle(
            campo="sector", etiqueta="Sector", valor="x", tipo=tipo, confianza="alta"
        )

    assert dato("confirmado").evidencia == "confirmado"
    assert dato("estimacion").evidencia == "estimacion"
    assert dato("no_verificado").evidencia == "sin-verificar"


def test_el_detalle_marca_la_evidencia_de_cada_dato(
    cliente_detalle: TestClient, ruta_db_detalle: Path
) -> None:
    optima = _id_empresa(ruta_db_detalle, "Óptima Analítica")

    texto = cliente_detalle.get(f"/empresa/{optima}").text

    assert "evidencia-confirmado" in texto
    assert "evidencia-sin-verificar" in texto


def test_cada_seccion_lleva_la_clase_de_su_banda(cliente: TestClient) -> None:
    """S3: el color de la banda pinta su sección, y la clase es lo que lo lleva.

    La cabecera de la sección y la barra de la nota de cada fila toman el color
    de `--banda`, que pone esta clase. Sin ella, las cuatro secciones se pintan
    igual y el color no significa nada.
    """
    texto = cliente.get("/").text
    aperturas = re.findall(r'<section class="(seccion-banda[^"]*)"', texto)

    assert aperturas, "el ranking no pinta ninguna sección de banda"
    for clase in aperturas:
        assert "banda-" in clase, f"la sección no lleva la clase de su banda: {clase}"


# --- S4: pegar una oferta desde la web ---------------------------------------

#: URL de un dominio que el proyecto prohíbe consultar automáticamente. Es la
#: que hace falta para LinkedIn: la página no puede descargarla, solo recibir su
#: texto pegado a mano.
URL_PEGADA = "https://www.linkedin.com/jobs/view/4012345678"

#: Texto de una oferta tal como se copia de la página: título, etiquetas y
#: descripción. El título es lo que el filtro clasifica.
TEXTO_PEGADO = (
    "Prácticas de datos en SQL y Power BI\n"
    "Empresa: Acme Analítica\n"
    "Ubicación: Sevilla\n"
    "Modalidad: Presencial\n"
    "Buscamos una persona en prácticas para hacer dashboards en Power BI y "
    "consultas SQL."
)


@pytest.fixture()
def ruta_db_pegada(tmp_path: Path) -> Path:
    """Base temporal vacía: aquí se prueba lo que escribe el formulario."""
    ruta = tmp_path / "pegada.sqlite"
    preparar(ruta).close()
    return ruta


@pytest.fixture()
def cliente_pegada(ruta_db_pegada: Path) -> TestClient:
    """Cliente en memoria sobre la base vacía, con el día fijo."""
    return TestClient(web_app.crear_app(ruta_db_pegada, hoy=date(2026, 11, 20)))


def _ofertas_guardadas(ruta: Path) -> list[sqlite3.Row]:
    """Ofertas de la base con el nombre de su empresa, para poder afirmar qué se escribió."""
    conexion = conectar(ruta)
    try:
        return conexion.execute(
            "SELECT o.*, e.nombre AS empresa FROM ofertas o"
            " JOIN empresas e ON e.id = o.empresa_id ORDER BY o.id"
        ).fetchall()
    finally:
        conexion.close()


def test_el_ranking_enlaza_con_la_pagina_de_pegar_una_oferta(
    cliente: TestClient,
) -> None:
    """La página nueva no se esconde: se llega desde el ranking, con las demás acciones."""
    texto = cliente.get("/").text

    assert 'href="/ofertas/pegar"' in texto


def test_la_pagina_de_pegar_una_oferta_tiene_el_formulario_sin_javascript(
    cliente_pegada: TestClient,
) -> None:
    """Un formulario HTML normal: etiquetas unidas a su campo y sin un solo script."""
    respuesta = cliente_pegada.get("/ofertas/pegar")
    texto = respuesta.text

    assert respuesta.status_code == 200
    assert 'action="/ofertas/pegar"' in texto
    assert 'method="post"' in texto
    # Sin JavaScript: la página funciona con los scripts bloqueados.
    assert "<script" not in texto
    # Etiquetas de verdad, unidas a su campo por `for`/`id`.
    assert 'for="campo-url"' in texto
    assert 'id="campo-url"' in texto
    assert 'for="campo-texto"' in texto
    assert 'id="campo-texto"' in texto
    # El botón dice lo que pasa, en frase normal (docs/06_DISENO_UI.md).
    assert "Guardar la oferta" in texto


def test_pegar_una_oferta_la_guarda_clasificada(
    cliente_pegada: TestClient, ruta_db_pegada: Path
) -> None:
    """Pegar URL y texto guarda una oferta y la deja clasificada por el filtro."""
    respuesta = cliente_pegada.post(
        "/ofertas/pegar", data={"url": URL_PEGADA, "texto": TEXTO_PEGADO}
    )
    texto = respuesta.text

    assert respuesta.status_code == 200
    # La confirmación nombra la oferta y su resultado, con las palabras del panel.
    assert "Oferta guardada" in texto
    assert "Prácticas de datos en SQL y Power BI" in texto
    assert "Resultado del filtro" in texto
    assert "Válido" in texto

    filas = _ofertas_guardadas(ruta_db_pegada)
    assert len(filas) == 1
    fila = filas[0]
    assert fila["url"] == URL_PEGADA
    assert fila["titulo"] == "Prácticas de datos en SQL y Power BI"
    assert fila["empresa"] == "Acme Analítica"
    assert fila["ciudad"] == "Sevilla"
    assert fila["modalidad"] == "Presencial"
    # Clasificada: el tipo de título y el nivel son los del filtro.
    assert fila["tipo_titulo"] == "Válido"
    assert fila["nivel"] == "practicas"
    # El texto pegado es el que se guarda: es el dato de la oferta.
    assert "dashboards en Power BI" in fila["descripcion"]


def test_pegar_otra_vez_la_misma_url_actualiza_en_vez_de_duplicar(
    cliente_pegada: TestClient, ruta_db_pegada: Path
) -> None:
    """`ofertas.url` es UNIQUE: la segunda vez se actualiza la misma fila."""
    cliente_pegada.post(
        "/ofertas/pegar", data={"url": URL_PEGADA, "texto": TEXTO_PEGADO}
    )
    primera = _ofertas_guardadas(ruta_db_pegada)[0]

    segundo_texto = (
        TEXTO_PEGADO.replace("Prácticas de datos", "Becario de datos")
        + "\nSalario: 900 EUR/mes"
    )
    respuesta = cliente_pegada.post(
        "/ofertas/pegar", data={"url": URL_PEGADA, "texto": segundo_texto}
    )

    assert respuesta.status_code == 200
    assert "se ha actualizado" in respuesta.text

    filas = _ofertas_guardadas(ruta_db_pegada)
    assert len(filas) == 1
    assert filas[0]["id"] == primera["id"]
    assert filas[0]["titulo"] == "Becario de datos en SQL y Power BI"
    assert filas[0]["retribucion_texto"] == "900 EUR/mes"
    # El nivel se deduce del título nuevo: el viejo ya no vale.
    assert filas[0]["nivel"] == "becario"


def test_sin_url_no_se_guarda_nada_y_se_dice_que_falta(
    cliente_pegada: TestClient, ruta_db_pegada: Path
) -> None:
    """Una URL vacía no escribe nada y el error dice qué falta, no «error»."""
    respuesta = cliente_pegada.post(
        "/ofertas/pegar", data={"url": "", "texto": TEXTO_PEGADO}
    )
    texto = respuesta.text

    assert respuesta.status_code == 200
    assert "No se guardó nada" in texto
    assert "Falta la URL" in texto
    assert _ofertas_guardadas(ruta_db_pegada) == []


def test_sin_texto_no_se_guarda_nada_y_se_dice_que_falta(
    cliente_pegada: TestClient, ruta_db_pegada: Path
) -> None:
    """Sin texto pegado no hay oferta: el formulario lo dice y no escribe."""
    respuesta = cliente_pegada.post(
        "/ofertas/pegar", data={"url": URL_PEGADA, "texto": ""}
    )
    texto = respuesta.text

    assert respuesta.status_code == 200
    assert "No se guardó nada" in texto
    assert "Falta el texto" in texto
    assert _ofertas_guardadas(ruta_db_pegada) == []


def test_un_texto_sin_titulo_no_se_guarda_y_se_explica_por_que(
    cliente_pegada: TestClient, ruta_db_pegada: Path
) -> None:
    """La ingesta ya dice por qué descarta: la web repite ese motivo, no otro."""
    respuesta = cliente_pegada.post(
        "/ofertas/pegar",
        data={"url": URL_PEGADA, "texto": "Empresa: Acme Analítica\nUbicación: Sevilla"},
    )
    texto = respuesta.text

    assert respuesta.status_code == 200
    assert "No se guardó nada" in texto
    assert "no trae ninguna línea con un título" in texto
    assert _ofertas_guardadas(ruta_db_pegada) == []


def test_pegar_una_oferta_no_descarga_nada(
    cliente_pegada: TestClient, ruta_db_pegada: Path
) -> None:
    """La prueba fuerte de S4: se guarda el texto pegado sin pedir nada a la red."""
    with respx.mock(assert_all_called=False) as router:
        cualquiera = router.route(url__regex=".*").mock(
            return_value=httpx.Response(200, text="no se debería pedir nada")
        )

        respuesta = cliente_pegada.post(
            "/ofertas/pegar", data={"url": URL_PEGADA, "texto": TEXTO_PEGADO}
        )

    assert not cualquiera.called
    assert respuesta.status_code == 200
    assert len(_ofertas_guardadas(ruta_db_pegada)) == 1
