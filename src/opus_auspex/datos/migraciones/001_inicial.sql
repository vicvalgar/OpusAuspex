-- Migración 001: esquema inicial de OpusAuspex.
-- Espejo de docs/02_ESQUEMA_DATOS.md. Si cambia uno, cambia el otro.
--
-- Los enums cerrados llevan CHECK: un valor con la tilde cambiada falla en vez
-- de guardarse como variante silenciosa.
--
-- `v_resumen` NO está aquí: llega en la migración 002, en la Fase 3, porque su
-- regla de "mejor oferta" depende de datos reales que todavía no existen.

CREATE TABLE empresas (
  id                 INTEGER PRIMARY KEY,
  nombre             TEXT NOT NULL,
  nombre_normalizado TEXT NOT NULL UNIQUE,
  sector             TEXT,
  subsector          TEXT,
  web                TEXT UNIQUE,
  tipo_objetivo      TEXT NOT NULL DEFAULT 'oferta'
                     CHECK (tipo_objetivo IN ('oferta', 'prospeccion')),
  favorita           INTEGER NOT NULL DEFAULT 0 CHECK (favorita IN (0, 1)),
  descartada         INTEGER NOT NULL DEFAULT 0 CHECK (descartada IN (0, 1)),
  motivo_descarte    TEXT,
  creada_en          TEXT NOT NULL
);

CREATE TABLE empresa_alias (
  alias      TEXT PRIMARY KEY,
  empresa_id INTEGER NOT NULL REFERENCES empresas(id) ON DELETE CASCADE
);

CREATE TABLE evaluaciones (
  id                INTEGER PRIMARY KEY,
  empresa_id        INTEGER NOT NULL REFERENCES empresas(id) ON DELETE CASCADE,
  fecha_consulta    TEXT NOT NULL,
  version_criterios INTEGER NOT NULL,
  ficha_json        TEXT NOT NULL,
  excluida          INTEGER NOT NULL DEFAULT 0 CHECK (excluida IN (0, 1)),
  nota_encaje       REAL CHECK (nota_encaje IS NULL OR (nota_encaje >= 0 AND nota_encaje <= 10)),
  cobertura         REAL NOT NULL CHECK (cobertura >= 0 AND cobertura <= 1),
  confianza_global  TEXT NOT NULL CHECK (confianza_global IN ('Alta', 'Media', 'Baja')),
  banda             TEXT NOT NULL CHECK (banda IN (
                      'Prioridad alta', 'Candidatar', 'Reserva', 'Descartar', 'Excluida')),
  UNIQUE (empresa_id, fecha_consulta, version_criterios)
);

CREATE TABLE subnotas (
  evaluacion_id INTEGER NOT NULL REFERENCES evaluaciones(id) ON DELETE CASCADE,
  criterio      TEXT NOT NULL,
  nota          REAL NOT NULL CHECK (nota >= 0 AND nota <= 10),
  peso          REAL NOT NULL CHECK (peso >= 0 AND peso <= 100),
  evidencia     TEXT,
  no_verificado INTEGER NOT NULL DEFAULT 0 CHECK (no_verificado IN (0, 1)),
  PRIMARY KEY (evaluacion_id, criterio)
);

CREATE TABLE fuentes (
  id              INTEGER PRIMARY KEY,
  evaluacion_id   INTEGER REFERENCES evaluaciones(id) ON DELETE CASCADE,
  campo           TEXT,
  url             TEXT NOT NULL,
  fecha           TEXT NOT NULL,
  cita            TEXT NOT NULL,
  http_status     INTEGER,
  cita_encontrada INTEGER NOT NULL DEFAULT 0 CHECK (cita_encontrada IN (0, 1)),
  verificada      INTEGER NOT NULL DEFAULT 0 CHECK (verificada IN (0, 1))
);

CREATE TABLE ofertas (
  id                    INTEGER PRIMARY KEY,
  empresa_id            INTEGER NOT NULL REFERENCES empresas(id) ON DELETE CASCADE,
  titulo                TEXT NOT NULL,
  tipo_titulo           TEXT CHECK (tipo_titulo IS NULL OR tipo_titulo IN (
                          'Válido', 'Relacionado', 'Descartado')),
  url                   TEXT NOT NULL UNIQUE,
  pais                  TEXT,
  ciudad                TEXT,
  modalidad             TEXT CHECK (modalidad IS NULL OR modalidad IN (
                          'Presencial', 'Híbrido', 'Remoto', 'Extranjero')),
  distancia_min         INTEGER CHECK (distancia_min IS NULL OR distancia_min >= 0),
  retribucion_texto     TEXT,
  periodo_incorporacion TEXT,
  duracion_texto        TEXT,
  compatible_200h       TEXT CHECK (compatible_200h IS NULL OR compatible_200h IN (
                          'Compatible', 'Incompatible', 'No verificado')),
  fecha_publicacion     TEXT,
  fecha_limite          TEXT,
  estado                TEXT CHECK (estado IS NULL OR estado IN (
                          'Activa', 'Caducada', 'Posible caducada', 'Sin oferta pública')),
  visto_primera_vez     TEXT NOT NULL,
  visto_ultima_vez      TEXT NOT NULL
);

CREATE TABLE candidaturas (
  id                 INTEGER PRIMARY KEY,
  empresa_id         INTEGER NOT NULL REFERENCES empresas(id) ON DELETE CASCADE,
  oferta_id          INTEGER REFERENCES ofertas(id) ON DELETE SET NULL,
  estado             TEXT NOT NULL DEFAULT 'Pendiente' CHECK (estado IN (
                       'Pendiente', 'Enviada', 'Entrevista', 'Oferta', 'Descartada', 'Sin respuesta')),
  fecha_contacto     TEXT,
  contacto           TEXT,
  proximo_paso       TEXT,
  fecha_proximo_paso TEXT,
  notas              TEXT
);

CREATE TABLE ejecuciones (
  id                 INTEGER PRIMARY KEY,
  inicio             TEXT NOT NULL,
  fin                TEXT,
  tipo               TEXT NOT NULL CHECK (tipo IN (
                       'investigacion', 'verificacion', 'reverificacion', 'ingesta')),
  empresa_id         INTEGER REFERENCES empresas(id) ON DELETE SET NULL,
  modelo             TEXT,
  tokens_entrada     INTEGER CHECK (tokens_entrada IS NULL OR tokens_entrada >= 0),
  tokens_salida      INTEGER CHECK (tokens_salida IS NULL OR tokens_salida >= 0),
  busquedas          INTEGER CHECK (busquedas IS NULL OR busquedas >= 0),
  paginas_leidas     INTEGER CHECK (paginas_leidas IS NULL OR paginas_leidas >= 0),
  coste_estimado_eur REAL CHECK (coste_estimado_eur IS NULL OR coste_estimado_eur >= 0),
  resultado          TEXT CHECK (resultado IS NULL OR resultado IN (
                       'ok', 'error', 'tope_alcanzado')),
  error              TEXT
);

CREATE TABLE interacciones_modelo (
  id              INTEGER PRIMARY KEY,
  ejecucion_id    INTEGER NOT NULL REFERENCES ejecuciones(id) ON DELETE CASCADE,
  rol             TEXT NOT NULL CHECK (rol IN ('investigador', 'verificador')),
  modelo          TEXT NOT NULL,
  prompt_hash     TEXT NOT NULL,
  respuesta_cruda TEXT,
  herramienta     TEXT,
  url             TEXT,
  http_status     INTEGER,
  creado_en       TEXT NOT NULL
);

CREATE TABLE cache_paginas (
  url           TEXT PRIMARY KEY,
  descargado_en TEXT NOT NULL,
  http_status   INTEGER NOT NULL,
  content_type  TEXT,
  texto         TEXT,
  bytes         INTEGER CHECK (bytes IS NULL OR bytes >= 0)
);

CREATE INDEX idx_cache_fecha ON cache_paginas(descargado_en);
CREATE INDEX idx_evaluaciones_empresa ON evaluaciones(empresa_id, fecha_consulta DESC);
CREATE INDEX idx_ofertas_empresa ON ofertas(empresa_id);
CREATE INDEX idx_ofertas_limite ON ofertas(fecha_limite);
CREATE INDEX idx_ejecuciones_inicio ON ejecuciones(inicio DESC);
CREATE INDEX idx_fuentes_evaluacion ON fuentes(evaluacion_id);
