"""Generador de base de datos sintética para `opus-auspex demo` (0 red, 0 API key).

Permite que cualquier persona pruebe el panel web completo de OpusAuspex / OpusAuspex
en segundos tras clonar el repositorio, con datos ficticios claramente marcados
como `(Demo)` y dominios `.example`.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from opus_auspex.agente.guardar import normalizar_nombre
from opus_auspex.datos import db
from opus_auspex.ofertas.guardar import guardar_ofertas
from opus_auspex.web import candidaturas as cand_mod

RUTA_DEMO_POR_DEFECTO = db.RAIZ / "data" / "demo.sqlite"


def crear_base_demo(ruta: Path | str | None = None, *, hoy: date | None = None) -> Path:
    """Crea (o regenera) una base SQLite sintética lista para abrir en la web."""
    destino = Path(ruta) if ruta is not None else RUTA_DEMO_POR_DEFECTO
    if destino.exists():
        destino.unlink()
    destino.parent.mkdir(parents=True, exist_ok=True)

    dia_hoy = hoy or date.today()
    momento = datetime.combine(dia_hoy, datetime.min.time(), tzinfo=timezone.utc)
    con = db.preparar(destino)
    try:
        empresas_demo = [
            {
                "nombre": "Aurora Analytics (Demo)",
                "sector": "Consultoría y Big Four",
                "web": "https://aurora-analytics.example",
                "tipo": "oferta",
                "nota": 8.4,
                "cobertura": 0.90,
                "banda": "Prioridad alta",
                "confianza": "Alta",
                "oferta": {
                    "url": "https://jobs.aurora-analytics.example/junior-da-1",
                    "titulo": "Junior Data Analyst (SQL & Power BI)",
                    "descripcion": "Buscamos analista junior con SQL, Power BI, DAX y nociones de Python/dbt.",
                    "modalidad": "Híbrido",
                    "ciudad": "Sevilla",
                    "fecha_limite": (dia_hoy + timedelta(days=9)).isoformat(),
                },
                "justificacion": "Equipo de datos consolidado, stack SQL/Power BI y sin conflictos en 5 años.",
                "cita": "Nuestro equipo de Data & Analytics cuenta con más de 120 especialistas en Power BI y SQL.",
            },
            {
                "nombre": "Vega Cloud Systems (Demo)",
                "sector": "Logística",
                "web": "https://vega-cloud.example",
                "tipo": "oferta",
                "nota": 7.6,
                "cobertura": 0.80,
                "banda": "Candidatar",
                "confianza": "Alta",
                "oferta": {
                    "url": "https://jobs.vega-cloud.example/bi-intern-2",
                    "titulo": "Prácticas BI & Reporting",
                    "descripcion": "Apoyo en cuadros de mando en Power BI, SQL Server y Excel avanzado.",
                    "modalidad": "Remoto",
                    "ciudad": "España",
                    "fecha_limite": (dia_hoy + timedelta(days=14)).isoformat(),
                },
                "justificacion": "Prácticas 100 % remotas con stack alineado y cuentas estables.",
                "cita": "Programa anual de prácticas remuneradas con modalidad 100 % remota desde España.",
            },
            {
                "nombre": "Helios Aero (Demo)",
                "sector": "Aeronáutica",
                "web": "https://helios-aero.example",
                "tipo": "prospeccion",
                "nota": 7.1,
                "cobertura": 0.70,
                "banda": "Candidatar",
                "confianza": "Media",
                "oferta": None,
                "justificacion": "Buena candidata para candidatura espontánea en el área de operaciones/datos.",
                "cita": "Operamos centro de ingeniería en Sevilla con más de 400 empleados.",
            },
            {
                "nombre": "Norte Finanzas (Demo)",
                "sector": "Banca y seguros",
                "web": "https://norte-finanzas.example",
                "tipo": "oferta",
                "nota": 5.4,
                "cobertura": 0.35,
                "banda": "Reserva",
                "confianza": "Baja",
                "oferta": {
                    "url": "https://jobs.norte-finanzas.example/reporting-3",
                    "titulo": "Analista de Reporting Junior",
                    "descripcion": "Reporting financiero con Excel, SQL y Looker Studio.",
                    "modalidad": "Presencial",
                    "ciudad": "Sevilla",
                    "fecha_limite": (dia_hoy + timedelta(days=5)).isoformat(),
                },
                "justificacion": "Cobertura inferior al 40 %: se mantiene en Reserva hasta verificar cuentas.",
                "cita": "Buscamos un perfil junior para apoyar reporting mensual.",
            },
        ]

        ids_empresa: dict[str, int] = {}
        ids_oferta: dict[str, int] = {}

        for item in empresas_demo:
            nombre = str(item["nombre"])
            with con:
                cur = con.execute(
                    "INSERT INTO empresas (nombre, nombre_normalizado, sector, web, tipo_objetivo, creada_en)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        nombre,
                        normalizar_nombre(nombre),
                        item["sector"],
                        item["web"],
                        item["tipo"],
                        dia_hoy.isoformat(),
                    ),
                )
                emp_id = int(cur.lastrowid)
                ids_empresa[nombre] = emp_id

                ficha = {
                    "empresa": nombre,
                    "fecha_consulta": dia_hoy.isoformat(),
                    "tipo_objetivo": item["tipo"],
                    "excluida": False,
                    "motivo_exclusion": None,
                    "datos": {
                        "sector": {
                            "valor": item["sector"],
                            "tipo": "confirmado",
                            "confianza": "Alta",
                            "fuentes": [{"url": item["web"], "fecha": dia_hoy.isoformat(), "cita": item["cita"]}],
                        },
                        "n_empleados": {"valor": "No verificado", "tipo": "no_verificado", "confianza": "Baja", "fuentes": []},
                        "sede_local": {"valor": "No verificado", "tipo": "no_verificado", "confianza": "Baja", "fuentes": []},
                        "modalidad": {"valor": "No verificado", "tipo": "no_verificado", "confianza": "Baja", "fuentes": []},
                        "distancia_min_coche": {"valor": "No verificado", "tipo": "no_verificado", "confianza": "Baja", "fuentes": []},
                        "madurez_datos": {"valor": "No verificado", "tipo": "no_verificado", "confianza": "Baja", "fuentes": []},
                        "practicas_programa": {"valor": "No verificado", "tipo": "no_verificado", "confianza": "Baja", "fuentes": []},
                        "titulo_puesto": {"valor": "No verificado", "tipo": "no_verificado", "confianza": "Baja", "fuentes": []},
                    },
                    "subnotas": {
                        "madurez_datos_y_stack": {"nota": item["nota"], "evidencia": item["justificacion"]},
                        "reputacion_y_conflictos": {"nota": 8.0, "evidencia": "Sin sanciones verificadas en el demo."},
                        "salud_financiera": {"nota": 7.0, "evidencia": "Estabilidad ficticia de ejemplo."},
                    },
                    "justificacion_nota": item["justificacion"],
                    "notas": [],
                    "datos_a_verificar_a_mano": ["Confirmar posibilidades de continuidad tras las prácticas."],
                }
                cur_ev = con.execute(
                    "INSERT INTO evaluaciones (empresa_id, fecha_consulta, version_criterios, ficha_json,"
                    " excluida, nota_encaje, cobertura, confianza_global, banda)"
                    " VALUES (?, ?, 6, ?, 0, ?, ?, ?, ?)",
                    (
                        emp_id,
                        dia_hoy.isoformat(),
                        json.dumps(ficha, ensure_ascii=False),
                        item["nota"],
                        item["cobertura"],
                        item["confianza"],
                        item["banda"],
                    ),
                )
                ev_id = int(cur_ev.lastrowid)
                con.execute(
                    "INSERT INTO fuentes (evaluacion_id, campo, url, fecha, cita, http_status, cita_encontrada, verificada)"
                    " VALUES (?, 'sector', ?, ?, ?, 200, 1, 1)",
                    (ev_id, item["web"], dia_hoy.isoformat(), item["cita"]),
                )

            oferta = item["oferta"]
            if isinstance(oferta, dict):
                guardar_ofertas(
                    [
                        {
                            "url": oferta["url"],
                            "titulo": oferta["titulo"],
                            "empresa": nombre,
                            "descripcion": oferta["descripcion"],
                            "tipo_titulo": "Válido",
                            "modalidad": oferta["modalidad"],
                            "ciudad": oferta["ciudad"],
                            "estado": "Activa",
                            "fecha_publicacion": (dia_hoy - timedelta(days=3)).isoformat(),
                            "fecha_limite": oferta["fecha_limite"],
                        }
                    ],
                    conexion=con,
                    ahora=momento,
                )
                fila_of = con.execute("SELECT id FROM ofertas WHERE url = ?", (oferta["url"],)).fetchone()
                if fila_of:
                    ids_oferta[nombre] = int(fila_of["id"])

        # Candidaturas demo con timeline
        r1 = cand_mod.crear(
            con,
            {
                "empresa_id": str(ids_empresa["Aurora Analytics (Demo)"]),
                "oferta_id": str(ids_oferta["Aurora Analytics (Demo)"]),
                "estado": "Entrevista",
                "fecha_contacto": (dia_hoy - timedelta(days=6)).isoformat(),
                "cv_usado": "CV_Data_Demo_v2.pdf",
                "canal": "Web corporativa",
                "proximo_paso": "Prueba técnica SQL",
                "fecha_proximo_paso": (dia_hoy + timedelta(days=2)).isoformat(),
            },
        )
        if r1.ok and r1.candidatura:
            cand_mod.registrar_evento(
                con,
                r1.candidatura.id,
                tipo="llamada_rrhh",
                nota="Entrevista inicial positiva (Demo)",
                fecha=(dia_hoy - timedelta(days=3)).isoformat(),
            )

        cand_mod.crear(
            con,
            {
                "empresa_id": str(ids_empresa["Vega Cloud Systems (Demo)"]),
                "oferta_id": str(ids_oferta["Vega Cloud Systems (Demo)"]),
                "estado": "Enviada",
                "fecha_contacto": (dia_hoy - timedelta(days=12)).isoformat(),
                "cv_usado": "CV_Data_Demo_v2.pdf",
                "canal": "Manfred",
                "proximo_paso": "Enviar follow-up amable",
                "fecha_proximo_paso": (dia_hoy + timedelta(days=1)).isoformat(),
            },
        )
        with con:
            con.execute(
                "UPDATE candidaturas SET actualizada_en = ? WHERE empresa_id = ?",
                ((dia_hoy - timedelta(days=12)).isoformat(), ids_empresa["Vega Cloud Systems (Demo)"]),
            )
            con.execute(
                "INSERT INTO ejecuciones (inicio, fin, tipo, empresa_id, modelo, tokens_entrada,"
                " tokens_salida, busquedas, paginas_leidas, coste_estimado_eur, resultado)"
                " VALUES (?, ?, 'investigacion', ?, 'demo-model', 4200, 620, 4, 3, 0.0012, 'ok')",
                (momento.isoformat(), momento.isoformat(), ids_empresa["Aurora Analytics (Demo)"]),
            )
    finally:
        con.close()
    return destino
