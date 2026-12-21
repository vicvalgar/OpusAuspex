# Contribuir a OpusAuspex / OpusAuspex

¡Gracias por tu interés! Este proyecto sigue reglas claras para mantener la fiabilidad de los datos y la simplicidad del código.

## Reglas clave
- **Evidencia literal obligatoria:** ningún dato verificado sin `url`, `fecha` y `cita` literal comprobada en código.
- **Puntuación en código:** los pesos, bandas y desplazamiento viven en `config/criterios.yaml`.
- **Seguridad y respeto:** `robots.txt` *fail-closed*, allowlist estricta en `config/fuentes.yaml`, cero scraping de LinkedIn/Indeed y cero envío automático de candidaturas o correos.
- **Pruebas offline:** todo test HTTP usa `respx` y fixtures locales.

## Cómo probar tu cambio

```bash
pip install -e ".[dev]"
pytest -q
python evals/golden_benchmark.py
python -m opus_auspex demo --solo-crear
```

## Añadir un Role Pack o adaptador ATS
- **Role Pack:** crea `profiles/<tu-perfil>/pack.yaml` copiando uno existente y pruébalo con `python -m opus_auspex init --pack <tu-perfil>`.
- **Adaptador público:** añade un módulo en `src/workia/tools/fuentes/` con `SPEC = FuenteSpec(...)` y su test con `respx`.
