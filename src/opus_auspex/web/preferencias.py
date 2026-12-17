"""Preferencias laborales configurables desde la web (`/preferencias`).

Lee y actualiza `config/criterios.yaml` sin tocar código: permite a cualquier
persona en España elegir su profesión objetivo (datos, desarrollo, cloud/sistemas,
producto/marketing, diseño o personalizado), nivel/seniority, ciudad de origen,
provincias objetivo y salario orientativo.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .. import config

__all__ = [
    "NIVELES_BUSCADOS",
    "PLANTILLAS_PERFIL",
    "PreferenciasVista",
    "guardar_preferencias",
    "leer_preferencias",
]

#: Seniority excluido cuando el usuario busca prácticas o primer empleo/junior.
SENIORITY_NO_JUNIOR_DEFECTO: tuple[str, ...] = (
    "senior",
    "sr",
    "lead",
    "principal",
    "head of",
    "manager",
    "director",
    "jefe",
    "responsable",
)

#: Opciones de nivel de experiencia en el formulario.
NIVELES_BUSCADOS: tuple[tuple[str, str], ...] = (
    ("practicas_y_junior", "Prácticas, becas y puestos junior (primer empleo)"),
    ("solo_practicas", "Principalmente prácticas / becas / trainee"),
    ("todos", "Todos los niveles (incluye mid y senior)"),
)

#: Plantillas rápidas para rellenar títulos y palabras clave con un clic.
PLANTILLAS_PERFIL: dict[str, dict[str, Any]] = {
    "datos": {
        "etiqueta": "Datos, BI e IA",
        "validos": [
            "Data Analyst",
            "Analista de Datos",
            "BI Analyst",
            "BI Developer",
            "Power BI Developer",
            "Junior Data Analyst",
            "Analytics Intern",
            "Becario de Datos",
            "Data Engineer",
        ],
        "relacionados": [
            "Data Scientist",
            "ML Engineer",
            "Business Analyst",
            "Analista de Negocio",
            "Reporting Analyst",
        ],
        "senales": [
            "data",
            "datos",
            "analitica",
            "analytics",
            "analista",
            "bi",
            "business intelligence",
            "sql",
            "power bi",
            "python",
            "etl",
            "dashboard",
            "big data",
            "machine learning",
        ],
        "funciones": [
            "SQL",
            "Power BI",
            "BI",
            "Python",
            "ETL",
            "modelado de datos",
            "dashboard",
            "análisis de datos",
            "visualización de datos",
        ],
        "descartar": [
            "data entry",
            "grabación de datos",
            "comercial",
            "soporte",
            "administrativo sin análisis",
        ],
    },
    "software": {
        "etiqueta": "Desarrollo de Software",
        "validos": [
            "Software Developer",
            "Desarrollador Software",
            "Backend Developer",
            "Frontend Developer",
            "Full Stack Developer",
            "Programador Junior",
            "Software Engineer",
            "Python Developer",
            "Java Developer",
        ],
        "relacionados": [
            "QA Engineer",
            "Mobile Developer",
            "Web Developer",
            "Solutions Engineer",
        ],
        "senales": [
            "developer",
            "desarrollador",
            "software",
            "backend",
            "frontend",
            "full stack",
            "fullstack",
            "programador",
            "python",
            "java",
            "typescript",
            "javascript",
            "react",
            "node",
        ],
        "funciones": [
            "Python",
            "Java",
            "TypeScript",
            "JavaScript",
            "React",
            "API REST",
            "Git",
            "Docker",
            "SQL",
        ],
        "descartar": ["comercial", "teleoperador", "data entry", "administrativo"],
    },
    "cloud_ciber": {
        "etiqueta": "Cloud, Sistemas y Ciberseguridad",
        "validos": [
            "DevOps Engineer",
            "Cloud Engineer",
            "Site Reliability Engineer",
            "SRE",
            "SysAdmin",
            "Administrador de Sistemas",
            "Cybersecurity Analyst",
            "Analista SOC",
        ],
        "relacionados": [
            "Platform Engineer",
            "Network Engineer",
            "Cloud Architect",
            "IT Infrastructure Engineer",
        ],
        "senales": [
            "devops",
            "cloud",
            "sre",
            "sysadmin",
            "sistemas",
            "ciberseguridad",
            "cybersecurity",
            "soc",
            "kubernetes",
            "docker",
            "aws",
            "azure",
            "linux",
            "redes",
        ],
        "funciones": [
            "Linux",
            "Docker",
            "Kubernetes",
            "AWS",
            "Azure",
            "Terraform",
            "CI/CD",
            "Redes",
            "Ciberseguridad",
        ],
        "descartar": ["comercial", "teleoperador", "helpdesk nivel 1"],
    },
    "producto_marketing": {
        "etiqueta": "Producto, Marketing y Negocio",
        "validos": [
            "Product Manager",
            "Product Owner",
            "Digital Marketing Specialist",
            "Especialista Marketing Digital",
            "SEO Specialist",
            "SEM Specialist",
            "Growth Analyst",
            "CRM Specialist",
            "Business Analyst",
        ],
        "relacionados": [
            "Marketing Analyst",
            "E-commerce Manager",
            "Operations Analyst",
            "Project Manager",
        ],
        "senales": [
            "product manager",
            "product owner",
            "marketing",
            "seo",
            "sem",
            "growth",
            "crm",
            "ecommerce",
            "e-commerce",
            "business analyst",
            "producto",
        ],
        "funciones": [
            "Google Analytics",
            "SEO",
            "SEM",
            "CRM",
            "KPI",
            "Excel",
            "SQL",
            "Agile",
        ],
        "descartar": ["puerta fría", "teleoperador", "captación calle"],
    },
    "diseno": {
        "etiqueta": "Diseño UX / UI y Producto",
        "validos": [
            "UX Designer",
            "UI Designer",
            "Product Designer",
            "UX/UI Designer",
            "Diseñador UX/UI",
            "UX Researcher",
        ],
        "relacionados": [
            "Visual Designer",
            "Interaction Designer",
            "Design Systems Designer",
            "Graphic Designer",
        ],
        "senales": [
            "ux",
            "ui",
            "product designer",
            "diseñador",
            "design",
            "figma",
            "ux research",
            "usabilidad",
        ],
        "funciones": [
            "Figma",
            "Prototipado",
            "Design System",
            "Investigación de usuarios",
            "Wireframes",
        ],
        "descartar": ["impresión", "rotulación", "comercial"],
    },
}


@dataclass(frozen=True, slots=True)
class PreferenciasVista:
    """Estado de `config/criterios.yaml` preparado para el formulario web."""

    origen: str
    ambitos: tuple[str, ...]
    provincias_disponibles: tuple[str, ...]
    validos_texto: str
    relacionados_texto: str
    senales_texto: str
    funciones_texto: str
    descartar_texto: str
    nivel_buscado: str
    salario_minimo: int
    corte_dentro_min: int
    max_desplazamiento_min: int
    extranjero_permitido: bool
    version_criterios: int


def _provincias_canonicas(desplazamiento: Mapping[str, Any]) -> tuple[str, ...]:
    """Devuelve las provincias españolas principales en orden legible."""
    cruda = desplazamiento.get("provincias") or ()
    resultado: list[str] = []
    vistas: set[str] = set()
    # Las últimas entradas en criterios.yaml son formas cooficiales repetidas;
    # nos quedamos con la lista principal hasta Melilla si aparece.
    for item in cruda:
        texto = str(item).strip()
        if not texto:
            continue
        clave = config.clave_zona(texto)
        if clave in vistas:
            continue
        vistas.add(clave)
        resultado.append(texto)
        if clave == "melilla":
            break
    return tuple(resultado)


def _unir_lista(valores: Any) -> str:
    if not isinstance(valores, list):
        return ""
    return ", ".join(str(v).strip() for v in valores if str(v).strip())


def _partir_lista(texto: str) -> list[str]:
    """Divide por comas o saltos de línea, limpiando duplicados y vacíos."""
    partes: list[str] = []
    vistas: set[str] = set()
    for linea in texto.replace("\r", "\n").replace("\n", ",").split(","):
        limpio = " ".join(linea.split()).strip()
        if not limpio:
            continue
        clave = limpio.casefold()
        if clave not in vistas:
            vistas.add(clave)
            partes.append(limpio)
    return partes


def leer_preferencias(ruta_criterios: Path | None = None) -> PreferenciasVista:
    """Lee las preferencias vigentes de `config/criterios.yaml`."""
    archivo = ruta_criterios or (config.DIR_CONFIG / "criterios.yaml")
    datos = yaml.safe_load(archivo.read_text(encoding="utf-8"))
    if not isinstance(datos, dict):
        raise ValueError(f"Estructura YAML inválida en {archivo}")

    puesto = datos.get("puesto") or {}
    ubicacion = datos.get("ubicacion") or {}
    objetivo = datos.get("objetivo") or {}
    retribucion = objetivo.get("retribucion") or {}
    desplazamiento = datos.get("desplazamiento") or {}
    extranjero = ubicacion.get("extranjero_verano") or {}

    seniority_no = puesto.get("seniority_no_junior") or []
    if not seniority_no:
        nivel_buscado = "todos"
    elif "practicas" in str(objetivo.get("prioridad_1", "")).lower():
        nivel_buscado = "practicas_y_junior"
    else:
        nivel_buscado = "practicas_y_junior"

    cortes = desplazamiento.get("cortes_min") or [25, 40]
    corte_dentro = int(cortes[-1]) if cortes else 40
    max_desp = int(desplazamiento.get("fuera_de_rango_mas_de") or 50)
    salario = int(retribucion.get("junior_minimo_bruto_mes_eur") or 1400)

    return PreferenciasVista(
        origen=str(ubicacion.get("origen") or "Madrid"),
        ambitos=tuple(str(p) for p in (desplazamiento.get("ambito") or ())),
        provincias_disponibles=_provincias_canonicas(desplazamiento),
        validos_texto=_unir_lista(puesto.get("validos")),
        relacionados_texto=_unir_lista(puesto.get("relacionados_menos_peso")),
        senales_texto=_unir_lista(puesto.get("senales_datos")),
        funciones_texto=_unir_lista(puesto.get("funciones_datos")),
        descartar_texto=_unir_lista(puesto.get("descartar")),
        nivel_buscado=nivel_buscado,
        salario_minimo=salario,
        corte_dentro_min=corte_dentro,
        max_desplazamiento_min=max_desp,
        extranjero_permitido=bool(extranjero.get("permitido", True)),
        version_criterios=int(datos.get("version") or 1),
    )


def guardar_preferencias(
    ruta_criterios: Path,
    *,
    origen: str,
    ambitos: list[str],
    validos: str,
    relacionados: str,
    senales: str,
    funciones: str,
    descartar: str,
    nivel_buscado: str,
    salario_minimo: int,
    corte_dentro_min: int,
    max_desplazamiento_min: int,
    extranjero_permitido: bool,
) -> int:
    """Actualiza `config/criterios.yaml` validando antes de escribir.

    Devuelve el nuevo número de versión de criterios.
    """
    crudo = yaml.safe_load(ruta_criterios.read_text(encoding="utf-8"))
    if not isinstance(crudo, dict):
        raise ValueError("El archivo de criterios no es un YAML válido.")

    nuevo = copy.deepcopy(crudo)

    origen_limpio = " ".join(origen.split()).strip()
    if not origen_limpio:
        raise ValueError("Indica tu ciudad o localidad de referencia.")

    lista_validos = _partir_lista(validos)
    lista_senales = _partir_lista(senales)
    if not lista_validos:
        raise ValueError("Añade al menos un título de puesto válido.")
    if not lista_senales:
        raise ValueError("Añade al menos una palabra clave o señal del puesto.")

    lista_relacionados = _partir_lista(relacionados)
    lista_funciones = _partir_lista(funciones) or list(lista_senales)
    lista_descartar = _partir_lista(descartar)

    ambitos_limpios = [a.strip() for a in ambitos if a.strip()]
    if not ambitos_limpios:
        raise ValueError("Selecciona al menos una provincia objetivo en España.")

    if corte_dentro_min < 5 or max_desplazamiento_min <= corte_dentro_min:
        raise ValueError(
            "El tiempo máximo de desplazamiento debe ser mayor que el tramo cómodo (mínimo 5 min)."
        )

    puesto = nuevo.setdefault("puesto", {})
    puesto["validos"] = lista_validos
    puesto["relacionados_menos_peso"] = lista_relacionados
    puesto["senales_datos"] = lista_senales
    puesto["funciones_datos"] = lista_funciones
    puesto["descartar"] = lista_descartar

    objetivo = nuevo.setdefault("objetivo", {})
    retribucion = objetivo.setdefault("retribucion", {})
    retribucion["junior_minimo_bruto_mes_eur"] = max(0, int(salario_minimo))

    if nivel_buscado == "todos":
        puesto["seniority_no_junior"] = []
        objetivo["prioridad_1"] = "empleo_directo"
    elif nivel_buscado == "solo_practicas":
        puesto["seniority_no_junior"] = list(SENIORITY_NO_JUNIOR_DEFECTO)
        objetivo["prioridad_1"] = "practicas_curriculares"
    else:
        puesto["seniority_no_junior"] = list(SENIORITY_NO_JUNIOR_DEFECTO)
        objetivo["prioridad_1"] = "practicas_y_junior"

    ubicacion = nuevo.setdefault("ubicacion", {})
    ubicacion["origen"] = origen_limpio
    ubicacion["incluye_zonas"] = list(ambitos_limpios)
    ubicacion["hibrido_base"] = origen_limpio
    ubicacion.setdefault("extranjero_verano", {})["permitido"] = bool(extranjero_permitido)

    desp = nuevo.setdefault("desplazamiento", {})
    desp["ambito"] = list(ambitos_limpios)
    primer_corte = max(5, min(25, corte_dentro_min - 5))
    desp["cortes_min"] = [primer_corte, int(corte_dentro_min)]
    desp["fuera_de_rango_mas_de"] = int(max_desplazamiento_min)

    # Garantizamos que cada provincia elegida (y el origen si es ciudad) tenga
    # entrada en `tiempos_por_zona` si no estaba aún, sin pisar tiempos ya medidos.
    tiempos = list(desp.get("tiempos_por_zona") or [])
    claves_existentes: set[str] = set()
    for entrada in tiempos:
        if isinstance(entrada, dict):
            z = config.clave_zona(str(entrada.get("zona", "")))
            if z:
                claves_existentes.add(z)
            for al in entrada.get("alias") or []:
                ca = config.clave_zona(str(al))
                if ca:
                    claves_existentes.add(ca)

    for prov in ambitos_limpios:
        if config.clave_zona(prov) not in claves_existentes:
            tiempos.append({"zona": prov, "minutos": 20, "alias": [f"{prov} capital"]})
            claves_existentes.add(config.clave_zona(prov))

    desp["tiempos_por_zona"] = tiempos

    nueva_version = int(nuevo.get("version") or 1) + 1
    nuevo["version"] = nueva_version

    texto_yaml = yaml.safe_dump(nuevo, sort_keys=False, allow_unicode=True)

    # Validación estricta antes de sobreescribir el archivo real.
    temporal = ruta_criterios.with_suffix(".yaml.tmp")
    temporal.write_text(texto_yaml, encoding="utf-8")
    try:
        config.cargar_criterios(temporal)
        config.cargar_perfil(temporal)
    except Exception as exc:
        temporal.unlink(missing_ok=True)
        raise ValueError(f"La configuración no es válida: {exc}") from exc

    temporal.replace(ruta_criterios)
    return nueva_version
