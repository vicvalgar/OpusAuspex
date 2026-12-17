-- Migración 013: Registrar la fuente de origen de empresas y ofertas.
-- Permite mostrar en el triaje y en las fichas de dónde salió cada empresa
-- (Manfred, Tecnoempleo, LinkedIn (Correo), SpanishTopTech MCP, SpainTechRadar,
-- Sevilla Tech Park, Aerópolis, etc.).

ALTER TABLE empresas ADD COLUMN fuente_origen TEXT;
ALTER TABLE ofertas ADD COLUMN fuente TEXT;

CREATE INDEX IF NOT EXISTS idx_empresas_fuente_origen ON empresas(fuente_origen);
