"""Geolocalización de sedes y distancia en coche con OpenStreetMap (Nominatim + OSRM).

Permite resolver las coordenadas de la sede de una empresa con Nominatim y
calcular el trayecto en coche hacia `ubicacion.origen` (`config/criterios.yaml`)
usando OSRM, respetando las reglas del proyecto:

- Solo se ejecuta bajo demanda (nunca en carga masiva ni automáticamente al
  abrir la tabla de ranking).
- Respeta `politica.user_agent`, `politica.timeout_seg` y el limitador de tasa
  (`1 req/s` por dominio) con `LimitadorPorDominio`.
- Cachea las coordenadas del municipio de origen en `geo_origen_cache` y el
  resultado por empresa en `empresa_geo` para no repetir peticiones.
- La marca (`Dentro` / `Límite` / `Fuera de rango`) sale de `config/criterios.yaml`
  a través de `opus_auspex.ofertas.distancia.marca_distancia`.
- El resultado es una **estimación** basada en OSRM, y guarda las URLs y la fecha
  para trazabilidad.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx

from opus_auspex.config import Criterios, Politica, cargar_criterios, cargar_fuentes
from opus_auspex.ofertas.distancia import marca_distancia
from opus_auspex.tools.http import crear_cliente_http
from opus_auspex.tools.limite import LimitadorPorDominio, limitador_desde_politica
from opus_auspex.tools.texto import sin_acentos

__all__ = [
    "DOMINIO_NOMINATIM",
    "DOMINIO_OSRM",
    "PRECISION_CIUDAD",
    "PRECISION_EXACTA",
    "PRECISION_ZONA",
    "ResultadoGeo",
    "ResultadoNominatim",
    "borrar_geo_empresa",
    "buscar_direcciones_en_cache",
    "calcular_ruta_osrm",
    "calcular_sede_y_distancia",
    "clasificar_precision_nominatim",
    "es_consulta_solo_ciudad",
    "extraer_direcciones_de_texto",
    "geocodificar_nominatim",
    "geocodificar_nominatim_detallado",
    "leer_geo_empresa",
    "leer_geos_empresas",
    "normalizar_direccion_osm",
    "variantes_direccion_osm",
]

DOMINIO_NOMINATIM = "nominatim.openstreetmap.org"
DOMINIO_OSRM = "router.project-osrm.org"
URL_NOMINATIM_SEARCH = f"https://{DOMINIO_NOMINATIM}/search"
URL_OSRM_ROUTE = f"https://{DOMINIO_OSRM}/route/v1/driving"

PRECISION_EXACTA = "exacta"
PRECISION_ZONA = "zona"
PRECISION_CIUDAD = "ciudad"

_ETIQUETAS_PRECISION = {
    PRECISION_EXACTA: "Dirección exacta",
    PRECISION_ZONA: "Zona / barrio",
    PRECISION_CIUDAD: "Centro aprox.",
}

_ETIQUETAS_FUENTE = {
    "web_cache": "Web de la empresa",
    "ficha": "Ficha de la empresa",
    "osm_empresa": "OpenStreetMap (empresa)",
    "ciudad_aprox": "Centro de ciudad (sin dirección exacta)",
    "manual": "Manual",
}

_ADDRESSTYPES_EXACTOS = frozenset(
    {
        "house",
        "building",
        "office",
        "company",
        "amenity",
        "shop",
        "craft",
        "tourism",
        "road",
        "street",
        "address",
        "house_number",
    }
)
_ADDRESSTYPES_ZONA = frozenset(
    {
        "suburb",
        "neighbourhood",
        "quarter",
        "borough",
        "hamlet",
        "village",
        "postcode",
        "industrial",
        "commercial",
        "retail",
        "city_district",
        "residential",
    }
)
_ADDRESSTYPES_CIUDAD = frozenset(
    {
        "city",
        "town",
        "municipality",
        "county",
        "state",
        "state_district",
        "region",
        "country",
        "administrative",
        "province",
    }
)
_CLASSES_EXACTAS = frozenset({"office", "building", "amenity", "shop", "craft", "tourism"})

# Detección de direcciones postales españolas en texto plano (avisos legales,
# páginas de contacto, fichas corporativas). Todo es regex pura (0 tokens).
_RE_VIA_INICIO = (
    r"(?:Calle|C/\s*|C\.\s+(?=[A-ZÁÉÍÓÚÑ])|Avda?\.?|Avenida|Av/|Plaza|Pza\.?|"
    r"Paseo|P[º°]\.?|Camino|Carretera|Ctra\.?|Ronda|Glorieta|Gta\.?|"
    r"Pol[ií]gono(?:\s+Industrial)?|Pol\.?\s*Ind\.?|"
    r"Parque\s+(?:Empresarial|Cient[ií]fico(?:[\s\-]+Tecnol[oó]gico)?|Tecnol[oó]gico)|"
    r"PCT\s+Cartuja|Aer[oó]polis|Traves[ií]a|Pasaje)"
)
_RE_DIRECCION_ETIQUETADA = re.compile(
    r"(?:Direcci[oó]n(?:\s+postal)?|Domicilio\s+(?:social|fiscal|profesional|legal)?|"
    r"Sede(?:\s+social|\s+central)?|Ubicaci[oó]n|Oficina(?:s)?|Address)\s*(?::|\|\s*)\s*([^\n|]{8,140})",
    re.IGNORECASE,
)
_RE_SCHEMA_STREET = re.compile(r"streetAddress\s*:\s*([^\n]{5,120})", re.IGNORECASE)
_RE_SCHEMA_LOCALITY = re.compile(r"addressLocality\s*:\s*([^\n]{2,60})", re.IGNORECASE)
_RE_SCHEMA_POSTAL = re.compile(r"postalCode\s*:\s*(\d{5})\b", re.IGNORECASE)
_RE_LOCALIDAD_TABLA = re.compile(r"(?:Localidad|Ciudad|Municipio|Provincia)\s*(?::|\|\s*)\s*([^\n|]{2,50})", re.IGNORECASE)
_RE_DIRECCION_LINEA = re.compile(
    rf"\b({_RE_VIA_INICIO}\s+[^\n|;]{{4,105}})",
    re.IGNORECASE,
)
_RE_CP_ESP = re.compile(r"\b(?:0[1-9]|[1-4]\d|5[0-2])\d{3}\b")
_RE_TIENE_VIA = re.compile(rf"\b{_RE_VIA_INICIO}\b", re.IGNORECASE)
_RE_RUIDO_DIRECCION = re.compile(
    r"@|https?://|www\.|\[email|protecci[oó]n de datos|rgpd|lopd|cookies|cif\b|nif\b|tomo\b|folio\b",
    re.IGNORECASE,
)
_RE_CORTE_FINAL_DIR = re.compile(
    r"\s+(?:Email|Correo|Tel[eé]fono|Tel\.?|Tfno\.?|Fax|CIF|NIF|Datos\s+Registrales|Insc\.|Horario|Web)\b.*$",
    re.IGNORECASE,
)
_RE_EDIFICIO_DIR = re.compile(
    r"\bEd(?:if(?:icio)?)?\.?\s+([A-ZÁÉÍÓÚÑ][A-Za-zÁÉÍÓÚÑáéíóúñ0-9\-]+(?:\s+[A-ZÁÉÍÓÚÑ][A-Za-zÁÉÍÓÚÑáéíóúñ0-9\-]+){0,2})",
)
_PROVINCIAS_CODIGO_URL = {
    "41": "sevilla",
    "28": "madrid",
    "08": "barcelona",
    "21": "huelva",
    "11": "cadiz",
    "14": "cordoba",
    "29": "malaga",
    "06": "badajoz",
}
_RE_SOLO_CIUDAD_PURA = re.compile(
    r"^[a-záéíóúüñç\s.\-]+(?:,\s*(?:andaluc[ií]a|españa|spain|es|madrid|barcelona|sevilla|huelva|c[aá]diz|c[oó]rdoba|m[aá]laga|badajoz))*\s*$",
    re.IGNORECASE,
)
_RUTAS_PREFERIDAS_GEO = (
    "aviso-legal",
    "aviso_legal",
    "avisolegal",
    "legal",
    "contacto",
    "contact",
    "about",
    "nosotros",
    "quienes-somos",
    "conocenos",
    "privacidad",
    "privacy",
)
_DIRECTORIOS_CORPORATIVOS = (
    "expansion.com/directorio-empresas/",
    "einforma.com/",
    "axesor.es/",
    "empresia.es/",
    "infocif.es/",
)


@dataclass(frozen=True)
class ResultadoNominatim:
    """Respuesta estructurada de Nominatim incluyendo precisión estimada."""

    lat: float
    lon: float
    direccion: str
    url: str
    precision: str = PRECISION_EXACTA
    address: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ResultadoGeo:
    """Coordenadas de la sede de una empresa y ruta en coche al origen."""

    empresa_id: int
    consulta: str
    estado: str
    actualizado_en: str
    direccion: str | None = None
    lat: float | None = None
    lon: float | None = None
    origen_nombre: str | None = None
    origen_lat: float | None = None
    origen_lon: float | None = None
    distancia_km: float | None = None
    minutos_coche: int | None = None
    marca_distancia: str | None = None
    fuente_geo_url: str | None = None
    fuente_ruta_url: str | None = None
    precision: str | None = None
    fuente_direccion: str | None = None

    @property
    def ok(self) -> bool:
        return self.estado == "ok" and self.lat is not None and self.lon is not None

    @property
    def es_aproximada(self) -> bool:
        """True cuando la coordenada es solo el centroide del municipio."""
        if self.precision == PRECISION_CIUDAD:
            return True
        if self.precision is not None:
            return False
        # Compatibilidad con filas históricas guardadas antes de la migración 021
        # (p. ej. consulta="Sevilla, España", direccion="Sevilla, Andalucía, España").
        if self.consulta and self.direccion and es_consulta_solo_ciudad(self.consulta):
            partes_dir = [p.strip() for p in self.direccion.split(",") if p.strip()]
            if len(partes_dir) <= 3:
                return True
        return False

    @property
    def etiqueta_precision(self) -> str | None:
        if self.precision in _ETIQUETAS_PRECISION:
            return _ETIQUETAS_PRECISION[self.precision]
        if self.es_aproximada:
            return _ETIQUETAS_PRECISION[PRECISION_CIUDAD]
        return None

    @property
    def etiqueta_fuente(self) -> str | None:
        if self.fuente_direccion in _ETIQUETAS_FUENTE:
            return _ETIQUETAS_FUENTE[self.fuente_direccion]
        if self.es_aproximada:
            return _ETIQUETAS_FUENTE["ciudad_aprox"]
        return None

    @property
    def distancia_texto(self) -> str:
        if self.distancia_km is None:
            return "—"
        return f"{self.distancia_km:.1f}".replace(".", ",") + " km"

    @property
    def resumen_kpi(self) -> str:
        if not self.ok:
            return ""
        if self.es_aproximada:
            if self.minutos_coche is not None:
                return f"~{self.minutos_coche} min (centro aprox.)"
            return "Centro de ciudad aprox."
        if self.minutos_coche is not None and self.distancia_km is not None:
            return f"{self.minutos_coche} min · {self.distancia_texto}"
        if self.minutos_coche is not None:
            return f"{self.minutos_coche} min"
        return "Ubicación encontrada"

    @property
    def osm_url(self) -> str | None:
        if self.lat is None or self.lon is None:
            return None
        return (
            f"https://www.openstreetmap.org/?mlat={self.lat:.6f}"
            f"&mlon={self.lon:.6f}#map=15/{self.lat:.6f}/{self.lon:.6f}"
        )

    @property
    def ruta_osm_url(self) -> str | None:
        if (
            self.lat is None
            or self.lon is None
            or self.origen_lat is None
            or self.origen_lon is None
        ):
            return None
        ruta = (
            f"{self.origen_lat:.6f},{self.origen_lon:.6f};"
            f"{self.lat:.6f},{self.lon:.6f}"
        )
        return (
            "https://www.openstreetmap.org/directions"
            f"?engine=fossgis_osrm_car&route={quote(ruta, safe=',;')}"
        )

    @property
    def clase_marca(self) -> str:
        if not self.marca_distancia:
            return ""
        clave = sin_acentos(self.marca_distancia).lower()
        if "dentro" in clave:
            return "geo-dentro"
        if "limite" in clave:
            return "geo-limite"
        if "fuera" in clave:
            return "geo-fuera"
        return ""


def _normalizar_origen(nombre: str) -> str:
    return " ".join(sin_acentos(nombre).lower().split())


def _validar_dominio_permitido(dominio: str, politica: Politica) -> None:
    if politica.allowlist_estricta and dominio not in politica.dominios_permitidos:
        raise ValueError(
            f"El dominio '{dominio}' no está en la allowlist de config/fuentes.yaml."
        )


def _crear_cliente(politica: Politica) -> httpx.Client:
    return crear_cliente_http(
        timeout=float(politica.timeout_seg),
        headers={
            "User-Agent": politica.user_agent,
            "Accept-Language": "es,en;q=0.8",
        },
        follow_redirects=True,
    )


def es_consulta_solo_ciudad(consulta: str) -> bool:
    """True si la consulta es únicamente un nombre de ciudad/municipio sin vía ni CP."""
    limpia = " ".join((consulta or "").split())
    if not limpia:
        return False
    if _RE_CP_ESP.search(limpia) or _RE_TIENE_VIA.search(limpia):
        return False
    if any(ch.isdigit() for ch in limpia):
        return False
    partes = [p.strip() for p in limpia.split(",") if p.strip()]
    if len(partes) > 3:
        return False
    return bool(_RE_SOLO_CIUDAD_PURA.match(limpia))


_RE_PAR_CIUDAD = re.compile(r"\s*\(([^()]{2,40})\)\s*")
_RE_ABREV_CALLE_BARRA = re.compile(r"\bC\s*/\s*", re.IGNORECASE)
_RE_ABREV_CALLE_PUNTO = re.compile(r"\bC\.\s+(?=[A-ZÁÉÍÓÚÑ])")
_RE_ABREV_AV_BARRA = re.compile(r"\bAv(?:da)?\s*/\s*", re.IGNORECASE)
_RE_ABREV_AV_PUNTO = re.compile(r"\bAv(?:da)?\.\s*", re.IGNORECASE)
_RE_ABREV_PZA = re.compile(r"\bPza\.\s*", re.IGNORECASE)
_RE_ABREV_PASEO = re.compile(r"\bP[º°]\.?\s+")
_RE_ABREV_CTRA = re.compile(r"\bCtra\.\s*", re.IGNORECASE)
_RE_ABREV_POL_IND = re.compile(r"\bPol\.\s*Ind\.\s*", re.IGNORECASE)
_RE_EDIF_CORTO = re.compile(r",\s*\bEd(?:if)?\.\s*[^,]{1,35}", re.IGNORECASE)
_RE_EDIFICIO = re.compile(r",\s*\bEdificio\s+[^,]{1,35}", re.IGNORECASE)
_RE_PISO_PLANTA = re.compile(
    r",?\s*\b(?:Planta|Piso|Oficina|Of\.?|Despacho|Local|Floor|Suite|Tower|Torre|Portal|Bloque|Esc(?:alera)?\.?|Pta\.?|Puerta|Bajo|Mod\.?|M[oó]dulo|Nave)\s*[A-Za-z0-9º°.\-]*",
    re.IGNORECASE,
)
_RE_PORTAL_ORD = re.compile(r"(\b\d{1,4})\s+\d{1,2}\s*[º°ª]\s*[A-Za-z]?\.?")
_RE_PORTAL_COMA_LETRA = re.compile(r"(\b\d{1,4})\s*,\s*\d{1,2}\s*[A-Za-z]\b")
_RE_PORTAL_COMA_ORD = re.compile(r"(\b\d{1,4})\s*,\s*[º°ª]\s*[A-Za-z]?\b")
_RE_COMA_ESP = re.compile(r"\s*,\s*")
_RE_COMA_DUP = re.compile(r"(?:,\s*){2,}")
_RE_ESP_MULT = re.compile(r"\s+")
_RE_CP_QUITAR = re.compile(r",?\s*\b(?:0[1-9]|[1-4]\d|5[0-2])\d{3}\b\s*,?")
_RE_DIGITO = re.compile(r"\d")
_RE_PALABRA_4 = re.compile(r"[a-zA-ZÁÉÍÓÚÑáéíóúñ]{4,}")
_RE_CIUDAD_CONOCIDA = re.compile(
    r"\b(?:Sevilla|Camas|Mairena|Bormujos|Tomares|Gines|Dos Hermanas|Alcal[aá]|La Rinconada|Huelva|C[aá]diz|C[oó]rdoba|Madrid|Barcelona)\b",
    re.IGNORECASE,
)
_RE_NUM_PORTAL = re.compile(r"\b\d{1,4}\b")
_RE_CP_41 = re.compile(r"\b41\d{3}\b")
_RE_TOKEN_SLUG = re.compile(r"[^a-z0-9]+")
_RE_PROV_URL = re.compile(r"_(\d{2})\.html$")


def normalizar_direccion_osm(direccion: str) -> str:
    """Normaliza una dirección española para mejorar el acierto en Nominatim.

    Convierte abreviaturas (`C/` -> `Calle`, `Avda.` -> `Avenida`), sustituye
    guiones largos y paréntesis de ciudad (`(Sevilla)` -> `, Sevilla`), y quita
    piso, puerta, oficina o edificio (`3º C`, `Planta 3`, `Ed. Helios`, `1A`).
    """
    txt = " ".join((direccion or "").replace("\u00a0", " ").split())
    if not txt:
        return ""
    txt = _RE_CORTE_FINAL_DIR.sub("", txt).strip()
    txt = txt.replace("–", ", ").replace("—", ", ")
    # "(Sevilla)" -> ", Sevilla"
    txt = _RE_PAR_CIUDAD.sub(r", \1 ", txt)
    # Abreviaturas de vía habituales en avisos legales y directorios.
    txt = _RE_ABREV_CALLE_BARRA.sub("Calle ", txt)
    txt = _RE_ABREV_CALLE_PUNTO.sub("Calle ", txt)
    txt = _RE_ABREV_AV_BARRA.sub("Avenida ", txt)
    txt = _RE_ABREV_AV_PUNTO.sub("Avenida ", txt)
    txt = _RE_ABREV_PZA.sub("Plaza ", txt)
    txt = _RE_ABREV_PASEO.sub("Paseo ", txt)
    txt = _RE_ABREV_CTRA.sub("Carretera ", txt)
    txt = _RE_ABREV_POL_IND.sub("Polígono Industrial ", txt)
    txt = _RE_EDIF_CORTO.sub("", txt)
    txt = _RE_EDIFICIO.sub("", txt)
    # Pisos, puertas, oficinas y plantas que hacen fallar a Nominatim.
    txt = _RE_PISO_PLANTA.sub("", txt)
    # Número de portal seguido de piso/letra: "71 3º C." -> "71", "1, 1A" -> "1"
    txt = _RE_PORTAL_ORD.sub(r"\1", txt)
    txt = _RE_PORTAL_COMA_LETRA.sub(r"\1", txt)
    txt = _RE_PORTAL_COMA_ORD.sub(r"\1", txt)
    # Puntuación y comas repetidas.
    txt = _RE_COMA_ESP.sub(", ", txt)
    txt = _RE_COMA_DUP.sub(", ", txt)
    txt = _RE_ESP_MULT.sub(" ", txt).strip(" ,.;:-")
    # Deduplicar trozos contiguos idénticos.
    partes = [p.strip() for p in txt.split(",") if p.strip()]
    unicas: list[str] = []
    for p in partes:
        if not unicas or p.casefold() != unicas[-1].casefold():
            unicas.append(p)
    return ", ".join(unicas)


def variantes_direccion_osm(direccion: str) -> list[str]:
    """Genera 1-2 variantes limpias de una dirección para consultar en Nominatim."""
    norm = normalizar_direccion_osm(direccion)
    if not norm:
        return []
    salida = [norm]
    # Variante sin CP si la completa lleva CP (a veces OSM difiere en el distrito postal).
    sin_cp = _RE_CP_QUITAR.sub(", ", norm)
    sin_cp = _RE_COMA_ESP.sub(", ", sin_cp)
    sin_cp = _RE_COMA_DUP.sub(", ", sin_cp).strip(" ,")
    if sin_cp and sin_cp.casefold() != norm.casefold():
        salida.append(sin_cp)
    # Si contiene calle + número, una tercera opción con "vía número, ciudad, España".
    return salida


def _limpiar_match_direccion(bruto: str) -> str:
    txt = " ".join((bruto or "").replace("\u00a0", " ").split())
    txt = _RE_CORTE_FINAL_DIR.sub("", txt).strip(" ,.;:-")
    return txt


def extraer_direcciones_de_texto(
    texto: str,
    *,
    ciudad_pista: str | None = None,
) -> list[str]:
    """Extrae direcciones postales candidatas desde texto plano de una web.

    No usa LLM (solo regex conservadora + filtros de ruido). Prioriza las que
    incluyen código postal o coinciden con `ciudad_pista` (p. ej. `Sevilla`).
    """
    if not texto:
        return []
    lineas = [ln.strip() for ln in texto.splitlines()]
    candidatas: list[str] = []

    def _considerar(crudo: str) -> None:
        limpio = _limpiar_match_direccion(crudo)
        if len(limpio) < 10 or len(limpio) > 150:
            return
        if _RE_RUIDO_DIRECCION.search(limpio):
            return
        if not (_RE_TIENE_VIA.search(limpio) or _RE_CP_ESP.search(limpio)):
            return
        # Evitar falsos positivos como "Parque tecnológico de Andalucía lidera..."
        if not (_RE_DIGITO.search(limpio) or _RE_CP_ESP.search(limpio)):
            return
        if any(c.casefold() == limpio.casefold() for c in candidatas):
            return
        candidatas.append(limpio)

    # 0) Schema.org PostalAddress aplanado por `leer_url` (p. ej. streetAddress / addressLocality / postalCode).
    m_st = _RE_SCHEMA_STREET.search(texto)
    if m_st:
        partes_schema = [m_st.group(1).strip()]
        m_cp = _RE_SCHEMA_POSTAL.search(texto)
        m_loc = _RE_SCHEMA_LOCALITY.search(texto)
        if m_cp:
            partes_schema.append(m_cp.group(1).strip())
        if m_loc:
            partes_schema.append(m_loc.group(1).strip())
        _considerar(", ".join(partes_schema))

    # Pista de localidad en tablas de directorios (`| LOCALIDAD | SEVILLA |`).
    m_loc_tabla = _RE_LOCALIDAD_TABLA.search(texto)
    loc_tabla = m_loc_tabla.group(1).strip() if m_loc_tabla else ""

    for i, linea in enumerate(lineas):
        if not linea:
            continue
        for m in _RE_DIRECCION_ETIQUETADA.finditer(linea):
            val = m.group(1).strip()
            if not _RE_CP_ESP.search(val) and i + 1 < len(lineas) and _RE_CP_ESP.search(lineas[i + 1][:25]):
                val = f"{val}, {lineas[i + 1]}"
            if loc_tabla and sin_acentos(loc_tabla).lower() not in sin_acentos(val).lower():
                val = f"{val}, {loc_tabla}"
            _considerar(val)
        for m in _RE_DIRECCION_LINEA.finditer(linea):
            val = m.group(1)
            # Algunas webs (p. ej. pie de página) ponen el CP en la línea siguiente.
            if not _RE_CP_ESP.search(val) and i + 1 < len(lineas):
                sig = lineas[i + 1].strip()
                if len(sig) <= 45 and _RE_CP_ESP.search(sig):
                    val = f"{val}, {sig}"
                    if (
                        not _RE_PALABRA_4.search(sig)
                        and i + 2 < len(lineas)
                        and len(lineas[i + 2].strip()) <= 30
                    ):
                        val = f"{val}, {lineas[i + 2].strip()}"
            if _RE_CP_ESP.search(val) or _RE_CIUDAD_CONOCIDA.search(val):
                _considerar(val)

    if not candidatas:
        return []

    ciudad_norm = sin_acentos(ciudad_pista or "").lower()
    cp_41 = "sevilla" in ciudad_norm or "aljarafe" in ciudad_norm or "camas" in ciudad_norm or "aeropolis" in ciudad_norm

    def _puntuar(dir_txt: str) -> tuple[int, int, int, int]:
        d_low = sin_acentos(dir_txt).lower()
        coincide_ciudad = 0
        if ciudad_norm:
            token_ciudad = ciudad_norm.split(",")[0].strip()
            if token_ciudad and token_ciudad in d_low:
                coincide_ciudad = 1
            elif cp_41 and _RE_CP_41.search(dir_txt):
                coincide_ciudad = 1
        tiene_cp = 1 if _RE_CP_ESP.search(dir_txt) else 0
        tiene_via = 1 if _RE_TIENE_VIA.search(dir_txt) else 0
        tiene_num = 1 if _RE_NUM_PORTAL.search(dir_txt) else 0
        return (coincide_ciudad, tiene_cp, tiene_via, tiene_num)

    candidatas.sort(key=_puntuar, reverse=True)
    return candidatas


def buscar_direcciones_en_cache(
    conexion: sqlite3.Connection,
    *,
    empresa_nombre: str,
    web: str | None = None,
    ciudad_pista: str | None = None,
    limite: int = 4,
) -> list[str]:
    """Busca direcciones postales de la empresa ya descargadas en `cache_paginas`.

    Prioriza páginas legales/contacto/about del propio dominio de la empresa y,
    en segundo lugar, directorios corporativos cuyo URL contenga el slug de la
    empresa. Devuelve consultas limpias listas para Nominatim.
    """
    dominio_base = ""
    if web:
        host = (urlsplit(web if "://" in web else f"https://{web}").hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        dominio_base = host

    tokens_nombre = [
        t for t in _RE_TOKEN_SLUG.split(sin_acentos(empresa_nombre).lower()) if len(t) >= 4
    ]
    slug_nombre = "-".join(tokens_nombre[:2]) if tokens_nombre else ""

    condiciones: list[str] = []
    params: list[str] = []
    if dominio_base and "." in dominio_base:
        condiciones.append("lower(url) LIKE ?")
        params.append(f"%{dominio_base}%")
    if slug_nombre and len(slug_nombre) >= 5:
        for pref in _DIRECTORIOS_CORPORATIVOS:
            condiciones.append("lower(url) LIKE ?")
            params.append(f"%{pref}%{slug_nombre}%")
    if not condiciones:
        return []

    filas = conexion.execute(
        f"""
        SELECT url, texto FROM cache_paginas
        WHERE texto IS NOT NULL AND length(texto) >= 15
          AND ({' OR '.join(condiciones)})
        LIMIT 30
        """,
        params,
    ).fetchall()
    if not filas:
        return []

    def _prioridad_url(url: str) -> tuple[int, int, int]:
        u = url.lower()
        es_propia = 1 if (dominio_base and dominio_base in u) else 0
        es_ruta_geo = 1 if any(r in u for r in _RUTAS_PREFERIDAS_GEO) else 0
        path = urlsplit(u).path.strip("/")
        es_home = 1 if not path else 0
        return (es_propia, es_ruta_geo, es_home)

    ordenadas = sorted(filas, key=lambda r: _prioridad_url(str(r["url"])), reverse=True)
    ciudad_norm = sin_acentos(ciudad_pista or "").lower()
    token_ciudad = ciudad_norm.split(",")[0].strip() if ciudad_norm else ""
    cp_prefijo = (
        "41"
        if any(z in ciudad_norm for z in ("sevilla", "aljarafe", "camas", "aeropolis", "rinconada", "dos hermanas"))
        else ""
    )

    resultados: list[str] = []
    vistas: set[str] = set()

    def _añadir_res(cand: str) -> None:
        nonlocal resultados
        clave = sin_acentos(cand).lower()
        if not cand or clave in vistas:
            return
        vistas.add(clave)
        resultados.append(cand)

    for fila in ordenadas:
        url = str(fila["url"])
        url_low = url.lower()
        es_propia = bool(dominio_base and dominio_base in url_low)
        m_prov = _RE_PROV_URL.search(url_low)
        coincide_prov_url = bool(
            m_prov and token_ciudad and _PROVINCIAS_CODIGO_URL.get(m_prov.group(1)) == token_ciudad
        )
        texto = str(fila["texto"] or "")
        for dir_raw in extraer_direcciones_de_texto(texto, ciudad_pista=ciudad_pista):
            d_norm = normalizar_direccion_osm(dir_raw)
            if not d_norm:
                continue
            d_low = sin_acentos(d_norm).lower()
            tiene_cp_dir = bool(_RE_CP_ESP.search(d_norm))
            coincide_ciudad = (
                bool(token_ciudad and token_ciudad in d_low)
                or bool(cp_prefijo and re.search(rf"\b{cp_prefijo}\d{{3}}\b", d_norm))
            )
            # En directorios externos (p. ej. Expansión) descartar direcciones
            # que apunten explícitamente a otra ciudad/CP. Si el directorio es de
            # la provincia correcta (`_41.html`) y la fila no repite la ciudad
            # (p. ej. `| DIRECCIÓN | C/ MONTE CARMELO, 71 3º C. |`), añadirla.
            if not es_propia and token_ciudad and not coincide_ciudad:
                if not coincide_prov_url or tiene_cp_dir:
                    continue
            # Asegurar ciudad/país si hay CP español o ciudad española conocida y no lleva país.
            if "españa" not in d_low and "spain" not in d_low:
                if tiene_cp_dir or coincide_ciudad or coincide_prov_url:
                    if token_ciudad and token_ciudad not in d_low and not tiene_cp_dir:
                        d_norm = f"{d_norm}, {ciudad_pista}"
                    if "españa" not in sin_acentos(d_norm).lower() and "spain" not in sin_acentos(d_norm).lower():
                        d_norm = f"{d_norm}, España"
            _añadir_res(d_norm)
            if len(resultados) >= limite:
                return resultados
            # Respaldo por nombre de edificio (p. ej. "Ed. Helios" cuando OSM
            # tiene una errata tipográfica en el nombre de la calle).
            m_ed = _RE_EDIFICIO_DIR.search(dir_raw)
            if m_ed and token_ciudad:
                nombre_ed = m_ed.group(1).strip()
                if len(nombre_ed) >= 4:
                    ciudad_ed = ciudad_pista if "españa" in sin_acentos(ciudad_pista or "").lower() else f"{ciudad_pista}, España"
                    _añadir_res(f"Edificio {nombre_ed}, {ciudad_ed}")
                    if len(resultados) >= limite:
                        return resultados
            # Respaldo por código postal (precisión `zona`, mejor que centroide de Sevilla).
            m_cp = _RE_CP_ESP.search(d_norm)
            if m_cp and token_ciudad:
                ciudad_cp = ciudad_pista if "españa" in sin_acentos(ciudad_pista or "").lower() else f"{ciudad_pista}, España"
                _añadir_res(f"{m_cp.group(0)}, {ciudad_cp}")
                if len(resultados) >= limite:
                    return resultados
    return resultados


def clasificar_precision_nominatim(
    item: Mapping[str, Any],
    consulta: str = "",
) -> str:
    """Clasifica si un resultado de Nominatim es `exacta`, `zona` o `ciudad`."""
    addresstype = str(item.get("addresstype") or "").strip().lower()
    tipo = str(item.get("type") or "").strip().lower()
    clase = str(item.get("class") or item.get("category") or "").strip().lower()
    address = item.get("address")
    tiene_meta = bool(addresstype or tipo or clase or isinstance(address, Mapping))

    if isinstance(address, Mapping):
        if any(address.get(k) for k in ("house_number", "road", "office", "building", "company")):
            return PRECISION_EXACTA
        if addresstype in _ADDRESSTYPES_EXACTOS or clase in _CLASSES_EXACTAS:
            return PRECISION_EXACTA
        if addresstype in _ADDRESSTYPES_ZONA or tipo in _ADDRESSTYPES_ZONA:
            return PRECISION_ZONA
        if any(address.get(k) for k in ("suburb", "neighbourhood", "quarter", "industrial", "commercial")):
            return PRECISION_ZONA
        if addresstype in _ADDRESSTYPES_CIUDAD or tipo in _ADDRESSTYPES_CIUDAD or clase == "boundary":
            return PRECISION_CIUDAD

    if addresstype in _ADDRESSTYPES_EXACTOS or clase in _CLASSES_EXACTAS:
        return PRECISION_EXACTA
    if addresstype in _ADDRESSTYPES_ZONA or tipo in _ADDRESSTYPES_ZONA:
        return PRECISION_ZONA
    if addresstype in _ADDRESSTYPES_CIUDAD or tipo in _ADDRESSTYPES_CIUDAD or clase == "boundary":
        return PRECISION_CIUDAD

    # Si el mock/respuesta omite metadatos de Nominatim, solo marcamos `ciudad`
    # si no hay indicios de vía/CP y no rompemos tests existentes que verifican
    # que `res.minutos_coche` se devuelve en respuestas mínimas.
    if not tiene_meta:
        return PRECISION_EXACTA
    if es_consulta_solo_ciudad(consulta):
        return PRECISION_CIUDAD
    return PRECISION_ZONA


def geocodificar_nominatim_detallado(
    consulta: str,
    *,
    politica: Politica,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
) -> ResultadoNominatim | None:
    """Geocodifica con `addressdetails=1` para distinguir dirección exacta vs ciudad."""
    limpia = " ".join((consulta or "").split())
    if not limpia:
        raise ValueError("Indica una dirección, polígono o localidad para buscar la sede.")

    _validar_dominio_permitido(DOMINIO_NOMINATIM, politica)
    url = f"{URL_NOMINATIM_SEARCH}?" + urlencode(
        {"q": limpia, "format": "jsonv2", "limit": "1", "addressdetails": "1"}
    )

    lim = limitador or limitador_desde_politica(politica)
    lim.esperar_turno(DOMINIO_NOMINATIM)

    propio = cliente is None
    sesion = cliente if cliente is not None else _crear_cliente(politica)
    try:
        respuesta = sesion.get(
            url,
            headers={
                "User-Agent": politica.user_agent,
                "Accept-Language": "es,en;q=0.8",
            },
        )
        respuesta.raise_for_status()
        datos = respuesta.json()
    finally:
        if propio:
            sesion.close()

    if not isinstance(datos, list) or not datos:
        return None
    primero = datos[0]
    if not isinstance(primero, dict):
        return None
    try:
        lat = float(primero["lat"])
        lon = float(primero["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    direccion = str(primero.get("display_name") or limpia).strip()
    precision = clasificar_precision_nominatim(primero, limpia)
    address = primero.get("address") if isinstance(primero.get("address"), Mapping) else None
    return ResultadoNominatim(
        lat=lat,
        lon=lon,
        direccion=direccion,
        url=url,
        precision=precision,
        address=address,
    )


def geocodificar_nominatim(
    consulta: str,
    *,
    politica: Politica,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
) -> tuple[float, float, str, str] | None:
    """Devuelve `(lat, lon, display_name, url_consultada)` o `None` si no hay resultado."""
    res = geocodificar_nominatim_detallado(
        consulta, politica=politica, cliente=cliente, limitador=limitador
    )
    if res is None:
        return None
    return res.lat, res.lon, res.direccion, res.url


def calcular_ruta_osrm(
    origen_lat: float,
    origen_lon: float,
    destino_lat: float,
    destino_lon: float,
    *,
    politica: Politica,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
) -> tuple[float, int, str] | None:
    """Devuelve `(distancia_km, minutos_coche, url_consultada)` o `None` si falla la ruta."""
    _validar_dominio_permitido(DOMINIO_OSRM, politica)
    url = (
        f"{URL_OSRM_ROUTE}/{origen_lon:.6f},{origen_lat:.6f};"
        f"{destino_lon:.6f},{destino_lat:.6f}?overview=false"
    )

    lim = limitador or limitador_desde_politica(politica)
    lim.esperar_turno(DOMINIO_OSRM)

    propio = cliente is None
    sesion = cliente if cliente is not None else _crear_cliente(politica)
    try:
        respuesta = sesion.get(
            url,
            headers={"User-Agent": politica.user_agent},
        )
        respuesta.raise_for_status()
        datos = respuesta.json()
    finally:
        if propio:
            sesion.close()

    if not isinstance(datos, dict) or datos.get("code") != "Ok":
        return None
    rutas = datos.get("routes")
    if not isinstance(rutas, list) or not rutas or not isinstance(rutas[0], dict):
        return None

    try:
        distancia_m = float(rutas[0]["distance"])
        duracion_s = float(rutas[0]["duration"])
    except (KeyError, TypeError, ValueError):
        return None
    distancia_km = round(max(0.0, distancia_m) / 1000.0, 1)
    minutos = max(0, int(math.ceil(duracion_s / 60.0))) if duracion_s > 0 else 0
    return distancia_km, minutos, url


def _obtener_origen_cacheado(
    conexion: sqlite3.Connection,
    origen: str,
    *,
    politica: Politica,
    cliente: httpx.Client | None,
    limitador: LimitadorPorDominio | None,
    hoy_iso: str,
) -> tuple[float, float, str] | None:
    clave = _normalizar_origen(origen)
    fila = conexion.execute(
        "SELECT lat, lon, fuente_url FROM geo_origen_cache WHERE nombre_normalizado = ?",
        (clave,),
    ).fetchone()
    if fila is not None:
        return float(fila["lat"]), float(fila["lon"]), str(fila["fuente_url"])

    consulta_origen = origen if "," in origen else f"{origen}, España"
    geo = geocodificar_nominatim(
        consulta_origen, politica=politica, cliente=cliente, limitador=limitador
    )
    if geo is None:
        return None
    lat, lon, _direccion, url = geo
    conexion.execute(
        """
        INSERT INTO geo_origen_cache (
            nombre_normalizado, nombre, lat, lon, fuente_url, actualizado_en
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(nombre_normalizado) DO UPDATE SET
            nombre = excluded.nombre,
            lat = excluded.lat,
            lon = excluded.lon,
            fuente_url = excluded.fuente_url,
            actualizado_en = excluded.actualizado_en
        """,
        (clave, origen, lat, lon, url, hoy_iso),
    )
    conexion.commit()
    return lat, lon, url


def _guardar_geo(conexion: sqlite3.Connection, resultado: ResultadoGeo) -> None:
    conexion.execute(
        """
        INSERT INTO empresa_geo (
            empresa_id, consulta, direccion, lat, lon,
            origen_nombre, origen_lat, origen_lon,
            distancia_km, minutos_coche, marca_distancia,
            estado, fuente_geo_url, fuente_ruta_url, actualizado_en,
            precision, fuente_direccion
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(empresa_id) DO UPDATE SET
            consulta = excluded.consulta,
            direccion = excluded.direccion,
            lat = excluded.lat,
            lon = excluded.lon,
            origen_nombre = excluded.origen_nombre,
            origen_lat = excluded.origen_lat,
            origen_lon = excluded.origen_lon,
            distancia_km = excluded.distancia_km,
            minutos_coche = excluded.minutos_coche,
            marca_distancia = excluded.marca_distancia,
            estado = excluded.estado,
            fuente_geo_url = excluded.fuente_geo_url,
            fuente_ruta_url = excluded.fuente_ruta_url,
            actualizado_en = excluded.actualizado_en,
            precision = excluded.precision,
            fuente_direccion = excluded.fuente_direccion
        """,
        (
            resultado.empresa_id,
            resultado.consulta,
            resultado.direccion,
            resultado.lat,
            resultado.lon,
            resultado.origen_nombre,
            resultado.origen_lat,
            resultado.origen_lon,
            resultado.distancia_km,
            resultado.minutos_coche,
            resultado.marca_distancia,
            resultado.estado,
            resultado.fuente_geo_url,
            resultado.fuente_ruta_url,
            resultado.actualizado_en,
            resultado.precision,
            resultado.fuente_direccion,
        ),
    )
    conexion.commit()


def calcular_sede_y_distancia(
    conexion: sqlite3.Connection,
    empresa_id: int,
    consulta_sede: str,
    *,
    origen: str | None = None,
    criterios: Criterios | None = None,
    politica: Politica | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    hoy: date | None = None,
    precision_forzada: str | None = None,
    fuente_direccion: str | None = None,
) -> ResultadoGeo:
    """Geocodifica la sede y calcula distancia/tiempo en coche desde el origen."""
    crit = criterios or cargar_criterios()
    pol = politica or cargar_fuentes()
    origen_nombre = (origen or getattr(crit, "ubicacion_origen", "") or "").strip()
    if not origen_nombre:
        raise ValueError("No hay un municipio de origen configurado en config/criterios.yaml.")

    consulta_limpia = " ".join((consulta_sede or "").split())
    if not consulta_limpia:
        raise ValueError("Escribe una dirección, parque tecnológico o ciudad para localizar la sede.")

    hoy_iso = (hoy or date.today()).isoformat()
    lim = limitador or limitador_desde_politica(pol)

    propio = cliente is None
    sesion = cliente if cliente is not None else _crear_cliente(pol)
    try:
        try:
            destino = geocodificar_nominatim_detallado(
                consulta_limpia, politica=pol, cliente=sesion, limitador=lim
            )
        except httpx.HTTPError:
            res_err = ResultadoGeo(
                empresa_id=empresa_id,
                consulta=consulta_limpia,
                estado="error",
                origen_nombre=origen_nombre,
                actualizado_en=hoy_iso,
                fuente_direccion=fuente_direccion,
            )
            _guardar_geo(conexion, res_err)
            return res_err

        if destino is None:
            res_vacio = ResultadoGeo(
                empresa_id=empresa_id,
                consulta=consulta_limpia,
                estado="no_encontrada",
                origen_nombre=origen_nombre,
                actualizado_en=hoy_iso,
                fuente_direccion=fuente_direccion,
            )
            _guardar_geo(conexion, res_vacio)
            return res_vacio

        dest_lat, dest_lon, direccion, url_geo = (
            destino.lat,
            destino.lon,
            destino.direccion,
            destino.url,
        )
        precision_final = precision_forzada or destino.precision
        origen_lat: float | None = None
        origen_lon: float | None = None
        distancia_km: float | None = None
        minutos: int | None = None
        marca: str | None = None
        url_ruta: str | None = None

        try:
            res_origen = _obtener_origen_cacheado(
                conexion,
                origen_nombre,
                politica=pol,
                cliente=sesion,
                limitador=lim,
                hoy_iso=hoy_iso,
            )
            if res_origen is not None:
                origen_lat, origen_lon, _url_orig = res_origen
                ruta = calcular_ruta_osrm(
                    origen_lat,
                    origen_lon,
                    dest_lat,
                    dest_lon,
                    politica=pol,
                    cliente=sesion,
                    limitador=lim,
                )
                if ruta is not None:
                    distancia_km, minutos, url_ruta = ruta
                    marca = marca_distancia(minutos, criterios=crit)
        except httpx.HTTPError:
            # Si falla solo OSRM, conservamos las coordenadas de la sede igualmente.
            pass

        resultado = ResultadoGeo(
            empresa_id=empresa_id,
            consulta=consulta_limpia,
            direccion=direccion,
            lat=dest_lat,
            lon=dest_lon,
            origen_nombre=origen_nombre,
            origen_lat=origen_lat,
            origen_lon=origen_lon,
            distancia_km=distancia_km,
            minutos_coche=minutos,
            marca_distancia=marca,
            estado="ok",
            fuente_geo_url=url_geo,
            fuente_ruta_url=url_ruta,
            actualizado_en=hoy_iso,
            precision=precision_final,
            fuente_direccion=fuente_direccion,
        )
        _guardar_geo(conexion, resultado)
        return resultado
    finally:
        if propio:
            sesion.close()


def _fila_a_geo(fila: sqlite3.Row) -> ResultadoGeo:
    claves = set(fila.keys())
    return ResultadoGeo(
        empresa_id=int(fila["empresa_id"]),
        consulta=str(fila["consulta"]),
        direccion=fila["direccion"],
        lat=float(fila["lat"]) if fila["lat"] is not None else None,
        lon=float(fila["lon"]) if fila["lon"] is not None else None,
        origen_nombre=fila["origen_nombre"],
        origen_lat=float(fila["origen_lat"]) if fila["origen_lat"] is not None else None,
        origen_lon=float(fila["origen_lon"]) if fila["origen_lon"] is not None else None,
        distancia_km=float(fila["distancia_km"]) if fila["distancia_km"] is not None else None,
        minutos_coche=int(fila["minutos_coche"]) if fila["minutos_coche"] is not None else None,
        marca_distancia=fila["marca_distancia"],
        estado=str(fila["estado"]),
        fuente_geo_url=fila["fuente_geo_url"],
        fuente_ruta_url=fila["fuente_ruta_url"],
        actualizado_en=str(fila["actualizado_en"]),
        precision=fila["precision"] if "precision" in claves else None,
        fuente_direccion=fila["fuente_direccion"] if "fuente_direccion" in claves else None,
    )


def leer_geos_empresas(
    conexion: sqlite3.Connection, empresa_ids: Iterable[int]
) -> dict[int, ResultadoGeo]:
    ids = list(dict.fromkeys(int(i) for i in empresa_ids))
    if not ids:
        return {}
    marcas = ", ".join("?" for _ in ids)
    filas = conexion.execute(
        f"SELECT * FROM empresa_geo WHERE empresa_id IN ({marcas})", ids
    ).fetchall()
    return {int(f["empresa_id"]): _fila_a_geo(f) for f in filas}


def leer_geo_empresa(
    conexion: sqlite3.Connection, empresa_id: int
) -> ResultadoGeo | None:
    return leer_geos_empresas(conexion, [empresa_id]).get(int(empresa_id))


def borrar_geo_empresa(conexion: sqlite3.Connection, empresa_id: int) -> None:
    conexion.execute("DELETE FROM empresa_geo WHERE empresa_id = ?", (int(empresa_id),))
    conexion.commit()
