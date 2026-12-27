"""Borradores de correo en frío y formulario de prácticas (ES / EN, sin envío).

Redacta textos breves en trato formal («usted») en español y equivalentes
naturales en inglés, sin muletillas de IA, sin rayas largas, sin punto y coma
y con coma tras el saludo. Nunca envía correos ni candidaturas: solo prepara
texto listo para copiar o abrir en el cliente de correo mediante `mailto:`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from urllib.parse import quote

__all__ = [
    "BorradorMensaje",
    "construir_borrador",
    "leer_borrador_empresa",
    "leer_borradores_empresa",
]

_MENCION_ES_DEFECTO = "el ámbito de los datos y la tecnología"
_MENCION_EN_DEFECTO = "data and technology"

#: Equivalencias limpias de sectores frecuentes en español -> inglés natural.
_SECTORES_EN: dict[str, str] = {
    "aeroespacial y defensa": "aerospace and defense",
    "análisis de datos y modelado predictivo": "data analysis and predictive modeling",
    "consultoría de inteligencia artificial e investigación operativa": (
        "artificial intelligence and operations research consulting"
    ),
    "consultoría de selección de personal y recursos humanos": (
        "recruitment and human resources consulting"
    ),
    "consultoría en datos, inteligencia artificial y análisis territorial": (
        "data, artificial intelligence, and territorial analysis consulting"
    ),
    "consultoría en estrategia digital, datos y sistemas de decisión": (
        "digital strategy, data, and decision systems consulting"
    ),
    "consultoría en participación ciudadana, opendata y desarrollo de productos digitales": (
        "citizen participation, OpenData, and digital product development"
    ),
    "consultoría tecnológica": "technology consulting",
    "consultoría tecnológica (ia y analítica)": "technology consulting in AI and analytics",
    "consultoría tecnológica y servicios digitales": "technology consulting and digital services",
    "consultoría tecnológica y servicios profesionales": (
        "technology consulting and professional services"
    ),
    "consultoría tecnológica y transformación digital": (
        "technology consulting and digital transformation"
    ),
    "consultoría y auditoría": "consulting and audit",
    "consultoría y servicios profesionales": "consulting and professional services",
    "desarrollo de productos digitales basados en tecnologías cloud, inteligencia artificial y datos": (
        "digital product development based on cloud, AI, and data technologies"
    ),
    "fintech y criptoactivos": "fintech and digital assets",
    "investigación y desarrollo en inteligencia artificial aplicada a ciencia e ingeniería": (
        "research and development in artificial intelligence applied to science and engineering"
    ),
    "tecnología de datos y analítica para logística y cadenas de suministro marítimas": (
        "data and analytics technology for maritime logistics and supply chains"
    ),
}

_TERMINOS_EN: tuple[tuple[str, str], ...] = (
    ("inteligencia artificial", "artificial intelligence"),
    ("transformación digital", "digital transformation"),
    ("análisis de datos", "data analysis"),
    ("ciencia de datos", "data science"),
    ("business intelligence", "business intelligence"),
    ("desarrollo de software", "software development"),
    ("productos digitales", "digital products"),
    ("servicios digitales", "digital services"),
    ("consultoría tecnológica", "technology consulting"),
    ("consultoría", "consulting"),
    ("ciberseguridad", "cybersecurity"),
    ("aeroespacial", "aerospace"),
    ("logística", "logistics"),
    ("ingeniería", "engineering"),
    ("analítica", "analytics"),
    ("tecnología", "technology"),
    ("software", "software"),
    ("datos", "data"),
    ("ia", "AI"),
)


@dataclass(frozen=True)
class BorradorMensaje:
    """Textos listos para copiar (cold email y formulario web) en un idioma."""

    empresa_id: int
    empresa: str
    tipo_objetivo: str
    sector: str
    web: str
    oferta_titulo: str
    mencion: str
    idioma: str
    asunto: str
    correo_cuerpo: str
    form_formacion: str
    form_por_que: str
    mailto_url: str


def _formatear_mencion_es(sector: str | None, subsector: str | None = None) -> str:
    """Adapta el sector/subsector para encajar dentro de una frase en español."""
    crudo = (subsector or sector or "").strip().rstrip(".")
    if not crudo:
        return _MENCION_ES_DEFECTO
    if len(crudo) >= 2 and crudo[0].isupper() and crudo[1].islower():
        return crudo[0].lower() + crudo[1:]
    return crudo


def _formatear_mencion_en(sector: str | None, subsector: str | None = None) -> str:
    """Devuelve una descripción natural en inglés para evitar huecos sin rellenar."""
    crudo = (subsector or sector or "").strip().rstrip(".")
    if not crudo:
        return _MENCION_EN_DEFECTO
    clave = crudo.lower()
    if clave in _SECTORES_EN:
        return _SECTORES_EN[clave]

    detectadas: list[str] = []
    for es, en in _TERMINOS_EN:
        if es in clave and en not in detectadas:
            detectadas.append(en)
        if len(detectadas) >= 3:
            break
    if detectadas:
        if len(detectadas) == 1:
            return detectadas[0]
        return ", ".join(detectadas[:-1]) + " and " + detectadas[-1]

    if crudo.isascii():
        return crudo[0].lower() + crudo[1:] if len(crudo) >= 2 and crudo[1].islower() else crudo
    return _MENCION_EN_DEFECTO


def _texto_formacion(idioma: str) -> str:
    if idioma == "en":
        return (
            "[Your degree] graduate currently doing [your program and university]. "
            "I work with [your main stack], and I have [your language level]."
        )
    return (
        "Graduado en [tu titulación] y cursando [tu programa y universidad]. "
        "Trabajo con [tu stack principal] y tengo [tu nivel de idiomas]."
    )


def construir_borrador(
    *,
    empresa_id: int,
    empresa: str,
    tipo_objetivo: str = "prospeccion",
    sector: str | None = None,
    subsector: str | None = None,
    web: str | None = None,
    oferta_titulo: str | None = None,
    idioma: str = "es",
) -> BorradorMensaje:
    """Construye borradores cortos genéricos en español (`es`) o inglés (`en`)."""
    lang = "en" if (idioma or "es").strip().lower() == "en" else "es"
    empresa_limpia = (empresa or "").strip() or ("your company" if lang == "en" else "su empresa")
    oferta_limpia = (oferta_titulo or "").strip()
    track = (tipo_objetivo or "prospeccion").strip().lower()
    es_oferta = track == "oferta" and bool(oferta_limpia)

    if lang == "en":
        mencion = _formatear_mencion_en(sector, subsector)
        if es_oferta:
            asunto = f"Application: {oferta_limpia}"
            correo_cuerpo = (
                "Good morning,\n\n"
                "I am [Your Name], a student in [your program and university]. "
                f"I am reaching out regarding the {oferta_limpia} role at "
                f"{empresa_limpia}.\n\n"
                "I believe it aligns well with my profile. I have attached my CV "
                "with the details of my background and other relevant information.\n\n"
                "I would be happy to discuss any potential fit on a brief call.\n\n"
                "Best regards,\n\n"
                "[Your Name]"
            )
            form_por_que = (
                "I am looking to keep growing in this field and the "
                f"{oferta_limpia} role at {empresa_limpia} caught my attention. "
                "I would like to apply [your main stack] on real projects and "
                "keep learning in practice."
            )
        else:
            asunto = "Internship inquiry"
            correo_cuerpo = (
                "Good morning,\n\n"
                "I am [Your Name], a student in [your program and university]. "
                f"I am reaching out to ask if {empresa_limpia} would be open to "
                "hosting a curricular internship through a university agreement.\n\n"
                f"Your focus on {mencion} caught my attention, as it aligns well "
                "with my profile. I have attached my CV with the details of my "
                "background and other relevant information.\n\n"
                "I would be happy to discuss any potential fit on a brief call.\n\n"
                "Best regards,\n\n"
                "[Your Name]"
            )
            form_por_que = (
                "I am looking for a curricular internship (open to continuing if "
                f"it is a good fit) and your work in {mencion} caught my "
                "attention. I would like to apply [your main stack] on real "
                "projects and keep learning in practice."
            )
    else:
        mencion = _formatear_mencion_es(sector, subsector)
        if es_oferta:
            asunto = f"Candidatura: {oferta_limpia}"
            correo_cuerpo = (
                "Buenos días,\n\n"
                "Soy [Tu nombre], estudiante de [tu programa y universidad]. "
                f"Les escribo en relación con la oferta de {oferta_limpia} en "
                f"{empresa_limpia}.\n\n"
                "Creo que encaja bien con mi perfil. Adjunto mi currículum con el "
                "detalle de mi formación y demás información relevante.\n\n"
                "Si les parece bien, encantado de comentarlo en una llamada breve.\n\n"
                "Un saludo,\n\n"
                "[Tu nombre]"
            )
            form_por_que = (
                "Busco seguir creciendo en el área y me llamó la atención la "
                f"oferta de {oferta_limpia} en {empresa_limpia}. Me gustaría "
                "aplicar [tu stack principal] en proyectos reales para seguir "
                "aprendiendo desde un punto de vista práctico."
            )
        else:
            asunto = "Consulta sobre prácticas mediante convenio"
            correo_cuerpo = (
                "Buenos días,\n\n"
                "Soy [Tu nombre], estudiante de [tu programa y universidad]. "
                f"Les escribo para preguntar si {empresa_limpia} estaría abierta "
                "a acoger unas prácticas curriculares mediante convenio con la "
                "universidad.\n\n"
                f"Me llamó la atención su enfoque en {mencion}, ya que encaja bien "
                "con mi perfil. Adjunto mi currículum con el detalle de mi "
                "formación y demás información relevante.\n\n"
                "Si les parece bien, encantado de comentarlo en una llamada breve.\n\n"
                "Un saludo,\n\n"
                "[Tu nombre]"
            )
            form_por_que = (
                "Busco prácticas curriculares (con opción de continuar si encajamos) "
                f"y me llamó la atención su trabajo en {mencion}. Me gustaría "
                "aplicar [tu stack principal] en proyectos reales para seguir "
                "aprendiendo desde un punto de vista práctico."
            )

    mailto_url = (
        f"mailto:?subject={quote(asunto, safe='')}"
        f"&body={quote(correo_cuerpo, safe='')}"
    )

    return BorradorMensaje(
        empresa_id=empresa_id,
        empresa=empresa_limpia,
        tipo_objetivo=track,
        sector=(sector or "").strip(),
        web=(web or "").strip(),
        oferta_titulo=oferta_limpia,
        mencion=mencion,
        idioma=lang,
        asunto=asunto,
        correo_cuerpo=correo_cuerpo,
        form_formacion=_texto_formacion(lang),
        form_por_que=form_por_que,
        mailto_url=mailto_url,
    )


def leer_borradores_empresa(
    conexion: sqlite3.Connection,
    empresa_id: int,
    *,
    oferta_titulo: str | None = None,
) -> dict[str, BorradorMensaje] | None:
    """Lee una empresa de SQLite y devuelve sus borradores en `es` y `en`."""
    fila = conexion.execute(
        """
        SELECT e.id, e.nombre, e.sector, e.subsector, e.web, e.tipo_objetivo,
               (
                 SELECT o.titulo FROM ofertas AS o
                 WHERE o.empresa_id = e.id AND COALESCE(o.archivada, 0) = 0
                 ORDER BY CASE WHEN o.estado = 'Activa' THEN 0 ELSE 1 END, o.id DESC
                 LIMIT 1
               ) AS oferta_titulo
        FROM empresas AS e
        WHERE e.id = ?
        """,
        (empresa_id,),
    ).fetchone()
    if fila is None:
        return None
    titulo = oferta_titulo if oferta_titulo is not None else (fila["oferta_titulo"] or "")
    kwargs = dict(
        empresa_id=int(fila["id"]),
        empresa=str(fila["nombre"]),
        tipo_objetivo=str(fila["tipo_objetivo"] or "prospeccion"),
        sector=str(fila["sector"]) if fila["sector"] else None,
        subsector=str(fila["subsector"]) if fila["subsector"] else None,
        web=str(fila["web"]) if fila["web"] else None,
        oferta_titulo=str(titulo) if titulo else None,
    )
    return {
        "es": construir_borrador(**kwargs, idioma="es"),
        "en": construir_borrador(**kwargs, idioma="en"),
    }


def leer_borrador_empresa(
    conexion: sqlite3.Connection,
    empresa_id: int,
    *,
    oferta_titulo: str | None = None,
    idioma: str = "es",
) -> BorradorMensaje | None:
    """Atajo para obtener el borrador de un solo idioma."""
    pares = leer_borradores_empresa(
        conexion, empresa_id, oferta_titulo=oferta_titulo
    )
    if pares is None:
        return None
    lang = "en" if (idioma or "es").strip().lower() == "en" else "es"
    return pares[lang]
