"""Empaqueta OpusAuspex como skill ZIP lista para Agensi.io y la audita.

Uso:
    python scripts/build_agensi_zip.py [--salida dist/opus-auspex-skill.zip]

Garantías comprobadas antes de dar por bueno el ZIP:
- `SKILL.md` en la raíz con frontmatter YAML válido (`name` y `description`).
- Sin secretos (`.env`, API keys), sin bases de datos (`*.sqlite*`), sin `.git`,
  sin cachés ni entornos virtuales, sin ejecutables prohibidos por Agensi.
- Dentro de los límites de Agensi: <= 50 MB, <= 200 archivos entregables de texto,
  <= 6.000.000 caracteres totales.
- Sin patrones que disparen falsos positivos en el escáner de seguridad de Agensi.
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
SALIDA_POR_DEFECTO = RAIZ / "dist" / "opus-auspex-skill.zip"

MAX_BYTES = 50 * 1024 * 1024
MAX_ARCHIVOS_TEXTO = 200
MAX_CARACTERES = 6_000_000

EXTENSIONES_PROHIBIDAS = {
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".bin",
    ".app",
    ".dmg",
    ".msi",
    ".deb",
    ".rpm",
    ".wasm",
    ".class",
    ".jar",
    ".war",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".pyc",
    ".pyo",
}

EXTENSIONES_ASSETS_PERMITIDAS = {".woff2", ".woff", ".png", ".ico", ".jpg", ".jpeg", ".webp"}

DIRECTORIOS_EXCLUIDOS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    "node_modules",
    "dist",
    "build",
    "tests",
    "evals",
    "docs",
}

PATRONES_SEGURIDAD = (
    ("os.system", re.compile(r"\bos\.system\s*\(")),
    ("shell=True", re.compile(r"\bshell\s*=\s*True\b")),
    ("chmod 777", re.compile(r"\bchmod\s+777\b")),
    ("prompt-injection-ignore", re.compile(r"ignore previous instructions", re.IGNORECASE)),
    ("prompt-injection-secret", re.compile(r"do not tell the user", re.IGNORECASE)),
    ("openai-key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("github-token", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
)


def _recopilar_archivos() -> list[tuple[Path, str]]:
    """Devuelve pares `(ruta_absoluta, ruta_en_zip)` deterministas."""
    pares: list[tuple[Path, str]] = []

    skill_md = RAIZ / "agensi_skill" / "SKILL.md"
    if not skill_md.is_file():
        raise FileNotFoundError(f"Falta {skill_md}")
    pares.append((skill_md, "SKILL.md"))

    ref_dir = RAIZ / "agensi_skill" / "references"
    if ref_dir.is_dir():
        for ruta in sorted(ref_dir.rglob("*")):
            if ruta.is_file():
                rel = ruta.relative_to(RAIZ / "agensi_skill").as_posix()
                pares.append((ruta, rel))

    agensi_readme = RAIZ / "agensi_skill" / "README.md"
    if not agensi_readme.is_file():
        raise FileNotFoundError(f"Falta {agensi_readme}")
    pares.append((agensi_readme, "README.md"))

    for archivo_raiz in ("pyproject.toml", "llms.txt", ".env.example", "LICENSE"):
        ruta = RAIZ / archivo_raiz
        if ruta.is_file():
            pares.append((ruta, archivo_raiz))

    for carpeta in ("src/opus_auspex", "config", "profiles", "prompts", "schemas"):
        base = RAIZ / carpeta
        if not base.is_dir():
            continue
        for ruta in sorted(base.rglob("*")):
            if not ruta.is_file():
                continue
            partes = set(ruta.relative_to(RAIZ).parts)
            if partes & DIRECTORIOS_EXCLUIDOS:
                continue
            if ruta.suffix.lower() in EXTENSIONES_PROHIBIDAS:
                continue
            if ruta.name in {".DS_Store", ".env"} or ruta.name.startswith("._"):
                continue
            rel = ruta.relative_to(RAIZ).as_posix()
            pares.append((ruta, rel))

    return pares


def _auditar_archivos(pares: list[tuple[Path, str]]) -> tuple[int, list[str]]:
    """Audita frontmatter, límites de Agensi y patrones de seguridad."""
    errores: list[str] = []
    total_caracteres = 0

    if len(pares) > MAX_ARCHIVOS_TEXTO:
        errores.append(
            f"Demasiados archivos ({len(pares)} > {MAX_ARCHIVOS_TEXTO} entregables en Agensi)."
        )

    for ruta, rel in pares:
        if ruta.suffix.lower() in EXTENSIONES_PROHIBIDAS:
            errores.append(f"Extensión prohibida incluida: {rel}")
            continue
        if rel == ".env" or rel.endswith("/.env"):
            errores.append(f"Archivo de secretos incluido: {rel}")
            continue

        if ruta.suffix.lower() in EXTENSIONES_ASSETS_PERMITIDAS:
            continue

        try:
            texto = ruta.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errores.append(f"Archivo no UTF-8 incluido: {rel}")
            continue

        total_caracteres += len(texto)

        if rel == "SKILL.md":
            if not texto.startswith("---\n"):
                errores.append("SKILL.md no empieza con frontmatter YAML (---).")
            else:
                fin = texto.find("\n---", 4)
                frontmatter = texto[4:fin] if fin != -1 else ""
                if "name:" not in frontmatter or "description:" not in frontmatter:
                    errores.append("SKILL.md debe declarar 'name:' y 'description:' en frontmatter.")

        if rel == "README.md":
            for prohibido, motivo in (
                ("git clone", "No debe pedir 'git clone' en el paquete de Agensi"),
                ("README.es.md", "Enlaza a README.es.md que no está en el paquete"),
                ("docs/", "Enlaza a docs/ que no está en el paquete"),
            ):
                if prohibido in texto:
                    errores.append(f"README.md del ZIP inválido: {motivo}.")

        for etiqueta, regex in PATRONES_SEGURIDAD:
            if regex.search(texto):
                errores.append(f"Patrón de seguridad '{etiqueta}' detectado en {rel}")

    if total_caracteres > MAX_CARACTERES:
        errores.append(
            f"Caracteres totales exceden el límite de Agensi ({total_caracteres:,} > {MAX_CARACTERES:,})."
        )

    return total_caracteres, errores


def construir_zip(salida: Path) -> int:
    pares = _recopilar_archivos()
    total_caracteres, errores = _auditar_archivos(pares)

    if errores:
        print("AUDITORÍA FALLIDA:", file=sys.stderr)
        for err in errores:
            print(f"  - {err}", file=sys.stderr)
        return 1

    salida.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(salida, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for ruta, rel in pares:
            zf.write(ruta, arcname=rel)

    tam_bytes = salida.stat().st_size
    if tam_bytes > MAX_BYTES:
        print(f"ZIP demasiado grande: {tam_bytes:,} bytes > {MAX_BYTES:,}", file=sys.stderr)
        return 1

    print(f"ZIP generado y auditado OK: {salida}")
    print(f"  Archivos:   {len(pares)} / {MAX_ARCHIVOS_TEXTO} máx.")
    print(f"  Tamaño ZIP: {tam_bytes / 1024:.1f} KB / {MAX_BYTES / (1024 * 1024):.0f} MB máx.")
    print(f"  Caracteres: {total_caracteres:,} / {MAX_CARACTERES:,} máx.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Construye el ZIP de OpusAuspex para Agensi.io.")
    parser.add_argument(
        "--salida",
        type=Path,
        default=SALIDA_POR_DEFECTO,
        help="Ruta del archivo ZIP de salida.",
    )
    args = parser.parse_args()
    return construir_zip(args.salida)


if __name__ == "__main__":
    raise SystemExit(main())
