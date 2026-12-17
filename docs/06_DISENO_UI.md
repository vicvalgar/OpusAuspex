# Diseño de la interfaz (v3 · Claro limpio + Triaje táctil)

> La web es una herramienta de trabajo diaria para una sola persona. Cada vista responde a un único objetivo: **buscar y evaluar en segundos** (`Explorar`) o **decidir sin distracciones** (`Triaje`). Si un dato no ayuda a decidir en la lista, pasa al panel lateral o a la ficha completa.

> Implementada en FastAPI + Jinja2 + CSS propio (`src/opus_auspex/web/estatico/estilos.css`). Esta guía es vinculante para toda la interfaz local.

## Principios v3

1. **Navegación sin sobrecarga (4 destinos + acción rápida + menú):**
   - Izquierda: marca `OpusAuspex` y 4 vistas principales (`Explorar`, `Triaje`, `Keywords`, `Candidaturas`).
   - Derecha: botón `+ Pegar oferta` y menú desplegable nativo `Más` con las herramientas secundarias (`Comparar`, `Informe`, `Recordatorios`, `Coste`).
2. **Explorar (`/`) centrado en la búsqueda:**
   - Buscador amplio arriba (`Buscar empresa, puesto o ciudad…`), seguido de **chips rápidos** de 1 clic (`Todas`, `Prioridad alta`, `Candidatar`, `Prácticas / beca`, `Remoto`, `Con oferta activa`).
   - Los filtros avanzados (`Track`, `Sector`, `Modalidad`, `Ubicación`, `Nota mínima`, `Cobertura mín.`, `Sin evaluar`, `Solo activas`) se mantienen plegados en `<details>` salvo que haya alguno activo.
   - Tabla de **5 columnas** por banda (`Empresa | Sector | Mejor oferta | Nota | Cobertura`) sin columnas redundantes de banda, agencia o monogramas repetidos.
   - Al hacer clic en una empresa, su ficha se abre en un **panel lateral deslizable (drawer)** sobre la derecha (`GET /empresa/{id}/panel`) sin desplazar ni encoger la tabla, conservando el enlace real a `/empresa/{id}`.
3. **Triaje (`/triaje`) inspirado en apps de citas:**
   - Sub-barra compacta con selector de modo/filtros en popover (`Mi Primer Empleo`, `Sin senior`, `Prospección Sevilla` y toggles combinables), contador `Pendientes · Hoy` y botón `Deshacer`.
   - Tarjeta protagonista apilada (`#tarjeta-activa`) con arrastre real (ratón y táctil) y sellos visuales (`Me gusta`, `Descartar`, `Favorita`), bloque destacado de la oferta, resumen corto y enlaces secundarios plegados.
   - Botonera circular táctil debajo (`Descartar`, `Saltar`, `Favorita`, `Me gusta` + `Solo me interesa la empresa`) y atajos de teclado (`←`, `↓`, `↑`, `→`, `E`).

## Tokens de diseño

### Color (tema claro limpio, contraste WCAG AA)

| Nombre | Hex | Uso |
|---|---|---|
| Papel | `#F7F8FA` | Fondo de página |
| Superficie | `#FFFFFF` | Tarjetas, tablas, barra superior, drawer |
| Superficie suave | `#F1F4F8` | Inputs, cabeceras de tabla, chips neutros |
| Tinta | `#0F172A` | Texto principal |
| Tinta suave | `#526071` | Texto secundario, etiquetas |
| Línea | `#E2E8F0` | Bordes de contenedores y campos |
| Línea suave | `#EEF2F6` | Separadores internos entre filas |
| Acento | `#1D4ED8` | Enlaces, acción principal, pestaña activa |

Colores semánticos, solo para bandas de decisión y estados (siempre acompañados de texto):

| Banda | Texto | Fondo suave | Borde |
|---|---|---|---|
| Prioridad alta | `#15803D` | `#F0FDF4` | `#BBF7D0` |
| Candidatar | `#1D4ED8` | `#EFF6FF` | `#BFDBFE` |
| Reserva | `#B45309` | `#FFFBEB` | `#FDE68A` |
| Descartar | `#64748B` | `#F8FAFC` | `#E2E8F0` |
| Excluida | `#B91C1C` | `#FEF2F2` | `#FECACA` |

### Tipografía

- **IBM Plex Sans** servida localmente (`ibm-plex-sans-latin.woff2`), con `font-variant-numeric: tabular-nums` para alinear comas y cifras.
- Escala: `12 / 13 / 14 / 16 / 20 / 26 px`. Pesos `400` y `600`.
- Líneas largas (citas, justificaciones, notas) acotadas a menos de `78ch`.
- **Sin MAYÚSCULAS sostenidas** en etiquetas ni *eyebrows* sobre títulos.

### Forma y espacio

- Radios jerárquicos: `8 px` en campos y botones, `12 px` en paneles y tablas, `18 px` en tarjetas de triaje, `999 px` en pastillas/chips.
- Elevación sutil mediante `--sombra-sm` en tarjetas/paneles, `--sombra-md` en la tarjeta activa de triaje y `--sombra-drawer` en el panel lateral.

## Detalles de interacción y accesibilidad

- Sin JavaScript obligatorio en navegación, filtros, formularios ni desplegables (`<details>` nativo). El `fetch` del drawer (`/empresa/{id}/panel`) tiene respaldo de enlace normal (`/empresa/{id}`).
- Foco de teclado `:focus-visible` siempre visible; cierre del drawer con `Escape` devolviendo el foco a la fila origen.
- Respetar `@media (prefers-reduced-motion: reduce)`.
- Funciona cómodo desde móvil hasta escritorio (`1280 px+`) sin desbordamiento horizontal.
- Todo el copy en español claro, sin iconos emoji ni flechas decorativas `→` en prosa.
