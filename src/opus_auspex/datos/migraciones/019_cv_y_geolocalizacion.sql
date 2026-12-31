-- Migración 019: Memoria persistente del CV y caché de geolocalización OSM.
--
-- - `cv_perfil`: guarda el último CV subido o pegado (nombre de archivo, texto
--   extraído, keywords detectadas y fecha) para recordarlo entre sesiones,
--   reanalizarlo cuando cambie `config/keywords.yaml` y sugerir `cv_usado` al
--   crear una candidatura.
-- - `empresa_geo`: guarda las coordenadas de la sede y la ruta en coche
--   calculada con OpenStreetMap (Nominatim + OSRM) hacia `ubicacion.origen`.
-- - `geo_origen_cache`: cachea las coordenadas del municipio de origen para no
--   volver a consultarlo.

CREATE TABLE IF NOT EXISTS cv_perfil (
  id              INTEGER PRIMARY KEY CHECK (id = 1),
  nombre_archivo  TEXT NOT NULL,
  texto_cv        TEXT NOT NULL,
  keywords_json   TEXT NOT NULL,
  actualizado_en  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS empresa_geo (
  empresa_id      INTEGER PRIMARY KEY REFERENCES empresas(id) ON DELETE CASCADE,
  consulta        TEXT NOT NULL,
  direccion       TEXT,
  lat             REAL,
  lon             REAL,
  origen_nombre   TEXT,
  origen_lat      REAL,
  origen_lon      REAL,
  distancia_km    REAL,
  minutos_coche   INTEGER,
  marca_distancia TEXT,
  estado          TEXT NOT NULL CHECK (estado IN ('ok', 'no_encontrada', 'error')),
  fuente_geo_url  TEXT,
  fuente_ruta_url TEXT,
  actualizado_en  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS geo_origen_cache (
  nombre_normalizado TEXT PRIMARY KEY,
  nombre             TEXT NOT NULL,
  lat                REAL NOT NULL,
  lon                REAL NOT NULL,
  fuente_url         TEXT NOT NULL,
  actualizado_en     TEXT NOT NULL
);
