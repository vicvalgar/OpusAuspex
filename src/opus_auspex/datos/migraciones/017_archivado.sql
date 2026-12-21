-- Migración 017: archivado de ofertas y candidaturas antiguas (limpieza cada 2 semanas).
--
-- Permite archivar ofertas viejas o ya cerradas y candidaturas cerradas sin
-- borrarlas de la base de datos: siguen ahí para historial y auditoría, pero
-- dejan de saturar el triaje, el ranking activo y la vista de candidaturas.
--
-- Se recrea `v_resumen` para que:
-- - `num_ofertas_activas` cuente solo ofertas `Activa` y NO archivadas (`archivada = 0`).
-- - `mejor_oferta` priorice ofertas no archivadas (`archivada = 0`) sobre archivadas.
-- - `ultima_candidatura` priorice candidaturas no archivadas.

ALTER TABLE ofertas ADD COLUMN archivada INTEGER NOT NULL DEFAULT 0
  CHECK (archivada IN (0, 1));
ALTER TABLE ofertas ADD COLUMN archivada_en TEXT;

ALTER TABLE candidaturas ADD COLUMN archivada INTEGER NOT NULL DEFAULT 0
  CHECK (archivada IN (0, 1));
ALTER TABLE candidaturas ADD COLUMN archivada_en TEXT;

CREATE INDEX IF NOT EXISTS idx_ofertas_archivada ON ofertas(archivada, estado);
CREATE INDEX IF NOT EXISTS idx_candidaturas_archivada ON candidaturas(archivada, estado);

DROP VIEW IF EXISTS v_resumen;

CREATE VIEW v_resumen AS
WITH ultima_evaluacion AS (
  SELECT
    ev.id,
    ev.empresa_id,
    ev.fecha_consulta,
    ev.version_criterios,
    ev.excluida,
    ev.nota_encaje,
    ev.cobertura,
    ev.confianza_global,
    ev.banda,
    ROW_NUMBER() OVER (
      PARTITION BY ev.empresa_id
      ORDER BY ev.fecha_consulta DESC, ev.id DESC
    ) AS orden
  FROM evaluaciones AS ev
),
ofertas_contadas AS (
  SELECT
    o.empresa_id,
    COUNT(*) AS num_ofertas,
    SUM(CASE WHEN o.estado = 'Activa' AND o.archivada = 0 THEN 1 ELSE 0 END) AS num_ofertas_activas
  FROM ofertas AS o
  GROUP BY o.empresa_id
),
mejor_oferta AS (
  SELECT
    o.*,
    ROW_NUMBER() OVER (
      PARTITION BY o.empresa_id
      ORDER BY
        -- 0. Las ofertas no archivadas siempre van antes que las archivadas.
        o.archivada ASC,
        -- 1. Activa con fecha límite futura y legible.
        CASE
          WHEN o.estado = 'Activa'
           AND date(o.fecha_limite) IS NOT NULL
           AND date(o.fecha_limite) >= date('now') THEN 0
          -- 2. Activa sin fecha límite futura.
          WHEN o.estado = 'Activa' THEN 1
          -- 3. Cualquier otra: caducada, posible caducada o sin oferta pública.
          ELSE 2
        END ASC,
        -- Dentro del grupo 1, la fecha límite más próxima.
        CASE
          WHEN o.estado = 'Activa'
           AND date(o.fecha_limite) IS NOT NULL
           AND date(o.fecha_limite) >= date('now') THEN date(o.fecha_limite)
        END ASC,
        -- Dentro del grupo 2, la publicada más recientemente.
        CASE WHEN o.estado = 'Activa' THEN date(o.fecha_publicacion) END DESC,
        -- Desempate y grupo 3: la vista por última vez más recientemente.
        o.visto_ultima_vez DESC,
        o.id DESC
    ) AS orden
  FROM ofertas AS o
),
ultima_candidatura AS (
  SELECT
    c.*,
    ROW_NUMBER() OVER (
      PARTITION BY c.empresa_id
      ORDER BY c.archivada ASC, c.id DESC
    ) AS orden
  FROM candidaturas AS c
)
SELECT
  e.id                 AS empresa_id,
  e.nombre             AS empresa,
  e.sector             AS sector,
  e.subsector          AS subsector,
  e.web                AS web,
  e.tipo_objetivo      AS tipo_objetivo,
  e.favorita           AS favorita,
  e.descartada         AS descartada,
  e.motivo_descarte    AS motivo_descarte,

  ue.id                AS evaluacion_id,
  ue.fecha_consulta    AS fecha_consulta,
  ue.version_criterios AS version_criterios,
  ue.nota_encaje       AS nota_encaje,
  ue.cobertura         AS cobertura,
  ue.confianza_global  AS confianza_global,
  ue.banda             AS banda,
  ue.excluida          AS excluida,

  COALESCE(oc.num_ofertas, 0)        AS num_ofertas,
  COALESCE(oc.num_ofertas_activas, 0) AS num_ofertas_activas,

  mo.id                    AS oferta_id,
  mo.titulo                AS oferta_titulo,
  mo.tipo_titulo           AS oferta_tipo_titulo,
  mo.nivel                 AS oferta_nivel,
  mo.url                   AS oferta_url,
  mo.ciudad                AS oferta_ciudad,
  mo.modalidad             AS oferta_modalidad,
  mo.distancia_min         AS oferta_distancia_min,
  mo.estado                AS oferta_estado,
  mo.fecha_publicacion     AS oferta_fecha_publicacion,
  mo.fecha_limite          AS oferta_fecha_limite,
  mo.visto_ultima_vez      AS oferta_visto_ultima_vez,
  mo.archivada             AS oferta_archivada,

  uc.id                AS candidatura_id,
  uc.estado            AS candidatura_estado,
  uc.fecha_contacto    AS candidatura_fecha_contacto,
  uc.proximo_paso      AS candidatura_proximo_paso,
  uc.fecha_proximo_paso AS candidatura_fecha_proximo_paso
FROM empresas AS e
LEFT JOIN ultima_evaluacion AS ue
  ON ue.empresa_id = e.id AND ue.orden = 1
LEFT JOIN ofertas_contadas AS oc
  ON oc.empresa_id = e.id
LEFT JOIN mejor_oferta AS mo
  ON mo.empresa_id = e.id AND mo.orden = 1
LEFT JOIN ultima_candidatura AS uc
  ON uc.empresa_id = e.id AND uc.orden = 1;
