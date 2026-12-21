"""Asistente de configuración inicial (`opus-auspex init`) para terceros.

Permite generar una configuración base adaptada a un Role Pack de `profiles/`
sin tocar código Python. Soporta modo interactivo (stdin) y no interactivo
(flags CLI), y nunca sobrescribe un `.env` existente salvo petición explícita.
"""

from __future__ import annotations

from pathlib import Path

from opus_auspex.config import DIR_CONFIG
from opus_auspex.profiles import aplicar_pack, cargar_pack, listar_packs

RAIZ = Path(__file__).resolve().parents[2]


def ejecutar_init(
    *,
    pack_id: str | None = None,
    origen: str | None = None,
    pais: str | None = None,
    nivel: str | None = None,
    skills_cv: list[str] | None = None,
    dir_config: Path | None = None,
    ruta_env: Path | None = None,
    interactivo: bool = False,
) -> tuple[str, Path, Path]:
    """Aplica un Role Pack y crea `.env` desde `.env.example` si no existe."""
    packs = listar_packs()
    if not packs:
        raise FileNotFoundError("No se encontraron Role Packs en profiles/.")

    elegido_id = pack_id
    if interactivo and not elegido_id:
        print("Role Packs disponibles:")
        for idx, pack in enumerate(packs, start=1):
            print(f"  {idx}. {pack.id} — {pack.nombre}: {pack.descripcion}")
        raw = input("Elige un pack (número o id) [1]: ").strip() or "1"
        if raw.isdigit() and 1 <= int(raw) <= len(packs):
            elegido_id = packs[int(raw) - 1].id
        else:
            elegido_id = raw
    elegido_id = elegido_id or packs[0].id
    pack = cargar_pack(elegido_id)

    if interactivo:
        origen = origen or (input("Ciudad de origen (ej. Madrid, Sevilla, remoto): ").strip() or None)
        pais = pais or (input("País para remoto [España]: ").strip() or "España")
        nivel = nivel or (input("Nivel objetivo (junior/mid/senior) [junior]: ").strip() or "junior")
        if skills_cv is None:
            crudo_skills = input("Skills que ya tienes (separadas por coma, opcional): ").strip()
            skills_cv = [s.strip() for s in crudo_skills.split(",") if s.strip()]

    destino_cfg = dir_config or DIR_CONFIG
    ruta_criterios = destino_cfg / "criterios.yaml"
    ruta_keywords = destino_cfg / "keywords.yaml"
    aplicar_pack(
        pack,
        ruta_criterios=ruta_criterios,
        ruta_keywords=ruta_keywords,
        origen=origen,
        pais=pais,
        nivel=nivel,
        skills_cv=skills_cv,
    )

    destino_env = ruta_env or (RAIZ / ".env")
    ejemplo_env = RAIZ / ".env.example"
    if not destino_env.exists() and ejemplo_env.is_file():
        destino_env.write_text(ejemplo_env.read_text(encoding="utf-8"), encoding="utf-8")

    return pack.id, ruta_criterios, ruta_keywords
