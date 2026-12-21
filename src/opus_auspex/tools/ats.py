"""Autodescubrimiento determinista de tablones ATS públicos en HTML o texto.

Detecta enlaces hacia APIs/portales de empleo públicos (Greenhouse, Lever, Ashby,
SmartRecruiters y Teamtailor) sin hacer peticiones de red ni gastar tokens LLM.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["TablonATS", "detectar_ats"]

_PATRONES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "greenhouse",
        re.compile(
            r"https?://(?:boards|job-boards)\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9][A-Za-z0-9_-]{1,99})",
            re.IGNORECASE,
        ),
    ),
    (
        "lever",
        re.compile(
            r"https?://jobs(?:\.eu)?\.lever\.co/([A-Za-z0-9][A-Za-z0-9_-]{1,99})",
            re.IGNORECASE,
        ),
    ),
    (
        "ashby",
        re.compile(
            r"https?://jobs\.ashbyhq\.com/([A-Za-z0-9][A-Za-z0-9_.-]{1,99})",
            re.IGNORECASE,
        ),
    ),
    (
        "smartrecruiters",
        re.compile(
            r"https?://(?:careers|jobs)\.smartrecruiters\.com/([A-Za-z0-9][A-Za-z0-9_-]{1,99})",
            re.IGNORECASE,
        ),
    ),
    (
        "teamtailor",
        re.compile(
            r"https?://([A-Za-z0-9][A-Za-z0-9-]{1,62})\.teamtailor\.com(?:/|\b)",
            re.IGNORECASE,
        ),
    ),
)

_IGNORAR_TOKENS = frozenset({"embed", "api", "www", "jobs", "careers", "v0", "v1"})


@dataclass(frozen=True, slots=True)
class TablonATS:
    """Referencia a un tablón público detectado en la web de una empresa."""

    tipo: str
    token: str
    url_encontrada: str


def detectar_ats(texto_o_html: str) -> list[TablonATS]:
    """Extrae tablones ATS únicos encontrados en el HTML o texto proporcionado."""
    if not texto_o_html:
        return []
    encontrados: list[TablonATS] = []
    vistos: set[tuple[str, str]] = set()
    for tipo, patron in _PATRONES:
        for match in patron.finditer(texto_o_html):
            token = match.group(1).strip().rstrip(".,;:/\"'")
            if not token or token.lower() in _IGNORAR_TOKENS:
                continue
            clave = (tipo, token.lower())
            if clave in vistos:
                continue
            vistos.add(clave)
            encontrados.append(
                TablonATS(tipo=tipo, token=token, url_encontrada=match.group(0))
            )
    return encontrados
