-- Migración 014: Ofertas saltadas en el modo triaje sin descartar la empresa.
-- Permite omitir una oferta concreta que no encaja y seguir valorando la empresa
-- (o pasar a su siguiente oferta activa).

CREATE TABLE IF NOT EXISTS triaje_ofertas (
  oferta_id INTEGER PRIMARY KEY REFERENCES ofertas(id) ON DELETE CASCADE,
  voto      TEXT NOT NULL CHECK (voto IN ('saltar', 'dislike')),
  fecha     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_triaje_ofertas_fecha ON triaje_ofertas(fecha);
