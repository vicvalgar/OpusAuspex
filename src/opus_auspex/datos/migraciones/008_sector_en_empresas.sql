-- Migración 008: el sector de la ficha llega a `empresas.sector` (S12 de
-- odd/tasks/usarlo-a-diario.md).
--
-- `v_resumen` (003, recreada en 007) expone `e.sector`, una columna de
-- `empresas`, pero **nadie la escribía**: el sector viaja dentro de
-- `evaluaciones.ficha_json` como `datos.sector.valor` y se perdía al guardar.
-- Medido el 2026-11-08 sobre la base real: 30 de 49 fichas tenían sector
-- confirmado y la vista devolvía vacío en las 49, así que el filtro por sector
-- de la web no tenía nada que ofrecer. Evidencia: «no me gusta que los sectores
-- no están identificados en las webs, creo que eso no es difícil y no está
-- hecho».
--
-- Desde esta migración `guardar_evaluacion` copia el dato al guardar, así que
-- esta sentencia solo arregla lo que ya estaba guardado. Se puede aplicar dos
-- veces sin daño: la condición `sector` vacío la deja sin trabajo la segunda.
--
-- Se rellena desde la **última** evaluación de cada empresa, con el mismo orden
-- que usa `ultima_evaluacion` de `v_resumen` (`fecha_consulta DESC, id DESC`):
-- si la vista y el relleno no ordenaran igual, la columna y la ficha de la que
-- sale podrían ser de pasadas distintas.
--
-- No se copian las **no respuestas**, por la misma razón que en Python:
--
--   - `tipo = 'no_verificado'`: el verificador degradó el dato.
--   - valor vacío o `No verificado`: no hay sector que escribir.
--
-- Escribir "No verificado" en la columna lo haría pasar por un sector de
-- verdad; `NULL` es la respuesta honesta y la web ya sabe decir «sin
-- verificar» cuando la columna está vacía (AGENTS.md).
--
-- `json_valid` protege la migración de una `ficha_json` corrupta: sin él,
-- `json_extract` aborta la migración entera y la base se queda a medio
-- actualizar. Una ficha ilegible se trata como no respuesta, que es lo que es.
--
-- `subsector` no se toca: la ficha no tiene ese campo, así que rellenarlo sería
-- inventar el dato.

WITH ultima AS (
  SELECT
    ev.empresa_id,
    CASE
      WHEN json_valid(ev.ficha_json)
        THEN TRIM(COALESCE(json_extract(ev.ficha_json, '$.datos.sector.valor'), ''))
      ELSE ''
    END AS sector,
    CASE
      WHEN json_valid(ev.ficha_json)
        THEN COALESCE(json_extract(ev.ficha_json, '$.datos.sector.tipo'), '')
      ELSE ''
    END AS tipo,
    ROW_NUMBER() OVER (
      PARTITION BY ev.empresa_id
      ORDER BY ev.fecha_consulta DESC, ev.id DESC
    ) AS orden
  FROM evaluaciones AS ev
)
UPDATE empresas
SET sector = (
  SELECT u.sector
  FROM ultima AS u
  WHERE u.empresa_id = empresas.id AND u.orden = 1
)
WHERE COALESCE(empresas.sector, '') = ''
  AND EXISTS (
    SELECT 1
    FROM ultima AS u
    WHERE u.empresa_id = empresas.id
      AND u.orden = 1
      AND u.tipo <> 'no_verificado'
      AND u.sector <> ''
      AND u.sector <> 'No verificado'
  );
