# Plan por fases

Cada fase termina con criterios de aceptación. No pasar a la siguiente sin cumplirlos.

## Fase 0: preparación (1-2 horas)
- [x] Python 3.11+ y entorno virtual (`.venv`).
- [x] `pyproject.toml` con las dependencias. **Pendiente**: fijar las versiones exactas con `pip freeze > requirements.lock.txt` tras la primera instalación correcta (motivo en el comentario del propio archivo).
- [x] Copiar `.env.example` a `.env` y rellenar la clave del modelo.
- [x] Elegir los dos modelos (Mistral) y anotar sus identificadores exactos en `.env` y en `config/precios.yaml`.
- [x] **Sin proveedor de búsqueda pago.** Brave eliminó el plan gratuito en febrero de 2026. Las fuentes se consultan directamente; ver `docs/01_ARQUITECTURA.md`.
- [ ] Revisar `config/criterios.yaml` y marcar `prioridad: true` en los sectores favoritos.
- **Aceptación:** `python -m opus_auspex doctor` carga la configuración, valida los YAML contra su forma esperada, hace una llamada de prueba al modelo e imprime su coste real. **Cumplida**: 20+2 tokens, 0,000004 EUR.

## Fase 0.5: spike de viabilidad (una tarde)

**La fase más importante del plan.** Sin ella, todo lo demás se construye sobre tres supuestos no verificados.

- [x] Script desechable (en `scratch/`, ignorado por git) que evalúe **3 empresas reales que conozcas bien**. Hecho sobre Indra, Izertis y Ayesa.
- [x] Medir: campos rellenos sobre 8, citas que se encuentran en la página sobre citas emitidas, tokens y coste reales por empresa. **62,5 % de relleno y 83,3 % de citas válidas**; 0,0041 € por las tres empresas.
- [x] Comprobar si Tecnoempleo responde a peticiones normales y qué dicen sus términos de uso. **HTTP 200, 10.880 caracteres**, y sus condiciones no mencionan el acceso automatizado.
- [x] Comprobar si `robots.txt` de las fuentes permite la lectura. Verificado: InfoJobs **prohíbe** las páginas de listado y de oferta; Tecnoempleo las permite para `*` aunque bloquea por nombre a varios bots de IA; Manfred, Remotive, RemoteOK y Arbeitnow son API públicas; Bing y Google News quedan descartados.
- **Aceptación:** un informe de una página con esas cuatro cifras. **Si el relleno es menor del 40 %, se rediseña el alcance antes de invertir semanas.** Cumplida: el informe está en `odd/tasks/fase-0-5-spike.md`. Umbral superado, no hay rediseño. Queda abierto un riesgo: los sitios renderizados en el cliente devuelven menos de 2.000 caracteres de páginas de medio megabyte.

## Fase 1a: herramientas HTTP (sin modelo)
- [x] `leer_url` con allowlist de dominios de `config/fuentes.yaml`: rechaza lo que no esté listado. Las redirecciones se comprueban salto a salto.
- [x] `robots.txt` con caché de 24 h y semántica de fallo: si no se puede leer, **no se descarga**. Tabla propia `cache_robots`.
- [x] Límite de tasa de 1 petición por segundo por dominio.
- [x] Dos reintentos con backoff 2 s y 8 s, solo en 429, 5xx y timeout.
- [x] Caché en la tabla `cache_paginas` con TTL de 7 días.
- [ ] `buscar_en_fuente`: un adaptador por fuente con registro autodescubierto (un archivo y su test por fuente). **Hecho Manfred**; faltan Remotive, RemoteOK y Arbeitnow.
- [x] `resolver_web_empresa`: DuckDuckGo HTML con filtro de sensatez y caché (incluido el "no encontrado").
- [x] Truncado a `max_caracteres_por_pagina` antes de devolver el texto.
- **Aceptación:** pruebas con `respx` sobre HTML guardado como fixture. Un dominio fuera de la allowlist se rechaza; un `robots.txt` que deniega se respeta; una segunda lectura de la misma URL no hace petición de red. **Cumplida**: 120 pruebas en verde.

## Fase 1b: bucle del investigador y ficha
- [x] Objeto `Presupuesto` consultado **antes** de cada llamada a herramienta. Devuelve qué tope se agotó, no un booleano.
- [x] Bucle con el contrato de `docs/01_ARQUITECTURA.md`: 8 iteraciones, corte por presupuesto, un reintento de reparación de JSON, política de contexto (3 extractos completos + resumen por página anterior).
- [x] Prompt `prompts/investigador.md` con los 8 campos y la cita obligatoria.
- [x] Validación contra `schemas/ficha_empresa.schema.json` v2 con `jsonschema`.
- [x] `guardar_ficha` rechaza datos confirmados sin cita, y valida antes de escribir nada.
- [x] Comando: `python -m opus_auspex investigar "NOMBRE DE EMPRESA"` → imprime la ficha y la guarda en `data/fichas/`.
- [x] Registro de la respuesta cruda en `interacciones_modelo`.
- **Aceptación:** con 3 empresas conocidas, la ficha valida; ningún dato confirmado sin cita; los "No verificado" aparecen donde falta información; no hay URLs fuera de la allowlist; al agotar el presupuesto la ficha se guarda incompleta con `resultado = "tope_alcanzado"`. **Cumplida** sobre Indra, Izertis y Ayesa: 4, 5 y 4 campos de 8, cero confirmados sin cita, cero URLs fuera de la allowlist, y el corte por páginas guarda la ficha incompleta con `tope_alcanzado`.

## Fase 2: verificación y puntuación
- [x] Verificador en código: la URL responde, el dominio está en la allowlist y **la cita aparece en el texto descargado**. Si no aparece, el dato se degrada a `no_verificado`. Degrada, no borra, y dice qué comprobación falló.
- [x] Segundo pase con `prompts/verificador.md`, solo para reputación y exclusiones. Un fallo del modelo no rompe la evaluación: devuelve vacío y la cobertura lo refleja.
- [x] Puntuación en código: renormalización sobre criterios verificados, cobertura, `confianza_global`, bandas y desempate por cobertura.
- [x] `carga_desplazamiento` calculada en código desde la matriz de `criterios.yaml`.
- [x] Pruebas unitarias de la puntuación: excluida = 0; todos los criterios no verificados → cobertura 0 y banda "Reserva"; cobertura 0,39 → "Reserva" forzada; empate ±0,3; matriz de desplazamiento en sus tres columnas.
- [x] Pruebas del verificador: cita presente, cita ausente, cita parcial.
- **Aceptación:** 10 empresas evaluadas, notas reproducibles al repetir con la misma ficha, y una empresa con conflicto real marcada como Excluida o Alerta con fuente. **Parcial**: 9 de 10 evaluadas (Accenture no entregó ficha: el modelo citó un PDF que nunca descargó y el validador lo rechazó, que es lo correcto); reproducibilidad cubierta por prueba; **ninguna empresa quedó marcada como Excluida ni en Alerta**, así que esa parte no tiene evidencia todavía.
- **Gate de calidad de datos**, partido por track porque miden cosas distintas. Cada track tiene que alcanzar **≥60 %** de sus campos verificados con cita válida:
  - **Track B (prospección)**, sobre lo que una web corporativa puede responder: `sector`, `n_empleados`, `madurez_datos` y `practicas_programa`.
  - **Track A (oferta)**, sobre lo que solo existe si hay oferta publicada: `titulo_puesto`, `modalidad` y `sede_local`. La oferta dice dónde está el centro de trabajo y en qué modalidad; la web corporativa casi nunca. Medido en prospección, esos tres campos dan **0 de 9**: no es que el agente no sepa leerlos, es que estaba leyendo la fuente equivocada.
  - `distancia_min_coche` no entra en ningún gate: la calcula el código, no se verifica con cita.
  - Si un track no alcanza su 60 %, el problema es el enfoque y se vuelve a la Fase 0.5.

  **Medido el 2026-11-06.** Track B, sobre 9 empresas en prospección: **25/36 = 69,4 %** (sector 8/9, madurez_datos 7/9, n_empleados 6/9, practicas_programa 4/9). **Cumple.** Track A, sobre 1 oferta real (Citibox, Data Analyst): `titulo_puesto` y `modalidad` confirmados con cita, `sede_local` no verificado porque la oferta es de Madrid → **2/3 = 67 %**. **Cumple**, con la advertencia de que la muestra es de una sola oferta: Manfred no da más ofertas vivas de datos. Los 8 campos completos, incluidos los que quedan fuera del gate, están en `odd/tasks/fase-2-verificacion-puntuacion.md`.

## Fase 3: almacén, presupuesto y lotes
- [x] Base de datos según `docs/02_ESQUEMA_DATOS.md`, con `PRAGMA user_version` y el módulo de migraciones. Tres migraciones aplicadas.
- [x] Vista `v_resumen` con la regla de "mejor oferta" definida: activa con plazo futuro más próximo, si no la activa más reciente, si no la vista más recientemente. En prospección no hay oferta y los campos salen NULL.
- [x] Cálculo de `coste_estimado_eur` con `config/precios.yaml`.
- [x] Comando por lotes (`opus-auspex lote`) con tope de 7 empresas por pasada leído de `config/precios.yaml`, que salta las ya evaluadas hoy con la versión actual de criterios y registra cada ejecución con su coste.
- [ ] Importar las candidatas del registro (`knowledge/03_registro_empresas.md`) si ya existen. **No existe ese archivo**: `knowledge/` tiene 01, 02 y el 00 archivado. Nada que importar.
- **Aceptación:** una tanda de 7 empresas se evalúa y queda en SQLite con su coste real registrado; una segunda pasada el mismo día no falla; reevaluar una empresa no duplica ni sobrescribe sus datos de persona. **Cumplida por prueba**: el tope, el salto de las ya evaluadas y la reevaluación al cambiar de versión están cubiertos con `tmp_path`; la tanda real de 7 queda pendiente de ejecutar.

## Fase 4: ofertas, filtro y prospección
- [x] Ingesta de `data/entrada_urls.txt` y de las páginas de empleo permitidas en `config/fuentes.yaml`. La bandeja manual acepta una URL o `URL<TAB>TEXTO` pegado: las ofertas que interesan suelen estar en sitios que el proyecto prohíbe consultar, y el texto pegado es lo que hace útil la bandeja sin abrir esos dominios.
- [x] Filtro determinista por título, ubicación, modalidad, fechas y estado de la fuente. 12 reglas, cada descarte con su motivo.
- [x] Cálculo de distancia desde la ubicación de origen con **tabla de tiempos precalculados** para las zonas habituales (Aerópolis, Cartuja, Puerto, Heliópolis, Huelva, Aljarafe). Sin API de rutas.
- [x] Marca Límite (41-50 min) / Fuera de rango (>50 min).
- [x] Track B: alta manual de empresas objetivo, sin oferta.
- [ ] Ampliar el comando por lotes: en track A, filtrar primero y no investigar lo que no pasa el filtro. **Pendiente**: el comando por lotes es de la Fase 3.
- **Aprendido en la Fase 4: el empleador de una oferta de agencia no está en los datos.** En una oferta publicada por una agencia de selección, `ofertas.empresa_id` es quien **publica**, no quien **contrata**, y el empleador real no aparece por ningún lado: la agencia lo oculta por diseño. Medido: la extracción del empleador corrió sobre 20 ofertas útiles y dio **0 con empleador y 20 en `No verificado`**; la del Junior Data Analyst decía literalmente «Contratación directamente en cliente final» y su `hiringOrganization` era Michael Page. No era un fallo del código, era cómo trabajan las agencias. La decisión es **marcarlo en vez de perseguirlo**: `ofertas.publicada_por_agencia` (migración `005`) marca la oferta, `opus-auspex empleador` no le gasta una llamada al modelo (salvo con `--incluir-agencias`) y la web lo dice con sus palabras en el detalle y en el ranking, en lugar de un «No verificado» a secas que parece una avería. La oferta **no se descarta**: el puesto y el lugar son reales y sirve para postularse.
- **Aceptación:** 20 ofertas reales clasificadas como Válido / Relacionado / Descartado con la regla explicada; una empresa de track B se evalúa sin oferta y no se descarta por no tenerla. **Cumplida con reservas**: 1687 ofertas reales de Manfred clasificadas, cada una con su motivo; 9 empresas de track B evaluadas sin oferta. Pero solo **3 de las 1687** pasan como Válido o Relacionado, porque Manfred trae 25 ofertas activas y 1662 cerradas. El filtro no es el problema: la fuente no da más.

## Fase 5a: ranking y CSV
- [x] FastAPI + Jinja2 + CSS propio según `docs/03_WEB_LOCAL.md`.
- [x] Vista de ranking con filtros en la URL, incluido el de track.
- [x] Exportación CSV de 12 columnas con `;` y BOM.
- **Aceptación:** el ranking carga con datos de ejemplo, los filtros se combinan, el CSV se abre en Excel con acentos correctos.

## Fase 5b: detalle y Excel
- [x] Vista de detalle con fuentes, citas y desglose.
- [x] Cobertura visible junto a la nota.
- [x] Exportación Excel de tres hojas.
- **Aceptación:** se llega a la fuente de cualquier dato en un clic; el Excel tiene las tres hojas y los enlaces funcionan.

## Fase 5c: candidaturas y edición
- [x] Vista de candidaturas y cambio de estado.
- [x] Marcar favorita y descartar con motivo.
- **Aceptación:** los criterios de aceptación de `docs/03_WEB_LOCAL.md` completos, y la lista de comprobación de `docs/06_DISENO_UI.md`.

## Fase 6a: seguimiento
- [x] Aviso de próximos pasos vencidos.
- [x] Informe semanal en la web y en un archivo Markdown.
- **Aceptación:** el informe se genera sin intervención y refleja las fechas límite de los próximos 14 días.

## Fase 6b: reverificación
- [x] Comprobación determinista de que la oferta sigue viva (sin modelo).
- [x] Reverificación con modelo cada 21 días de favoritas y de nota ≥ 6,5, **recibiendo la ficha anterior** y pidiendo solo deltas.
- [x] Programar la ejecución con el programador de tareas del sistema, con fichero de lock para evitar solapes.
- **Aceptación:** una ejecución programada completa sin intervención y sin superar los topes; el coste de reverificar 20 empresas es menor que el de investigarlas desde cero.

## Fase 7: mejoras opcionales
- [ ] Vista de ejecuciones y coste con alerta de gasto mensual.
- [ ] Dashboard en Power BI conectado a `v_resumen`.
- [ ] Comparador de 2-4 empresas.
- [ ] Segunda fuente de ofertas si alguna API oficial o agregador lo permite.
- [ ] Descubrimiento de empresas nuevas por sector.
- [ ] Notificaciones locales (no por correo) de fechas límite.

## Sobre el orden: una dependencia que conviene conocer

El plan construye el investigador (Fases 1-3) antes que el filtro de ofertas (Fase 4). Eso significa que durante las primeras pasadas se pueden investigar empresas que después el filtro habría descartado, gastando tokens de más.

No se reordena porque el filtro necesita la ingesta y el almacén, que llegan después. Pero en cuanto la Fase 4 esté lista, el comando por lotes debe **filtrar antes de investigar** en track A. Y mientras la Fase 4 no exista, la lista de empresas se alimenta a mano, que es lo que ya hace `data/entrada_urls.txt`.

## Orden de trabajo sugerido con el asistente de código

1. "Lee README.md, AGENTS.md y docs/. Haz la Fase 0."
2. "Haz la Fase 0.5 y dame el informe de viabilidad."
3. "Haz la Fase 1a. Explícame cada módulo al terminar."
4. "Haz la Fase 1b."
5. Probar a mano con empresas que conozcas bien, para detectar datos incorrectos.
6. Seguir fase a fase, sin saltarse los criterios de aceptación.
