# Connecting OpusAuspex to Your AI Agent

OpusAuspex is designed to work both with its **built-in research loop** (pointing `.env` to your preferred LLM provider) and **operated externally by an AI coding or personal agent** (Claude Code, Antigravity, Cursor, Codex, OpenClaw/Hermes, or custom scripts).

For a compact machine-readable project map, see [`llms.txt`](../llms.txt) at the repository root.

---

## 1. Connect OpusAuspex to Your Own LLM Provider (`.env`)

OpusAuspex uses an OpenAI-compatible client (`src/opus_auspex/agente/modelo.py`). It defaults to Mistral, and works with any OpenAI-compatible endpoint (OpenRouter, Groq, OpenAI, or local servers such as **Ollama** and **llama-server**).

1. Copy the template and fill in your credentials (never commit `.env`):

   ```bash
   cp .env.example .env
   ```

2. Set your provider variables in `.env`:

   ```ini
   # Example: Mistral (default)
   LLM_API_KEY=your_key_here
   LLM_BASE_URL=https://api.mistral.ai/v1
   LLM_MODEL_EXTRACCION=mistral-small-latest
   LLM_MODEL_VERIFICACION=mistral-large-latest
   ```

   For a local OpenAI-compatible server (e.g., Ollama on port `11434`):

   ```ini
   LLM_API_KEY=ollama
   LLM_BASE_URL=http://127.0.0.1:11434/v1
   LLM_MODEL_EXTRACCION=qwen2.5:14b
   LLM_MODEL_VERIFICACION=qwen2.5:14b
   ```

3. If you change models, update token prices in [`config/precios.yaml`](../config/precios.yaml) so cost tracking in `/ejecuciones` stays accurate.
4. Verify your setup without modifying the database:

   ```bash
   python -m opus_auspex doctor
   # Or offline without spending tokens:
   python -m opus_auspex doctor --sin-red
   ```

---

## 2. Connect an External Agent (Antigravity, Claude Code, Cursor, Hermes, etc.)

### Step 1: Point the agent to the context files

Have your agent read these files at session start:

1. [`llms.txt`](../llms.txt) — concise map of CLI commands, SQLite tables, web routes, and invariants.
2. [`config/criterios.yaml`](../config/criterios.yaml) — target roles, Spain provinces, commute thresholds, and freshness rules (`archivar_ofertas_dias: 14`).
3. [`docs/01_ARQUITECTURA.md`](01_ARQUITECTURA.md) & [`docs/02_ESQUEMA_DATOS.md`](02_ESQUEMA_DATOS.md) — pipeline and database contracts.

### Step 2: Use the CLI as the agent's tool interface

All ingestion, cleanup, keyword matching, and reporting commands are deterministic, idempotent, and zero-LLM-cost:

| Task | Command | LLM Cost |
|---|---|---|
| Validate config & DB offline | `python -m opus_auspex doctor --sin-red` | $0 |
| Ingest & classify public sources + inbox | `python -m opus_auspex ofertas` | $0 |
| Read job alert emails (read-only IMAP) | `python -m opus_auspex correo` | $0 |
| Archive offers >14 days or expired | `python -m opus_auspex limpiar` | $0 |
| Check live URLs for closed/filled banners & archive | `python -m opus_auspex limpiar --comprobar-urls` | $0 |
| Recompute CV skill matches | `python -m opus_auspex keywords --recalcular` | $0 |
| Evaluate pending companies within budget | `python -m opus_auspex tanda` (or `--sin-guardar`) | Bounded by `config/precios.yaml` |
| Evaluate a single company | `python -m opus_auspex evaluar "Company"` | Bounded |
| Generate weekly Markdown summary | `python -m opus_auspex informe` | $0 |
| Launch local web UI (`127.0.0.1:8000`) | `python -m opus_auspex web` | $0 |

> Tip: Add `--sin-guardar` to `ofertas`, `limpiar`, `tanda`, `evaluar`, or `reverificar` whenever an agent runs a dry run.

### Step 3: Query results in SQLite (read-only)

Agents can query `data/agente.sqlite` in **read-only** mode (prefer `v_resumen` for company-level decisions):

```sql
-- Top-ranked companies with non-archived active offers
SELECT empresa, banda, nota_encaje, cobertura, oferta_titulo, oferta_url, oferta_fecha_publicacion
FROM v_resumen
WHERE descartada = 0 AND num_ofertas_activas > 0
ORDER BY nota_encaje DESC, cobertura DESC
LIMIT 15;
```

```sql
-- Active offers from the last 14 days
SELECT e.nombre, o.titulo, o.ciudad, o.modalidad, o.url,
       COALESCE(NULLIF(substr(TRIM(o.fecha_publicacion), 1, 10), ''), substr(TRIM(o.visto_primera_vez), 1, 10)) AS fecha
FROM ofertas AS o
JOIN empresas AS e ON e.id = o.empresa_id
WHERE o.archivada = 0
  AND o.estado = 'Activa'
  AND fecha >= date('now', '-14 days')
ORDER BY fecha DESC;
```

---

## 3. Non-Negotiable Guardrails for Any Connected Agent

1. **Never submit applications or send emails**: OpusAuspex is strictly human-in-the-loop.
2. **Respect `config/fuentes.yaml` and `robots.txt`**: never scrape LinkedIn, Indeed, or disallowed hosts. When a job link shows a closed/filled notice, archive it (`opus-auspex limpiar --comprobar-urls` or the **Ya cerrada** button in `/triaje`).
3. **Never fabricate facts or citations**: verified fields require a verbatim 10–400 character quote found in downloaded text; otherwise `"No verificado"`.
4. **Never expose the local dashboard or commit secrets**: `opus-auspex web` binds only to `127.0.0.1`, and `.env` / `data/*.sqlite` stay untracked.
