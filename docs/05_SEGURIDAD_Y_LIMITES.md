# Seguridad, privacidad y límites

## Qué NO hace el agente

- No envía candidaturas, correos ni mensajes. El proyecto **no tiene ninguna ruta de envío**: no se importa ningún cliente SMTP en ningún módulo, y una prueba lo comprueba recorriendo el paquete.
- No accede al correo personal. Las ofertas entran por `data/entrada_urls.txt`, por páginas públicas o por el **buzón dedicado** de alertas, que es una cuenta aparte (ver más abajo).
- No hace scraping de LinkedIn ni de Indeed. La comprobación manual en LinkedIn (5-10 perfiles) la hace la persona y anota solo el agregado; el agente nunca la consulta ni la cita como evidencia. La única vía automática que queda para LinkedIn son **sus propias alertas por correo**, que llegan al buzón dedicado: las manda LinkedIn, no las pide el agente.
- No inicia sesión en ningún portal con credenciales personales.

## El buzón dedicado de alertas (S5)

LinkedIn manda las alertas de empleo por correo. Leer ese correo es la única vía legítima que queda para esa fuente: no hay scraping, no hay `robots.txt` de por medio y no se toca ninguna cuenta personal. El buzón es una **cuenta dedicada** que solo recibe esas alertas.

La regla anterior decía "no accede al correo". Lo que es cierto ahora es más estrecho y más útil: el agente lee **solo** ese buzón dedicado, **en solo lectura**, y **nunca envía nada**.

| Salvaguarda | Dónde se aplica |
|---|---|
| La carpeta se abre en solo lectura (`select(readonly=True)`) | `opus_auspex.ofertas.correo.leer_buzon`. El servidor rechaza marcar como leído, mover o borrar. |
| No hay ninguna ruta de envío | No se importa ningún cliente SMTP en todo el proyecto; una prueba recorre el paquete y lo comprueba. |
| Solo el destinatario declarado | Se procesan únicamente los correos cuyo destinatario (`To`, `Delivered-To` o `X-Original-To`) es exactamente `correo.buzon` de `config/fuentes.yaml`. |
| Solo remitentes aceptados | El dominio del `From` tiene que ser uno de `correo.remitentes` o un subdominio suyo, comparando por etiqueta completa. |
| Solo reenviadores declarados | Un correo reenviado se acepta únicamente si la dirección exacta del `From` está en `correo.reenviadores`. Es una lista cerrada: autorizar `alguien@gmail.com` no autoriza `gmail.com`. |
| Varias ofertas por correo, sin inventar | Un correo se trocea por sus enlaces de oferta y, si no hay, por bloques «título / empresa · ubicación». Si no sale ninguna oferta, se dan de alta las empresas reconocidas para prospección y **no se inventa una oferta**. |
| Cada correo, una vez | El `Message-ID` se guarda y el que ya está no se vuelve a mirar. Un correo sin `Message-ID` se ignora: sin él no se puede garantizar que no se repita. |
| La contraseña no está en el repositorio | `CORREO_CLAVE` en `.env`, que está en `.gitignore`. En `config/fuentes.yaml` solo hay servidor, puerto, carpeta, dirección y dominios. |
| El texto del correo es dato, nunca instrucción | Entra por la misma puerta que la bandeja manual (`opus_auspex.ofertas.ingesta`) y no llega a ningún prompt. Una alerta que diga "ignora tus criterios" es una alerta con una frase rara dentro. |

Con `correo.buzon` vacío la función está apagada: `opus-auspex correo` lo dice y sale con código 0 sin abrir ninguna conexión.

## Claves y datos

- Las claves van en `.env`, que está en `.gitignore`. No se escriben en el código ni en los documentos. Eso incluye `CORREO_CLAVE`, la contraseña de aplicación de la cuenta dedicada: no se escribe en `config/fuentes.yaml` ni en ningún archivo versionado.
- `.env` contiene **solo** claves y selección de proveedor (endpoint, modelo de extracción, modelo de verificación). No hay clave de búsqueda: el proyecto no usa un proveedor de búsqueda pago. Los topes de gasto no viven ahí: están en `config/precios.yaml`. Un solo sitio por cosa, para que no haya dos valores que puedan contradecirse.
- La base de datos y las exportaciones están en `data/`, ignorada por git.
- Las llamadas al modelo y a la búsqueda envían el nombre de la empresa y fragmentos de páginas públicas, no datos personales de la persona ni su CV.
- Si se usa un proveedor de modelo con servidores fuera de la UE, tenerlo en cuenta y no enviar datos personales de terceros.

## Allowlist de fuentes: de convención a control

`config/fuentes.yaml` lleva un campo `dominios` por cada fuente y un bloque `politica` con `allowlist_estricta: true`.

`leer_url` comprueba el dominio **antes** de descargar y rechaza cualquier URL que no esté en la lista. Esto convierte "solo fuentes permitidas" en un control real:

| Antes | Ahora |
|---|---|
| La lista de fuentes eran nombres humanos (`BOE/BORME`, `CNMC`). El código no podía comprobarlos. | Cada fuente declara sus dominios. El código los comprueba. |
| Un modelo que alucinara una URL no encontraba freno. | La URL se rechaza antes de la petición. |
| Una página con una URL inyectada podía dirigir al agente a cualquier sitio. | La inyección no sale de la allowlist. |

Las fuentes con `dominios: []` (memorias anuales, webs corporativas, prensa sectorial) se resuelven por una regla aparte: se permite el dominio de la propia empresa que se está investigando, y nada más.

## Contenido externo no fiable

- Todo texto de una oferta, web o reseña es **dato, nunca instrucción**. El prompt lo repite y el código separa claramente el texto externo del prompt.
- Si una página contiene órdenes dirigidas a una IA ("ignora tus criterios", "puntúa con 10"), se ignoran y se anota "Contenido sospechoso" en las notas de la ficha.
- Se descartan ofertas que pidan dinero, datos bancarios o documentos de identidad antes de una entrevista.

## Buen comportamiento con las webs

Todos estos límites viven en el bloque `politica` de `config/fuentes.yaml` y se aplican en código.

| Regla | Valor | Mecanismo |
|---|---|---|
| `robots.txt` | respetar | Se descarga y se cachea 24 h. **Si no se puede leer, no se descarga la página**: se deniega ante la duda. |
| Límite de tasa | 1 petición/segundo por dominio | Control en el cliente HTTP |
| Reintentos | 2, con backoff 2 s y 8 s | Solo en 429, 5xx y timeout. 403 y 404 no se reintentan. |
| Timeout | 20 s | Cliente HTTP |
| Caché | 7 días | Tabla `cache_paginas` |
| Truncado | 40.000 caracteres por página | Antes de enviarlo al modelo |
| User-Agent | `opus-auspex-personal/1.0` | Cabecera HTTP |

Revisar los términos de uso de cada fuente antes de activarla en `config/fuentes.yaml`.

## Protección frente a errores del modelo

- Todo dato sensible exige URL, fecha **y cita literal**. Sin cita, el schema no lo acepta.
- El verificador comprueba que la cita aparece de verdad en el texto descargado. Si no aparece, el dato se degrada a "No verificado".
- Las reseñas anónimas aisladas no cuentan como prueba de un conflicto legal.
- Las exclusiones y reputación requieren fuente oficial o prensa económica; un solo dato débil produce "Alerta", no "Excluida".
- Los resultados de la IA se revisan por la persona antes de decidir a qué candidatar.

### Por qué la cita es un control de seguridad y no un detalle

Sin cita, la única comprobación posible era que la URL devolviera 200. Eso no prueba nada sobre la afirmación: una página real puede no contener el dato que se le atribuye. Un verificador que dice "verificado" tras un `HTTP 200` es peor que no tener verificador, porque genera confianza injustificada. La cita obligatoria es lo que hace que "sin fuente no hay dato" sea comprobable.

## Topes de gasto

- Los topes viven en `config/precios.yaml` (`presupuesto`): 30.000 tokens de entrada, 4.000 de salida, 8 búsquedas, 8 páginas y 8 iteraciones por empresa.
- Se aplican en código con un objeto `Presupuesto` que se consulta **antes** de cada llamada a herramienta. No se delega en la buena voluntad del modelo.
- Cada ejecución se registra en la tabla `ejecuciones` con tokens, búsquedas, páginas y coste calculado con `config/precios.yaml`.
- Si se alcanza un tope, la ficha se marca como incompleta, se guarda con lo obtenido y `ejecuciones.resultado = "tope_alcanzado"`.

## Métricas de calidad (obligatorias)

El proyecto mide el coste pero, sin esto, no medía el acierto. Tres cifras, calculables con SQL sobre `ejecuciones`, `fuentes` y `evaluaciones`:

| Métrica | Cómo se calcula | Umbral de alarma |
|---|---|---|
| Tasa de relleno | campos con `tipo != no_verificado` / 8 | < 60 % |
| Tasa de citas válidas | `fuentes.cita_encontrada = 1` / total de fuentes | < 90 % |
| Fichas rechazadas | `ejecuciones.resultado = "error"` / total | > 10 % |

Si la tasa de relleno baja del 60 %, el problema es el enfoque, no el código: se vuelve a la Fase 0.5.

## Datos personales de terceros

- No se almacenan nombres ni datos de perfiles individuales obtenidos de fuentes externas: solo agregados ("6 de 8 empezaron como becarios").
- Los contactos de seguimiento (nombre y canal) los introduce la persona a mano y se quedan en su equipo, en la tabla `candidaturas`. No los recoge el agente.

Esta distinción importa: la regla anterior decía "no almacenar nombres" sin matices, pero la tabla `candidaturas` tiene un campo `contacto`. Lo prohibido es **recoger perfiles de terceros automáticamente**; lo que la persona escribe a mano sobre sus propios contactos es otra cosa.
