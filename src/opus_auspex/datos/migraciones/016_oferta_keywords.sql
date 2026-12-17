-- Migración 016: tabla de keywords detectadas por oferta (determinista, sin LLM).
-- Permite cruzar el mercado real de ofertas guardadas con el inventario del CV.

CREATE TABLE IF NOT EXISTS oferta_keywords (
  oferta_id  INTEGER NOT NULL REFERENCES ofertas(id) ON DELETE CASCADE,
  keyword    TEXT NOT NULL,
  categoria  TEXT NOT NULL,
  en_titulo  INTEGER NOT NULL DEFAULT 0 CHECK (en_titulo IN (0, 1)),
  en_desc    INTEGER NOT NULL DEFAULT 0 CHECK (en_desc IN (0, 1)),
  PRIMARY KEY (oferta_id, keyword)
);

CREATE INDEX IF NOT EXISTS idx_oferta_keywords_keyword ON oferta_keywords(keyword);
CREATE INDEX IF NOT EXISTS idx_oferta_keywords_categoria ON oferta_keywords(categoria);
