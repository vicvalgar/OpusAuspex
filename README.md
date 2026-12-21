# OpusAuspex

**Evidence-first, local-first job and company research agent for Spain.**

🇬🇧 **English** · 🇪🇸 [Leer en Español](README.es.md)

[![CI](https://github.com/Grimaldus-7/OpusAuspex/actions/workflows/ci.yml/badge.svg)](https://github.com/Grimaldus-7/OpusAuspex/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Jinja2%20%2B%20CSS-009688?logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-v__resumen-003B57?logo=sqlite&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)

> *Auspex* (Latin: observer of omens) + *Opus* (work): a local Python & FastAPI assistant that gathers, filters, investigates, and scores companies and job offers across **Spain** (Data, Software, Cloud, Product, Design, or any custom profession and experience level) with **code-verified literal citations**, deterministic scoring, CV keyword matching, bi-weekly offer archiving, and a distraction-free local web dashboard.

---

## Why I Built This

Searching for internships and junior roles across dozens of job boards quickly turns into noise: hallucinated AI summaries, unverified company claims, closed job postings still listed as active weeks later, and thousands of stale offers burying the handful posted in the last two weeks. I wanted a local, auditable tool where **every claim links to an exact quote on a real web page**, scoring happens strictly in Python code, and I could learn how to build reliable, bounded-budget AI agents in practice.

---

## Core Features

| Module / View | What it does | Path / Route |
| :--- | :--- | :--- |
| **Explore & Ranking** | Search-first table with band grouping, quick chips (`Últimos 14 días`), and slide-over source/citation drawer | `/`, `web/ranking.py` |
| **Swipe Triage** | Card stack with keyboard/touch swipe, `≤14d` pending counter, profile presets, and 1-click **Ya cerrada** archiving | `/triaje`, `web/triaje.py` |
| **Job Preferences** | 5 role presets or custom titles/keywords, experience level, origin city, 52 Spain provinces, commute & salary thresholds | `/preferencias`, `web/preferencias.py` |
| **Keywords & CV Matcher** | Deterministic skill extraction from job descriptions + `.pdf`/`.docx`/`.txt`/`.md` CV upload (zero LLM cost) | `/keywords`, `ofertas/keywords.py` |
| **Bi-Weekly Cleanup** | Deterministic 14-day archiving (`limpiar`) plus HTTP 200 closed/filled job banner detection (`reverificacion.py`) | `ofertas/limpieza.py`, `cli.py` |
| **Applications & Reports** | Manual status tracking with archive toggle, overdue reminders, and weekly Markdown report | `/candidaturas`, `/informe`, `/recordatorios` |
| **Compare & Cost Control** | Side-by-side comparison (2–4 companies) and strict per-company token/request budgets (`config/precios.yaml`) | `/comparar`, `/ejecuciones` |
| **Exports** | UTF-8 BOM CSV (`;`) and 3-sheet Excel workbooks ready for Excel or Power BI | `/exportar.csv`, `/exportar.xlsx` |

---

## Architecture

```mermaid
flowchart LR
  F["Spanish & Remote Job Boards + Manual Inbox"] --> D["Deterministic Filter (YAML rules)"]
  D --> L["Bi-weekly Cleanup & Archiving (limpieza.py)"]
  D --> I["Research Agent (OpenAI-compatible LLM + Budget Guard)"]
  I --> V["Code Verifier (Allowlist + RFC 9309 robots.txt + Literal Quote Check)"]
  V --> P["Deterministic Scoring (Weights + Coverage)"]
  P --> DB[("SQLite + v_resumen")]
  L --> DB
  DB --> W["Local FastAPI Web UI (127.0.0.1)"]
  DB --> E["CSV / Excel (3 sheets)"]
```

---

## Connecting Your AI Agent

OpusAuspex works both with its **built-in research loop** and **operated externally by another AI agent** (Antigravity, Claude Code, Cursor, Codex, Hermes/OpenClaw, or custom scripts):

- **Machine-readable agent map**: [`llms.txt`](llms.txt) summarizes CLI commands, SQLite tables/`v_resumen`, web routes, and non-negotiable invariants.
- **Integration guide**: [`docs/07_AGENT_INTEGRATION.md`](docs/07_AGENT_INTEGRATION.md) ([Español](docs/07_CONEXION_AGENTES.md)) covers:
  1. Pointing `.env` to Mistral, any OpenAI-compatible API, or a local server (**Ollama** / **llama-server**), and verifying with `python -m opus_auspex doctor`.
  2. Operating OpusAuspex via deterministic CLI commands (`ofertas`, `limpiar`, `tanda`, `evaluar --sin-guardar`, `keywords`, `informe`) and read-only SQLite queries.
  3. Safety guardrails: domain allowlists, fail-closed `robots.txt`, verified literal citations, and never submitting applications automatically.

---

## Trade-offs & What I Learned

| Decision | Trade-off | What I Learned |
| :--- | :--- | :--- |
| **Custom RFC 9309 `robots.txt` parser instead of `urllib.robotparser` (`tools/robots.py`)** | More code to write and test, plus strict fail-closed blocking when `robots.txt` cannot be fetched | Exploring real job boards showed why stdlib wasn't enough: **InfoJobs** disallows listing/offer pages; **Remotive** returns HTTP 200 on `/api/remote-jobs` yet declares `Disallow: /api/*` (which `urllib.robotparser` failed to match due to `*` wildcards); and **Tecnoempleo** allows `*` while blocking specific AI bots by name. Checking real `robots.txt` files directly taught me to treat HTTP 200 ≠ permission and build a wildcard/prefix/longest-match RFC 9309 parser with 24h caching |
| **Literal 10–400 char quote check + soft-404 guards (`verificador.py`, `leer_url.py`, `confirmador.md`)** | Rejects valid facts if the LLM paraphrases instead of quoting verbatim, lowering coverage until re-run | In end-to-end runs, `databay.com` returned **HTTP 200** with `"404: This page could not be found"` and the model cited it anyway; client-rendered SPAs also returned <2,000 chars of useful text. Checking HTTP status alone creates false confidence—only matching the exact normalized quote in downloaded text plus a domain-identity check (`confirmador.md`) keeps hallucinations out |
| **Renormalized scoring + visible coverage instead of a neutral `5` (`puntuacion.py`)** | Incomplete company profiles require reading two numbers (`score` + `coverage %`) and force scores `< 40 %` coverage into `Reserva` | Giving a neutral `5.0` to unverified criteria rewarded opaque companies over companies with real weak data (a company with zero data scored `5.0` while an honest weak signal scored lower). Renormalizing over verified criteria and exposing `cobertura` makes uncertainty explicit |
| **Detecting staffing agencies in code (`ofertas/agencia.py`)** | Leaves the hiring client unknown on agency posts instead of retrying with the LLM | Running LLM employer extraction on 20 real agency offers yielded **0/20** employers because agencies hide the client by design. Detecting agency publishers deterministically in code saves tokens and surfaces an honest label instead of looking like a bug |
| **14-day archiving + closed-job banner detection (`ofertas/limpieza.py`, `agente/reverificacion.py`)** | Old postings disappear from active triage/ranking unless unarchived (unless they have an open application or future deadline) | Without decay rules, over **2,000** offers stayed marked `"Activa"` when only ~5 % were from the last two weeks, and many live HTTP 200 URLs actually said *"puesto ya ocupado"* / *"no longer accepting applications"*. Combining `fecha_publicacion`/`visto_primera_vez` 14-day archiving, closed-text markers, a `≤14d` counter, and a **Ya cerrada** button keeps the daily queue focused on live roles |

---

## Quickstart

```bash
git clone https://github.com/Grimaldus-7/OpusAuspex.git
cd OpusAuspex

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / macOS:
source .venv/bin/activate

pip install -e ".[dev]"
cp .env.example .env          # Fill LLM_API_KEY (and optionally MONID_API_KEY)

pytest -q
python -m opus_auspex limpiar # Archive expired/old (>14d) offers (0 LLM cost)
python -m opus_auspex web     # Open http://127.0.0.1:8000
```

### Useful CLI Commands

```bash
python -m opus_auspex doctor --sin-red            # Validate config, schema & DB offline
python -m opus_auspex ofertas                     # Fetch & filter offers from enabled sources
python -m opus_auspex limpiar --comprobar-urls    # Check recent URLs for 404/closed text & archive >14d
python -m opus_auspex investigar "Company"        # Research a single company with verified citations
python -m opus_auspex lote data/urls.txt          # Batch-research companies within budget caps
python -m opus_auspex keywords --recalcular       # Re-extract market keywords across saved offers
python -m opus_auspex web                         # Launch local dashboard on 127.0.0.1:8000
```

---

## Customizing for Your Role & City in Spain

All personal and regional settings can be edited either from **`/preferencias` in the web UI** or directly in YAML files—no code changes required:

1. **`/preferencias` or `config/criterios.yaml`**: pick one of the 5 role presets or define your own `puesto.validos`, `puesto.senales_datos`, `puesto.descartar`, `ubicacion.origen`, any of Spain's **52 provinces** in `desplazamiento.ambito`, and `verificacion.archivar_ofertas_dias` (default: `14`).
2. **`/keywords` or `config/keywords.yaml`**: upload your `.pdf`/`.docx`/`.txt`/`.md` CV in `/keywords` to automatically update `mi_cv.tengo`.
3. **`config/fuentes.yaml`**: manage domain allowlists, `robots.txt` policies, and optional read-only IMAP job alert inbox (`correo`).
4. **`config/precios.yaml`**: set token, search, page, and batch caps per company to keep LLM costs predictable.

---

## Safety & Privacy Guarantees

- Local-only web server (`127.0.0.1`, no external exposure).
- Domain allowlist enforced in code before every HTTP download.
- `robots.txt` fail-closed policy with per-domain rate limiting (1 req/s).
- Web page content is isolated as untrusted data to prevent prompt injection.
- Never scrapes LinkedIn or Indeed directly; never sends emails or job applications.

---

## License

MIT
