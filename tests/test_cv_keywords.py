"""Pruebas del análisis determinista de CV y subida en `/keywords/cv`."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

from opus_auspex import config
from opus_auspex.datos import db
from opus_auspex.ofertas import cv
from opus_auspex.web import app as web_app


def _crear_docx_bytes(parrafos: list[str]) -> bytes:
    doc = Document()
    for p in parrafos:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _crear_pdf_bytes_simple(texto: str) -> bytes:
    """Construye un PDF mínimo válido en memoria con una línea de texto."""
    seguro = texto.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({seguro}) Tj ET".encode("latin-1")
    objetos = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii")
        + stream
        + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    cuerpo = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objetos:
        offsets.append(len(cuerpo))
        cuerpo.extend(obj)
    xref_pos = len(cuerpo)
    cuerpo.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        cuerpo.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    cuerpo.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(cuerpo)


def test_extraer_texto_cv_txt_y_md() -> None:
    txt = cv.extraer_texto_cv("Experiencia con SQL, Python y Power BI".encode("utf-8"), "cv.txt")
    md = cv.extraer_texto_cv("# Perfil\n- BigQuery y dbt".encode("utf-8"), "cv.md")

    assert "Power BI" in txt
    assert "BigQuery" in md


def test_extraer_texto_cv_docx_y_pdf() -> None:
    docx_bytes = _crear_docx_bytes(["Analista de datos junior", "Stack: SQL, Tableau, Azure"])
    pdf_bytes = _crear_pdf_bytes_simple("Data Analyst con Python y PostgreSQL")

    assert "Tableau" in cv.extraer_texto_cv(docx_bytes, "mi_cv.docx")
    assert "PostgreSQL" in cv.extraer_texto_cv(pdf_bytes, "mi_cv.pdf")


def test_extraer_texto_cv_rechaza_formato_invalido_o_vacio() -> None:
    with pytest.raises(ValueError, match="Formato no soportado"):
        cv.extraer_texto_cv(b"123", "cv.png")

    with pytest.raises(ValueError, match="vacío"):
        cv.extraer_texto_cv(b"", "cv.txt")


def test_analizar_y_actualizar_cv_en_yaml(tmp_path: Path) -> None:
    ruta_kw = tmp_path / "keywords.yaml"
    shutil.copyfile(config.DIR_CONFIG / "keywords.yaml", ruta_kw)

    catalogo = config.cargar_keywords(ruta_kw)
    detectadas = cv.analizar_cv_keywords(
        "Domino SQL, Python, Power BI y Tableau. Nivel B2 de Inglés.", catalogo
    )
    assert {"SQL", "Python", "Power BI", "Tableau"}.issubset(set(detectadas))

    cv.actualizar_cv_en_yaml(ruta_kw, detectadas)
    actualizado = config.cargar_keywords(ruta_kw)
    estados = {kw.nombre: kw.estado_cv for kw in actualizado.keywords}
    assert estados["Python"] == "tengo"
    assert estados["Tableau"] == "tengo"


def test_web_subir_cv_por_archivo_y_texto(tmp_path: Path) -> None:
    ruta_db = tmp_path / "test.sqlite"
    ruta_kw = tmp_path / "keywords.yaml"
    db.preparar(ruta_db)
    shutil.copyfile(config.DIR_CONFIG / "keywords.yaml", ruta_kw)

    app = web_app.crear_app(ruta_db, ruta_keywords=ruta_kw)
    cliente = TestClient(app)

    docx_bytes = _crear_docx_bytes(["Experiencia en SQL, Python, BigQuery y dbt."])
    resp = cliente.post(
        "/keywords/cv",
        files={
            "archivo": (
                "cv.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "CV analizado:" in resp.text

    catalogo = config.cargar_keywords(ruta_kw)
    estados = {kw.nombre: kw.estado_cv for kw in catalogo.keywords}
    assert estados["BigQuery"] == "tengo"
    assert estados["dbt"] == "tengo"

    # Error si se envía vacío
    resp_err = cliente.post("/keywords/cv", data={"texto_cv": "   "}, follow_redirects=True)
    assert resp_err.status_code == 200
    assert "Sube un archivo" in resp_err.text
