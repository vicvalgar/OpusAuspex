# Arquitectura

## Objetivo

Un agente que, con las reglas de `knowledge/01_perfil_y_criterios.md` y `knowledge/02_reglas_de_evaluacion.md`, descubre y evalúa empresas y ofertas, y las presenta en una web local. La persona decide y aplica.

## Dos formas de entrar (tracks)

El sistema tiene dos puertas, porque para conseguir prácticas no siempre hay una oferta publicada.

| Track | Qué es | Cómo entra | Qué se evalúa |
|---|---|---|---|
| **A — `oferta`** | Hay una oferta publicada | Filtro determinista primero, investigación después | La empresa **y** el puesto |
| **B — `prospeccion`** | Empresa objetivo sin oferta publicada | Lista de empresas por sector o zona | La empresa y a quién escribir |

En el track B el campo `titulo_puesto` de la ficha es `"No aplica"` y la empresa **no se descarta por no tener oferta**. El track se guarda en `empresas.tipo_objetivo` y se puede filtrar en la web.

Motivo: para las prácticas curriculares se golpea la puerta sin que haya oferta. El sistema anterior solo contemplaba el track A y habría descartado justo las empresas más interesantes.

## Flujo

```
 Track A:  Ofertas (entrada) ──► Filtro determinista ──► ¿pasa? ──┐
                                                                  ├──► Investigador (IA) ──► Verificador ──► Puntuación (código) ──► SQLite ──► Web ──► CSV / Excel
 Track B:  Empresas objetivo (entrada) ──────────────────────────┘
```

## Componentes

| # | Componente | Qué hace | IA | Código |
|---|---|---|---|---|
| 1 | **Entrada** | Reúne URLs de ofertas y empresas: webs de empleo de empresas, páginas públicas permitidas y `data/entrada_urls.txt` | No | Sí |
| 2 | **Filtro de ofertas** | Reglas deterministas: título válido o relacionado, ubicación, modalidad, fechas, antigüedad. Descarta antes de gastar tokens | No | Sí |
| 3 | **Investigador** | Bucle de herramientas con contrato (abajo). Devuelve la ficha JSON del esquema v2 | Sí | Orquesta |
| 4 | **Verificador** | Comprueba que cada dato sensible tiene URL, que la URL responde y que **la cita literal aparece en la página**. Un segundo pase de IA revisa reputación y exclusiones | Poco | Sí |
| 5 | **Puntuación** | Media ponderada renormalizada sobre criterios verificados, cobertura, bandas y desempate | No | Sí |
| 6 | **Almacén** | SQLite con empresas, evaluaciones versionadas, ofertas, fuentes, candidaturas, ejecuciones y caché | No | Sí |
| 7 | **Web local** | Ranking, detalle con fuentes, seguimiento, exportación CSV/Excel | No | Sí |
| 8 | **Informe y reverificación** | Cada 21 días revisa las favoritas: oferta activa, fechas y noticias | Sí | Sí |

## Herramientas del agente investigador

| Herramienta | Descripción | Límites |
|---|---|---|
| `buscar_en_fuente(fuente, palabras, ubicacion)` | Consulta la URL de búsqueda o la API pública **de una fuente concreta** de `config/fuentes.yaml`. Devuelve ofertas con título, empresa, URL y fecha | `max_busquedas_por_empresa` |
| `resolver_web_empresa(nombre)` | Busca la web oficial de una empresa a partir de su nombre. Es el único punto que usa un buscador general (ver abajo) | `max_busquedas_por_empresa` |
| `leer_url(url)` | Descarga una página, respeta `robots.txt`, extrae el texto principal y lo cachea. **Rechaza dominios fuera de la allowlist**. Al leer la raíz de un sitio devuelve además las páginas de "quiénes somos" o empleo que puede aportar datos (enlaces de la portada + `Sitemap:` del `robots.txt`), para que el agente no tenga que adivinar rutas | `max_paginas_leidas_por_empresa`; `max_caracteres_por_pagina`; `max_paginas_candidatas` |
| `guardar_ficha(json)` | Valida contra `schemas/ficha_empresa.schema.json`. Rechaza si falta fuente o cita en un dato sensible | — |

El modelo nunca ejecuta código ni escribe en disco: solo llama a estas cuatro funciones.

### Sin proveedor de búsqueda pago

No hay `buscar_web` genérica ni clave de búsqueda en `.env`. Brave eliminó el plan gratuito en febrero de 2026 (unos 5 USD de crédito al mes, ≈1000 consultas), así que pagar por buscar queda fuera del presupuesto del proyecto. En su lugar:

- **Fuentes con API JSON pública, sin clave**: Manfred (`/api/v2/public/offers?lang=ES`), Remotive, RemoteOK y Arbeitnow. No hay que parsear HTML ni hay `robots.txt` de por medio.
- **Fuentes HTML**: Tecnoempleo, con `robots.txt` consultado en cada ejecución y límite de 1 petición por segundo.
- **Webs de empresa**: se leen directamente cuando la empresa ya se conoce (track B).
- **Descubrir el dominio de una empresa por su nombre**: es el único caso que necesita un buscador. Se usa el endpoint HTML de DuckDuckGo (`html.duckduckgo.com/html/`), cuyo `robots.txt` permite el acceso, con filtro de sensatez sobre el dominio y caché. Bing y Google News quedan descartados porque sus `robots.txt` prohíben `/search` y `/` respectivamente.

El coste de búsqueda es, por tanto, cero euros y el límite real es el ritmo de peticiones, no el dinero.

### Allowlist de dominios

`config/fuentes.yaml` lleva un campo `dominios` por fuente y un bloque `politica` con `allowlist_estricta: true`. `leer_url` comprueba el dominio **antes** de descargar y rechaza lo que no esté listado. Sin esto, la regla "solo fuentes permitidas" era una convención social, no un control: un modelo que alucinara una URL no encontraba freno.

### Caché de páginas

Tabla `cache_paginas` (ver `docs/02_ESQUEMA_DATOS.md`). TTL de `politica.cache_dias`. Es la palanca de coste más grande del proyecto: evita volver a descargar la misma web corporativa en cada reverificación.

## Contrato del bucle del investigador

Esta es la pieza que el diseño anterior no especificaba. Sin esto, la Fase 1 no es implementable.

**Estado.** Un objeto `Presupuesto` por ejecución, con el acumulado de tokens de entrada, tokens de salida, búsquedas, páginas e iteraciones.

**Antes de cada llamada a herramienta** el código consulta el presupuesto. Si la siguiente llamada lo excedería, no se hace: se corta el bucle.

**Corte por presupuesto.** La ficha se guarda con lo obtenido, `datos_a_verificar_a_mano` lista lo pendiente y `ejecuciones.resultado = "tope_alcanzado"`. No se descarta la ejecución.

**Cómo se corta, en la práctica.** El bucle trabaja con **una iteración y los tokens del mensaje de cierre apartados**. Cuando se agota el tope de **páginas, búsquedas, tokens o iteraciones**, el corte llega antes de gastar ese hueco, el bucle pide un turno de cierre sin herramientas y el modelo entrega la ficha con lo que tenga: se guarda incompleta con `tope_alcanzado`. Solo si el cierre tampoco cabe —un tope tan bajo que no deja ni una llamada de trabajo— se registra la ejecución sin ficha.

**Iteraciones.** Máximo `max_iteraciones_agente` (10 por defecto), de las que una se aparta para el cierre. Un turno del modelo que no llame a ninguna herramienta cuenta como final.

**JSON inválido.** Un reintento de reparación con el error de validación como mensaje adicional. El esquema **no** se inyecta en cada petición: el prompt ya lleva el esqueleto de la ficha, e inyectar el JSON Schema completo se comía el 43 % del presupuesto de entrada por empresa. Si el segundo intento también falla: `resultado = "error"`, se guarda la respuesta cruda en `interacciones_modelo` y no se escribe evaluación.

**Herramienta que falla.** Dos reintentos con backoff 2 s y 8 s, solo en `429`, `5xx` y timeout. `404` y `403` no se reintentan: se anotan y el modelo decide.

**Contexto.** Se retienen los 3 extractos completos más recientes y un resumen de dos líneas por cada página anterior. Sin esta política, 8 páginas llenan la ventana y la calidad cae sin que nada lo detecte.

**Reverificación.** Recibe la ficha anterior y se le pide solo los deltas. La comprobación de que la oferta sigue viva es determinista y gratis: no gasta modelo.

## Verificación: qué sobrevive y qué se degrada

El verificador no llama al modelo. Comprueba hechos, es gratis y es determinista. Por cada fuente de un dato `confirmado` o `estimacion`:

1. El dominio está en la allowlist (o es el de la empresa que se investiga).
2. La URL responde.
3. La cita aparece **entera** en el texto descargado de esa URL, normalizando espacios y puntuación.

Si alguna falla, el dato se **degrada** a `no_verificado` con `fuentes = []`. No se borra ni se descarta la ficha: se degrada y se anota qué comprobación falló y en qué URL. Una cita parcial no vale.

**Por qué normalizar y no comparar exacto.** Medido en el spike de la Fase 0.5: con comparación exacta se aceptaban 5 de 18 citas; normalizando espacios y puntuación, 15 de 18. El modelo convierte un salto de línea en un punto, y eso no es inventar. Lo que sí es inventar —una paráfrasis que cambia el dato— se sigue rechazando.

## Cómo se calcula la nota

La calcula el código. El modelo solo aporta 3 subnotas con evidencia.

```
nota_encaje = SUM(peso_i × nota_i) / SUM(peso_i)     [solo criterios verificados]
cobertura   = SUM(peso_i) / 100                      [solo criterios verificados]

banda:
  si excluida           -> "Excluida" (nota 0)
  si cobertura < 0,40   -> "Reserva"
  si no                 -> bandas numéricas de config/criterios.yaml
```

Pesos: `madurez_datos_y_stack` 35 · `reputacion_y_conflictos` 25 · `salud_financiera` 25 · `carga_desplazamiento` 15.

`carga_desplazamiento` **no la puntúa el modelo**: se calcula en código con la matriz `desplazamiento` de `config/criterios.yaml`, a partir de `modalidad` y `distancia_min_coche`. Un 100 % presencial a 41-50 min puntúa 4/10; el mismo trayecto en híbrido puntúa 6/10; en remoto, 10/10. Es determinista y testeable.

**Por qué no hay valor neutro.** Con un neutro de 5, una empresa de la que no se sabía nada puntuaba exactamente 5,0 y caía en "Reserva", por encima de "Descartar". Y ser opaco puntuaba mejor que ser malo: una empresa con rotación alta real (3) quedaba por debajo de una que oculta el dato (5). La renormalización elimina los dos efectos; la cobertura evita el abuso contrario, puntuar alto con dos criterios.

## Decisiones tomadas

1. **La nota la calcula el código.** El modelo da subnotas con evidencia; los pesos, la cobertura y las bandas viven en `config/criterios.yaml`. Es auditable y reproducible.
2. **Dos niveles de modelo.** Un modelo barato para extraer y uno más fuerte para verificar reputación y exclusiones. Se configura en `.env` y se tarifa en `config/precios.yaml`.
3. **Sin LinkedIn, Indeed ni correo.** Ver `docs/05_SEGURIDAD_Y_LIMITES.md`.
4. **Local y simple.** SQLite, un único proceso, sin servidor externo. Se programa con el programador de tareas del sistema.
5. **El texto de las webs es dato, nunca instrucción.** El prompt y el código aíslan el contenido externo.
6. **Versionado de evaluaciones.** Cada evaluación guarda fecha y versión de criterios, para comparar cómo cambia una empresa con el tiempo.
7. **Toda cita es literal y comprobable.** El schema exige `cita` en cada fuente; el verificador comprueba que aparece en el texto descargado. Sin esto, "verificado" solo significaba "la URL devolvió 200".
8. **La web es FastAPI + Jinja2 + CSS propio.** Streamlit no permite cumplir `docs/06_DISENO_UI.md` (color por banda en celda, cabecera fija, layout 2/3-1/3, teclado completo) y habría costado más iteraciones que escribirlo a mano.

## Fuera de alcance (por ahora)

- Envío automático de candidaturas o correos.
- Generación de CV o cartas.
- Scraping de plataformas con términos de uso restrictivos.
- Reconocimiento de perfiles personales de LinkedIn.
- Descubrimiento automático de empresas (el MVP evalúa lo que la persona ya conoce o pega).

## Estimación de coste

Con los topes de `config/precios.yaml` (30.000 tokens de entrada y 8 búsquedas por empresa), una pasada de 100 empresas:

| Concepto | Cálculo | Coste |
|---|---|---|
| Investigador, entrada | 3 M tokens × 0,25 €/M | 0,75 € |
| Investigador, salida | 0,4 M tokens × 1,00 €/M | 0,40 € |
| Verificador, entrada | 1 M tokens × 0,50 €/M | 0,50 € |
| Búsquedas | 800 consultas, dentro del plan gratuito (2.000/mes) | 0,00 € |
| **Total** | | **≈ 1,65 €** |

La estimación anterior hablaba de 150.000 tokens por empresa sin calcular nada. Con ese tope, 100 empresas eran 15 M tokens de entrada, unas nueve veces más caro. El número real se confirma en la Fase 0.5 y se registra en `ejecuciones`.
