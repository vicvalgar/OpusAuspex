-- Migración 002: caché de robots.txt (S2 de odd/tasks/fase-1a-herramientas-http.md).
--
-- Tabla PROPIA, no `cache_paginas`: un robots.txt no es una fuente citable y no
-- debe poder acabar en `fuentes.cita`. Mezclarlos permitiría citar un robots.txt
-- como evidencia de un dato de empresa.
--
-- `http_status` guarda el código observado; 404 y 410 significan "no hay
-- robots.txt" y por tanto se permite. `contenido` es el cuerpo en texto y queda
-- NULL cuando no se pudo decodificar (contenido ilegible = se deniega).
--
-- Los fallos de red y los timeouts NO se cachean: son transitorios y cachearlos
-- bloquearía el dominio 24 h por un corte de un segundo.

CREATE TABLE cache_robots (
  dominio       TEXT PRIMARY KEY,
  descargado_en TEXT NOT NULL,
  http_status   INTEGER NOT NULL,
  contenido     TEXT
);

CREATE INDEX idx_cache_robots_fecha ON cache_robots(descargado_en);
