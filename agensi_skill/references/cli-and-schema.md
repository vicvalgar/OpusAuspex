# OpusAuspex — CLI, Role Packs & SQLite Reference

## Role Packs (`profiles/`)

Apply any pack with `python -m opus_auspex init --pack <id> --origen "<City>" --pais "<Country>" --nivel "<Level>" --skills "A,B,C"`:

- `data-analyst-junior`: Data Analyst / BI / Junior Analytics (SQL, Python, Power BI, Tableau, Excel)
- `software-backend`: Backend / API / Python / Java / Go / Node
- `software-frontend`: Frontend / TypeScript / React / Vue / CSS
- `cybersecurity-devops`: DevOps / Cloud / SRE / Cybersecurity
- `product-business`: Product / Operations / Business Analyst

## Core CLI Commands

| Command | Purpose |
| :--- | :--- |
| `python -m opus_auspex init --listar` | List available role packs |
| `python -m opus_auspex doctor --sin-red` | Validate YAML configs, JSON schemas, and SQLite DB offline |
| `python -m opus_auspex importar-ofertas <file.json> [--fuente NAME] [--sin-guardar] [--db PATH]` | Normalize, filter, deduplicate, and store offers returned by Agensi tools |
| `python -m opus_auspex ofertas [--solo-bandeja] [--sin-guardar]` | Fetch & filter free built-in boards (Manfred, Tecnoempleo, RemoteOK, Arbeitnow, Himalayas, Jobicy) |
| `python -m opus_auspex limpiar [--dias 14] [--comprobar-urls] [--sin-guardar]` | Archive stale/expired offers (>14 days) and detect closed job banners |
| `python -m opus_auspex keywords --recalcular` | Recompute deterministic CV skill matches across saved offers |
| `python -m opus_auspex evaluar "Company" [--sin-guardar]` | Research, verify literal citations, score deterministically, and save |
| `python -m opus_auspex tanda [--sin-guardar]` | Batch-evaluate pending companies within `config/precios.yaml` budget caps |
| `python -m opus_auspex informe` | Generate a weekly Markdown summary in `data/informes/` |
| `python -m opus_auspex web [--puerto 8000]` | Start local FastAPI dashboard on `127.0.0.1` |
| `python -m opus_auspex demo --solo-crear` | Generate synthetic demo SQLite DB (`data/demo.sqlite`) |
| `python -m opus_auspex mcp` | Start read-only local MCP server over stdio |

## Useful Read-Only SQLite Queries (`data/agente.sqlite`)

Top ranked companies with active non-archived offers:

```sql
SELECT empresa, banda, nota_encaje, cobertura, oferta_titulo, oferta_url, oferta_fecha_publicacion
FROM v_resumen
WHERE descartada = 0 AND num_ofertas_activas > 0
ORDER BY nota_encaje DESC, cobertura DESC
LIMIT 15;
```

Fresh active offers from the last 14 days:

```sql
SELECT e.nombre AS empresa, o.titulo, o.ciudad, o.modalidad, o.fuente, o.url,
       COALESCE(NULLIF(substr(TRIM(o.fecha_publicacion), 1, 10), ''), substr(TRIM(o.visto_primera_vez), 1, 10)) AS fecha
FROM ofertas AS o
JOIN empresas AS e ON e.id = o.empresa_id
WHERE o.archivada = 0
  AND o.estado = 'Activa'
  AND fecha >= date('now', '-14 days')
ORDER BY fecha DESC
LIMIT 25;
```

## Configuration Files (`config/`)

- `config/criterios.yaml`: Role keywords, target city/country, Spain 52-province commute matrix, scoring weights, and freshness window (`archivar_ofertas_dias: 14`).
- `config/keywords.yaml`: Skill taxonomy and user CV skills (`mi_cv.tengo`).
- `config/fuentes.yaml`: Domain allowlist, `robots.txt` fail-closed policy, and 1 req/s rate limit.
- `config/precios.yaml`: Per-company token/page/search budget caps and model pricing.
