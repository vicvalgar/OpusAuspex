-- Migración 007: el nivel de la oferta (S2 de odd/tasks/buscar-mejor.md).
--
-- El filtro ya clasifica el **rol** del título (`tipo_titulo`: Válido,
-- Relacionado, Descartado), pero no decía nada del **nivel**: «junior»,
-- «becario», «prácticas», «intern» o «trainee» no se guardaban en ningún sitio,
-- así que esas ofertas eran invisibles como lo que son. La petición fue literal:
-- «Me gustaría eso ver ofertas de junior o de becario barra intern».
--
-- `nivel` es una columna **aparte** de `tipo_titulo` y no lo sustituye: una
-- oferta puede ser un puesto de datos válido (`Válido`) y de prácticas a la vez.
-- Mezclar las dos cosas en una columna perdería una de las dos.
--
-- Valores admitidos, los cuatro que devuelve `opus_auspex.ofertas.filtro.nivel_de_titulo`:
--
--   junior      el título dice «junior» y nada más específico.
--   becario     el título dice «becario» o «beca».
--   practicas   el título dice «prácticas» / «practicas».
--   trainee     el título dice «trainee», «intern», «internship» o «graduate».
--
-- El CHECK es el mismo patrón que el resto de enums de `ofertas`: un valor raro
-- falla en vez de guardarse como variante silenciosa. Se admite NULL porque
-- NULL es la respuesta honesta a «este título no dice el nivel»: no se rellena
-- con una suposición (AGENTS.md).
--
-- `ALTER TABLE ... ADD COLUMN` y no una tabla nueva: `ofertas` ya tiene datos
-- reales y SQLite admite añadir la columna sin reescribir la tabla. Las filas
-- que ya estaban se quedan con NULL: el nivel se deduce del título y **no** se
-- recalcula aquí, porque duplicar en SQL la lista de palabras del filtro sería
-- una segunda fuente de verdad que se desincroniza a la primera corrección. Se
-- rellena en la siguiente ingesta de la misma URL, que recalcula el nivel con
-- los datos de ahora.
--
-- La vista `v_resumen` (003) se recrea para exponer `oferta_nivel`: el ranking
-- lee de la vista y no de `ofertas`, así que sin esta columna la etiqueta no
-- tendría de dónde salir. Lo único que cambia de la vista es la columna nueva,
-- al lado de `oferta_tipo_titulo`, que es su sitio: las dos describen el título
-- de la misma oferta. El resto de la definición está copiado de la 003 tal cual
-- (regla de «mejor oferta» incluida), porque `CREATE VIEW` no admite añadir una
-- columna sin volver a escribir la consulta entera.
--
-- `DROP VIEW` antes del `CREATE VIEW`: `CREATE VIEW IF NOT EXISTS` no
-- redefiniría la vista que ya existe, y `CREATE OR REPLACE` no existe en SQLite.

ALTER TABLE ofertas ADD COLUMN nivel TEXT
  CHECK (nivel IS NULL OR nivel IN ('junior', 'becario', 'practicas', 'trainee'));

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
  -- Migración 007: el nivel del título (junior, becario, practicas, trainee).
  mo.nivel                 AS oferta_nivel,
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
