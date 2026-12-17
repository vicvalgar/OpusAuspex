# Web local y exportación

## Objetivo

Ver y gestionar los resultados desde el navegador, sin servidor externo, y poder exportar a CSV y Excel.

## Implementación: FastAPI + Jinja2 + CSS propio

Decidido. Se descarta Streamlit.

**Por qué.** `docs/06_DISENO_UI.md` pide cosas que Streamlit no permite: color por banda en celdas individuales, cabecera de tabla fija, layout 2/3 + 1/3 en el detalle, navegación completa por teclado, radios de 2 px, sin sombras y cifras tabulares. Cada una de esas es un bucle de iteración con Streamlit. Con Jinja2 y un CSS propio se escribe una vez, de forma determinista, y no se toca más.

**Nota sobre coste.** El framework no consume tokens: los consume el modelo. Lo que cambia es cuántas iteraciones hacen falta para que se vea bien. Escribir el CSS a mano es la vía barata cuando "que se vea bien" es un requisito.

- Se lanza con `uvicorn src.web.main:app --host 127.0.0.1 --port 8000`.
- Sin HTMX. JavaScript mínimo: un `fetch` para cambiar el estado de una candidatura y nada más.
- Sin autenticación: solo escucha en `127.0.0.1`, no es accesible desde la red.

### Rutas

| Ruta | Fase | Función |
|---|---|---|
| `GET /` | 5a | Ranking con filtros por parámetros de URL |
| `GET /exportar.csv` | 5a | Exportación CSV con los filtros activos |
| `GET /empresa/{id}` | 5b | Detalle con fuentes, citas y desglose |
| `GET /exportar.xlsx` | 5b | Exportación Excel |
| `GET /candidaturas` | 5c | Seguimiento |
| `POST /candidaturas/{id}` | 5c | Cambiar estado o próximo paso |
| `POST /empresa/{id}/favorita` | 5c | Marcar o desmarcar favorita |
| `POST /empresa/{id}/descartar` | 5c | Descartar con motivo |
| `GET /ofertas/pegar` | 7 | Formulario para pegar una oferta a mano |
| `POST /ofertas/pegar` | 7 | Guarda la oferta pegada (no descarga nada) |
| `GET /ejecuciones` | 7 | Consumo y coste |

El comparador de empresas y la vista "Por verificar" con edición quedan **fuera del MVP**. Si con el uso diario se demuestra que hacen falta, se añaden en la Fase 7.

### Separación de capas

```
src/
├── datos/          Consultas SQLite y la vista v_resumen (sin código de interfaz)
├── exportacion/    CSV y Excel: funciones puras que reciben filas
└── web/            Solo la interfaz: rutas, plantillas y CSS
```

La exportación no importa nada de `web/`. Se puede probar sin levantar el servidor.

## Vistas

### 1. Ranking (`/`)

- **Frase superior con los datos clave**, no tarjetas con números enormes: *"7 empresas en Prioridad alta · 2 ofertas cierran esta semana · 3 con cobertura baja"*.
- Tabla ocupando casi toda la pantalla: empresa, sector, puesto, nota, cobertura, banda, incorporación, distancia, estado de candidatura.
- Cabecera fija, ordenable. La nota se muestra con una barra fina en la propia celda.
- Filtros fijos a la izquierda, combinables, todos en la URL para poder enlazar una vista filtrada.

**Filtros del MVP:**

- **Track**: ofertas / prospección / ambos. Es el filtro que separa las dos puertas del sistema.
- Sector.
- Banda y rango de nota.
- Cobertura mínima (para esconder las notas poco fiables).
- Ubicación: Presencial dentro de rango / Límite / Híbrido / Remoto / Extranjero.
- Estado de la oferta y estado de candidatura.
- Búsqueda de texto por empresa o puesto.

### 2. Detalle de empresa (`/empresa/{id}`)

- Datos a 2/3 del ancho: campo, valor, tipo (confirmado / estimación / no verificado), confianza y **fuente como enlace con fecha y la cita entrecomillada**. Lo no verificado se ve distinto y se puede filtrar.
- Desglose a 1/3: criterio, nota, peso, contribución y evidencia en una frase.
- **Cobertura visible**: `8,4 · cobertura 70 %` se lee como "muy buena, pero faltan datos". `8,6 · cobertura 25 %` se lee como "prometedora, hay que investigar". Sin la segunda cifra, la primera miente.
- Historial de evaluaciones.
- Notas y "datos a verificar a mano".
- Botones: marcar favorita, descartar con motivo, abrir la oferta, crear candidatura.

En track `prospeccion` el detalle muestra un estado distinto: *"Sin oferta publicada — candidatura espontánea"*, con el enlace a la página de empleo o al formulario de contacto si existe.

### 3. Candidaturas (`/candidaturas`)

- Tabla editable por estado: Pendiente, Enviada, Entrevista, Oferta, Descartada, Sin respuesta.
- Campos: fecha de contacto, contacto, próximo paso, fecha del próximo paso, notas.
- Aviso de próximos pasos vencidos.
- Funciona igual en los dos tracks: en prospección la candidatura no tiene oferta asociada.

## Exportación

### CSV

- Separador `;`, UTF-8 con BOM (para que Excel en español abra bien los acentos).
- Una fila por empresa, con las **12 columnas** definidas en `docs/02_ESQUEMA_DATOS.md`.
- Respeta los filtros activos ("exportar vista actual") o todo ("exportar todo").
- Nombre: `empresas_AAAA-MM-DD.csv`.

### Excel (.xlsx)

Libro con **tres hojas**, creado con `openpyxl`:

| Hoja | Contenido |
|---|---|
| `Resumen` | Las mismas 12 columnas que el CSV, cabecera fija, filtros automáticos, anchos ajustados, formato condicional por banda y enlaces clicables |
| `Desglose` | Subnotas por criterio, peso, contribución, nota, cobertura y confianza global |
| `Fuentes` | Cada dato con su URL, fecha, cita y si la cita se encontró en la página |

Antes eran seis hojas. `Ofertas`, `Candidaturas` y `Leyenda` se van: las dos primeras ya están en la web, y la leyenda cabe en una línea de la cabecera.

- Nombre: `opus-auspex_AAAA-MM-DD.xlsx`.
- Guardado en `data/exportaciones/` (ignorada por git) y ofrecido como descarga.

### Power BI

Fase 7. Dos vías: importar el CSV o el Excel, o conectar Power BI a `v_resumen` mediante un controlador ODBC para SQLite.

## Requisitos no funcionales

- Arranca en menos de 5 segundos con unos cientos de empresas.
- Las ediciones de la persona (favorita, descartada, candidaturas, datos verificados a mano) **nunca se sobrescriben** por una nueva evaluación: viven en tablas propias y se muestran con prioridad.
- Todo en español.
- Sin telemetría ni llamadas externas desde la web.
- Si en el resultado hay más de una `version_criterios`, la cabecera avisa: las notas de versiones distintas no son comparables.

## Criterios de aceptación

- [ ] La web carga con la base de datos de ejemplo sin errores.
- [ ] Cada filtro reduce la tabla de forma correcta y se pueden combinar.
- [ ] El filtro de track separa ofertas de prospección.
- [ ] La cobertura se ve junto a la nota en el ranking y en el detalle.
- [ ] El CSV exportado se abre en Excel con acentos correctos y las 12 columnas en orden.
- [ ] El Excel tiene las tres hojas y los enlaces funcionan.
- [ ] Marcar una empresa como favorita persiste tras reiniciar y tras una nueva evaluación.
- [ ] Se cumple la lista de comprobación de `docs/06_DISENO_UI.md`.
