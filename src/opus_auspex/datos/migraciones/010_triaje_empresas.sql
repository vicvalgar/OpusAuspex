-- Migración 010: Triaje rápido de empresas ("Modo Tinder").
-- Permite clasificar manualmente empresas con 'like', 'superlike' o 'dislike'.

CREATE TABLE IF NOT EXISTS triaje_empresas (
  empresa_id INTEGER PRIMARY KEY REFERENCES empresas(id) ON DELETE CASCADE,
  voto       TEXT NOT NULL CHECK (voto IN ('like', 'superlike', 'dislike')),
  fecha      TEXT NOT NULL,
  notas      TEXT
);

CREATE INDEX IF NOT EXISTS idx_triaje_fecha ON triaje_empresas(fecha);
