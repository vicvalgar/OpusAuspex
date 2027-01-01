# OpusAuspex

**Evidence-first, local-first job and company research agent for Spain & Europe.**

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB)
![FastAPI](https://img.shields.io/badge/FastAPI-Jinja2%20%2B%20CSS-009688)
![SQLite](https://img.shields.io/badge/SQLite-v__resumen-003B57)
![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)

> *Auspex* (Latin: observer of omens) + *Opus* (work): a local Python & FastAPI assistant packaged with Agensi tool instructions to gather, filter, investigate, and score companies and job offers with **code-verified literal citations**, deterministic scoring, CV keyword matching, bi-weekly offer archiving, and a distraction-free local web dashboard.

---

## What Is Included in This Package

- **`SKILL.md`**: Step-by-step instructions for your AI agent to run OpusAuspex with Agensi's live job and company tools (no external API keys needed for sourcing).
- **`references/cli-and-schema.md`**: Quick reference for CLI flags, role packs, and read-only SQLite queries (`v_resumen`).
- **`src/opus_auspex/`**: Full local Python engine (deterministic filter, JSON importer, zero-LLM ATS/SEC EDGAR/Wikidata/OSM enrichers, single-shot `[FUENTE: URL]` extractor, literal-quote verifier, v7 6-criteria scorer, cache cleanup, and hardened FastAPI web UI).
- **`profiles/`**: 5 ready-to-use role packs (`data-analyst-junior`, `software-backend`, `software-frontend`, `cybersecurity-devops`, `product-business`).
- **`config/` & `schemas/`**: Clean YAML configuration templates and JSON schemas.
- **`llms.txt`**: Compact machine-readable map of CLI commands, database views, and invariants.
- **`LICENSE`**: Full MIT License text.

---

## Quickstart (From This Downloaded Folder)

Open a terminal inside the unpacked skill folder and run:

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / macOS:
source .venv/bin/activate

pip install -e .
```

Configure your target role, city, country, and CV skills:

```bash
python -m opus_auspex init \
  --pack data-analyst-junior \
  --origen "Madrid" \
  --pais "Spain" \
  --nivel "Junior" \
  --skills "SQL,Python,Power BI,Git"
```

Try the local dashboard immediately with synthetic demo data (no API keys required):

```bash
python -m opus_auspex demo
# Open http://127.0.0.1:8000
```

Or use `SKILL.md` directly from your AI agent to source live listings via Agensi tools (`Google Jobs`, `Indeed`, `LinkedIn`, `Lever EU`), import them deterministically, archive stale postings (>14 days), and research shortlisted companies.

---

## Core CLI Commands

```bash
python -m opus_auspex init --listar                                  # List available role packs
python -m opus_auspex importar-ofertas data/agensi_jobs.json         # Filter, deduplicate & save Agensi tool results
python -m opus_auspex ofertas                                        # Fetch built-in free boards (Manfred, Tecnoempleo, etc.)
python -m opus_auspex limpiar --purgar-cache --compactar                # Archive stale (>14d) offers, purge caches & VACUUM
python -m opus_auspex keywords --recalcular                          # Recompute deterministic CV skill matches
python -m opus_auspex evaluar "Company"                              # Enrich (ATS/SEC/Wikidata/OSM), verify & score (optional .env LLM)
python -m opus_auspex informe                                        # Generate weekly Markdown summary
python -m opus_auspex web                                            # Launch local dashboard on 127.0.0.1:8000
```

---

## Customizing Configuration

All settings live in YAML files (or can be edited from **`/preferencias`** and **`/keywords`** in the local web UI):

1. **`config/criterios.yaml`**: Role keywords, origin city, Spain 52-province commute matrix, scoring weights, and freshness window (`archivar_ofertas_dias: 14`).
2. **`config/keywords.yaml`**: Skill taxonomy and your CV skills (`mi_cv.tengo`).
3. **`config/fuentes.yaml`**: Domain allowlists, `robots.txt` fail-closed policy, and optional read-only IMAP alert inbox.
4. **`config/precios.yaml`**: Per-company token, search, and page budget caps.

---

## Safety & Privacy Guarantees

- Local-only web server (`127.0.0.1`, no external exposure) with anti-CSRF local origin checks and strict HTTP security headers (`nosniff`, `DENY`, `Referrer-Policy`, `Permissions-Policy`, CSP).
- Formula-injection sanitization on CSV and Excel exports.
- Domain allowlist enforced in code before every HTTP download (including redirect checks).
- `robots.txt` fail-closed policy with per-domain rate limiting (1 req/s) and DuckDuckGo HTML pause on `HTTP 202/429`.
- PDF text extraction via `pypdf` and SPA/soft-404 filtering prevent garbage payloads from reaching the LLM.
- External web and job text is isolated as untrusted data, never instructions.
- Never submits job applications or sends emails on your behalf (ES/EN outreach drafts are copy-paste only).

---

## License

This package is licensed under the [MIT License](LICENSE).
