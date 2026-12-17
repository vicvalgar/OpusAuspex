-- Migración 003: vista `v_resumen` (Fase 3 de docs/04_PLAN_POR_FASES.md).
--
-- Espejo de docs/02_ESQUEMA_DATOS.md, sección "Vista para exportación". La 001
-- anunciaba la vista en la 002, pero la 002 se gastó en `cache_robots`, así que
-- la vista llega aquí.
--
-- Una fila por empresa, con:
--   - su ÚLTIMA evaluación (por `fecha_consulta` y, a igualdad, por `id`),
--   - cuántas ofertas tiene registradas y cuántas están activas,
--   - su MEJOR oferta, con la regla de docs/02,
--   - su última candidatura.
--
-- Regla de "mejor oferta" (docs/02_ESQUEMA_DATOS.md), en este orden:
--   1. la `Activa` con `fecha_limite` más próxima y futura,
--   2. si no hay, la `Activa` más reciente por `fecha_publicacion`,
--   3. si no hay, la de `visto_ultima_vez` más reciente,
--   4. en track `prospeccion` no hay oferta: los campos de oferta salen NULL.
--
-- El orden de las reglas no es decorativo: una oferta `Activa` sin fecha límite
-- gana a una `Caducada` vista ayer, porque la activa sigue viva.
--
-- `date()` de SQLite devuelve NULL con una fecha que no entiende ("15/03/2027",
-- por ejemplo). Esa oferta no cuenta como "con fecha límite futura" y se ordena
-- por las reglas siguientes. Es lo honesto: una fecha ilegible no es una fecha
-- futura, y dar por buena la comparación de texto la colaría como la más
-- próxima por puro orden alfabético.
--
-- `LEFT JOIN` desde `empresas`: una empresa sin evaluar (dada de alta en
-- prospección y todavía sin pasar por el investigador) también es una fila, con
-- la nota a NULL. Esconderla haría que el ranking olvidara empresas que la
-- persona ya apuntó.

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
    SUM(CASE WHEN o.estado = 'Activa' THEN 1 ELSE 0 END) AS num_ofertas_activas
  FROM ofertas AS o
  GROUP BY o.empresa_id
),
mejor_oferta AS (
  SELECT
    o.*,
    ROW_NUMBER() OVER (
      PARTITION BY o.empresa_id
      ORDER BY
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
        -- Dentro del grupo 1, la fecha límite más próxima. NULL en los demás
        -- grupos, que ya están separados por la clave anterior.
        CASE
          WHEN o.estado = 'Activa'
           AND date(o.fecha_limite) IS NOT NULL
           AND date(o.fecha_limite) >= date('now') THEN date(o.fecha_limite)
        END ASC,
        -- Dentro del grupo 2, la publicada más recientemente. Una oferta sin
        -- `fecha_publicacion` queda detrás de las que sí la tienen.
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
      ORDER BY c.id DESC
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
  mo.url                   AS oferta_url,
  mo.ciudad                AS oferta_ciudad,
  mo.modalidad             AS oferta_modalidad,
  mo.distancia_min         AS oferta_distancia_min,
  mo.estado                AS oferta_estado,
  mo.fecha_publicacion     AS oferta_fecha_publicacion,
  mo.fecha_limite          AS oferta_fecha_limite,
  mo.visto_ultima_vez      AS oferta_visto_ultima_vez,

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
