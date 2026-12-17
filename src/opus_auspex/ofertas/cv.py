"""Análisis determinista del CV para detectar keywords del catálogo.

Extrae texto de un CV en PDF, DOCX, TXT o Markdown sin llamadas a LLM,
detecta qué keywords de `config/keywords.yaml` aparecen en él usando el mismo
motor de alias exactos de `opus_auspex.ofertas.keywords`, y actualiza `mi_cv.tengo`.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from pathlib import Path

import yaml

from opus_auspex.config import CatalogoKeywords
from opus_auspex.ofertas.keywords import extraer_keywords

__all__ = [
    "EXTENSIONES_CV",
    "analizar_cv_keywords",
    "actualizar_cv_en_yaml",
    "extraer_texto_cv",
]

EXTENSIONES_CV: tuple[str, ...] = (".pdf", ".docx", ".txt", ".md")


def _decodificar_texto_plano(contenido: bytes) -> str:
    """Decodifica un archivo de texto intentando UTF-8 y luego latin-1."""
    for codificacion in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return contenido.decode(codificacion)
        except UnicodeDecodeError:
            continue
    return contenido.decode("utf-8", errors="ignore")


def _extraer_texto_pdf(contenido: bytes) -> str:
    """Extrae texto de un PDF usando pypdf y pdfplumber como respaldo."""
    partes: list[str] = []
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]

        lector = PdfReader(io.BytesIO(contenido))
        for pagina in lector.pages:
            texto = pagina.extract_text() or ""
            if texto.strip():
                partes.append(texto)
    except ImportError as exc:
        raise ValueError(
            "Falta la librería 'pypdf' para leer archivos PDF."
        ) from exc
    except Exception as exc:
        raise ValueError(f"No se pudo leer el PDF: {exc}") from exc

    resultado = "\n".join(partes).strip()
    if resultado:
        return resultado

    # Respaldo opcional con pdfplumber para PDFs con maquetación compleja.
    try:
        import pdfplumber  # type: ignore[import-not-found]

        with pdfplumber.open(io.BytesIO(contenido)) as pdf:
            partes_plumber = [
                (p.extract_text() or "") for p in pdf.pages if (p.extract_text() or "").strip()
            ]
        return "\n".join(partes_plumber).strip()
    except ImportError:
        return ""
    except Exception:
        return ""


def _extraer_texto_docx(contenido: bytes) -> str:
    """Extrae texto de párrafos y tablas de un documento Word (.docx)."""
    try:
        from docx import Document  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ValueError(
            "Falta la librería 'python-docx' para leer archivos DOCX."
        ) from exc

    try:
        doc = Document(io.BytesIO(contenido))
    except Exception as exc:
        raise ValueError(f"No se pudo leer el archivo DOCX: {exc}") from exc

    bloques: list[str] = [p.text for p in doc.paragraphs if p.text.strip()]
    for tabla in doc.tables:
        for fila in tabla.rows:
            celdas = [c.text.strip() for c in fila.cells if c.text.strip()]
            if celdas:
                bloques.append(" ".join(celdas))
    return "\n".join(bloques).strip()


def extraer_texto_cv(contenido: bytes, nombre_archivo: str) -> str:
    """Extrae texto legible desde un CV en PDF, DOCX, TXT o Markdown."""
    if not contenido:
        raise ValueError("El archivo del CV está vacío.")

    extension = Path(nombre_archivo or "").suffix.lower()
    if extension not in EXTENSIONES_CV:
        soportados = ", ".join(EXTENSIONES_CV)
        raise ValueError(
            f"Formato no soportado ({extension or 'sin extensión'}). Usa: {soportados}."
        )

    if extension == ".pdf":
        texto = _extraer_texto_pdf(contenido)
    elif extension == ".docx":
        texto = _extraer_texto_docx(contenido)
    else:
        texto = _decodificar_texto_plano(contenido).strip()

    if not texto.strip():
        raise ValueError(
            "No se pudo extraer texto del CV. Si es un PDF escaneado como imagen, "
            "pega el texto del CV directamente."
        )
    return texto


def analizar_cv_keywords(texto_cv: str, catalogo: CatalogoKeywords) -> list[str]:
    """Detecta qué keywords del catálogo aparecen en el texto del CV."""
    limpio = texto_cv.strip()
    if not limpio:
        raise ValueError("El texto del CV está vacío.")

    detectadas = extraer_keywords("", limpio, catalogo)
    return [kw.keyword for kw in detectadas]


def actualizar_cv_en_yaml(ruta_yaml: Path, detectadas: Sequence[str]) -> list[str]:
    """Actualiza `mi_cv.tengo` en `keywords.yaml` con las keywords detectadas."""
    crudo = yaml.safe_load(ruta_yaml.read_text(encoding="utf-8"))
    if not isinstance(crudo, dict):
        raise ValueError(f"Estructura YAML inesperada en {ruta_yaml}")

    mi_cv = crudo.setdefault("mi_cv", {})
    if not isinstance(mi_cv, dict):
        raise ValueError(f"La sección 'mi_cv' de {ruta_yaml} debe ser un diccionario")

    ordenadas = list(dict.fromkeys(str(k).strip() for k in detectadas if str(k).strip()))
    mi_cv["tengo"] = ordenadas
    mi_cv.pop("en_progreso", None)

    ruta_yaml.write_text(
        yaml.safe_dump(crudo, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return ordenadas
