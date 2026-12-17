-- Migración 012: Campos extra para resúmenes enriquecidos por Nemotron.
-- Añade columnas para LinkedIn, Glassdoor, número de empleados y sedes.

-- Migración 012: Campos extra para resúmenes enriquecidos por Nemotron.
-- Añade columnas para LinkedIn, Glassdoor, número de empleados y sedes.

ALTER TABLE resumenes_locales ADD COLUMN linkedin TEXT;
ALTER TABLE resumenes_locales ADD COLUMN glassdoor TEXT;
ALTER TABLE resumenes_locales ADD COLUMN empleados INTEGER;
ALTER TABLE resumenes_locales ADD COLUMN sedes TEXT; -- JSON codificado de lista de sedes

-- Índice para consultas rápidas por LinkedIn/Glassdoor (opcional)
CREATE INDEX IF NOT EXISTS idx_resumenes_linkedin ON resumenes_locales(linkedin);
CREATE INDEX IF NOT EXISTS idx_resumenes_glassdoor ON resumenes_locales(glassdoor);

