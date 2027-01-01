"""Triaje rápido de empresas ("Modo Tinder") para clasificación manual.

Permite a la persona clasificar empresas de forma rápida sin sobrecarga cognitiva
ni gasto de tokens de modelo:
- `dislike`: descarta la empresa (descartada = 1).
- `like`: marca interés en la empresa.
- `superlike`: marca la empresa como favorita (favorita = 1).
- `saltar`: pasa a la siguiente sin tomar una decisión definitiva.

Las decisiones se guardan en la tabla `triaje_empresas` (migración 010) y se
sincronizan con las columnas `favorita` y `descartada` de la tabla `empresas`.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from opus_auspex.datos.db import firma_db
from opus_auspex.ofertas.guardar import EMPRESA_DESCONOCIDA, deducir_fuente_de_url
from opus_auspex.ofertas.keywords import MatchCV, match_cv_de_ofertas
from opus_auspex.ofertas.limpieza import marcar_oferta_archivada

#: Votos válidos permitidos en el triaje.
VOTOS_VALIDOS = ("like", "superlike", "dislike", "saltar")

#: Expresión para limpiar espacios repetidos o saltos de línea excesivos.
_ESPACIOS = re.compile(r"\s+")
_TAGS_HTML = re.compile(r"<[^>]+>")

#: Modelos de `resumenes_locales` que son descripciones importadas (no Nemotron GPU).
_MODELOS_DESCRIPCION_EXTERNA = {
    "spaintechradar": "SpainTechRadar",
    "spanishtoptech-mcp": "SpanishTopTech MCP",
}


#: Sufijos de país redundantes al resumir ciudades en la tarjeta de triaje.
_SUFIJO_PAIS = re.compile(r",\s*(spain|españa|espana)\s*$", re.IGNORECASE)

#: Ciudades prioritarias en España para resumir ubicaciones multisede en triaje.
_CIUDADES_PRIORITARIAS = (
    "madrid",
    "barcelona",
    "valencia",
    "sevilla",
    "seville",
    "malaga",
    "bilbao",
    "zaragoza",
)


def resumir_ubicacion_oferta(ciudad: str | None) -> tuple[str, str | None]:
    """Resume una cadena de ubicaciones potencialmente larga para la tarjeta de triaje.

    Devuelve `(etiqueta_corta, lista_completa_para_tooltip)`:
    - Limpia sufijos redundantes como `, Spain` o `, España`.
    - Prioriza Sevilla/Aljarafe al principio cuando la oferta lista varias sedes.
    - Si hay 3 o más ciudades, devuelve `Sevilla (+N ciudades)` y deja el detalle
      en el tooltip para no llenar la tarjeta de ruido visual.
    """
    if not ciudad or not ciudad.strip():
        return "", None

    crudo = _ESPACIOS.sub(" ", ciudad).strip()
    if ";" in crudo or "|" in crudo:
        partes = [p.strip() for p in re.split(r"[;|]", crudo) if p.strip()]
    else:
        partes = [crudo]

    limpias: list[str] = []
    vistas: set[str] = set()
    for parte in partes:
        sin_pais = _SUFIJO_PAIS.sub("", parte).strip(" ,;-")
        if not sin_pais:
            continue
        clave = sin_pais.casefold()
        if clave not in vistas:
            vistas.add(clave)
            limpias.append(sin_pais)

    if not limpias:
        return crudo, None

    # Ponemos primero Sevilla / entorno si aparece en la lista
    prioritarias = [
        c for c in limpias if any(p in c.casefold() for p in _CIUDADES_PRIORITARIAS)
    ]
    otras = [c for c in limpias if c not in prioritarias]
    ordenadas = prioritarias + otras

    if len(ordenadas) == 1:
        unica = ordenadas[0]
        if len(unica) <= 32:
            return unica, None
        return unica[:31].rstrip() + "…", unica

    tooltip = " · ".join(ordenadas)
    if len(ordenadas) == 2:
        par = f"{ordenadas[0]}, {ordenadas[1]}"
        if len(par) <= 32:
            return par, None
        return f"{ordenadas[0]} (+1 ciudad)", tooltip

    restantes = len(ordenadas) - 1
    etiqueta = f"{ordenadas[0]} (+{restantes} {'ciudad' if restantes == 1 else 'ciudades'})"
    return etiqueta, tooltip


@dataclass(frozen=True)
class TarjetaTriaje:
    """Información sintetizada para mostrar en una tarjeta de triaje rápido."""

    empresa_id: int
    empresa: str
    sector: str | None
    subsector: str | None
    web: str | None
    tipo_objetivo: str
    oferta_id: int | None
    oferta_titulo: str | None
    oferta_modalidad: str | None
    es_remoto: bool
    distancia_min: int | None
    oferta_ciudad: str | None
    oferta_url: str | None
    resumen: str
    total_pendientes: int
    votadas_hoy: int
    total_recientes: int = 0
    tiene_resumen_ia: bool = False
    linkedin: str | None = None
    glassdoor: str | None = None
    empleados: int | None = None
    sedes: tuple[str, ...] = ()
    es_sevilla: bool = False
    fuente_origen: str = "Prospección"
    oferta_retribucion: str | None = None
    oferta_nivel: str | None = None
    resumen_etiqueta: str | None = None
    oferta_compatible_200h: str | None = None
    oferta_periodo: str | None = None
    oferta_duracion: str | None = None
    oferta_fecha: str | None = None
    ofertas_activas_empresa: int = 0
    match_cv: MatchCV | None = None

    @property
    def dominio(self) -> str:
        """Devuelve el dominio limpio de la empresa o de su oferta para logotipos."""
        url = self.web or self.oferta_url or ""
        if not url:
            return ""
        try:
            from urllib.parse import urlsplit
            host = urlsplit(url).hostname or ""
            return host[4:] if host.startswith("www.") else host
        except Exception:
            return ""

    @property
    def oferta_ubicacion_corta(self) -> str:
        """Ubicación resumida de la oferta sin muros de texto (ej. `Sevilla (+24 ciudades)`)."""
        corta, _ = resumir_ubicacion_oferta(self.oferta_ciudad)
        return corta

    @property
    def oferta_ubicacion_completa(self) -> str | None:
        """Lista completa de ubicaciones para mostrar en tooltip si se resumió."""
        _, completa = resumir_ubicacion_oferta(self.oferta_ciudad)
        return completa


def _limpiar_texto(texto: str | None, max_caracteres: int = 280) -> str:
    """Limpia etiquetas HTML y espacios superfluos, recortando al máximo indicado."""
    if not texto:
        return ""
    sin_html = _TAGS_HTML.sub(" ", texto)
    limpio = _ESPACIOS.sub(" ", sin_html).strip()
    if len(limpio) <= max_caracteres:
        return limpio
    return limpio[: max_caracteres - 1].rstrip() + "…"


def _sin_tildes_sql(expr: str) -> str:
    """Expresión SQLite que pasa a minúsculas y quita tildes habituales en español.

    SQLite `LOWER()` solo convierte ASCII: `LOWER('Prácticas')` deja la `á` y
    `LOWER('Científico')` deja la `í`, lo que rompía búsquedas `LIKE`.
    """
    normalizado = f"LOWER(COALESCE({expr}, ''))"
    for origen, destino in (
        ("Á", "a"), ("É", "e"), ("Í", "i"), ("Ó", "o"), ("Ú", "u"),
        ("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"),
        ("Ü", "u"), ("ü", "u"),
    ):
        normalizado = f"REPLACE({normalizado}, '{origen}', '{destino}')"
    return normalizado


def _zonas_locales_triaje() -> tuple[str, ...]:
    """Lee el ámbito geográfico configurado en `criterios.yaml` o usa el de España."""
    try:
        from opus_auspex import config

        criterios = config.cargar_criterios()
        zonas = [
            config.clave_zona(p) for p in criterios.desplazamiento_ambito if config.clave_zona(p)
        ]
        for z in criterios.desplazamiento_tiempos:
            cz = config.clave_zona(z.zona)
            if cz:
                zonas.append(cz)
        if zonas:
            return tuple(dict.fromkeys(zonas))
    except Exception:
        pass
    return ("madrid", "barcelona", "valencia", "sevilla", "malaga", "bilbao", "zaragoza")


def _sql_oferta_sevilla(alias: str) -> str:
    """Predicado SQL: la oferta está en las ciudades/provincias del ámbito configurado."""
    ciudad = _sin_tildes_sql(f"{alias}.ciudad")
    zonas = _zonas_locales_triaje()
    return "(" + " OR ".join(f"{ciudad} LIKE '%{zona}%'" for zona in zonas) + ")"


def _sql_oferta_europa(alias: str) -> str:
    """Predicado SQL: la oferta está en Europa (modalidad Extranjero o países/ciudades europeas de verano)."""
    mod = _sin_tildes_sql(f"{alias}.modalidad")
    ciudad = _sin_tildes_sql(f"{alias}.ciudad")
    lugares_europa = (
        "suecia", "sweden", "estocolmo", "stockholm", "gotemburgo", "gothenburg",
        "polonia", "poland", "varsovia", "warsaw", "cracovia", "krakow",
        "paises bajos", "netherlands", "holanda", "amsterdam", "rotterdam", "delft",
        "reino unido", "united kingdom", "england", "londres", "london", "manchester", "edimburgo", "edinburgh",
        "irlanda", "ireland", "dublin", "cork",
        "luxemburgo", "luxembourg",
        "suiza", "switzerland", "zurich", "ginebra", "geneva",
        "finlandia", "finland", "helsinki",
        "noruega", "norway", "oslo",
        "alemania", "germany", "berlin", "munich", "munchen", "hamburgo", "hamburg", "frankfurt", "hannover",
        "francia", "france", "paris", "toulouse", "bordeaux", "lyon",
        "dinamarca", "denmark", "copenhague", "copenhagen",
        "belgica", "belgium", "bruselas", "brussels",
        "austria", "viena", "vienna",
        "riga", "latvia", "lisboa", "lisbon", "porto", "oporto", "portugal", "milan", "italia", "italy",
    )
    coincide_europa = " OR ".join(f"{ciudad} LIKE '%{lugar}%'" for lugar in lugares_europa)
    return f"({mod} = 'extranjero' OR ({coincide_europa}))"


def _sql_oferta_remoto(alias: str) -> str:
    """Predicado SQL: 100% Remoto en cualquier ciudad, o Híbrido solo si es viable desde Sevilla.

    Un puesto Híbrido en Madrid o Barcelona obliga a ir a la oficina allí y no
    sirve como remoto desde la ubicación de origen/Sevilla. Si `modalidad` está vacía,
    también reconoce señales explícitas como `Spain Remote` o `Works From Home`.
    """
    mod = _sin_tildes_sql(f"{alias}.modalidad")
    ciudad = _sin_tildes_sql(f"{alias}.ciudad")
    tit = _sin_tildes_sql(f"{alias}.titulo")
    sin_mod = f"({alias}.modalidad IS NULL OR TRIM({alias}.modalidad) = '')"
    es_remoto_puro = (
        f"({mod} LIKE '%remoto%' OR {mod} LIKE '%remote%'"
        f" OR ({sin_mod} AND ({ciudad} LIKE '%remoto%' OR {ciudad} LIKE '%remote%'"
        f" OR {ciudad} LIKE '%works from home%' OR {tit} LIKE '%remote%' OR {tit} LIKE '%remoto%')))"
    )
    es_hibrido_local = (
        f"({mod} LIKE '%hibrid%'"
        f" AND ({alias}.ciudad IS NULL OR TRIM({alias}.ciudad) = ''"
        + "".join(f" OR {ciudad} LIKE '%{z}%'" for z in _zonas_locales_triaje())
        + "))"
    )
    return f"({es_remoto_puro} OR {es_hibrido_local})"


def _tokens_perfil_desde_config() -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Lee señales positivas, términos de descarte y seniority excluido desde `criterios.yaml`."""
    try:
        from opus_auspex import config
        from opus_auspex.tools.texto import sin_acentos

        perfil = config.cargar_perfil()
        brutos = (
            *perfil.senales_datos,
            *perfil.titulos_validos,
            *perfil.titulos_relacionados,
        )
        positivos: list[str] = []
        vistas: set[str] = set()
        for item in brutos:
            limpio = " ".join(sin_acentos(item).lower().replace("'", " ").split())
            if len(limpio) >= 2 and limpio not in vistas:
                vistas.add(limpio)
                positivos.append(limpio)

        descartar = tuple(
            " ".join(sin_acentos(d).lower().replace("'", " ").split())
            for d in perfil.titulos_descartados
            if len(d.strip()) >= 2
        )
        seniority = tuple(
            " ".join(sin_acentos(s).lower().replace("'", " ").split())
            for s in perfil.seniority_no_junior
            if s.strip()
        )
        if positivos:
            return tuple(positivos), descartar, seniority
    except Exception:
        pass
    return (
        ("data", "datos", "analyst", "analista", "bi", "etl", "analytics", "sql", "python"),
        ("data entry", "grabacion de datos"),
        ("senior", "sr", "lead", "principal", "head of", "manager", "director", "jefe", "responsable"),
    )


def _sql_oferta_datos(alias: str) -> str:
    """Predicado SQL: la oferta encaja con las preferencias laborales de `criterios.yaml`."""
    tit = _sin_tildes_sql(f"{alias}.titulo")
    # Rodeamos de espacios para reconocer palabras cortas (`bi`, `ux`, `ui`, `qa`, `etl`) sin falsos positivos
    tit_pad = f"(' ' || REPLACE(REPLACE(REPLACE(REPLACE(REPLACE({tit}, '(', ' '), ')', ' '), '/', ' '), '-', ' '), ',', ' ') || ' ')"
    positivos, descartar, _ = _tokens_perfil_desde_config()

    conds_pos = [f"{alias}.tipo_titulo IN ('Válido', 'Relacionado')"]
    for tok in positivos:
        if len(tok) <= 3:
            conds_pos.append(f"{tit_pad} LIKE '% {tok} %'")
        else:
            conds_pos.append(f"{tit} LIKE '%{tok}%'")

    positivo = "(" + " OR ".join(conds_pos) + ")"

    conds_neg = [f"{tit} NOT LIKE '%{d}%'" for d in descartar]
    if "data" in positivos or "datos" in positivos:
        conds_neg.extend(
            [
                f"{tit} NOT LIKE '%data center%'",
                f"{tit} NOT LIKE '%datacenter%'",
                f"{tit} NOT LIKE '%proteccion de datos%'",
            ]
        )
    if not conds_neg:
        return positivo
    return f"({positivo} AND ({' AND '.join(conds_neg)}))"


def _sql_partes_entrada(alias: str) -> tuple[str, str, str, str]:
    """Devuelve `(tit, tit_limpio, tit_pad, desc)` normalizados para reglas de entrada."""
    tit = _sin_tildes_sql(f"{alias}.titulo")
    desc = _sin_tildes_sql(f"{alias}.descripcion")
    # Quitamos frases falsas como «buenas prácticas» antes de buscar «practic»
    tit_limpio = f"REPLACE(REPLACE({tit}, 'buenas practicas', ' '), 'mejores practicas', ' ')"
    tit_pad = f"(' ' || REPLACE(REPLACE(REPLACE(REPLACE(REPLACE({tit}, '(', ' '), ')', ' '), '/', ' '), '-', ' '), ',', ' ') || ' ')"
    return tit, tit_limpio, tit_pad, desc


def _sql_exclusion_entrada(tit: str, tit_pad: str, desc: str) -> str:
    """Exclusiones comunes para prácticas y primer empleo (senior, PhD, 2+ años).

    Si el usuario configuró `nivel_buscado = todos` (`seniority_no_junior` vacío),
    no se excluyen ofertas por seniority ni por años de experiencia.
    """
    _, descartar, seniority = _tokens_perfil_desde_config()
    conds: list[str] = []
    if "data entry" in descartar:
        conds.append(f"{tit} NOT LIKE '%data entry%'")
    if "grabacion de datos" in descartar:
        conds.append(f"{tit} NOT LIKE '%grabacion de datos%'")

    if seniority:
        tokens_senior = list(dict.fromkeys([*seniority, "sr", "staff", "head", "phd", "ph d"]))
        conds.extend(f"{tit_pad} NOT LIKE '% {tok} %'" for tok in tokens_senior)
        conds.extend(
            [
                f"{desc} NOT LIKE '%2+ years%'",
                f"{desc} NOT LIKE '%3+ years%'",
                f"{desc} NOT LIKE '%4+ years%'",
                f"{desc} NOT LIKE '%5+ years%'",
                f"{desc} NOT LIKE '%2-4 years%'",
                f"{desc} NOT LIKE '%2–4 years%'",
                f"{desc} NOT LIKE '%3-5 years%'",
                f"{desc} NOT LIKE '%3–5 years%'",
                f"{desc} NOT LIKE '%at least 2 years%'",
                f"{desc} NOT LIKE '%minimum 2 years%'",
                f"{desc} NOT LIKE '%2+ anos%'",
                f"{desc} NOT LIKE '%3+ anos%'",
                f"{desc} NOT LIKE '%2-4 anos%'",
                f"{desc} NOT LIKE '%2–4 anos%'",
                f"{desc} NOT LIKE '%minimo 2 anos%'",
                f"{desc} NOT LIKE '%al menos 2 anos%'",
            ]
        )

    if not conds:
        return "1=1"
    return "(" + " AND ".join(conds) + ")"


def _sql_positivo_practicas(alias: str, tit: str, tit_limpio: str, tit_pad: str, desc: str) -> str:
    """Señales específicas de prácticas, beca, intern, trainee o aprendiz (sin junior)."""
    return (
        f"({alias}.nivel IN ('becario', 'practicas', 'trainee')"
        f" OR {tit} LIKE '%beca%'"
        f" OR {tit_limpio} LIKE '%practic%'"
        f" OR {tit} LIKE '%internship%'"
        f" OR {tit_pad} LIKE '% intern %'"
        f" OR {tit} LIKE '%trainee%'"
        f" OR {tit} LIKE '%apprentice%'"
        f" OR {tit} LIKE '%aprendiz%'"
        f" OR {tit} LIKE '%fp dual%'"
        f" OR {tit} LIKE '%graduat%'"
        f" OR {tit} LIKE '%graduad%'"
        f" OR {tit} LIKE '%summer intern%'"
        f" OR {desc} LIKE '%convenio de practicas%'"
        f" OR {desc} LIKE '%practicas curriculares%'"
        f" OR {desc} LIKE '%practicas extracurriculares%'"
        f" OR {desc} LIKE '%nivel: practicas / intern%')"
    )


def _sql_oferta_practicas(alias: str) -> str:
    """Predicado SQL: puesto específico de prácticas, beca, intern o trainee (excluye junior puro)."""
    tit, tit_limpio, tit_pad, desc = _sql_partes_entrada(alias)
    positivo = _sql_positivo_practicas(alias, tit, tit_limpio, tit_pad, desc)
    exclusion = _sql_exclusion_entrada(tit, tit_pad, desc)
    return f"({positivo} AND {exclusion})"


def _sql_oferta_primer_empleo(alias: str) -> str:
    """Predicado SQL: puesto de primer empleo (prácticas, beca, trainee o junior).

    Evita falsos positivos como `internacional`, `internal`, `buenas prácticas`,
    `data entry`, puestos senior/lead/PhD, o descripciones que piden 2+ años de
    experiencia.
    """
    tit, tit_limpio, tit_pad, desc = _sql_partes_entrada(alias)
    positivo_practicas = _sql_positivo_practicas(alias, tit, tit_limpio, tit_pad, desc)
    positivo = (
        f"({positivo_practicas}"
        f" OR {alias}.nivel = 'junior'"
        f" OR {tit} LIKE '%junior%'"
        f" OR {tit_pad} LIKE '% jr %'"
        f" OR {tit} LIKE '%entry level%'"
        f" OR {tit} LIKE '%entry-level%'"
        f" OR {tit_pad} LIKE '% associate %'"
        f" OR {tit} LIKE '%cantera%'"
        f" OR ({desc} LIKE '%primer empleo%' AND {desc} NOT LIKE '%nivel: junior (primer empleo%')"
        f" OR {desc} LIKE '%sin experiencia%'"
        f" OR {desc} LIKE '%recien graduad%')"
    )
    exclusion = _sql_exclusion_entrada(tit, tit_pad, desc)
    return f"({positivo} AND {exclusion})"


def _sql_oferta_sin_senior(alias: str) -> str:
    """Predicado SQL: oferta que no exige perfil senior/lead/PhD ni 2+ años.

    Paso intermedio entre 'Primer empleo' (que exige etiqueta explícita) y
    todas las ofertas: muchas vacantes de entrada no incluyen 'Junior' en el título.
    """
    tit, _, tit_pad, desc = _sql_partes_entrada(alias)
    return f"({alias}.id IS NOT NULL AND {_sql_exclusion_entrada(tit, tit_pad, desc)})"


def _sql_oferta_nov_may(alias: str) -> str:
    """Predicado SQL: excluye ofertas de prácticas pensadas para verano/otoño/2027-2028."""
    tit = _sin_tildes_sql(f"{alias}.titulo")
    desc = _sin_tildes_sql(f"{alias}.descripcion")
    periodo = _sin_tildes_sql(f"{alias}.periodo_incorporacion")
    return (
        f"({tit} NOT LIKE '%summer%'"
        f" AND {tit} NOT LIKE '%verano%'"
        f" AND {tit} NOT LIKE '%2027-2028%'"
        f" AND {tit} NOT LIKE '%2027/2028%'"
        f" AND {tit} NOT LIKE '%septiembre%'"
        f" AND {tit} NOT LIKE '%september%'"
        f" AND {tit} NOT LIKE '%octubre%'"
        f" AND {tit} NOT LIKE '%october%'"
        f" AND {desc} NOT LIKE '%incorporacion en septiembre%'"
        f" AND {desc} NOT LIKE '%summer internship%'"
        f" AND {periodo} NOT IN ('junio-julio', 'septiembre'))"
    )


def _sql_oferta_idioma_compatible(alias: str) -> str:
    """Predicado SQL: excluye ofertas que exigen otro idioma distinto de español o inglés."""
    tit = _sin_tildes_sql(f"{alias}.titulo")
    desc = _sin_tildes_sql(f"{alias}.descripcion")
    combinado = f"({tit} || ' ' || {desc})"
    patrones_excluidos = (
        "french native",
        "native french",
        "french speaker",
        "con frances",
        "frances alto",
        "frances fluido",
        "frances bilingue",
        "german native",
        "native german",
        "german speaker",
        "con aleman",
        "aleman alto",
        "aleman fluido",
        "dutch native",
        "dutch speaker",
        "italian speaker",
        "portuguese speaker",
        "polish speaker",
    )
    return "(" + " AND ".join(f"{combinado} NOT LIKE '%{p}%'" for p in patrones_excluidos) + ")"


def _corte_reciente_iso(dias: int = 14, hoy_iso: str | None = None) -> str:
    """Fecha ISO `AAAA-MM-DD` límite para considerar una oferta reciente (`<= dias`)."""
    base_dia = date.fromisoformat(hoy_iso[:10]) if hoy_iso else date.today()
    return (base_dia - timedelta(days=dias)).isoformat()


def _sql_oferta_reciente(alias: str, corte_iso: str) -> str:
    """Predicado SQL: oferta publicada o vista por primera vez desde `corte_iso`."""
    fecha_expr = (
        f"COALESCE("
        f"NULLIF(substr(TRIM({alias}.fecha_publicacion), 1, 10), ''), "
        f"substr(TRIM({alias}.visto_primera_vez), 1, 10)"
        f")"
    )
    return f"({alias}.id IS NOT NULL AND {fecha_expr} >= '{corte_iso}')"


def _sql_subconsulta_mejor_oferta(
    filtro_sevilla: bool = False,
    filtro_remoto: bool = False,
    filtro_europa: bool = False,
    filtro_datos: bool = False,
    filtro_practicas: bool = False,
    filtro_primer_empleo: bool = False,
    filtro_sin_senior: bool = False,
    filtro_con_oferta: bool = False,
    filtro_nov_may: bool = False,
    filtro_idioma: bool = False,
    filtro_recientes: bool = False,
    corte_reciente_iso: str | None = None,
) -> str:
    """Subconsulta que elige la mejor oferta por empresa priorizando las que cumplen filtros.

    Excluye ofertas archivadas (`o.archivada = 0`) y ofertas ya omitidas en
    `triaje_ofertas`, y prioriza activas, prácticas/beca/trainee, título válido
    y fecha de publicación más reciente.
    """
    criterios_oferta: list[str] = []
    ubicaciones_oferta: list[str] = []
    if filtro_sevilla:
        ubicaciones_oferta.append(_sql_oferta_sevilla("o"))
    if filtro_remoto:
        ubicaciones_oferta.append(_sql_oferta_remoto("o"))
    if filtro_europa:
        ubicaciones_oferta.append(_sql_oferta_europa("o"))
    if ubicaciones_oferta:
        criterios_oferta.append("(" + " OR ".join(ubicaciones_oferta) + ")")

    if filtro_datos:
        criterios_oferta.append(_sql_oferta_datos("o"))
    if filtro_practicas:
        criterios_oferta.append(_sql_oferta_practicas("o"))
    elif filtro_primer_empleo:
        criterios_oferta.append(_sql_oferta_primer_empleo("o"))
    elif filtro_sin_senior:
        criterios_oferta.append(_sql_oferta_sin_senior("o"))
    if filtro_con_oferta:
        criterios_oferta.append("o.estado = 'Activa'")
    if filtro_nov_may:
        criterios_oferta.append(_sql_oferta_nov_may("o"))
    if filtro_idioma:
        criterios_oferta.append(_sql_oferta_idioma_compatible("o"))
    if filtro_recientes and corte_reciente_iso:
        criterios_oferta.append(_sql_oferta_reciente("o", corte_reciente_iso))

    orden_match = ""
    if criterios_oferta:
        match_expr = " AND ".join(criterios_oferta)
        orden_match = f"CASE WHEN ({match_expr}) THEN 0 ELSE 1 END ASC,\n            "

    return f"""
      SELECT
        o.*,
        ROW_NUMBER() OVER (
          PARTITION BY o.empresa_id
          ORDER BY
            {orden_match}CASE WHEN o.estado = 'Activa' THEN 0 ELSE 1 END ASC,
            CASE WHEN o.nivel IN ('practicas', 'becario', 'trainee') THEN 0 WHEN o.nivel = 'junior' THEN 1 ELSE 2 END ASC,
            CASE WHEN o.tipo_titulo = 'Válido' THEN 0 WHEN o.tipo_titulo = 'Relacionado' THEN 1 ELSE 2 END ASC,
            COALESCE(NULLIF(substr(TRIM(o.fecha_publicacion), 1, 10), ''), substr(TRIM(o.visto_primera_vez), 1, 10)) DESC,
            o.visto_ultima_vez DESC,
            o.id DESC
        ) AS orden
      FROM ofertas AS o
      WHERE o.archivada = 0
        AND o.id NOT IN (SELECT oferta_id FROM triaje_ofertas)
    """


def construir_condiciones_triaje(
    filtro_sevilla: bool = False,
    filtro_remoto: bool = False,
    filtro_europa: bool = False,
    filtro_datos: bool = False,
    filtro_practicas: bool = False,
    filtro_primer_empleo: bool = False,
    filtro_sin_senior: bool = False,
    filtro_con_oferta: bool = False,
    filtro_nov_may: bool = False,
    filtro_idioma: bool = False,
    filtro_recientes: bool = False,
    corte_reciente_iso: str | None = None,
) -> list[str]:
    """Construye las cláusulas WHERE para el triaje según los filtros activos."""
    condiciones = [
        "e.descartada = 0",
        "te.empresa_id IS NULL",
        f"e.nombre != '{EMPRESA_DESCONOCIDA}'",
    ]

    sedes_norm = _sin_tildes_sql("rl.sedes")
    sector_norm = _sin_tildes_sql("e.sector")
    subsector_norm = _sin_tildes_sql("e.subsector")

    zonas_locales = _zonas_locales_triaje()
    pred_sedes_locales = " OR ".join(
        f"{sedes_norm} LIKE '%{z}%' OR {sector_norm} LIKE '%{z}%' OR {subsector_norm} LIKE '%{z}%'"
        for z in zonas_locales
    )
    empresa_sevilla = (
        f"({_sql_oferta_sevilla('mo')}"
        f" OR (mo.id IS NULL AND ({pred_sedes_locales})))"
    )
    oferta_remoto = _sql_oferta_remoto("mo")
    oferta_europa = _sql_oferta_europa("mo")

    # Filtros geográficos / modalidad combinados con OR cuando hay más de uno activo
    predicados_lugar: list[str] = []
    if filtro_sevilla:
        predicados_lugar.append(empresa_sevilla)
    if filtro_remoto:
        predicados_lugar.append(oferta_remoto)
    if filtro_europa:
        predicados_lugar.append(oferta_europa)
    if predicados_lugar:
        condiciones.append("(" + " OR ".join(predicados_lugar) + ")")

    # Filtro por perfil laboral configurado: si hay oferta mira la oferta; sin oferta mira sector/subsector
    if filtro_datos:
        positivos, _, _ = _tokens_perfil_desde_config()
        senales_sector = list(dict.fromkeys([*positivos[:12], "datos", "data", "analytics", "inteligencia artificial", "tecnolog", "software"]))
        conds_sector = [
            f"{sector_norm} LIKE '%{s}%' OR {subsector_norm} LIKE '%{s}%'"
            for s in senales_sector
            if len(s) >= 3
        ]
        empresa_datos = "(" + " OR ".join(conds_sector) + ")"
        condiciones.append(f"({_sql_oferta_datos('mo')} OR (mo.id IS NULL AND {empresa_datos}))")

    # Filtro prácticas puras vs primer empleo (prácticas + junior) vs sin senior
    if filtro_practicas:
        condiciones.append(_sql_oferta_practicas("mo"))
    elif filtro_primer_empleo:
        condiciones.append(_sql_oferta_primer_empleo("mo"))
    elif filtro_sin_senior:
        condiciones.append(_sql_oferta_sin_senior("mo"))

    # Filtro solo con oferta activa
    if filtro_con_oferta:
        condiciones.append("(mo.id IS NOT NULL AND mo.estado = 'Activa')")

    # Filtro ventana noviembre-mayo (sin ofertas de verano / 2027-2028)
    if filtro_nov_may:
        condiciones.append(f"(mo.id IS NULL OR {_sql_oferta_nov_may('mo')})")

    # Filtro idioma compatible (español / inglés)
    if filtro_idioma:
        condiciones.append(f"(mo.id IS NULL OR {_sql_oferta_idioma_compatible('mo')})")

    # Filtro de antigüedad reciente (ej. últimos 14 días)
    if filtro_recientes and corte_reciente_iso:
        condiciones.append(f"(mo.id IS NOT NULL AND {_sql_oferta_reciente('mo', corte_reciente_iso)})")

    return condiciones


def _resolver_fuente_origen(
    *,
    oferta_fuente: str | None,
    oferta_url: str | None,
    empresa_fuente: str | None,
    resumen_modelo: str | None,
    tipo_objetivo: str,
) -> str:
    """Determina la etiqueta más precisa del origen de la empresa/oferta."""
    if oferta_fuente:
        return str(oferta_fuente)
    if oferta_url:
        deducida = deducir_fuente_de_url(oferta_url)
        if deducida:
            return deducida
    if empresa_fuente:
        return str(empresa_fuente)
    if resumen_modelo in _MODELOS_DESCRIPCION_EXTERNA:
        return _MODELOS_DESCRIPCION_EXTERNA[resumen_modelo]
    return "Prospección (directorio)" if tipo_objetivo == "prospeccion" else "Importación manual"


def contar_pendientes(
    conexion: sqlite3.Connection,
    filtro_sevilla: bool = False,
    filtro_remoto: bool = False,
    filtro_europa: bool = False,
    filtro_datos: bool = False,
    filtro_practicas: bool = False,
    filtro_primer_empleo: bool = False,
    filtro_sin_senior: bool = False,
    filtro_con_oferta: bool = False,
    filtro_nov_may: bool = False,
    filtro_idioma: bool = False,
    filtro_recientes: bool = False,
    dias_recientes: int = 14,
    hoy_iso: str | None = None,
) -> int:
    """Devuelve cuántas empresas quedan por clasificar según los filtros activos."""
    corte = _corte_reciente_iso(dias=dias_recientes, hoy_iso=hoy_iso)
    condiciones = construir_condiciones_triaje(
        filtro_sevilla=filtro_sevilla,
        filtro_remoto=filtro_remoto,
        filtro_europa=filtro_europa,
        filtro_datos=filtro_datos,
        filtro_practicas=filtro_practicas,
        filtro_primer_empleo=filtro_primer_empleo,
        filtro_sin_senior=filtro_sin_senior,
        filtro_con_oferta=filtro_con_oferta,
        filtro_nov_may=filtro_nov_may,
        filtro_idioma=filtro_idioma,
        filtro_recientes=filtro_recientes,
        corte_reciente_iso=corte,
    )
    subconsulta_mo = _sql_subconsulta_mejor_oferta(
        filtro_sevilla=filtro_sevilla,
        filtro_remoto=filtro_remoto,
        filtro_europa=filtro_europa,
        filtro_datos=filtro_datos,
        filtro_practicas=filtro_practicas,
        filtro_primer_empleo=filtro_primer_empleo,
        filtro_sin_senior=filtro_sin_senior,
        filtro_con_oferta=filtro_con_oferta,
        filtro_nov_may=filtro_nov_may,
        filtro_idioma=filtro_idioma,
        filtro_recientes=filtro_recientes,
        corte_reciente_iso=corte,
    )

    sql = f"""
    SELECT COUNT(*)
    FROM empresas AS e
    LEFT JOIN triaje_empresas AS te ON te.empresa_id = e.id
    LEFT JOIN resumenes_locales AS rl ON rl.empresa_id = e.id
    LEFT JOIN ({subconsulta_mo}) AS mo ON mo.empresa_id = e.id AND mo.orden = 1
    WHERE {' AND '.join(condiciones)}
    """
    fila = conexion.execute(sql).fetchone()
    return int(fila[0]) if fila else 0


def contar_pendientes_recientes(
    conexion: sqlite3.Connection,
    *,
    filtro_sevilla: bool = False,
    filtro_remoto: bool = False,
    filtro_europa: bool = False,
    filtro_datos: bool = False,
    filtro_practicas: bool = False,
    filtro_primer_empleo: bool = False,
    filtro_sin_senior: bool = False,
    filtro_con_oferta: bool = False,
    filtro_nov_may: bool = False,
    filtro_idioma: bool = False,
    dias_recientes: int = 14,
    hoy_iso: str | None = None,
) -> int:
    """Devuelve cuántas empresas pendientes tienen oferta reciente (`<= dias_recientes`)."""
    return contar_pendientes(
        conexion,
        filtro_sevilla=filtro_sevilla,
        filtro_remoto=filtro_remoto,
        filtro_europa=filtro_europa,
        filtro_datos=filtro_datos,
        filtro_practicas=filtro_practicas,
        filtro_primer_empleo=filtro_primer_empleo,
        filtro_sin_senior=filtro_sin_senior,
        filtro_con_oferta=filtro_con_oferta,
        filtro_nov_may=filtro_nov_may,
        filtro_idioma=filtro_idioma,
        filtro_recientes=True,
        dias_recientes=dias_recientes,
        hoy_iso=hoy_iso,
    )


_PRESETS_CACHE: dict[tuple[object, ...], dict[str, int]] = {}
_PRESETS_CACHE_MAX = 16


def contar_presets(
    conexion: sqlite3.Connection,
    *,
    dias_recientes: int = 14,
    hoy_iso: str | None = None,
) -> dict[str, int]:
    """Devuelve los pendientes reales para cada preset del triaje (cacheado por firma DB)."""
    corte = _corte_reciente_iso(dias=dias_recientes, hoy_iso=hoy_iso)
    firma = firma_db(conexion)
    clave_cache: tuple[object, ...] | None = (
        (firma, corte) if firma is not None else None
    )
    if clave_cache is not None:
        hit = _PRESETS_CACHE.get(clave_cache)
        if hit is not None:
            return dict(hit)
    res = {
        "primer_empleo": contar_pendientes(
            conexion,
            filtro_sevilla=True,
            filtro_remoto=True,
            filtro_datos=True,
            filtro_primer_empleo=True,
            filtro_con_oferta=True,
        ),
        "sin_senior": contar_pendientes(
            conexion,
            filtro_sevilla=True,
            filtro_remoto=True,
            filtro_datos=True,
            filtro_sin_senior=True,
            filtro_con_oferta=True,
        ),
        "recientes_14d": contar_pendientes(
            conexion,
            filtro_sevilla=True,
            filtro_remoto=True,
            filtro_datos=True,
            filtro_sin_senior=True,
            filtro_con_oferta=True,
            filtro_recientes=True,
            dias_recientes=dias_recientes,
            hoy_iso=hoy_iso,
        ),
        "prospeccion_sevilla": contar_pendientes(
            conexion,
            filtro_sevilla=True,
            filtro_datos=True,
        ),
    }
    if clave_cache is not None:
        if len(_PRESETS_CACHE) >= _PRESETS_CACHE_MAX:
            _PRESETS_CACHE.clear()
        _PRESETS_CACHE[clave_cache] = dict(res)
    return res


def contar_votadas_hoy(conexion: sqlite3.Connection, hoy_iso: str | None = None) -> int:
    """Devuelve cuántas empresas se han clasificado hoy."""
    fecha_hoy = hoy_iso or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    sql = """
    SELECT COUNT(*)
    FROM triaje_empresas
    WHERE date(fecha) = date(?)
    """
    fila = conexion.execute(sql, (fecha_hoy,)).fetchone()
    return int(fila[0]) if fila else 0


def obtener_siguiente_tarjeta(
    conexion: sqlite3.Connection,
    saltadas: Sequence[int] = (),
    filtro_sevilla: bool = False,
    filtro_remoto: bool = False,
    filtro_europa: bool = False,
    filtro_datos: bool = False,
    filtro_practicas: bool = False,
    filtro_primer_empleo: bool = False,
    filtro_sin_senior: bool = False,
    filtro_con_oferta: bool = False,
    filtro_nov_may: bool = False,
    filtro_idioma: bool = False,
    filtro_recientes: bool = False,
    dias_recientes: int = 14,
    hoy_iso: str | None = None,
    empresa_fijada: int | None = None,
) -> TarjetaTriaje | None:
    """Obtiene la siguiente empresa pendiente para mostrar en la tarjeta de triaje.

    Prioriza empresas con ofertas activas recientes que encajan con los filtros
    activos para que el triaje sea relevante y rápido. Si `empresa_fijada` está
    indicado (tras saltar o archivar una oferta concreta), mantiene esa empresa
    visible para que la persona pueda seguir valorándola o ver su siguiente oferta.
    """
    corte = _corte_reciente_iso(dias=dias_recientes, hoy_iso=hoy_iso)
    parametros: list[Any] = []
    subconsulta_mo = _sql_subconsulta_mejor_oferta(
        filtro_sevilla=filtro_sevilla,
        filtro_remoto=filtro_remoto,
        filtro_europa=filtro_europa,
        filtro_datos=filtro_datos,
        filtro_practicas=filtro_practicas,
        filtro_primer_empleo=filtro_primer_empleo,
        filtro_sin_senior=filtro_sin_senior,
        filtro_con_oferta=filtro_con_oferta,
        filtro_nov_may=filtro_nov_may,
        filtro_idioma=filtro_idioma,
        filtro_recientes=filtro_recientes,
        corte_reciente_iso=corte,
    )

    if empresa_fijada is not None:
        condiciones = [
            "e.id = ?",
            "e.descartada = 0",
            "te.empresa_id IS NULL",
        ]
        parametros.append(empresa_fijada)
    else:
        condiciones = construir_condiciones_triaje(
            filtro_sevilla=filtro_sevilla,
            filtro_remoto=filtro_remoto,
            filtro_europa=filtro_europa,
            filtro_datos=filtro_datos,
            filtro_practicas=filtro_practicas,
            filtro_primer_empleo=filtro_primer_empleo,
            filtro_sin_senior=filtro_sin_senior,
            filtro_con_oferta=filtro_con_oferta,
            filtro_nov_may=filtro_nov_may,
            filtro_idioma=filtro_idioma,
            filtro_recientes=filtro_recientes,
            corte_reciente_iso=corte,
        )

        if saltadas:
            placeholders = ",".join("?" for _ in saltadas)
            condiciones.append(f"e.id NOT IN ({placeholders})")
            parametros.extend(saltadas)

    where_sql = " AND ".join(condiciones)

    sql = f"""
    SELECT
      e.id                    AS empresa_id,
      e.nombre                AS empresa,
      e.sector                AS sector,
      e.subsector             AS subsector,
      e.web                   AS web,
      e.tipo_objetivo         AS tipo_objetivo,
      e.fuente_origen         AS empresa_fuente,
      mo.id                   AS oferta_id,
      mo.titulo               AS oferta_titulo,
      mo.modalidad            AS oferta_modalidad,
      mo.distancia_min        AS oferta_distancia_min,
      mo.ciudad               AS oferta_ciudad,
      mo.url                  AS oferta_url,
      mo.descripcion          AS oferta_descripcion,
      mo.estado               AS oferta_estado,
      mo.fuente               AS oferta_fuente,
      mo.retribucion_texto    AS oferta_retribucion,
      mo.nivel                AS oferta_nivel,
      mo.compatible_200h      AS oferta_compatible_200h,
      mo.periodo_incorporacion AS oferta_periodo,
      mo.duracion_texto       AS oferta_duracion,
      COALESCE(NULLIF(TRIM(mo.fecha_publicacion), ''), substr(mo.visto_ultima_vez, 1, 10)) AS oferta_fecha,
      rl.resumen              AS resumen_ia,
      rl.modelo               AS resumen_modelo,
      rl.linkedin             AS linkedin,
      rl.glassdoor            AS glassdoor,
      rl.empleados            AS empleados,
      rl.sedes                AS sedes_raw
    FROM empresas AS e
    LEFT JOIN triaje_empresas AS te ON te.empresa_id = e.id
    LEFT JOIN resumenes_locales AS rl ON rl.empresa_id = e.id
    LEFT JOIN ({subconsulta_mo}) AS mo ON mo.empresa_id = e.id AND mo.orden = 1
    WHERE {where_sql}
    ORDER BY
      CASE WHEN (mo.ciudad LIKE '%Sevilla%' OR rl.sedes LIKE '%Sevilla%') THEN 0 ELSE 1 END ASC,
      CASE WHEN mo.estado = 'Activa' THEN 0 ELSE 1 END ASC,
      CASE WHEN mo.nivel IN ('practicas', 'becario', 'trainee') THEN 0 WHEN mo.nivel = 'junior' THEN 1 ELSE 2 END ASC,
      CASE WHEN mo.id IS NOT NULL THEN 0 ELSE 1 END ASC,
      COALESCE(NULLIF(substr(TRIM(mo.fecha_publicacion), 1, 10), ''), substr(TRIM(mo.visto_primera_vez), 1, 10)) DESC,
      e.id ASC
    LIMIT 1
    """

    fila = conexion.execute(sql, parametros).fetchone()
    if fila is None:
        return None

    # Determinamos si la modalidad es remota (incluyendo señales explícitas sin modalidad)
    modalidad = fila["oferta_modalidad"] or ""
    ciudad_oferta_raw = fila["oferta_ciudad"] or ""
    titulo_oferta_raw = fila["oferta_titulo"] or ""
    es_remoto = (
        "remoto" in modalidad.lower()
        or "remote" in modalidad.lower()
        or (
            not modalidad.strip()
            and (
                "remote" in ciudad_oferta_raw.lower()
                or "remoto" in ciudad_oferta_raw.lower()
                or "works from home" in ciudad_oferta_raw.lower()
                or "remote" in titulo_oferta_raw.lower()
                or "remoto" in titulo_oferta_raw.lower()
            )
        )
    )

    # Distinguimos resúmenes IA (Nemotron) de descripciones importadas (SpainTechRadar / MCP)
    resumen_ia = fila["resumen_ia"]
    resumen_modelo = fila["resumen_modelo"]
    if resumen_ia:
        resumen = resumen_ia
        if resumen_modelo in _MODELOS_DESCRIPCION_EXTERNA:
            tiene_resumen_ia = False
            resumen_etiqueta = f"Sobre la empresa ({_MODELOS_DESCRIPCION_EXTERNA[resumen_modelo]})"
        else:
            tiene_resumen_ia = True
            resumen_etiqueta = "Resumen Nemotron (GPU)"
    else:
        tiene_resumen_ia = False
        resumen_etiqueta = "Sobre la empresa"
        descripcion = fila["oferta_descripcion"]
        if descripcion:
            resumen = _limpiar_texto(descripcion)
        else:
            sector_texto = fila["sector"] or "tecnología y servicios"
            resumen = f"Empresa del sector {sector_texto} registrada para seguimiento."

    # Parsear sedes
    sedes_raw = fila["sedes_raw"]
    sedes_tupla: tuple[str, ...] = ()
    if sedes_raw:
        try:
            parsed = json.loads(sedes_raw)
            if isinstance(parsed, list):
                sedes_tupla = tuple(str(s) for s in parsed)
            else:
                sedes_tupla = (str(parsed),)
        except Exception:
            sedes_tupla = tuple(s.strip() for s in sedes_raw.split(",") if s.strip())

    ciudad_oferta = fila["oferta_ciudad"] or ""
    es_sevilla = (
        "sevilla" in ciudad_oferta.lower()
        or "seville" in ciudad_oferta.lower()
        or any("sevilla" in s.lower() for s in sedes_tupla)
    )

    fuente_origen = _resolver_fuente_origen(
        oferta_fuente=fila["oferta_fuente"],
        oferta_url=fila["oferta_url"],
        empresa_fuente=fila["empresa_fuente"],
        resumen_modelo=resumen_modelo,
        tipo_objetivo=fila["tipo_objetivo"],
    )

    pendientes = contar_pendientes(
        conexion,
        filtro_sevilla=filtro_sevilla,
        filtro_remoto=filtro_remoto,
        filtro_europa=filtro_europa,
        filtro_datos=filtro_datos,
        filtro_practicas=filtro_practicas,
        filtro_primer_empleo=filtro_primer_empleo,
        filtro_sin_senior=filtro_sin_senior,
        filtro_con_oferta=filtro_con_oferta,
        filtro_nov_may=filtro_nov_may,
        filtro_idioma=filtro_idioma,
        filtro_recientes=filtro_recientes,
        dias_recientes=dias_recientes,
        hoy_iso=hoy_iso,
    )
    recientes = contar_pendientes_recientes(
        conexion,
        filtro_sevilla=filtro_sevilla,
        filtro_remoto=filtro_remoto,
        filtro_europa=filtro_europa,
        filtro_datos=filtro_datos,
        filtro_practicas=filtro_practicas,
        filtro_primer_empleo=filtro_primer_empleo,
        filtro_sin_senior=filtro_sin_senior,
        filtro_con_oferta=filtro_con_oferta,
        filtro_nov_may=filtro_nov_may,
        filtro_idioma=filtro_idioma,
        dias_recientes=dias_recientes,
        hoy_iso=hoy_iso,
    )
    votadas = contar_votadas_hoy(conexion, hoy_iso=hoy_iso)
    ofertas_activas_empresa = 0
    match_cv: MatchCV | None = None
    if fila["oferta_id"] is not None:
        fila_n = conexion.execute(
            "SELECT COUNT(*) FROM ofertas WHERE empresa_id = ? AND estado = 'Activa'"
            " AND archivada = 0"
            " AND id NOT IN (SELECT oferta_id FROM triaje_ofertas)",
            (fila["empresa_id"],),
        ).fetchone()
        ofertas_activas_empresa = int(fila_n[0]) if fila_n else 0
        try:
            match_cv = match_cv_de_ofertas(conexion, [int(fila["oferta_id"])]).get(
                int(fila["oferta_id"])
            )
        except Exception:
            match_cv = None

    return TarjetaTriaje(
        empresa_id=fila["empresa_id"],
        empresa=fila["empresa"],
        sector=fila["sector"],
        subsector=fila["subsector"],
        web=fila["web"],
        tipo_objetivo=fila["tipo_objetivo"],
        oferta_id=fila["oferta_id"],
        oferta_titulo=fila["oferta_titulo"],
        oferta_modalidad=fila["oferta_modalidad"],
        es_remoto=es_remoto,
        distancia_min=fila["oferta_distancia_min"],
        oferta_ciudad=fila["oferta_ciudad"],
        oferta_url=fila["oferta_url"],
        resumen=resumen,
        total_pendientes=pendientes,
        votadas_hoy=votadas,
        total_recientes=recientes,
        tiene_resumen_ia=tiene_resumen_ia,
        linkedin=fila["linkedin"],
        glassdoor=fila["glassdoor"],
        empleados=fila["empleados"],
        sedes=sedes_tupla,
        es_sevilla=es_sevilla,
        fuente_origen=fuente_origen,
        oferta_retribucion=fila["oferta_retribucion"],
        oferta_nivel=fila["oferta_nivel"],
        resumen_etiqueta=resumen_etiqueta,
        oferta_compatible_200h=fila["oferta_compatible_200h"],
        oferta_periodo=fila["oferta_periodo"],
        oferta_duracion=fila["oferta_duracion"],
        oferta_fecha=fila["oferta_fecha"],
        ofertas_activas_empresa=ofertas_activas_empresa,
        match_cv=match_cv,
    )


def archivar_oferta_triaje(
    conexion: sqlite3.Connection,
    oferta_id: int,
    *,
    caducada: bool = True,
    ahora_iso: str | None = None,
) -> bool:
    """Marca una oferta como cerrada/archivada desde el triaje para que no vuelva a salir."""
    momento = datetime.fromisoformat(ahora_iso) if ahora_iso else None
    return marcar_oferta_archivada(
        conexion,
        oferta_id,
        archivada=True,
        caducada=caducada,
        ahora=momento,
    )


def saltar_oferta(
    conexion: sqlite3.Connection,
    oferta_id: int,
    ahora_iso: str | None = None,
    voto: str = "saltar",
) -> bool:
    """Descarta/salta solo una oferta concreta en triaje sin descartar la empresa.

    La oferta queda registrada en `triaje_ofertas` para no volver a proponerse
    en la tarjeta de la empresa, permitiendo ver otra oferta de la misma empresa
    o valorar la empresa igualmente para prospección.
    """
    voto_limpio = (voto or "saltar").strip().lower()
    if voto_limpio not in ("saltar", "dislike"):
        raise ValueError(f"Voto de oferta inválido: '{voto}'")
    ahora = ahora_iso or datetime.now(timezone.utc).isoformat()
    with conexion:
        conexion.execute(
            """
            INSERT INTO triaje_ofertas (oferta_id, voto, fecha)
            VALUES (?, ?, ?)
            ON CONFLICT(oferta_id) DO UPDATE SET
              voto = excluded.voto,
              fecha = excluded.fecha
            """,
            (oferta_id, voto_limpio, ahora),
        )
    return True


def descartar_oferta_y_gustar_empresa(
    conexion: sqlite3.Connection,
    empresa_id: int,
    oferta_id: int | None,
    ahora_iso: str | None = None,
) -> bool:
    """Descarta la oferta actual pero marca interés (`like`) en la empresa."""
    ahora = ahora_iso or datetime.now(timezone.utc).isoformat()
    if oferta_id is not None:
        saltar_oferta(conexion, oferta_id, ahora_iso=ahora, voto="dislike")
    return registrar_voto(
        conexion,
        empresa_id,
        "like",
        notas="Oferta descartada; empresa interesante",
        ahora_iso=ahora,
    )


def registrar_voto(
    conexion: sqlite3.Connection,
    empresa_id: int,
    voto: str,
    notas: str | None = None,
    ahora_iso: str | None = None,
) -> bool:
    """Registra la decisión manual tomada para una empresa.

    Sincroniza con la tabla `empresas`:
    - 'dislike': `descartada = 1`, `motivo_descarte = 'Descarte en triaje'`
    - 'superlike': `favorita = 1`, `descartada = 0`
    - 'like': `descartada = 0`
    - 'saltar': no persiste voto (la deja pendiente para más adelante)
    """
    voto_limpio = (voto or "").strip().lower()
    if voto_limpio not in VOTOS_VALIDOS:
        raise ValueError(f"Voto inválido: '{voto}'. Válidos: {VOTOS_VALIDOS}")

    if voto_limpio == "saltar":
        return True

    ahora = ahora_iso or datetime.now(timezone.utc).isoformat()

    with conexion:
        # Guardamos en la tabla de triaje
        conexion.execute(
            """
            INSERT INTO triaje_empresas (empresa_id, voto, fecha, notas)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(empresa_id) DO UPDATE SET
              voto = excluded.voto,
              fecha = excluded.fecha,
              notas = excluded.notas
            """,
            (empresa_id, voto_limpio, ahora, notas),
        )

        # Sincronizamos con la tabla empresas
        if voto_limpio == "dislike":
            conexion.execute(
                """
                UPDATE empresas
                SET descartada = 1, motivo_descarte = 'Descarte en modo triaje'
                WHERE id = ?
                """,
                (empresa_id,),
            )
        elif voto_limpio == "superlike":
            conexion.execute(
                """
                UPDATE empresas
                SET favorita = 1, descartada = 0, motivo_descarte = NULL
                WHERE id = ?
                """,
                (empresa_id,),
            )
        elif voto_limpio == "like":
            conexion.execute(
                """
                UPDATE empresas
                SET descartada = 0, motivo_descarte = NULL
                WHERE id = ?
                """,
                (empresa_id,),
            )

    return True


def deshacer_ultimo_voto(conexion: sqlite3.Connection) -> int | None:
    """Deshace el último voto de triaje registrado.

    Devuelve el id de la empresa restaurada, o None si no hay votos.
    """
    fila = conexion.execute(
        "SELECT empresa_id, voto, fecha FROM triaje_empresas ORDER BY fecha DESC, empresa_id DESC LIMIT 1"
    ).fetchone()
    if fila is None:
        return None

    empresa_id = int(fila["empresa_id"])
    voto_anterior = fila["voto"]
    fecha_anterior = fila["fecha"]

    with conexion:
        conexion.execute(
            "DELETE FROM triaje_empresas WHERE empresa_id = ?", (empresa_id,)
        )
        conexion.execute(
            "DELETE FROM triaje_ofertas WHERE voto = 'dislike' AND fecha = ?",
            (fecha_anterior,),
        )
        if voto_anterior == "dislike":
            conexion.execute(
                "UPDATE empresas SET descartada = 0, motivo_descarte = NULL WHERE id = ?",
                (empresa_id,),
            )
        elif voto_anterior == "superlike":
            conexion.execute(
                "UPDATE empresas SET favorita = 0 WHERE id = ?",
                (empresa_id,),
            )

    return empresa_id
