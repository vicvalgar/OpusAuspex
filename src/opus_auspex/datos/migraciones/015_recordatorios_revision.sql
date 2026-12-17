-- Migración 015: recordatorios de revisión periódica de páginas externas.
-- Permite guardar páginas concretas (por ejemplo bolsas o portales) para que
-- la web local recuerde revisarlas cada N días (por defecto, 1 vez a la semana).

CREATE TABLE recordatorios_revision (
  id              INTEGER PRIMARY KEY,
  nombre          TEXT NOT NULL,
  url             TEXT,
  cada_dias       INTEGER NOT NULL DEFAULT 7 CHECK (cada_dias >= 1),
  ultima_revision TEXT,
  creado_en       TEXT NOT NULL
);
