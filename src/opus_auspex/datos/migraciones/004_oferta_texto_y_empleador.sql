-- Migración 004: texto de la oferta y empleador real (S1-S6).
--
-- `ofertas.empresa_id` es **quien publica** el anuncio, y en las ofertas de una
-- agencia de selección eso no es **quien contrata**. Medido sobre la base real:
-- de 643 empresas sin evaluar, 18 tenían ofertas útiles y ninguna tenía web ni
-- sector, porque eran Michael Page, Digital Talent Agency, Baoss, PANEL
-- Sistemas. Para postularse da igual; para el track de prospección no: evaluar a
-- la agencia no dice nada de la empresa donde se trabajaría.
--
-- Tres columnas nuevas, todas opcionales:
--
--   descripcion     el texto de la oferta. El adaptador de Tecnoempleo ya lo
--                   extraía y se perdía al no haber columna. Sin texto no hay
--                   de dónde sacar el empleador, así que esta columna va
--                   primero. Se guarda recortado a `MAX_CARACTERES_DESCRIPCION`
--                   (opus_auspex.ofertas.ingesta): lo que no se guarda no se puede
--                   citar, y lo que se guarda es lo que se le manda al modelo.
--   empleador       el nombre de la empresa que contrata, extraído del texto.
--   empleador_cita  el fragmento **literal** del texto que respalda ese nombre.
--                   Sin cita no hay dato (AGENTS.md), así que un empleador sin
--                   cita no se guarda: se guarda `No verificado`.
--
-- `empleador` **no sustituye** a `empresa_id` (S6): la agencia sigue siendo
-- quien publica, y eso es un dato. Por eso son columnas aparte y no un cambio
-- de `empresa_id`.
--
-- `ALTER TABLE ... ADD COLUMN` y no una tabla nueva: la tabla `ofertas` ya tiene
-- datos reales y SQLite admite añadir columnas sin reescribir la tabla. Las
-- filas que ya estaban se quedan con NULL en las tres: no se inventa el texto
-- de una oferta que no se guardó, y no se inventa un empleador.
--
-- No hay CHECK en estas columnas: `empleador` admite el marcador `No verificado`
-- y cualquier nombre, y `descripcion` es texto libre de una página ajena.

ALTER TABLE ofertas ADD COLUMN descripcion TEXT;
ALTER TABLE ofertas ADD COLUMN empleador TEXT;
ALTER TABLE ofertas ADD COLUMN empleador_cita TEXT;
