"""Interfaz web local (Fase 5a): ranking y exportación CSV.

Solo interfaz: rutas, plantillas y CSS. La lectura de datos vive en
`ranking.py`, y la exportación en `exportacion.py`, que no importa nada de
FastAPI y se puede probar sin levantar el servidor.

La app escucha **solo en 127.0.0.1**: es un panel personal, no un servicio de
red, y no hay autenticación. Ver `docs/03_WEB_LOCAL.md` y `docs/06_DISENO_UI.md`.
"""
