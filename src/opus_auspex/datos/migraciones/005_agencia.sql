-- Migración 005: la oferta la publica una agencia de selección.
--
-- En una oferta de agencia, `ofertas.empresa_id` es quien **publica** el
-- anuncio, no quien **contrata**, y el empleador real no está en los datos: la
-- agencia lo oculta por diseño («Contratación directamente en cliente final»).
-- Medido sobre la base real: la extracción del empleador corrió sobre 20 ofertas
-- útiles y dio 0 con empleador y 20 en `No verificado`. Gastar una llamada al
-- modelo en un nombre que no existe es tirar dinero.
--
-- `publicada_por_agencia` marca esas ofertas para que `opus-auspex empleador` no las
-- procese (salvo con `--incluir-agencias`). **No las descarta**: el puesto y el
-- lugar son reales y la oferta sirve para postularse. Es una marca, no un
-- descarte, y por eso es una columna y no un `tipo_titulo = 'Descartado'`.
--
-- El CHECK de 0/1 es el mismo patrón que el resto de banderas del esquema
-- (`favorita`, `descartada`): un valor raro falla en vez de guardarse como
-- variante silenciosa.
--
-- `NOT NULL DEFAULT 0` y no una columna opcional: las filas que ya estaban se
-- quedan en 0, que es lo honesto —no se puede marcar hacia atrás sin volver a
-- mirar la oferta— y se marcan en la siguiente ingesta de la misma URL, que
-- recalcula la marca con los datos de ahora.

ALTER TABLE ofertas ADD COLUMN publicada_por_agencia INTEGER NOT NULL DEFAULT 0
  CHECK (publicada_por_agencia IN (0, 1));
