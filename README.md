# OpusAuspex — Evidence-First Job & Company Research Agent for Spain

> *Auspex* (Latin: observer of omens) + *Opus* (work): a local-first Python & FastAPI assistant that gathers, filters, investigates, and scores companies and junior/internship tech & data roles in **Spain** with **verified literal citations**, deterministic scoring, CV keyword matching, and a distraction-free local web dashboard.

**[Leer en español (README.es.md)](README.es.md)**

---

## Why OpusAuspex?

Most AI job tools hallucinate company details or blindly let an LLM score opportunities. **OpusAuspex enforces strict evidence rules in code**:

- **No source, no claim:** every sensitive data point requires a URL, date, and a **10–400 character literal quote** checked in code against the downloaded web page. If the quote isn't literally on the page, the field is automatically downgraded to `"No verificado"`.
- **Deterministic scoring:** the LLM only proposes 3 evidence-backed sub-scores (`madurez_datos_y_stack`, `reputacion_y_conflictos`, `salud_financiera`). The final score, commute burden, coverage percentage, and decision band (`Prioridad alta`, `Candidatar`, `Reserva`, `Descartar`) are computed strictly in Python from `config/criterios.yaml`.
- **Human-in-the-loop:** OpusAuspex never sends applications, emails, or messages. You review, triage, and apply manually.
- **Built for the Spanish market:** includes adapters for Spanish & remote job boards (`Manfred`, `Tecnoempleo`, `Himalayas`, `Jobicy`, `RemoteOK`, `Arbeitnow`), ATS feeds (`Greenhouse`, `Lever`), Spanish tech park directories, optional LinkedIn bridge via **Monid** (`MONID_API_KEY`), and a manual paste inbox (`/ofertas/pegar`).

## Features

- **Explore (`/`)**: Search-first company & offer explorer with quick filter chips, band grouping, and a slide-over detail drawer showing every verified source and literal quote.
- **Triage (`/triaje`)**: Dating-app style card stack with mouse/touch swipe, keyboard shortcuts (`←`, `→`, `↑`, `↓`, `E`), quick presets (`Mi Primer Empleo`, `Sin senior`, `Prospección local`), and optional local GPU summary via Ollama/Nemotron.
- **Keywords & CV Matcher (`/keywords`)**: Deterministic keyword extraction from saved job descriptions (zero LLM cost). Upload your CV (`.pdf`, `.docx`, `.txt`, `.md`) or paste it to see which market-demanded skills you already cover and which ones you are missing.
- **Applications & Weekly Report (`/candidaturas`, `/informe`, `/recordatorios`)**: Track application status, overdue next steps, and recurring job-board check reminders.
- **Compare & Cost Control (`/comparar`, `/ejecuciones`)**: Side-by-side comparison (2–4 companies) and strict per-company token/request budgets (`config/precios.yaml`) with monthly cost tracking.
- **Exports**: UTF-8 BOM CSV (`;`) and 3-sheet Excel workbooks ready for Excel or Power BI.

## Architecture

```mermaid
flowchart LR
  F["Spanish & Remote Job Boards + Manual Inbox"] --> D["Deterministic Filter (YAML rules)"]
  D --> I["Research Agent (OpenAI-compatible LLM + Budget Guard)"]
  I --> V["Code Verifier (Allowlist + robots.txt + Literal Quote Check)"]
  V --> P["Deterministic Scoring (Weights + Coverage)"]
  P --> DB[("SQLite + v_resumen")]
  DB --> W["Local FastAPI Web UI (127.0.0.1)"]
  DB --> E["CSV / Excel (3 sheets)"]
```

## Quickstart

```bash
git clone https://github.com/<your-username>/OpusAuspex.git
cd OpusAuspex

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / macOS:
source .venv/bin/activate

pip install -e ".[dev]"
cp .env.example .env    # Set LLM_API_KEY (and optionally MONID_API_KEY)

pytest -q
python -m opus_auspex web   # Opens http://127.0.0.1:8000
```

## Customizing for Your City in Spain

All personal/regional settings live in YAML files—no code changes required:

1. **`config/criterios.yaml`**
   - Set `ubicacion.origen` to your city (default: `Madrid`).
   - Set `desplazamiento.ambito` to your target Spanish provinces (defaults to major Spain hubs: `Madrid`, `Barcelona`, `Valencia`, `Sevilla`, `Málaga`, `Vizcaya`, `Zaragoza`) and adjust `tiempos_por_zona` to match commute times from your area.
   - Tune `puesto.validos`, `puesto.seniority_no_junior`, and `puntuacion.pesos` to match your target role and seniority.
2. **`config/keywords.yaml`** (or via **`/keywords` in the web UI**)
   - Upload your `.pdf`/`.docx`/`.txt`/`.md` CV directly in `/keywords` to automatically update `mi_cv.tengo`.
3. **`config/fuentes.yaml`**
   - Configure domain allowlists, `robots.txt` policies, and optional read-only IMAP job alert inbox (`correo`).
4. **`config/precios.yaml`**
   - Set token, search, page, and batch caps per company to keep LLM costs predictable.

## Useful CLI Commands

```bash
python -m opus_auspex doctor --sin-red       # Validate config, schema & DB offline
python -m opus_auspex ofertas                # Fetch & filter offers from enabled sources
python -m opus_auspex investigar "Company"   # Research a single company with citations
python -m opus_auspex lote data/urls.txt     # Batch-research companies within budget caps
python -m opus_auspex keywords --recalcular  # Re-extract market keywords across saved offers
python -m opus_auspex web                    # Launch local dashboard on 127.0.0.1:8000
```

## Safety & Privacy Guarantees

- Local-only web server (`127.0.0.1`, no external exposure).
- Domain allowlist enforced in code before every HTTP download.
- `robots.txt` fail-closed policy with per-domain rate limiting (1 req/s).
- Web page content is isolated as untrusted data to prevent prompt injection.
- Never scrapes LinkedIn or Indeed directly; never sends emails or job applications.

## License

MIT
