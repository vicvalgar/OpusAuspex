-- Migración 021: Precisión y origen de la dirección en `empresa_geo`.
--
-- Permite distinguir una dirección exacta o POI de la empresa frente a un
-- centroide de municipio (p. ej. "Sevilla, Andalucía, España" -> 19 min desde
-- la ubicación de origen aunque la oficina real esté en la periferia a >28 min).
--
-- - `precision`: 'exacta' | 'zona' | 'ciudad' (NULL en filas previas).
-- - `fuente_direccion`: 'web_cache' | 'ficha' | 'osm_empresa' | 'ciudad_aprox' | 'manual'.

ALTER TABLE empresa_geo ADD COLUMN precision TEXT;
ALTER TABLE empresa_geo ADD COLUMN fuente_direccion TEXT;
