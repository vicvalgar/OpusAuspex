-- Migración 009: `sector` entra en el CHECK de `ejecuciones.tipo` (S17 de
-- odd/tasks/usarlo-a-diario.md).
--
-- `opus-auspex sectores` completa `empresas.sector` con una página y una llamada al
-- modelo por empresa, y hasta hoy registraba esa lectura como
-- `tipo = 'investigacion'`. Así se mezclaba con las investigaciones de verdad y
-- cualquier recuento por tipo mentía: el gasto de completar sectores se sumaba
-- al de las fichas de ocho campos. El CHECK de la 001 es cerrado, así que el
-- valor nuevo necesita una migración.
--
-- SQLite no sabe quitar ni ampliar un CHECK con `ALTER TABLE`, así que hay que
-- reconstruir la tabla: crear-copiar-borrar-renombrar. Lo que hay que conservar
-- y por qué:
--
--   - **Las filas y sus `id`.** `interacciones_modelo.ejecucion_id` apunta a
--     ellos; renumerar rompería la auditoría de qué contestó el modelo. El `id`
--     se copia explícitamente en vez de dejar que se autogenere.
--   - **Todas las columnas y todos los CHECK de la 001**, copiados tal cual. Lo
--     único que cambia es la lista de `tipo`, que gana `'sector'`.
--   - **`empresa_id ... ON DELETE SET NULL` y el `ON DELETE CASCADE` de
--     `interacciones_modelo`.** Sin ellos, borrar una empresa rompería y borrar
--     una ejecución dejaría interacciones huérfanas.
--   - **El índice `idx_ejecuciones_inicio` de la 001.** `DROP TABLE` se lleva
--     sus índices, así que se recrea al final.
--
-- `PRAGMA foreign_keys = OFF` alrededor del baile, y no dentro de la
-- transacción, porque el PRAGMA no se puede cambiar con una transacción abierta.
-- Desactivarlo hace falta por dos razones: `DROP TABLE ejecuciones` con las
-- claves activas ejecuta un `DELETE FROM` implícito que se llevaría por delante
-- las `interacciones_modelo` en cascada, y con las claves activas un
-- `ALTER TABLE ... RENAME TO` reescribiría el `REFERENCES ejecuciones` de
-- `interacciones_modelo` para apuntar al nombre temporal. Al terminar se vuelve
-- a activar: `conectar` las deja activas y esta migración no puede dejarlas
-- apagadas para el resto de la sesión.
--
-- **Las filas que ya existen no se reescriben.** No se puede distinguir una
-- lectura vieja de `opus-auspex sectores` (registrada como `'investigacion'`) de una
-- investigación de verdad: las dos tienen el mismo `tipo`, y adivinarlo por el
-- número de páginas leídas o por `herramienta = 'sector'` de
-- `interacciones_modelo` sería inventar historia. Se deja como está y se dice
-- aquí: los recuentos anteriores a esta migración siguen mezclando las dos
-- cosas, y a partir de ahora ya no.

PRAGMA foreign_keys = OFF;

BEGIN;

CREATE TABLE ejecuciones_nueva (
  id                 INTEGER PRIMARY KEY,
  inicio             TEXT NOT NULL,
  fin                TEXT,
  tipo               TEXT NOT NULL CHECK (tipo IN (
                       'investigacion', 'verificacion', 'reverificacion', 'ingesta',
                       'sector')),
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

INSERT INTO ejecuciones_nueva
  (id, inicio, fin, tipo, empresa_id, modelo, tokens_entrada, tokens_salida,
   busquedas, paginas_leidas, coste_estimado_eur, resultado, error)
SELECT
   id, inicio, fin, tipo, empresa_id, modelo, tokens_entrada, tokens_salida,
   busquedas, paginas_leidas, coste_estimado_eur, resultado, error
FROM ejecuciones;

DROP TABLE ejecuciones;

ALTER TABLE ejecuciones_nueva RENAME TO ejecuciones;

CREATE INDEX idx_ejecuciones_inicio ON ejecuciones(inicio DESC);

COMMIT;

PRAGMA foreign_keys = ON;
