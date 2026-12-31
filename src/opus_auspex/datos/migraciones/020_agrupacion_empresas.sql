-- Migración 020: Agrupación jerárquica no destructiva de empresas y divisiones.
--
-- Permite mostrar una sola línea desplegable por familia de marca en Explorar
-- (`/`) —por ejemplo `Accenture` con `Accenture`, `Accenture España` y
-- `Accenture DACH`, o `Airbus` con `Airbus Defence and Space`— sin borrar
-- filas ni mezclar evaluaciones o historiales.
--
-- `v_resumen` no se altera para mantener compatibilidad total con lectores
-- externos y pruebas existentes.

ALTER TABLE empresas ADD COLUMN empresa_padre_id INTEGER REFERENCES empresas(id) ON DELETE SET NULL;
ALTER TABLE empresas ADD COLUMN tipo_relacion TEXT
  CHECK (tipo_relacion IS NULL OR tipo_relacion IN ('matriz', 'variante_geo', 'variante_legal', 'division'));

CREATE INDEX IF NOT EXISTS idx_empresas_padre ON empresas(empresa_padre_id);
