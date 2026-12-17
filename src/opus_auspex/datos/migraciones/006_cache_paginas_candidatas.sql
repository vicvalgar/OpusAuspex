-- Páginas candidatas descubiertas al leer la raíz de un sitio.
--
-- Se guardan junto a la página porque solo se pueden calcular con el HTML
-- delante: después de extraer el texto los enlaces ya no están, así que una
-- lectura servida desde la caché no podría volver a deducirlas. Es un JSON con
-- la lista, o NULL cuando la página no es la raíz del sitio o no se calculó.
--
-- No es una fuente citable: es una pista para el agente sobre qué leer después.

ALTER TABLE cache_paginas ADD COLUMN paginas_candidatas TEXT;
