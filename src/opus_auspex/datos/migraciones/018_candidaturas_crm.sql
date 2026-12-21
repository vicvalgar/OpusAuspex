-- Migración 018: Mini-CRM de candidaturas (trazabilidad, timeline y métricas).
--
-- Añade campos opcionales a `candidaturas` sin romper filas existentes:
-- - `cv_usado`: nombre o versión del CV enviado.
-- - `canal`: vía por la que se envió (Web corporativa, LinkedIn, Tecnoempleo, etc.).
-- - `enlace_portal`: URL opcional del portal de seguimiento del candidato.
-- - `salario_ofrecido`: rango o cifra comunicada en el proceso.
-- - `motivo_descarte_propio`: razón si la candidatura se cerró/descartó.
-- - `actualizada_en`: última actualización ISO (`AAAA-MM-DD`).
--
-- Y añade `candidatura_eventos` para registrar automáticamente cambios de
-- estado e hitos manuales (llamada RRHH, prueba técnica, follow-up, feedback).

ALTER TABLE candidaturas ADD COLUMN cv_usado TEXT;
ALTER TABLE candidaturas ADD COLUMN canal TEXT;
ALTER TABLE candidaturas ADD COLUMN enlace_portal TEXT;
ALTER TABLE candidaturas ADD COLUMN salario_ofrecido TEXT;
ALTER TABLE candidaturas ADD COLUMN motivo_descarte_propio TEXT;
ALTER TABLE candidaturas ADD COLUMN actualizada_en TEXT;

CREATE TABLE IF NOT EXISTS candidatura_eventos (
  id              INTEGER PRIMARY KEY,
  candidatura_id  INTEGER NOT NULL REFERENCES candidaturas(id) ON DELETE CASCADE,
  tipo            TEXT NOT NULL CHECK (tipo IN (
                    'creacion', 'cambio_estado', 'cv_enviado', 'llamada_rrhh',
                    'prueba_tecnica', 'entrevista', 'follow_up', 'feedback', 'nota'
                  )),
  estado_anterior TEXT,
  estado_nuevo    TEXT,
  nota            TEXT,
  fecha           TEXT NOT NULL,
  creado_en       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_candidatura_eventos_cand
  ON candidatura_eventos(candidatura_id, fecha DESC, id DESC);
