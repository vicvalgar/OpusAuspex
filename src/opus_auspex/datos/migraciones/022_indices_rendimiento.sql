-- Índices de rendimiento sobre consultas frecuentes de web, agente y CRM.
-- Todos se crean con IF NOT EXISTS para que la migración sea segura y repetible.

-- Última evaluación por empresa (v_resumen, ranking, detalle): evita temp B-tree.
CREATE INDEX IF NOT EXISTS idx_evaluaciones_empresa_reciente
    ON evaluaciones(empresa_id, fecha_consulta DESC, id DESC);

-- Ofertas activas por empresa (v_resumen, detalle, triaje, operaciones).
CREATE INDEX IF NOT EXISTS idx_ofertas_empresa_estado
    ON ofertas(empresa_id, archivada, estado, id DESC);

-- Candidaturas por empresa y por oferta (v_resumen, detalle, CRM, operaciones).
CREATE INDEX IF NOT EXISTS idx_candidaturas_empresa_arch
    ON candidaturas(empresa_id, archivada, id DESC);

CREATE INDEX IF NOT EXISTS idx_candidaturas_oferta
    ON candidaturas(oferta_id);

-- Última ejecución por empresa y tipo (operaciones, lotes, diagnóstico).
CREATE INDEX IF NOT EXISTS idx_ejecuciones_empresa_tipo
    ON ejecuciones(empresa_id, tipo, id DESC);

-- Claves foráneas sin índice en tablas de alto volumen / CASCADE.
CREATE INDEX IF NOT EXISTS idx_interacciones_ejecucion
    ON interacciones_modelo(ejecucion_id);

CREATE INDEX IF NOT EXISTS idx_empresa_alias_empresa
    ON empresa_alias(empresa_id);

-- Duplica la clave primaria de resumenes_locales(empresa_id).
DROP INDEX IF EXISTS idx_resumenes_empresa;
