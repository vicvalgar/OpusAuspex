"""Track A: ofertas de empleo y prácticas en datos (Fase 4).

Módulos de esta entrega:

- `distancia`: minutos desde la ubicación de origen con la tabla precalculada de
  `config/criterios.yaml` y la marca Dentro / Límite / Fuera de rango (S3, S4).
- `filtro`: clasificación determinista de una oferta en Válido, Relacionado o
  Descartado, con el motivo de la decisión (S2).
- `ingesta`: la bandeja manual `data/entrada_urls.txt` y las fuentes permitidas,
  normalizadas a la forma de la tabla `ofertas` (S1).
- `guardar`: escritura en `ofertas` sin duplicar por `url` y alta de empresas de
  track B sin oferta (S1, S5).

El comando que lo une todo es `opus-auspex ofertas` (`opus_auspex.cli`). Nada de este
paquete usa el modelo: el filtro es determinista y testeable.
"""

__all__: list[str] = []
