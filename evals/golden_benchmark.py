"""Arnés de evaluación reproducible (Golden Benchmark) sin red.

Permite comparar cambios de prompt, contexto o modelo midiendo siempre las
mismas métricas objetivas sobre fichas/casos congelados:
- cobertura media de campos verificados
- tasa de citas literales válidas
- precisión / recall / F1 de exclusiones
- tokens medios y coste estimado por empresa

Uso:
    python evals/golden_benchmark.py
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from opus_auspex.agente.validador import normalizar


@dataclass(frozen=True)
class CasoBenchmark:
    """Un caso sintético o congelado con su verdad terreno."""

    nombre: str
    ficha: dict[str, Any]
    textos_por_url: dict[str, str]
    esperado_excluida: bool
    tokens_entrada: int = 0
    tokens_salida: int = 0
    coste_eur: float = 0.0


@dataclass(frozen=True)
class ResultadoBenchmark:
    """Resumen agregado de una pasada del Golden Benchmark."""

    casos: int
    cobertura_campos: float
    tasa_citas_validas: float
    f1_exclusion: float
    tokens_medios: float
    coste_medio_eur: float


def evaluar_casos(casos: list[CasoBenchmark]) -> ResultadoBenchmark:
    """Calcula métricas agregadas deterministas sobre una lista de casos."""
    if not casos:
        return ResultadoBenchmark(0, 0.0, 0.0, 0.0, 0.0, 0.0)

    campos_total = 0
    campos_verificados = 0
    citas_total = 0
    citas_validas = 0
    tp = fp = fn = 0
    tokens_suma = 0
    coste_suma = 0.0

    for caso in casos:
        tokens_suma += caso.tokens_entrada + caso.tokens_salida
        coste_suma += caso.coste_eur

        pred_exc = bool(caso.ficha.get("excluida"))
        if pred_exc and caso.esperado_excluida:
            tp += 1
        elif pred_exc and not caso.esperado_excluida:
            fp += 1
        elif not pred_exc and caso.esperado_excluida:
            fn += 1

        datos = caso.ficha.get("datos") or {}
        if isinstance(datos, dict):
            for contenido in datos.values():
                campos_total += 1
                if not isinstance(contenido, dict):
                    continue
                if contenido.get("tipo") == "no_verificado":
                    continue
                campos_verificados += 1
                for fuente in contenido.get("fuentes") or []:
                    if not isinstance(fuente, dict):
                        continue
                    citas_total += 1
                    url = str(fuente.get("url") or "")
                    cita = str(fuente.get("cita") or "")
                    texto = caso.textos_por_url.get(url, "")
                    if cita and texto and normalizar(cita) in normalizar(texto):
                        citas_validas += 1

    precision = tp / (tp + fp) if (tp + fp) else (1.0 if fn == 0 else 0.0)
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    return ResultadoBenchmark(
        casos=len(casos),
        cobertura_campos=round(campos_verificados / campos_total, 4) if campos_total else 0.0,
        tasa_citas_validas=round(citas_validas / citas_total, 4) if citas_total else 0.0,
        f1_exclusion=round(f1, 4),
        tokens_medios=round(tokens_suma / len(casos), 1),
        coste_medio_eur=round(coste_suma / len(casos), 6),
    )


def _casos_smoke() -> list[CasoBenchmark]:
    """Mínimo de 2 casos sintéticos para comprobar el arnés sin red."""
    return [
        CasoBenchmark(
            nombre="Empresa Demo Limpia",
            ficha={
                "excluida": False,
                "datos": {
                    "sector": {
                        "tipo": "confirmado",
                        "valor": "Consultoría",
                        "fuentes": [{"url": "https://a.example", "cita": "Somos una consultora de datos en España."}],
                    },
                    "n_empleados": {"tipo": "no_verificado", "valor": "No verificado", "fuentes": []},
                },
            },
            textos_por_url={"https://a.example": "Hola. Somos una consultora de datos en España. Bienvenidos."},
            esperado_excluida=False,
            tokens_entrada=1200,
            tokens_salida=250,
            coste_eur=0.001,
        ),
        CasoBenchmark(
            nombre="Empresa Demo Sancion",
            ficha={
                "excluida": True,
                "datos": {
                    "sector": {
                        "tipo": "confirmado",
                        "valor": "Logística",
                        "fuentes": [{"url": "https://b.example", "cita": "La CNMC impuso una sanción grave en 2025."}],
                    },
                },
            },
            textos_por_url={"https://b.example": "Nota oficial: La CNMC impuso una sanción grave en 2025."},
            esperado_excluida=True,
            tokens_entrada=1500,
            tokens_salida=300,
            coste_eur=0.002,
        ),
    ]


if __name__ == "__main__":
    resultado = evaluar_casos(_casos_smoke())
    print(json.dumps(resultado.__dict__, ensure_ascii=False, indent=2))
