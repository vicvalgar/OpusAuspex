-- Migración 011: Almacén de resúmenes locales generados con modelos de Ollama (Nemotron/Gemma).

CREATE TABLE IF NOT EXISTS resumenes_locales (
  empresa_id INTEGER PRIMARY KEY REFERENCES empresas(id) ON DELETE CASCADE,
  resumen    TEXT NOT NULL,
  modelo     TEXT NOT NULL,
  creado_en  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_resumenes_empresa ON resumenes_locales(empresa_id);
