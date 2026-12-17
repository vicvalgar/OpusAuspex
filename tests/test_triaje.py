"""Pruebas del modo triaje rápido ("Tinder") de empresas."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from opus_auspex import config
from opus_auspex.datos import db
from opus_auspex.web import app as web_app
from opus_auspex.web import triaje


@pytest.fixture
def ruta_db(tmp_path: Path) -> Path:
    """Ruta a base de datos en archivo temporal con todas las migraciones aplicadas."""
    ruta = tmp_path / "test.sqlite"
    db.preparar(ruta)
    return ruta


@pytest.fixture
def base_datos(ruta_db: Path) -> sqlite3.Connection:
    """Conexión abierta a la base temporal."""
    return db.conectar(ruta_db)


@pytest.fixture
def cliente(ruta_db: Path) -> TestClient:
    """Cliente de pruebas sobre la aplicación web."""
    app = web_app.crear_app(ruta_db)
    return TestClient(app)


def _insertar_empresa(
    conexion: sqlite3.Connection,
    nombre: str,
    sector: str = "Tecnología",
    web: str | None = None,
    descartada: int = 0,
    favorita: int = 0,
) -> int:
    url_web = web or f"https://{nombre.lower().replace(' ', '')}.com"
    with conexion:
        cursor = conexion.execute(
            """
            INSERT INTO empresas (nombre, nombre_normalizado, sector, web, tipo_objetivo, descartada, favorita, creada_en)
            VALUES (?, ?, ?, ?, 'oferta', ?, ?, '2026-11-20T00:00:00')
            """,
            (nombre, nombre.lower(), sector, url_web, descartada, favorita),
        )
        return int(cursor.lastrowid)


def _insertar_oferta(
    conexion: sqlite3.Connection,
    empresa_id: int,
    titulo: str,
    modalidad: str = "Remoto",
    ciudad: str = "Madrid",
    distancia: int | None = None,
    descripcion: str = "Buscamos Data Analyst junior para proyectos internacionales.",
    nivel: str | None = None,
) -> int:
    with conexion:
        cursor = conexion.execute(
            """
            INSERT INTO ofertas (
                empresa_id, titulo, url, modalidad, ciudad, distancia_min,
                estado, descripcion, nivel, visto_primera_vez, visto_ultima_vez
            ) VALUES (?, ?, ?, ?, ?, ?, 'Activa', ?, ?, '2026-11-20', '2026-11-20')
            """,
            (
                empresa_id,
                titulo,
                f"https://oferta.com/{empresa_id}",
                modalidad,
                ciudad,
                distancia,
                descripcion,
                nivel,
            ),
        )
        return int(cursor.lastrowid)


def test_triaje_obtiene_siguiente_empresa_con_oferta(base_datos: sqlite3.Connection) -> None:
    id1 = _insertar_empresa(base_datos, "Empresa Uno")
    id2 = _insertar_empresa(base_datos, "Empresa Dos")
    _insertar_oferta(base_datos, id2, "Junior Data Engineer", modalidad="Remoto")

    tarjeta = triaje.obtener_siguiente_tarjeta(base_datos)
    assert tarjeta is not None
    # Prioriza Empresa Dos porque tiene oferta activa
    assert tarjeta.empresa_id == id2
    assert tarjeta.empresa == "Empresa Dos"
    assert tarjeta.oferta_titulo == "Junior Data Engineer"
    assert tarjeta.es_remoto is True
    assert "Data Analyst junior" in tarjeta.resumen
    assert tarjeta.total_pendientes == 2


def test_triaje_registrar_voto_dislike(base_datos: sqlite3.Connection) -> None:
    empresa_id = _insertar_empresa(base_datos, "Empresa Descarte")
    triaje.registrar_voto(base_datos, empresa_id, "dislike")

    fila_e = base_datos.execute("SELECT descartada, motivo_descarte FROM empresas WHERE id = ?", (empresa_id,)).fetchone()
    assert fila_e["descartada"] == 1
    assert fila_e["motivo_descarte"] == "Descarte en modo triaje"

    fila_t = base_datos.execute("SELECT voto FROM triaje_empresas WHERE empresa_id = ?", (empresa_id,)).fetchone()
    assert fila_t["voto"] == "dislike"


def test_triaje_registrar_voto_like(base_datos: sqlite3.Connection) -> None:
    empresa_id = _insertar_empresa(base_datos, "Empresa Interes")
    triaje.registrar_voto(base_datos, empresa_id, "like")

    fila_e = base_datos.execute("SELECT descartada, favorita FROM empresas WHERE id = ?", (empresa_id,)).fetchone()
    assert fila_e["descartada"] == 0

    fila_t = base_datos.execute("SELECT voto FROM triaje_empresas WHERE empresa_id = ?", (empresa_id,)).fetchone()
    assert fila_t["voto"] == "like"


def test_triaje_registrar_voto_superlike(base_datos: sqlite3.Connection) -> None:
    empresa_id = _insertar_empresa(base_datos, "Empresa Top")
    triaje.registrar_voto(base_datos, empresa_id, "superlike")

    fila_e = base_datos.execute("SELECT favorita, descartada FROM empresas WHERE id = ?", (empresa_id,)).fetchone()
    assert fila_e["favorita"] == 1
    assert fila_e["descartada"] == 0

    fila_t = base_datos.execute("SELECT voto FROM triaje_empresas WHERE empresa_id = ?", (empresa_id,)).fetchone()
    assert fila_t["voto"] == "superlike"


def test_triaje_deshacer_ultimo_voto(base_datos: sqlite3.Connection) -> None:
    empresa_id = _insertar_empresa(base_datos, "Empresa Deshacer")
    triaje.registrar_voto(base_datos, empresa_id, "dislike")

    # Restauramos
    restaurado = triaje.deshacer_ultimo_voto(base_datos)
    assert restaurado == empresa_id

    fila_e = base_datos.execute("SELECT descartada, motivo_descarte FROM empresas WHERE id = ?", (empresa_id,)).fetchone()
    assert fila_e["descartada"] == 0
    assert fila_e["motivo_descarte"] is None

    fila_t = base_datos.execute("SELECT COUNT(*) FROM triaje_empresas WHERE empresa_id = ?", (empresa_id,)).fetchone()
    assert fila_t[0] == 0


def test_triaje_rutas_web(cliente: TestClient, base_datos: sqlite3.Connection) -> None:
    empresa_id = _insertar_empresa(base_datos, "Empresa Web")
    _insertar_oferta(base_datos, empresa_id, "Python Dev")

    # GET /triaje
    resp = cliente.get("/triaje")
    assert resp.status_code == 200
    assert "Empresa Web" in resp.text
    assert "Python Dev" in resp.text

    # POST /triaje/votar (like)
    post_resp = cliente.post("/triaje/votar", data={"empresa_id": str(empresa_id), "voto": "like"}, follow_redirects=True)
    assert post_resp.status_code == 200
    # Como ya se votó, ya no hay más empresas pendientes
    assert "¡Cola de triaje al día!" in post_resp.text

    # POST /triaje/deshacer
    undo_resp = cliente.post("/triaje/deshacer", follow_redirects=True)
    assert undo_resp.status_code == 200
    assert "Empresa Web" in undo_resp.text


def test_limpiar_respuesta_nemotron() -> None:
    from opus_auspex.agente.resumen_nemotron import limpiar_respuesta_nemotron
    texto = "<|channel>thought\nThinking here...\n<channel|>* Servicios: Consultoría\n* Tecnologías: Python, SQL"
    limpio = limpiar_respuesta_nemotron(texto)
    assert "<|channel>" not in limpio
    assert "* Servicios: Consultoría" in limpio
    assert "* Tecnologías: Python, SQL" in limpio



# ---------------------------------------------------------------------------
#  Nuevos tests: filtros (Sevilla, Remoto) y datos enriquecidos (Nemotron)
# ---------------------------------------------------------------------------

def _insertar_resumen_local(
    conexion: sqlite3.Connection,
    empresa_id: int,
    resumen: str = "Resumen de prueba generado por Nemotron",
    linkedin: str | None = None,
    glassdoor: str | None = None,
    empleados: int | None = None,
    sedes: str | None = None,
) -> None:
    """Inserta un resumen enriquecido en resumenes_locales."""
    import json as _json
    with conexion:
        conexion.execute(
            """
            INSERT INTO resumenes_locales (empresa_id, resumen, modelo, creado_en, linkedin, glassdoor, empleados, sedes)
            VALUES (?, ?, 'test-model', '2026-11-20T00:00:00', ?, ?, ?, ?)
            ON CONFLICT(empresa_id) DO UPDATE SET
                resumen = excluded.resumen,
                linkedin = excluded.linkedin,
                glassdoor = excluded.glassdoor,
                empleados = excluded.empleados,
                sedes = excluded.sedes
            """,
            (empresa_id, resumen, linkedin, glassdoor, empleados, sedes),
        )


def test_filtro_sevilla_muestra_solo_empresas_sevillanas(base_datos: sqlite3.Connection) -> None:
    """Con filtro_sevilla=True, solo se muestran empresas con sede o oferta en Sevilla."""
    id_sevilla = _insertar_empresa(base_datos, "Empresa Sevilla")
    _insertar_oferta(base_datos, id_sevilla, "Data Analyst", ciudad="Sevilla")

    id_madrid = _insertar_empresa(base_datos, "Empresa Madrid")
    _insertar_oferta(base_datos, id_madrid, "DevOps", ciudad="Madrid")

    tarjeta = triaje.obtener_siguiente_tarjeta(base_datos, filtro_sevilla=True)
    assert tarjeta is not None
    assert tarjeta.empresa_id == id_sevilla
    assert tarjeta.empresa == "Empresa Sevilla"


def test_filtro_sevilla_por_sedes_en_resumen(base_datos: sqlite3.Connection) -> None:
    """Filtro Sevilla detecta empresas con sede Sevilla en resumenes_locales."""
    import json as _json
    id_emp = _insertar_empresa(base_datos, "Empresa ConSede")
    _insertar_resumen_local(
        base_datos, id_emp,
        sedes=_json.dumps(["Sevilla", "Madrid"]),
    )

    tarjeta = triaje.obtener_siguiente_tarjeta(base_datos, filtro_sevilla=True)
    assert tarjeta is not None
    assert tarjeta.empresa_id == id_emp
    assert "Sevilla" in tarjeta.sedes


def test_filtro_remoto_muestra_solo_ofertas_remotas(base_datos: sqlite3.Connection) -> None:
    """Con filtro_remoto=True, solo se muestran empresas con oferta remota o híbrida."""
    id_remoto = _insertar_empresa(base_datos, "Empresa Remota")
    _insertar_oferta(base_datos, id_remoto, "ML Engineer", modalidad="Remoto")

    id_presencial = _insertar_empresa(base_datos, "Empresa Presencial")
    _insertar_oferta(base_datos, id_presencial, "Consultor BI", modalidad="Presencial", ciudad="Bilbao")

    tarjeta = triaje.obtener_siguiente_tarjeta(base_datos, filtro_remoto=True)
    assert tarjeta is not None
    assert tarjeta.empresa_id == id_remoto
    assert tarjeta.es_remoto is True


def test_filtro_remoto_incluye_hibrido(base_datos: sqlite3.Connection) -> None:
    """Filtro remoto también acepta ofertas con modalidad Híbrido."""
    id_hib = _insertar_empresa(base_datos, "Empresa Hibrida")
    _insertar_oferta(base_datos, id_hib, "Data Engineer", modalidad="Híbrido", ciudad="Sevilla")

    tarjeta = triaje.obtener_siguiente_tarjeta(base_datos, filtro_remoto=True)
    assert tarjeta is not None
    assert tarjeta.empresa_id == id_hib


def test_tarjeta_incluye_datos_enriquecidos(base_datos: sqlite3.Connection) -> None:
    """Cuando hay datos enriquecidos en resumenes_locales, la tarjeta los incluye."""
    import json as _json
    id_emp = _insertar_empresa(base_datos, "Empresa Rica")
    _insertar_oferta(base_datos, id_emp, "Python Dev")
    _insertar_resumen_local(
        base_datos, id_emp,
        resumen="Consultoría especializada en datos y BI.",
        linkedin="https://www.linkedin.com/company/empresa-rica",
        glassdoor="https://www.glassdoor.es/Reviews/empresa-rica",
        empleados=250,
        sedes=_json.dumps(["Sevilla", "Madrid"]),
    )

    tarjeta = triaje.obtener_siguiente_tarjeta(base_datos)
    assert tarjeta is not None
    assert tarjeta.linkedin == "https://www.linkedin.com/company/empresa-rica"
    assert tarjeta.glassdoor == "https://www.glassdoor.es/Reviews/empresa-rica"
    assert tarjeta.empleados == 250
    assert tarjeta.sedes == ("Sevilla", "Madrid")
    assert tarjeta.tiene_resumen_ia is True
    assert "Consultoría" in tarjeta.resumen


def test_contar_pendientes_con_filtro_sevilla(base_datos: sqlite3.Connection) -> None:
    """contar_pendientes respeta el filtro de ámbito local."""
    id1 = _insertar_empresa(base_datos, "EmpSevilla")
    _insertar_oferta(base_datos, id1, "Analista", ciudad="Sevilla")

    id2 = _insertar_empresa(base_datos, "EmpAlmeria")
    _insertar_oferta(base_datos, id2, "Frontend", ciudad="Almería")

    total_sin_filtro = triaje.contar_pendientes(base_datos)
    total_sevilla = triaje.contar_pendientes(base_datos, filtro_sevilla=True)

    assert total_sin_filtro == 2
    assert total_sevilla == 1


def test_ruta_triaje_con_filtro_sevilla(cliente: TestClient, base_datos: sqlite3.Connection) -> None:
    """GET /triaje?sevilla=1 aplica el filtro geográfico."""
    id_sev = _insertar_empresa(base_datos, "Accenture Sevilla")
    _insertar_oferta(base_datos, id_sev, "Junior Data", ciudad="Sevilla")

    id_mad = _insertar_empresa(base_datos, "Accenture Madrid")
    _insertar_oferta(base_datos, id_mad, "Senior Data", ciudad="Madrid")

    resp = cliente.get("/triaje?sevilla=1")
    assert resp.status_code == 200
    assert "Accenture Sevilla" in resp.text
    # Madrid no debería aparecer con el filtro de Sevilla
    assert "Accenture Madrid" not in resp.text


# ---------------------------------------------------------------------------
#  El modelo local no puede inventar un resumen
# ---------------------------------------------------------------------------


def _empresa_con_texto(conexion: sqlite3.Connection, nombre: str) -> int:
    """Empresa con oferta: es lo que necesita `generar_resumen` para tener texto."""
    empresa_id = _insertar_empresa(conexion, nombre)
    _insertar_oferta(conexion, empresa_id, "Data Analyst junior")
    return empresa_id


def _sin_ollama(*args: object, **kwargs: object) -> None:
    """Simula Ollama apagado: la conexión se rechaza, como anoche."""
    raise httpx.ConnectError("Connection refused")


def test_generar_resumen_falla_si_ollama_no_responde(
    base_datos: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sin Ollama no hay dato: se informa del fallo, no se rellena con una suposición."""
    from opus_auspex.agente import resumen_nemotron

    empresa_id = _empresa_con_texto(base_datos, "Empresa Sin Modelo")
    monkeypatch.setattr(resumen_nemotron.httpx, "post", _sin_ollama)

    with pytest.raises(resumen_nemotron.ErrorNemotron):
        resumen_nemotron.generar_resumen(base_datos, empresa_id)

    # Y no se guarda ninguna fila: un resumen inventado es peor que ninguno.
    fila = base_datos.execute(
        "SELECT COUNT(*) FROM resumenes_locales WHERE empresa_id = ?", (empresa_id,)
    ).fetchone()
    assert fila[0] == 0


def test_la_ruta_de_resumen_informa_del_fallo_del_modelo(
    cliente: TestClient, base_datos: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La ruta dice la causa real en vez de devolver un resumen de utilería."""
    from opus_auspex.agente import resumen_nemotron

    empresa_id = _empresa_con_texto(base_datos, "Empresa Ruta Caida")
    monkeypatch.setattr(resumen_nemotron.httpx, "post", _sin_ollama)

    respuesta = cliente.post(f"/triaje/resumir/{empresa_id}")

    assert respuesta.status_code == 503
    cuerpo = respuesta.json()
    assert cuerpo["ok"] is False
    assert "Ollama" in cuerpo["error"]


def test_generar_resumen_guarda_lo_que_devuelve_el_modelo(
    base_datos: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El camino bueno sigue igual: lo que responde Ollama es lo que se guarda."""
    from opus_auspex.agente import resumen_nemotron

    empresa_id = _empresa_con_texto(base_datos, "Empresa Con Modelo")

    class Respuesta:
        status_code = 200

        @staticmethod
        def json() -> dict[str, str]:
            return {"response": "* Servicios: consultoría de datos\n* Tecnologías: Python, SQL"}

    monkeypatch.setattr(resumen_nemotron.httpx, "post", lambda *a, **k: Respuesta())

    datos = resumen_nemotron.generar_resumen(base_datos, empresa_id)

    assert datos is not None
    assert "Python, SQL" in datos.resumen
    fila = base_datos.execute(
        "SELECT resumen FROM resumenes_locales WHERE empresa_id = ?", (empresa_id,)
    ).fetchone()
    assert "Python, SQL" in fila["resumen"]


def test_la_peticion_al_modelo_pide_una_ventana_que_el_modelo_soporta(
    base_datos: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El modelo entrenó 65.536 tokens: pedir más se recorta y no aporta nada."""
    from opus_auspex.agente import resumen_nemotron

    empresa_id = _empresa_con_texto(base_datos, "Empresa Con Ventana")
    opciones: dict[str, object] = {}

    class Respuesta:
        status_code = 200

        @staticmethod
        def json() -> dict[str, str]:
            return {"response": "* Servicios: datos"}

    def capturar(url: str, json: dict | None = None, timeout: float | None = None) -> Respuesta:
        assert json is not None
        opciones.update(json["options"])
        return Respuesta()

    monkeypatch.setattr(resumen_nemotron.httpx, "post", capturar)

    resumen_nemotron.generar_resumen(base_datos, empresa_id)

    # El prompt real ronda los 2.200 tokens: 16k deja margen de sobra.
    assert opciones["num_ctx"] == 16384


def test_la_peticion_al_modelo_deja_sitio_para_una_respuesta_completa(
    base_datos: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Con 240 el modelo terminaba en `length`: cortaba la frase a la mitad."""
    from opus_auspex.agente import resumen_nemotron

    empresa_id = _empresa_con_texto(base_datos, "Empresa Con Salida")
    opciones: dict[str, object] = {}

    class Respuesta:
        status_code = 200

        @staticmethod
        def json() -> dict[str, str]:
            return {"response": "* Servicios: datos"}

    def capturar(url: str, json: dict | None = None, timeout: float | None = None) -> Respuesta:
        assert json is not None
        opciones.update(json["options"])
        return Respuesta()

    monkeypatch.setattr(resumen_nemotron.httpx, "post", capturar)

    resumen_nemotron.generar_resumen(base_datos, empresa_id)

    # Su respuesta natural ronda los 240 tokens: 512 deja que cierre sola.
    assert opciones["num_predict"] == 512


def test_la_peticion_al_modelo_no_gasta_tokens_razonando_en_ingles(
    base_datos: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sin `think:false` el bloque de razonamiento se comía casi todo el cupo."""
    from opus_auspex.agente import resumen_nemotron

    empresa_id = _empresa_con_texto(base_datos, "Empresa Que Piensa")
    peticion: dict = {}

    class Respuesta:
        status_code = 200

        @staticmethod
        def json() -> dict[str, str]:
            return {"response": "* Servicios: datos"}

    def capturar(url: str, json: dict | None = None, timeout: float | None = None) -> Respuesta:
        assert json is not None
        peticion.update(json)
        return Respuesta()

    monkeypatch.setattr(resumen_nemotron.httpx, "post", capturar)

    resumen_nemotron.generar_resumen(base_datos, empresa_id)

    # Medido: con razonamiento eran 284 tokens de salida y 527 chars útiles;
    # sin él, 97 tokens y 406 chars, todo contenido.
    assert peticion["think"] is False


def test_la_ruta_de_resumen_conserva_su_respuesta_cuando_el_modelo_funciona(
    cliente: TestClient, base_datos: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El camino bueno no cambia: mismos campos y sedes como lista."""
    from opus_auspex.agente import resumen_nemotron

    empresa_id = _insertar_empresa(base_datos, "Empresa Con Modelo Web")
    _insertar_oferta(
        base_datos,
        empresa_id,
        "Data Analyst junior",
        descripcion="Buscamos Data Analyst junior para nuestra sede de Sevilla.",
    )

    class Respuesta:
        status_code = 200

        @staticmethod
        def json() -> dict[str, str]:
            return {"response": "* Servicios: datos y BI\n* Tecnologías: Python"}

    monkeypatch.setattr(resumen_nemotron.httpx, "post", lambda *a, **k: Respuesta())

    respuesta = cliente.post(f"/triaje/resumir/{empresa_id}")

    assert respuesta.status_code == 200
    cuerpo = respuesta.json()
    assert cuerpo["ok"] is True
    assert set(cuerpo) == {
        "ok", "resumen", "linkedin", "glassdoor", "empleados", "sedes"
    }
    assert "Python" in cuerpo["resumen"]
    # Las sedes salen del texto de la empresa, no de lo que inventa el modelo.
    assert cuerpo["sedes"] == ["Sevilla"]


def test_el_boton_del_triaje_informa_del_motivo_que_da_el_servidor(
    cliente: TestClient, base_datos: sqlite3.Connection
) -> None:
    """El aviso del botón nombra la causa: no un «Error de conexión» para todo."""
    _insertar_empresa(base_datos, "Empresa Aviso")

    texto = cliente.get("/triaje").text

    assert "data.error" in texto
    assert 'textContent = "Error de conexión"' not in texto


def test_ruta_triaje_muestra_chips_enriquecidos(cliente: TestClient, base_datos: sqlite3.Connection) -> None:
    """La tarjeta renderiza chips de LinkedIn, Glassdoor, empleados y sedes."""
    import json as _json
    id_emp = _insertar_empresa(base_datos, "Empresa Visual")
    _insertar_oferta(base_datos, id_emp, "BI Analyst")
    _insertar_resumen_local(
        base_datos, id_emp,
        linkedin="https://www.linkedin.com/company/visual",
        glassdoor="https://www.glassdoor.es/Reviews/visual",
        empleados=120,
        sedes=_json.dumps(["Sevilla"]),
    )

    resp = cliente.get("/triaje")
    assert resp.status_code == 200
    assert "LinkedIn" in resp.text
    assert "Glassdoor" in resp.text
    assert "120 empleados" in resp.text
    assert "Sevilla" in resp.text


# ---------------------------------------------------------------------------
#  Nuevos tests: combinación Sevilla OR Remoto, Roles Datos y Primer Empleo
# ---------------------------------------------------------------------------


def test_filtro_sevilla_y_remoto_combinados_hace_or(base_datos: sqlite3.Connection) -> None:
    """Si se activan Sevilla y Remoto, se muestran ambas (lógica OR)."""
    id_sev = _insertar_empresa(base_datos, "Empresa Sevilla Presencial")
    _insertar_oferta(base_datos, id_sev, "Analista", modalidad="Presencial", ciudad="Sevilla")

    id_rem = _insertar_empresa(base_datos, "Empresa Barcelona Remota")
    _insertar_oferta(base_datos, id_rem, "Científico", modalidad="Remoto", ciudad="Barcelona")

    id_otro = _insertar_empresa(base_datos, "Empresa Almería Presencial")
    _insertar_oferta(base_datos, id_otro, "DevOps", modalidad="Presencial", ciudad="Almería")

    total = triaje.contar_pendientes(base_datos, filtro_sevilla=True, filtro_remoto=True)
    assert total == 2


def test_filtro_datos_filtra_analistas_cientificos_arquitectos(base_datos: sqlite3.Connection) -> None:
    """filtro_datos muestra puestos de Analista de Datos, Científico, Arquitecto o BI."""
    id1 = _insertar_empresa(base_datos, "Empresa Data Analyst")
    _insertar_oferta(base_datos, id1, "Junior Data Analyst")

    id2 = _insertar_empresa(base_datos, "Empresa Data Scientist")
    _insertar_oferta(base_datos, id2, "Data Scientist")

    id3 = _insertar_empresa(base_datos, "Empresa Data Architect")
    _insertar_oferta(base_datos, id3, "Cloud Data Architect")

    id4 = _insertar_empresa(base_datos, "Empresa Sysadmin")
    _insertar_oferta(base_datos, id4, "Linux Sysadmin")

    total = triaje.contar_pendientes(base_datos, filtro_datos=True)
    assert total == 3


def test_filtro_primer_empleo_filtra_junior_becas_practicas(base_datos: sqlite3.Connection) -> None:
    """filtro_primer_empleo acepta junior, becas, practicas, intern y trainee."""
    id1 = _insertar_empresa(base_datos, "Empresa Becario")
    _insertar_oferta(base_datos, id1, "Becario BI")

    id2 = _insertar_empresa(base_datos, "Empresa Junior")
    _insertar_oferta(base_datos, id2, "Junior Data Analyst")

    id3 = _insertar_empresa(base_datos, "Empresa Senior")
    _insertar_oferta(base_datos, id3, "Lead Data Architect")

    total = triaje.contar_pendientes(base_datos, filtro_primer_empleo=True)
    assert total == 2


def test_ruta_triaje_con_preset_mi_primer_empleo(cliente: TestClient, base_datos: sqlite3.Connection) -> None:
    """GET /triaje con los nuevos filtros aplica la combinación y persiste en los votos."""
    id_valido = _insertar_empresa(base_datos, "Startup Sevillana")
    _insertar_oferta(base_datos, id_valido, "Junior Data Scientist", ciudad="Sevilla")

    id_descarte = _insertar_empresa(base_datos, "Consultora Excluida")
    _insertar_oferta(base_datos, id_descarte, "Senior Java Developer", ciudad="Madrid", modalidad="Presencial")

    resp = cliente.get("/triaje?datos=1&primer_empleo=1&sevilla=1&remoto=1")
    assert resp.status_code == 200
    assert "Startup Sevillana" in resp.text
    assert "Consultora Excluida" not in resp.text
    assert "Mi Primer Empleo" in resp.text

    # Al votar like, redirige manteniendo los filtros activos
    post_resp = cliente.post(
        "/triaje/votar",
        data={
            "empresa_id": str(id_valido),
            "voto": "like",
            "datos": "1",
            "primer_empleo": "1",
            "sevilla": "1",
            "remoto": "1",
        },
        follow_redirects=False,
    )
    assert post_resp.status_code == 303
    ubicacion = post_resp.headers["location"]
    assert "datos=1" in ubicacion
    assert "primer_empleo=1" in ubicacion
    assert "sevilla=1" in ubicacion
    assert "remoto=1" in ubicacion


# ---------------------------------------------------------------------------
#  Tests de auditoría: falsos positivos, tildes, multi-oferta y fuente origen
# ---------------------------------------------------------------------------


def test_filtro_datos_evita_falsos_positivos_mobile_y_data_entry(base_datos: sqlite3.Connection) -> None:
    """`%bi%` no debe atrapar Mobile/Reliability/Embebido, ni `data entry`."""
    id_ok1 = _insertar_empresa(base_datos, "Empresa BI Real")
    _insertar_oferta(base_datos, id_ok1, "Consultor BI Junior")

    id_ok2 = _insertar_empresa(base_datos, "Empresa Cientifico Tilde")
    _insertar_oferta(base_datos, id_ok2, "Científico de Datos")

    id_mob = _insertar_empresa(base_datos, "Empresa Mobile")
    _insertar_oferta(base_datos, id_mob, "Lead Mobile Developer")

    id_rel = _insertar_empresa(base_datos, "Empresa SRE")
    _insertar_oferta(base_datos, id_rel, "Site Reliability Engineer")

    id_entry = _insertar_empresa(base_datos, "Empresa Data Entry")
    _insertar_oferta(base_datos, id_entry, "Data Entry Clerk")

    assert triaje.contar_pendientes(base_datos, filtro_datos=True) == 2


def test_filtro_primer_empleo_soporta_tildes_y_evita_internacional(base_datos: sqlite3.Connection) -> None:
    """Reconoce 'Prácticas' con tilde y no confunde 'Internacional'/'Internal' con 'Intern'."""
    id_prac = _insertar_empresa(base_datos, "Empresa Practicas")
    _insertar_oferta(base_datos, id_prac, "Prácticas Analista de Datos", descripcion="Convenio universitario.")

    id_intern = _insertar_empresa(base_datos, "Empresa Intern")
    _insertar_oferta(base_datos, id_intern, "Data Analyst Intern", descripcion="Internship 6 months.")

    id_intl = _insertar_empresa(base_datos, "Empresa Internacional")
    _insertar_oferta(base_datos, id_intl, "Lead UX Designer | Hub Tech Internacional", descripcion="Senior role.")

    id_internal = _insertar_empresa(base_datos, "Empresa Internal")
    _insertar_oferta(base_datos, id_internal, "Internal Communications Director", descripcion="Director role.")

    assert triaje.contar_pendientes(base_datos, filtro_primer_empleo=True) == 2


def test_empresa_con_varias_ofertas_muestra_la_que_cumple_filtros(base_datos: sqlite3.Connection) -> None:
    """Si una empresa tiene ofertas irrelevantes más recientes, elige la que cumple los filtros."""
    id_emp = _insertar_empresa(base_datos, "Consultora MultiOferta")
    with base_datos:
        # Oferta 1 (más antigua): la que SÍ cumple los filtros
        base_datos.execute(
            """
            INSERT INTO ofertas (
                empresa_id, titulo, url, modalidad, ciudad, estado,
                descripcion, visto_primera_vez, visto_ultima_vez, nivel
            ) VALUES (?, 'Junior Data Analyst', 'https://tecnoempleo.com/ok', 'Híbrido', 'Sevilla',
                      'Activa', 'SQL y Power BI', '2026-11-10', '2026-11-10', 'junior')
            """,
            (id_emp,),
        )
        # Oferta 2 (más reciente): Senior Java en Madrid
        base_datos.execute(
            """
            INSERT INTO ofertas (
                empresa_id, titulo, url, modalidad, ciudad, estado,
                descripcion, visto_primera_vez, visto_ultima_vez
            ) VALUES (?, 'Senior Java Developer', 'https://tecnoempleo.com/java', 'Presencial', 'Madrid',
                      'Activa', 'Spring Boot 8 años', '2026-11-22', '2026-11-22')
            """,
            (id_emp,),
        )

    tarjeta = triaje.obtener_siguiente_tarjeta(
        base_datos,
        filtro_sevilla=True,
        filtro_datos=True,
        filtro_primer_empleo=True,
    )
    assert tarjeta is not None
    assert tarjeta.empresa_id == id_emp
    assert tarjeta.oferta_titulo == "Junior Data Analyst"
    assert tarjeta.fuente_origen == "Tecnoempleo"


def test_tarjeta_muestra_fuente_origen_en_html(cliente: TestClient, base_datos: sqlite3.Connection) -> None:
    """La tarjeta y el HTML de /triaje muestran la fuente de dónde salió la empresa."""
    id_emp = _insertar_empresa(base_datos, "Empresa MCP")
    with base_datos:
        base_datos.execute(
            "UPDATE empresas SET fuente_origen = 'SpanishTopTech MCP (Workday)' WHERE id = ?",
            (id_emp,),
        )
        base_datos.execute(
            """
            INSERT INTO ofertas (
                empresa_id, titulo, url, modalidad, ciudad, estado,
                fuente, retribucion_texto, visto_primera_vez, visto_ultima_vez
            ) VALUES (?, 'Data Analyst Intern', 'https://criteo.wd3.myworkdayjobs.com/job/1',
                      'Remoto', 'España', 'Activa', 'SpanishTopTech MCP (Workday)',
                      '30.000 EUR', '2026-11-24', '2026-11-24')
            """,
            (id_emp,),
        )

    resp = cliente.get("/triaje")
    assert resp.status_code == 200
    assert "SpanishTopTech MCP (Workday)" in resp.text
    assert "30.000 EUR" in resp.text


def test_triaje_excluye_empresa_comodin_no_verificado(base_datos: sqlite3.Connection) -> None:
    """El contenedor genérico 'No verificado' no debe aparecer como tarjeta de empresa."""
    _insertar_empresa(base_datos, "No verificado")
    assert triaje.contar_pendientes(base_datos) == 0
    assert triaje.obtener_siguiente_tarjeta(base_datos) is None


def test_filtro_remoto_excluye_hibrido_de_madrid_o_barcelona(base_datos: sqlite3.Connection) -> None:
    """Híbrido fuera del ámbito configurado no sirve como remoto; 100% Remoto e Híbrido local sí."""
    id_rem_bcn = _insertar_empresa(base_datos, "Remota BCN")
    _insertar_oferta(base_datos, id_rem_bcn, "Junior Data Analyst", modalidad="Remoto", ciudad="Barcelona")

    id_hib_sev = _insertar_empresa(base_datos, "Hibrida Sevilla")
    _insertar_oferta(base_datos, id_hib_sev, "Junior Data Analyst", modalidad="Híbrido", ciudad="Sevilla")

    id_hib_fuera = _insertar_empresa(base_datos, "Hibrida Almería")
    _insertar_oferta(base_datos, id_hib_fuera, "Junior Data Analyst", modalidad="Híbrido", ciudad="Almería")

    assert triaje.contar_pendientes(base_datos, filtro_remoto=True) == 2
    assert triaje.contar_pendientes(base_datos, filtro_sevilla=True, filtro_remoto=True) == 2


def test_cumple_primer_empleo_sevilla_o_remoto() -> None:
    """Puerta de entrada de ingestas: solo Sevilla o 100% Remoto y puestos de entrada."""
    from opus_auspex.ofertas.filtro import cumple_primer_empleo_sevilla_o_remoto

    # Acepta puesto junior/prácticas en Sevilla (presencial o híbrido)
    ok, _ = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Prácticas Data Analyst", "ciudad": "Sevilla", "modalidad": "Híbrido"}
    )
    assert ok is True

    # Acepta puesto de entrada 100% remoto desde cualquier ciudad
    ok, _ = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Junior Data Scientist", "ciudad": "Madrid", "modalidad": "Remoto"}
    )
    assert ok is True

    # Acepta puesto con seniority='intern' del MCP en Sevilla aunque el título no diga intern
    ok, _ = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Data Analyst", "ciudad": "Seville, Spain", "modalidad": "Presencial"},
        seniority="intern",
    )
    assert ok is True

    # Rechaza híbrido fuera del ámbito configurado (obliga a ir allí)
    ok, motivo = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Junior Data Analyst", "ciudad": "Almería", "modalidad": "Híbrido"}
    )
    assert ok is False
    assert "ámbito" in motivo

    # Rechaza puesto senior aunque sea 100% remoto
    ok, motivo = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Senior Data Architect", "ciudad": "Sevilla", "modalidad": "Remoto"}
    )
    assert ok is False
    assert "senior" in motivo

    # Rechaza puesto sin señal de entrada
    ok, _ = cumple_primer_empleo_sevilla_o_remoto(
        {"titulo": "Data Engineer", "ciudad": "Sevilla", "modalidad": "Híbrido"}
    )
    assert ok is False


def test_resumir_ubicacion_oferta_prioriza_sevilla_y_compacta_lista_larga() -> None:
    """Una oferta con muchas sedes se compacta priorizando ciudades del ámbito y guarda el resto en tooltip."""
    corta, completa = triaje.resumir_ubicacion_oferta(
        "A Coruna, Spain; Alicante, Spain; Bilbao, Spain; Sevilla, Spain; Madrid, Spain"
    )
    assert corta == "Bilbao (+4 ciudades)"
    assert completa == "Bilbao · Sevilla · Madrid · A Coruna · Alicante"

    # Una sola ciudad limpia el sufijo `, Spain` y no necesita tooltip
    corta_unica, completa_unica = triaje.resumir_ubicacion_oferta("Sevilla, Spain")
    assert corta_unica == "Sevilla"
    assert completa_unica is None

    # Dos ciudades cortas caben juntas
    corta_par, completa_par = triaje.resumir_ubicacion_oferta("Madrid, Spain; Sevilla, Spain")
    assert corta_par == "Madrid, Sevilla"
    assert completa_par is None


def test_triaje_web_no_muestra_muro_de_ciudades(
    cliente: TestClient, base_datos: sqlite3.Connection
) -> None:
    """En /triaje la pastilla de ubicación muestra la versión compacta y el detalle en title."""
    emp_id = _insertar_empresa(base_datos, "NTT Data")
    _insertar_oferta(
        base_datos,
        emp_id,
        "Prácticas Data Analyst",
        modalidad="Híbrido",
        ciudad="A Coruna, Spain; Alicante, Spain; Sevilla, Spain; Valencia, Spain",
    )

    resp = cliente.get("/triaje")
    assert resp.status_code == 200
    assert "Sevilla (+3 ciudades)" in resp.text
    assert 'title="Sevilla · Valencia · A Coruna · Alicante"' in resp.text


def test_saltar_oferta_mantiene_empresa_y_pasa_a_siguiente_oferta(
    cliente: TestClient, base_datos: sqlite3.Connection
) -> None:
    """Saltar una oferta la oculta permanentemente sin descartar la empresa."""
    emp_id = _insertar_empresa(base_datos, "Empresa Buena")
    oferta_mala = _insertar_oferta(
        base_datos,
        emp_id,
        "Growth Analytics Engineer",
        modalidad="Remoto",
        ciudad="Remoto",
    )
    with base_datos:
        cur = base_datos.execute(
            """
            INSERT INTO ofertas (
                empresa_id, titulo, url, modalidad, ciudad, estado,
                descripcion, visto_primera_vez, visto_ultima_vez
            ) VALUES (?, ?, ?, 'Remoto', 'Remoto', 'Activa', ?, '2026-11-19', '2026-11-19')
            """,
            (
                emp_id,
                "Junior Data Analyst",
                "https://oferta.com/emp-segunda",
                "Primer empleo en datos",
            ),
        )
        oferta_buena = int(cur.lastrowid)

    # Al saltar la oferta mala, la empresa sigue visible con la siguiente oferta
    resp = cliente.post(
        "/triaje/saltar-oferta",
        data={"oferta_id": str(oferta_mala), "empresa_id": str(emp_id)},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "Empresa Buena" in resp.text
    assert "Junior Data Analyst" in resp.text
    assert "Growth Analytics Engineer" not in resp.text

    # La empresa NO ha sido descartada ni votada
    fila_emp = base_datos.execute(
        "SELECT descartada FROM empresas WHERE id = ?", (emp_id,)
    ).fetchone()
    assert fila_emp["descartada"] == 0

    # Si saltamos también la segunda oferta, la empresa sigue en pantalla para valorarla
    resp2 = cliente.post(
        "/triaje/saltar-oferta",
        data={"oferta_id": str(oferta_buena), "empresa_id": str(emp_id)},
        follow_redirects=True,
    )
    assert resp2.status_code == 200
    assert "Empresa Buena" in resp2.text
    assert "Oferta saltada" in resp2.text


def test_filtro_primer_empleo_rechaza_etiqueta_mcp_junior_y_experiencia_2_4_anos(
    base_datos: sqlite3.Connection,
) -> None:
    """No cuela puestos sin título junior aunque el MCP pusiera 'Nivel: junior' o pidan 2-4 años."""
    from opus_auspex.ofertas.filtro import cumple_primer_empleo_sevilla_o_remoto

    # 1) Puerta de entrada rechaza 2-4 años de experiencia incluso con título junior
    ok, motivo = cumple_primer_empleo_sevilla_o_remoto(
        {
            "titulo": "Junior Risk (Data) Analyst",
            "ciudad": "Remoto",
            "modalidad": "Remoto",
            "descripcion": "2–4 years of experience in credit risk, fraud analytics.",
        }
    )
    assert ok is False
    assert "experiencia" in motivo

    # 2) Puerta de entrada rechaza seniority='junior' del MCP si el título no es de entrada
    ok_mcp, _ = cumple_primer_empleo_sevilla_o_remoto(
        {
            "titulo": "Growth Analytics Engineer [España]",
            "ciudad": "Remoto",
            "modalidad": "Remoto",
        },
        seniority="junior",
    )
    assert ok_mcp is False

    # 3) En SQL de triaje, las filas viejas con 'Nivel: junior (primer empleo, 0-2 años)' no pasan
    emp_falso = _insertar_empresa(base_datos, "Tabby")
    _insertar_oferta(
        base_datos,
        emp_falso,
        "Risk (Data) Analyst",
        modalidad="Remoto",
        ciudad="Remoto",
        descripcion="Puesto de Risk (Data) Analyst. Nivel: junior (primer empleo, 0-2 años).",
    )
    emp_real = _insertar_empresa(base_datos, "Empresa Practicas")
    _insertar_oferta(
        base_datos,
        emp_real,
        "Prácticas Data Analyst",
        modalidad="Remoto",
        ciudad="Remoto",
        descripcion="Beca de análisis de datos.",
    )

    tarjeta = triaje.obtener_siguiente_tarjeta(
        base_datos,
        filtro_remoto=True,
        filtro_datos=True,
        filtro_primer_empleo=True,
    )
    assert tarjeta is not None
    assert tarjeta.empresa == "Empresa Practicas"
    assert tarjeta.total_pendientes == 1


def test_filtro_practicas_separa_practicas_de_junior_y_evita_buenas_practicas(
    base_datos: sqlite3.Connection,
) -> None:
    """filtro_practicas deja solo prácticas/becas/trainee/apprentice y excluye junior o PhD."""
    emp_prac = _insertar_empresa(base_datos, "Empresa Prácticas")
    _insertar_oferta(base_datos, emp_prac, "Prácticas Analista de Datos", nivel="practicas")

    emp_app = _insertar_empresa(base_datos, "Empresa Apprentice")
    _insertar_oferta(base_datos, emp_app, "Apprentice Business Analyst")

    emp_jr = _insertar_empresa(base_datos, "Empresa Junior Puro")
    _insertar_oferta(base_datos, emp_jr, "Junior Data Analyst", nivel="junior")

    emp_bp = _insertar_empresa(base_datos, "Empresa Buenas Practicas")
    _insertar_oferta(base_datos, emp_bp, "Developer con buenas prácticas")

    emp_phd = _insertar_empresa(base_datos, "Empresa PhD")
    _insertar_oferta(base_datos, emp_phd, "Data Science Intern - PhD", nivel="trainee")

    assert triaje.contar_pendientes(base_datos, filtro_practicas=True) == 2
    assert triaje.contar_pendientes(base_datos, filtro_primer_empleo=True) == 3


def test_sevilla_y_datos_no_cuelan_ofertas_ajenas_por_ficha_de_empresa(
    base_datos: sqlite3.Connection,
) -> None:
    """Con oferta presente, Sevilla y Datos miran la oferta concreta, no la sede/sector genérico."""
    import json as _json

    emp_vizcaya = _insertar_empresa(base_datos, "Multi Con Sede Sevilla")
    _insertar_resumen_local(base_datos, emp_vizcaya, sedes=_json.dumps(["Sevilla", "Barcelona"]))
    _insertar_oferta(base_datos, emp_vizcaya, "Data Analyst Trainee", ciudad="Biscay, Spain", nivel="trainee")

    emp_dotnet = _insertar_empresa(base_datos, "Consultora IA con oferta .Net")
    with base_datos:
        base_datos.execute(
            "UPDATE empresas SET sector = 'Consultoría e Inteligencia Artificial' WHERE id = ?",
            (emp_dotnet,),
        )
    _insertar_oferta(base_datos, emp_dotnet, "Junior .Net Developer", ciudad="Sevilla", nivel="junior")

    emp_dc = _insertar_empresa(base_datos, "Tech Data Center")
    _insertar_oferta(base_datos, emp_dc, "Data Center Technician - Intern", ciudad="Sevilla", nivel="trainee")

    emp_ok = _insertar_empresa(base_datos, "KPMG Sevilla")
    _insertar_oferta(base_datos, emp_ok, "Prácticas Data & BI", ciudad="Sevilla", nivel="practicas")

    assert triaje.contar_pendientes(base_datos, filtro_sevilla=True, filtro_datos=True, filtro_practicas=True) == 1
    tarjeta = triaje.obtener_siguiente_tarjeta(
        base_datos, filtro_sevilla=True, filtro_datos=True, filtro_practicas=True
    )
    assert tarjeta is not None
    assert tarjeta.empresa == "KPMG Sevilla"


def test_filtro_europa_y_prioridad_practicas_en_multioferta(
    cliente: TestClient, base_datos: sqlite3.Connection
) -> None:
    """europa=1 incluye verano europeo y la empresa con varias ofertas prioriza prácticas sobre junior."""
    emp_eu = _insertar_empresa(base_datos, "Criteo Europa")
    with base_datos:
        base_datos.execute(
            """
            INSERT INTO ofertas (
                empresa_id, titulo, url, modalidad, ciudad, estado,
                compatible_200h, periodo_incorporacion, duracion_texto,
                nivel, visto_primera_vez, visto_ultima_vez
            ) VALUES (?, 'Junior Data Analyst', 'https://eu.test/jr', 'Presencial', 'Amsterdam',
                      'Activa', 'No verificado', 'No indicado', NULL, 'junior', '2026-11-20', '2026-11-25')
            """,
            (emp_eu,),
        )
        base_datos.execute(
            """
            INSERT INTO ofertas (
                empresa_id, titulo, url, modalidad, ciudad, estado,
                compatible_200h, periodo_incorporacion, duracion_texto,
                nivel, visto_primera_vez, visto_ultima_vez
            ) VALUES (?, 'BI Analyst Intern', 'https://eu.test/intern', 'Presencial', 'Amsterdam',
                      'Activa', 'Compatible', 'Junio-julio', '6 meses', 'trainee', '2026-11-18', '2026-11-18')
            """,
            (emp_eu,),
        )

    emp_us = _insertar_empresa(base_datos, "US Only Corp")
    _insertar_oferta(base_datos, emp_us, "Data Intern", ciudad="New York, US", modalidad="Presencial", nivel="trainee")

    resp = cliente.get("/triaje?datos=1&practicas=1&europa=1&con_oferta=1")
    assert resp.status_code == 200
    assert "Criteo Europa" in resp.text
    assert "BI Analyst Intern" in resp.text
    assert "200h: Compatible" in resp.text
    assert "Junio-julio" in resp.text
    assert "6 meses" in resp.text
    assert "US Only Corp" not in resp.text


def test_filtro_nov_may_y_filtro_idioma_en_triaje(
    cliente: TestClient, base_datos: sqlite3.Connection
) -> None:
    """nov_may=1 excluye Summer/2027-2028 e idioma_ok=1 excluye francés/alemán nativo."""
    emp_summer = _insertar_empresa(base_datos, "Visa Summer")
    _insertar_oferta(
        base_datos,
        emp_summer,
        "Consulting & Analytics Summer Intern",
        modalidad="Remoto",
        ciudad="España",
        nivel="trainee",
    )

    emp_fr = _insertar_empresa(base_datos, "IQVIA Francés")
    _insertar_oferta(
        base_datos,
        emp_fr,
        "Fresh Graduate Data Analyst - French Native Speaker (Spain Remote)",
        modalidad="Remoto",
        ciudad="Madrid, Spain",
        nivel="trainee",
    )

    emp_ok = _insertar_empresa(base_datos, "KPMG Invierno")
    _insertar_oferta(
        base_datos,
        emp_ok,
        "Prácticas Data & BI - Enero 2027 Sevilla",
        modalidad="Híbrido",
        ciudad="Sevilla, Spain",
        nivel="practicas",
        descripcion="Uso de SQL y Power BI.",
    )

    assert triaje.contar_pendientes(
        base_datos,
        filtro_datos=True,
        filtro_practicas=True,
        filtro_nov_may=True,
        filtro_idioma=True,
    ) == 1

    resp = cliente.get("/triaje?datos=1&practicas=1&sevilla=1&remoto=1&con_oferta=1&nov_may=1&idioma_ok=1")
    assert resp.status_code == 200
    assert "KPMG Invierno" in resp.text
    assert "Visa Summer" not in resp.text
    assert "IQVIA Francés" not in resp.text

    post = cliente.post(
        "/triaje/votar",
        data={
            "empresa_id": str(emp_ok),
            "voto": "like",
            "datos": "1",
            "practicas": "1",
            "sevilla": "1",
            "remoto": "1",
            "con_oferta": "1",
            "nov_may": "1",
            "idioma_ok": "1",
        },
        follow_redirects=False,
    )
    assert post.status_code == 303
    assert "nov_may=1" in post.headers["location"]
    assert "idioma_ok=1" in post.headers["location"]


def test_filtro_sin_senior_y_contar_presets(
    cliente: TestClient, base_datos: sqlite3.Connection
) -> None:
    """`sin_senior=1` incluye ofertas de datos sin etiqueta junior y excluye las senior."""
    emp_sin_nivel = _insertar_empresa(base_datos, "Datos Sin Etiqueta")
    _insertar_oferta(
        base_datos,
        emp_sin_nivel,
        "Analista de Datos",
        modalidad="Remoto",
        ciudad="Spain",
        nivel=None,
        descripcion="SQL y Power BI.",
    )
    emp_senior = _insertar_empresa(base_datos, "Datos Senior")
    _insertar_oferta(
        base_datos,
        emp_senior,
        "Senior Data Analyst",
        modalidad="Remoto",
        ciudad="Spain",
        nivel=None,
        descripcion="5+ years of experience.",
    )

    assert triaje.contar_pendientes(
        base_datos,
        filtro_datos=True,
        filtro_sin_senior=True,
        filtro_remoto=True,
        filtro_con_oferta=True,
    ) == 1

    conteos = triaje.contar_presets(base_datos)
    assert conteos["sin_senior"] == 1
    assert conteos["primer_empleo"] == 0

    resp = cliente.get("/triaje?datos=1&sin_senior=1&sevilla=1&remoto=1&con_oferta=1")
    assert resp.status_code == 200
    assert "Datos Sin Etiqueta" in resp.text
    assert "Datos Senior" not in resp.text


def test_solo_empresa_descarta_oferta_y_guarda_like(
    cliente: TestClient, base_datos: sqlite3.Connection
) -> None:
    """`voto=solo_empresa` descarta esa oferta en `triaje_ofertas`, da `like` a la empresa y permite deshacer."""
    emp_id = _insertar_empresa(base_datos, "Empresa Interesante")
    oferta_id = _insertar_oferta(base_datos, emp_id, "Puesto que no encaja")

    resp = cliente.post(
        "/triaje/votar",
        data={"empresa_id": str(emp_id), "oferta_id": str(oferta_id), "voto": "solo_empresa"},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    voto_emp = base_datos.execute(
        "SELECT voto, notas FROM triaje_empresas WHERE empresa_id = ?", (emp_id,)
    ).fetchone()
    assert voto_emp is not None
    assert voto_emp[0] == "like"

    voto_of = base_datos.execute(
        "SELECT voto FROM triaje_ofertas WHERE oferta_id = ?", (oferta_id,)
    ).fetchone()
    assert voto_of is not None
    assert voto_of[0] == "dislike"

    # Deshacer revierte ambos votos
    cliente.post("/triaje/deshacer", data={}, follow_redirects=False)
    assert base_datos.execute(
        "SELECT 1 FROM triaje_empresas WHERE empresa_id = ?", (emp_id,)
    ).fetchone() is None
    assert base_datos.execute(
        "SELECT 1 FROM triaje_ofertas WHERE oferta_id = ?", (oferta_id,)
    ).fetchone() is None
