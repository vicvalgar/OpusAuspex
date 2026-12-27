"""Punto de entrada de línea de comandos de OpusAuspex.

Comandos disponibles:

- `opus-auspex doctor`: comprueba que la configuración, el schema, la base de datos y
  el `.env` están en condiciones, y hace una llamada de prueba al modelo para
  imprimir su coste real. Es el criterio de aceptación de la Fase 0 de
  `docs/04_PLAN_POR_FASES.md`.
- `opus-auspex investigar "NOMBRE"`: ejecuta el bucle del investigador sobre una
  empresa, imprime el resumen de la ejecución y guarda la ficha en `data/fichas/`
  (S9 de `odd/tasks/fase-1b-bucle-investigador.md`). Con `--oferta URL` investiga
  **una oferta concreta** de la tabla `ofertas`: el modelo la ve en el encargo y
  la ficha sale con `tipo_objetivo = "oferta"` (sin ella, `"prospeccion"`).
- `opus-auspex evaluar "NOMBRE"`: convierte una ficha en una nota. Si no hay ficha
  guardada investiga, y con `--ficha <ruta>` reutiliza un JSON concreto; después
  verifica en código, hace el segundo pase, puntúa y guarda (T5 de
  `odd/tasks/fase-2-verificacion-puntuacion.md`). Acepta `--oferta URL` igual que
  `investigar`, y solo se aplica cuando hay que investigar: una ficha
  reutilizada no cambia por la oferta. Una ficha reutilizada no lleva
  la web de la empresa (el schema no la tiene), así que el comando la resuelve
  antes de verificar: sin ese dominio el verificador no puede aceptar la web
  corporativa y degradaría todos los datos que la citan.
- `opus-auspex lote <archivo>`: evalúa de una pasada las empresas de una lista, con
  el mismo camino que `evaluar` (investigar o reutilizar la ficha, verificar,
  segundo pase, puntuar y guardar). Salta las que ya tienen una evaluación de
  hoy con la versión actual de criterios y respeta el tope de empresas por
  pasada de `config/precios.yaml` (Fase 3 de `docs/04_PLAN_POR_FASES.md`).
- `opus-auspex ofertas`: el track A de la Fase 4. Ingiere la bandeja manual y las
  fuentes permitidas, filtra y clasifica cada oferta con el filtro determinista
  y guarda el resultado (S1). Con `--empresa "NOMBRE"` da de alta una empresa de
  **track B** sin oferta, que no se descarta por no tenerla (S5).
- `opus-auspex descubrir`: propone empresas candidatas de prospección desde el
  directorio de `config/fuentes.yaml`, los directorios de los parques
  tecnológicos (Sevilla Tech Park y Aerópolis, cada uno con su provincia) y el
  buscador libre, con su URL de origen, las filtra por ámbito y
  las da de alta sin duplicar (`odd/tasks/descubrir-empresas.md`, S1-S6). **No
  evalúa nada**: si tienen departamento de datos se responde con `opus-auspex lote`,
  que es lo que cuesta dinero. Con `--sin-guardar` no escribe en la base.
- `opus-auspex tanda`: el comando del día a día. Encadena descubrimiento y
  evaluación en una sola pasada: da de alta las candidatas nuevas y evalúa solo
  las empresas que todavía no tienen nota, en una tanda del tope de `lote`
  (S2 de `odd/tasks/usarlo-a-diario.md`). No duplica ninguna de las dos piezas:
  es `descubrir` y `lote` en un solo comando. Con `--sin-guardar` no escribe
  nada.
- `opus-auspex sectores`: completa `empresas.sector` de las empresas que ya tienen
  web y no lo tienen, **sin volver a investigarlas enteras** (S13 de
  `odd/tasks/usarlo-a-diario.md`). Por empresa: se lee la portada con
  `leer_url`, se pide al modelo solo el sector con una cita literal y se valida
  la cita con el verificador. Una página y una llamada, en vez de la pasada
  completa con sus ocho campos. Lo que no se puede verificar se queda como
  está: nunca se rellena con una suposición. Con `--sin-guardar` no escribe
  nada.
- `opus-auspex empleador`: saca del texto de cada oferta útil **quién contrata**, que
  no es quien publica el anuncio, y lo guarda con la cita literal que lo
  respalda. Es un comando aparte y no una opción de `ofertas` porque gasta
  dinero: `ofertas` ingiere y clasifica sin llamar al modelo, y este paso se
  puede repetir sobre lo que ya está en la base sin volver a descargar nada.
- `opus-auspex web`: arranca el panel local de la Fase 5a (ranking y exportación
  CSV) escuchando **solo** en 127.0.0.1. Con `--puerto N` se cambia el puerto;
  la dirección no se puede cambiar, porque el panel no tiene autenticación y no
  debe ser accesible desde la red.
- `opus-auspex informe`: escribe el informe semanal de seguimiento en Markdown, en
  `data/informes/` (Fase 6a). Es el mismo informe que sirve la web en
  `/informe`, y es lo que se puede programar con el programador de tareas del
  sistema: se genera sin intervención y **no envía nada**.
- `opus-auspex correo`: lee el buzón dedicado de alertas de empleo por IMAP, en
  **solo lectura**, y entrega los textos a la misma ingesta que la bandeja
  manual y el formulario de pegar (S5 de `odd/tasks/usarlo-a-diario.md`). Es la
  única vía legítima que queda para LinkedIn: LinkedIn manda las alertas por
  correo, así que no hay scraping. El agente no envía nada: el proyecto no tiene
  ninguna ruta de envío.
- `opus-auspex reverificar`: la pasada de la Fase 6b, pensada para el programador de
  tareas del sistema. Hace las dos cosas de una vez: comprueba en código si las
  ofertas de las favoritas siguen vivas (**sin modelo**, sin coste) y reverifica
  las favoritas cuya última evaluación es más antigua que
  `verificacion.reverificar_favoritas_cada_dias` **y cuya nota llega a
  `verificacion.reverificar_nota_minima`**, pasándole al modelo la ficha anterior
  y pidiéndole solo los deltas. Un fichero de bloqueo impide que dos pasadas se
  pisen.

`doctor` no escribe nada salvo lo que imprimen las llamadas de prueba: es un
diagnóstico, y un diagnóstico que modifica el estado no sirve para diagnosticar.

`investigar`, `evaluar` y `lote` sí escriben, así que los tres tienen
`--sin-guardar`: con esa opción no se registra nada en la base ni se escribe
ninguna ficha, que es lo que hace falta para probar el bucle y la puntuación sin
dejar rastro en `data/`.

`evaluar` imprime siempre lo mismo, se guarde o no: empresa, nota con dos
decimales, cobertura, confianza, banda, el detalle por criterio, qué datos se
degradaron y por qué, y el coste total de las dos llamadas al modelo.

Un `Resultado: error` **nunca** sale mudo: el resumen imprime el motivo y, uno por
línea con su ruta de campo, los errores de validación que lo provocaron. Cuando
el bucle no trae motivo, el comando lo redacta a partir de esos errores (S4).
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from . import config
from .agente import reverificacion as reverificacion_mod
from .agente.bloqueo import BloqueoOcupado, bloqueo_exclusivo
from .agente.bucle import (
    RESULTADO_ERROR,
    RESULTADO_OK,
    TIPO_INVESTIGACION,
    ResultadoInvestigacion,
)
from .agente.bucle import investigar as investigar_empresa
from .agente.guardar import (
    DIR_FICHAS,
    FichaRechazada,
    guardar_evaluacion,
    guardar_ficha,
    nombre_archivo,
    normalizar_nombre,
    registrar_fallo,
)
from .agente.modelo import ClienteModelo, ErrorModelo
from .agente.presupuesto import Consumo
from .agente.desplazamiento_oferta import (
    contexto_oferta_para_evaluacion,
    distancia_de_la_mejor_oferta,
)
from .agente.puntuacion import Evaluacion, calcular_evaluacion
from .agente.reverificacion import InformeReverificacion, InformeVida, PlanReverificacion
from .agente.segundo_pase import (
    ResultadoSegundoPase,
    aplicar_a_ficha,
    segundo_pase,
)
from .agente.verificador import InformeVerificacion, verificar_ficha
from .datos import db
from .empresas import descubrir as descubrir_mod
from .empresas import sectores as sectores_mod
from .empresas import tanda as tanda_mod
from .entorno import claves_faltantes, leer_env
from .ofertas import correo as correo_ofertas
from .ofertas import empleador as empleador_ofertas
from .ofertas import importar_json as importar_json_ofertas
from .ofertas import ingesta as ingesta_ofertas
from .ofertas import keywords as keywords_ofertas
from .ofertas import limpieza as limpieza_ofertas
from .ofertas.agencia import detectar_agencia
from .ofertas.filtro import (
    ETIQUETAS_REGLA,
    TIPOS_TITULO,
    Clasificacion,
    clasificar,
    cumple_primer_empleo_sevilla_o_remoto,
)
from .ofertas.guardar import (
    OfertaInvalida,
    alta_empresa_objetivo,
    guardar_ofertas,
)
from .ofertas.reclasificar import (
    SIN_CLASIFICAR,
    InformeReclasificacion,
    reclasificar,
)
from .tools.cache import ahora_utc
from .tools.resolver_web_empresa import ErrorBusqueda, resolver_web_empresa
from .tools.urls import UrlInvalida, dominio_empresa

RAIZ = Path(__file__).resolve().parents[2]
RUTA_SCHEMA = RAIZ / "schemas" / "ficha_empresa.schema.json"
RUTA_EJEMPLO = RAIZ / "data" / "ejemplo_ficha_FICTICIA.json"

#: Bandeja manual de ofertas. Es una constante del módulo para que las pruebas
#: la sustituyan por un archivo temporal sin tocar `data/`.
DIR_ENTRADA = RAIZ / "data" / "entrada_urls.txt"

#: Dónde escribe `opus-auspex informe` el Markdown del informe semanal. También es
#: una constante para que las pruebas no escriban en `data/`.
DIR_INFORMES = RAIZ / "data" / "informes"

#: Fichero de bloqueo de `opus-auspex reverificar`. Es una constante del módulo por el
#: mismo motivo que las anteriores: las pruebas usan una ruta temporal y no
#: tocan `data/`.
RUTA_BLOQUEO = RAIZ / "data" / "reverificar.lock"

#: Código de salida cuando ya hay otra pasada de `reverificar` en marcha. Es
#: distinto de 0 (no había nada que hacer o la pasada terminó), de 1 (error) y de
#: 2 (argumentos): un programador de tareas puede distinguir "se solapó" de
#: "falló", que son dos problemas distintos.
SALIDA_BLOQUEADA = 3

AYUDA = """Uso: opus-auspex <comando> [opciones]

Comandos:
  doctor        Comprueba configuración, schema, base de datos y claves, y hace
                una llamada de prueba al modelo con su coste real.
  investigar    Investiga una empresa, imprime el resumen y guarda la ficha.
                Uso: opus-auspex investigar "NOMBRE DE EMPRESA" [--oferta URL]
  evaluar       Verifica, hace el segundo pase, puntúa y guarda la nota.
                Uso: opus-auspex evaluar "NOMBRE DE EMPRESA" [--ficha RUTA]
                     [--oferta URL]
                Si no hay ficha guardada de esa empresa, investiga primero.
  lote          Evalúa de una pasada las empresas de un archivo de texto.
                Uso: opus-auspex lote ARCHIVO [--sin-guardar]
  ofertas       Ingiere la bandeja manual y las fuentes, filtra, clasifica y
                guarda las ofertas.
                Uso: opus-auspex ofertas [--palabras "datos,power bi"]
                     [--ubicacion "Sevilla"] [--solo-bandeja] [--sin-guardar]
                     opus-auspex ofertas --empresa "NOMBRE DE EMPRESA"
                     opus-auspex ofertas --reclasificar [--sin-guardar]
  descubrir     Propone empresas candidatas de prospección desde el directorio
                de config/fuentes.yaml, los parques tecnológicos (Sevilla Tech
                Park y Aerópolis) y el buscador libre, con su URL de origen, las
                filtra por ámbito y las da de alta sin
                duplicar. No evalúa nada: eso es `opus-auspex lote`.
                Uso: opus-auspex descubrir [--sin-guardar]
  tanda         Descubre empresas candidatas, las da de alta y evalúa las que
                todavía no tienen nota, en una tanda del tope de `lote`. Es
                descubrir y lote en un solo comando: el del día a día.
                Uso: opus-auspex tanda [--sin-guardar]
  sectores      Completa el sector de las empresas que ya tienen web y no lo
                tienen, sin volver a investigarlas enteras: una página y una
                llamada al modelo por empresa.
                Uso: opus-auspex sectores [--sin-guardar]
  empleador     Saca del texto de cada oferta útil quién contrata (el empleador
                real, no la agencia que publica) y lo guarda con su cita.
                Uso: opus-auspex empleador [--sin-guardar] [--forzar]
                     [--incluir-agencias]
  web           Arranca el panel local (ranking, triaje y exportación CSV) en
                127.0.0.1 y abre el navegador automáticamente.
                Uso: opus-auspex web [--puerto N] [--ruta RUTA] [--sin-abrir]
  informe       Escribe el informe semanal de seguimiento en Markdown. No
                envía nada: el archivo es para leerlo.
                Uso: opus-auspex informe [--hoy AAAA-MM-DD] [--salida RUTA]
  correo        Lee el buzón dedicado de alertas de empleo por IMAP, en solo
                lectura, y convierte sus correos en ofertas con la misma
                ingesta que la bandeja manual. No envía nada.
                Uso: opus-auspex correo [--sin-guardar]
  reverificar   Comprueba si las ofertas de las favoritas siguen vivas (sin
                modelo) y reverifica las favoritas que tocan. Pensado para el
                programador de tareas del sistema.
                Uso: opus-auspex reverificar [--sin-guardar]
  keywords      Analiza las keywords técnicas pedidas en las ofertas guardadas
                y las cruza con tu CV (determinista, sin llamar al modelo).
                Uso: opus-auspex keywords [--recalcular]
                     [--tipo utiles|valido|relacionado|todas] [--nivel VALOR]
                     [--categoria ID] [--estado tengo|falta]
                     [--top N]
  limpiar       Archiva ofertas caducadas o con más de N días (por defecto 14,
                config/criterios.yaml) y candidaturas cerradas antiguas.
                Uso: opus-auspex limpiar [--dias N] [--candidaturas-dias N]
                     [--comprobar-urls] [--sin-guardar]
  --help        Muestra esta ayuda.

Opciones de doctor:
  --sin-red     No hace la llamada de prueba (no gasta tokens).

Opciones de investigar:
  --sin-guardar No escribe nada: ni ficha en data/fichas/ ni fila en la base.
                Útil para probar el bucle sin dejar rastro.
  --oferta URL  Investiga esa oferta concreta de la tabla `ofertas` (la URL
                exacta de una oferta ya ingerida con `opus-auspex ofertas`). El
                modelo la ve en el encargo y la ficha sale con
                tipo_objetivo = "oferta". Si la URL no está en la tabla, se
                dice y se sale con 2: no se inventa la oferta.

Opciones de evaluar:
  --ficha RUTA  Evalúa ese JSON en vez de buscar la última ficha guardada de la
                empresa o investigarla.
  --oferta URL  Igual que en investigar. Solo se aplica cuando el comando tiene
                que investigar; con una ficha reutilizada no cambia nada.
  --sin-guardar No escribe nada: ni evaluación en la base ni ejecución del
                segundo pase. Útil para ver la nota sin dejar rastro.

Opciones de lote:
  --sin-guardar No escribe nada: ni ficha, ni evaluación, ni ejecución. Útil
                para ver qué saldría sin dejar rastro en data/.

Opciones de descubrir:
  --sin-guardar   No escribe nada en la base: ni empresas ni altas. La caché de
                  páginas sí se actualiza, que es lo que evita descargar dos
                  veces. El resumen se imprime igual, para poder juzgar la
                  pasada antes de dar de alta nada.

El tope de candidatas por pasada sale de `presupuesto.max_candidatas_por_pasada`
en config/precios.yaml. El descubrimiento no llama al modelo; el tope existe
porque cada candidata es una evaluación futura y una lista larga no se revisa.

Opciones de tanda:
  --sin-guardar   No escribe nada: ni las empresas nuevas, ni fichas, ni
                  evaluaciones, ni ejecuciones. Como las candidatas no se dan de
                  alta, tampoco entran en la tanda: se evalúan solo las que ya
                  estaban en la base sin nota. El resumen se imprime igual, para
                  ver qué saldría antes de gastar.

Tanda (opus-auspex tanda): es `opus-auspex descubrir` y `opus-auspex lote` en un solo comando.
Da de alta las candidatas nuevas y evalúa solo las empresas que todavía no
tienen nota, así que pasarla dos veces no vuelve a pagar la misma empresa. La
tanda cabe en `presupuesto.max_empresas_por_lote` de config/precios.yaml —el
mismo tope que `lote`, porque es el mismo gasto— y las que no caben se dicen al
terminar: quedan para la siguiente. Se atienden de la más antigua a la más
nueva, para que una cola larga no deje atrás a las de siempre.

Opciones de sectores:
  --sin-guardar   No escribe nada: ni el sector en la empresa, ni la ejecución
                  ni la interacción del modelo. La caché de páginas sí se
                  actualiza, que es lo que evita descargar dos veces. El resumen
                  y el coste se imprimen igual, para ver qué saldría antes de
                  gastar.

Sectores (opus-auspex sectores): completa `empresas.sector`, la columna que lee
`v_resumen`, de las empresas que ya tienen web y no lo tienen. La investigación
completa cuesta ocho campos y varias páginas; el sector es una línea de la
portada, así que aquí se lee **una** página con `leer_url` (allowlist,
robots.txt, límite de tasa y caché ya resueltos) y se hace **una** llamada al
modelo que pide solo el sector con una cita literal. La cita se valida con el
verificador de la ficha: si no aparece entera en el texto descargado, la empresa
se queda sin sector y el resumen dice por qué. Nunca se rellena con una
suposición. Entran en la cola las empresas con web, sin sector y no descartadas,
de la más antigua a la más nueva. El tope por pasada es
`presupuesto.max_empresas_por_lote` de config/precios.yaml —el mismo gasto que
`lote`— y las que no caben se dicen al terminar.

Opciones de empleador:
  --sin-guardar   No escribe nada: ni el empleador en la oferta, ni la ejecución
                  ni la interacción del modelo. El resumen y el coste se
                  imprimen igual, para ver qué saldría antes de gastar.
  --forzar        Vuelve a extraerlo también en las ofertas que ya lo tienen
                  (o que ya quedaron en `No verificado`). Sin esta opción, una
                  oferta ya mirada no se vuelve a pagar.
  --incluir-agencias  Procesa también las ofertas que publica una agencia de
                  selección. Sin esta opción se omiten y se cuentan aparte: en
                  esas ofertas el empleador no está en los datos, porque la
                  agencia lo oculta por diseño. La opción existe para poder
                  comprobarlo a mano, no para el día a día.

El tope de ofertas por pasada sale de `presupuesto.max_ofertas_por_pasada_empleador`
en config/precios.yaml: cada oferta es una llamada al modelo, y las que quedan
fuera se dicen al terminar.

Opciones de web:
  --puerto N    Puerto de escucha (por defecto 8000). La dirección es siempre
                127.0.0.1: no hay opción para publicarlo en la red.
  --ruta RUTA   Ruta que se abre en el navegador (por defecto /). Ejemplo:
                --ruta "/triaje?datos=1&primer_empleo=1&sevilla=1&remoto=1"
  --sin-abrir   Arranca el servidor sin abrir el navegador automáticamente.

Opciones de informe:
  --hoy AAAA-MM-DD  Genera el informe como si ese día fuera hoy. Sirve para
                recuperar el de una semana pasada; sin la opción se usa la
                fecha del sistema.
  --salida RUTA Escribe el archivo en esa ruta en vez de en
                data/informes/informe_AAAA-MM-DD.md.

Opciones de correo:
  --sin-guardar   No escribe nada: ni las ofertas, ni la marca del Message-ID
                  del correo. El resumen se imprime igual, para ver qué saldría
                  antes de dejar rastro. Sin esta opción, cada correo queda
                  marcado y no se vuelve a procesar.

Correo (opus-auspex correo): el buzón dedicado se declara en el bloque `correo` de
config/fuentes.yaml. `buzon` es la dirección y también el interruptor: si está
vacío, el comando lo dice y sale sin conectar. Solo se procesan los correos cuyo
destinatario es esa dirección y cuyo remitente es de un dominio de `remitentes`;
el resto se ignora con su motivo. La carpeta se abre en SOLO LECTURA y el agente
no envía nada. La contraseña es una contraseña de aplicación de la cuenta
dedicada y vive en `.env` como CORREO_CLAVE, nunca en config/ ni en git.

Opciones de reverificar:
  --sin-guardar   No escribe nada: ni el estado de las ofertas, ni la ficha, ni
                  la evaluación, ni la ejecución. La comprobación de vida y la
                  reverificación se hacen igual y el resumen se imprime, para
                  ver qué saldría antes de dejar rastro. La caché de páginas sí
                  se actualiza, que es lo que evita descargar dos veces.

Reverificación (opus-auspex reverificar): la mitad gratis comprueba en CÓDIGO si
cada oferta de una empresa favorita sigue viva, comparando el título con el
texto de su URL. Una URL que responde con el título → Activa; que responde sin
el título → Posible caducada; un 404 o un 410 → Caducada. Un 403, un robots.txt
que deniega o un timeout NO cambian el estado: un sitio que nos bloquea no ha
dicho nada de la oferta.

La mitad con modelo solo toca las favoritas que cumplen las dos condiciones de
config/criterios.yaml: su última evaluación es más antigua que
`verificacion.reverificar_favoritas_cada_dias` y su nota llega a
`verificacion.reverificar_nota_minima`. Una favorita por debajo de la nota
mínima no se reverifica, y una sin nota tampoco: no hay nada que comparar. Las
dos cosas se cuentan aparte en el resumen. Reciben su ficha anterior y se les
pide solo los deltas, así que cuestan menos que investigarlas desde cero. La
evaluación nueva se añade: la anterior sigue en `evaluaciones`.

El tope de empresas por pasada es `presupuesto.max_empresas_por_lote` de
config/precios.yaml: es el mismo tipo de gasto (N evaluaciones con modelo) y no
hay razón para tener dos números que digan lo mismo. Las que no caben se dicen.

El fichero de bloqueo (data/reverificar.lock) impide que dos pasadas se pisen.
Si ya hay una en marcha, el comando sale con código 3 y no hace nada. El bloqueo
se libera siempre al terminar, y uno huérfano de un proceso muerto se retira
cuando supera `verificacion.bloqueo_huerfano_minutos`.

Opciones de ofertas:
  --palabras LISTA  Qué buscar en las fuentes, separado por comas:
                  --palabras "datos,power bi,sql". Sin esta opción se usan las
                  palabras del perfil (puesto.senales_datos de
                  config/criterios.yaml); si el perfil no da ninguna, se usan
                  unas por defecto y se dice cuáles.
  --ubicacion LUGAR Solo ofertas de ese lugar: --ubicacion "Sevilla". Sin esta
                  opción se usa la ubicación del perfil si la tiene; si no, se
                  consulta sin filtro de ubicación y se dice.
  --solo-bandeja  No consulta las fuentes: solo lee data/entrada_urls.txt.
  --sin-guardar   No escribe ofertas ni empresas. La caché de páginas sí se
                  actualiza, que es lo que evita descargar dos veces.
  --empresa NOMBRE Da de alta una empresa de track B (prospección) sin oferta:
                  no se descarta por no tener oferta. No se combina con
                  --solo-bandeja ni con --sin-guardar.
  --reclasificar  Vuelve a clasificar las ofertas que ya están en la tabla
                  `ofertas` con los criterios y el perfil de ahora, sin
                  descargar nada: ni bandeja, ni fuentes, ni fichas. Actualiza
                  tipo_titulo, distancia_min y estado, e imprime el antes y el
                  después. Se combina con --sin-guardar para verlo sin escribir.
                  No se combina con --solo-bandeja, --palabras, --ubicacion ni
                  --empresa, que son opciones de búsqueda o de alta.

Criterios y clasificaciones guardadas: las ofertas de la tabla `ofertas` se
clasificaron con los criterios de su día. Si cambia `criterios.version` en
config/criterios.yaml, esas clasificaciones pueden estar obsoletas y hay que
volver a pasarlas con `opus-auspex ofertas --reclasificar`.

Bandeja manual (data/entrada_urls.txt): una entrada por línea, comentarios con
#. Una URL sola se descarga; URL<TAB>TEXTO usa el texto pegado y no descarga
nada, que es como se procesa una oferta de un sitio que el proyecto no consulta.

Informe semanal (opus-auspex informe): escribe un Markdown con los próximos pasos
vencidos, los de las dos próximas semanas, las ofertas que cierran en esos 14
días, las candidaturas pendientes y las que llevan mucho sin respuesta. La
misma información está en la web, en /informe, y se puede guardar en Markdown
desde /informe.md. No envía nada: ni correos ni candidaturas.

Lista de empresas (opus-auspex lote): un nombre por línea; las líneas vacías y las
que empiezan por # se ignoran, y un nombre repetido se evalúa una sola vez. El
tope de empresas por pasada sale de `presupuesto.max_empresas_por_lote` en
config/precios.yaml, y las que quedan fuera se dicen. Una empresa que ya tiene
una evaluación de hoy con la versión actual de criterios se salta; si su última
evaluación es de otra versión, se reevalúa.
"""


class Informe:
    """Acumula las líneas del diagnóstico y recuerda si algo falló."""

    def __init__(self) -> None:
        self.fallos: list[str] = []

    def ok(self, etiqueta: str, detalle: str = "") -> None:
        print(f"  OK    {etiqueta}{f': {detalle}' if detalle else ''}")

    def fallo(self, etiqueta: str, detalle: str) -> None:
        self.fallos.append(f"{etiqueta}: {detalle}")
        print(f"  FALLO {etiqueta}: {detalle}")

    def aviso(self, etiqueta: str, detalle: str) -> None:
        print(f"  AVISO {etiqueta}: {detalle}")


def _comprobar_fuentes(informe: Informe) -> config.Politica | None:
    try:
        politica = config.cargar_fuentes()
    except config.ErrorConfiguracion as exc:
        informe.fallo("config/fuentes.yaml", str(exc))
        return None
    informe.ok(
        "config/fuentes.yaml",
        f"{len(politica.dominios_permitidos)} dominios permitidos, "
        f"{len(politica.dominios_prohibidos)} prohibidos",
    )
    return politica


def _comprobar_criterios(informe: Informe) -> config.Criterios | None:
    try:
        criterios = config.cargar_criterios()
    except config.ErrorConfiguracion as exc:
        informe.fallo("config/criterios.yaml", str(exc))
        return None
    informe.ok(
        "config/criterios.yaml",
        f"version {criterios.version}, pesos suman {sum(criterios.pesos.values()):.0f}",
    )
    return criterios


def _comprobar_precios(informe: Informe) -> config.Precios | None:
    try:
        precios = config.cargar_precios()
    except config.ErrorConfiguracion as exc:
        informe.fallo("config/precios.yaml", str(exc))
        return None
    informe.ok(
        "config/precios.yaml",
        f"version {precios.version}, {len(precios.modelos)} modelos, "
        f"búsqueda {precios.proveedor_busqueda}, USD->EUR {precios.usd_por_eur}",
    )
    return precios


def _comprobar_keywords(informe: Informe) -> config.CatalogoKeywords | None:
    try:
        catalogo = config.cargar_keywords()
    except config.ErrorConfiguracion as exc:
        informe.fallo("config/keywords.yaml", str(exc))
        return None
    informe.ok(
        "config/keywords.yaml",
        f"version {catalogo.version}, {len(catalogo.keywords)} keywords en "
        f"{len(catalogo.categorias)} categorías",
    )
    return catalogo


def _comprobar_schema(informe: Informe) -> None:
    """Valida que el schema parsea y que el ejemplo ficticio lo respeta."""
    try:
        schema = json.loads(RUTA_SCHEMA.read_text(encoding="utf-8"))
    except FileNotFoundError:
        informe.fallo("schemas/ficha_empresa.schema.json", "no existe")
        return
    except json.JSONDecodeError as exc:
        informe.fallo("schemas/ficha_empresa.schema.json", f"JSON inválido: {exc}")
        return

    obligatorios = schema.get("required")
    if not isinstance(obligatorios, list) or not obligatorios:
        informe.fallo("schemas/ficha_empresa.schema.json", "no declara una lista 'required'")
        return

    try:
        ejemplo = json.loads(RUTA_EJEMPLO.read_text(encoding="utf-8"))
    except FileNotFoundError:
        informe.aviso("data/ejemplo_ficha_FICTICIA.json", "no existe; no se contrasta")
        return
    except json.JSONDecodeError as exc:
        informe.fallo("data/ejemplo_ficha_FICTICIA.json", f"JSON inválido: {exc}")
        return

    ausentes = [clave for clave in obligatorios if clave not in ejemplo]
    if ausentes:
        informe.fallo(
            "data/ejemplo_ficha_FICTICIA.json",
            f"le faltan campos obligatorios del schema: {', '.join(ausentes)}",
        )
        return
    informe.ok("schemas/ficha_empresa.schema.json", f"{len(obligatorios)} campos obligatorios")


def _comprobar_base_de_datos(informe: Informe) -> None:
    """Informa del estado de la base sin crearla: doctor no escribe."""
    ruta = db.RUTA_POR_DEFECTO
    if not Path(ruta).is_file():
        informe.aviso("base de datos", f"{ruta} no existe todavía (se crea con las migraciones)")
        return
    conexion = None
    try:
        conexion = db.conectar(ruta)
        version = db.version_actual(conexion)
    except Exception as exc:  # sqlite3.Error y errores de migración
        informe.fallo("base de datos", str(exc))
        return
    finally:
        if conexion is not None:
            conexion.close()
    informe.ok("base de datos", f"{ruta} en la migración {version}")


def _llamar_modelo(
    informe: Informe, variables: dict[str, str], precios: config.Precios
) -> float:
    """Hace una llamada mínima al modelo y devuelve su coste en euros."""
    import httpx

    id_modelo = variables["LLM_MODEL_EXTRACCION"]
    base = variables["LLM_BASE_URL"].rstrip("/")
    try:
        precio = precios.modelo(id_modelo)
    except config.ErrorConfiguracion as exc:
        informe.fallo("modelo", str(exc))
        return 0.0

    respuesta = httpx.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {variables['LLM_API_KEY']}"},
        json={
            "model": id_modelo,
            "messages": [{"role": "user", "content": "Responde solo: ok"}],
            "max_tokens": 5,
        },
        timeout=60.0,
    )
    respuesta.raise_for_status()
    uso = respuesta.json().get("usage", {})
    entrada = int(uso.get("prompt_tokens", 0))
    salida = int(uso.get("completion_tokens", 0))
    coste = precios.coste_eur(id_modelo, entrada, salida)
    informe.ok(
        "llamada al modelo",
        f"{id_modelo}: {entrada}+{salida} tokens, "
        f"{precio.coste_usd(entrada, salida):.6f} USD = {coste:.6f} EUR",
    )
    return coste


def _informar_busqueda(informe: Informe, precios: config.Precios) -> None:
    """Informa del proveedor de búsqueda. Sin proveedor pago no hay llamada."""
    if precios.proveedor_busqueda == "ninguno":
        informe.ok(
            "búsqueda",
            "sin proveedor pago; las fuentes se consultan directamente (Fase 1a)",
        )
        return
    informe.aviso(
        "búsqueda",
        f"proveedor {precios.proveedor_busqueda!r} configurado pero sin implementar",
    )


def doctor(opciones: list[str]) -> int:
    """Diagnóstico de la Fase 0. Devuelve 0 solo si todo está en condiciones."""
    desconocidas = [o for o in opciones if o != "--sin-red"]
    if desconocidas:
        print(f"Opción desconocida en doctor: {desconocidas[0]}", file=sys.stderr)
        print(AYUDA, file=sys.stderr)
        return 2
    sin_red = "--sin-red" in opciones

    print("opus-auspex doctor\n")
    informe = Informe()

    _comprobar_fuentes(informe)
    _comprobar_criterios(informe)
    precios = _comprobar_precios(informe)
    _comprobar_keywords(informe)
    _comprobar_schema(informe)
    _comprobar_base_de_datos(informe)

    variables = leer_env()
    faltantes = claves_faltantes(variables)
    if faltantes:
        informe.fallo(".env", f"faltan claves obligatorias: {', '.join(faltantes)}")
    else:
        informe.ok(".env", "todas las claves obligatorias están puestas")

    if precios is not None:
        _informar_busqueda(informe, precios)

    coste = 0.0
    if sin_red:
        informe.aviso("llamada de prueba", "omitida por --sin-red")
    elif faltantes:
        informe.aviso("llamada de prueba", "omitida: sin claves no hay a qué llamar")
    elif precios is not None:
        try:
            coste = _llamar_modelo(informe, variables, precios)
        except Exception as exc:  # httpx.HTTPError o respuesta con forma inesperada
            informe.fallo("llamada de prueba", f"{type(exc).__name__}: {exc}")
        else:
            print(f"\nCoste de la llamada de prueba: {coste:.6f} EUR")

    print()
    if informe.fallos:
        print(f"Doctor encontró {len(informe.fallos)} problema(s).")
        return 1
    print("Todo en orden: la Fase 0 está cerrada.")
    return 0


def abrir_base() -> sqlite3.Connection:
    """Abre la base real y aplica las migraciones pendientes.

    Es una función y no una llamada suelta para que las pruebas puedan
    sustituirla por una base temporal sin tocar `data/agente.sqlite`.
    """
    return db.preparar()


def cliente_modelo() -> ClienteModelo:
    """Construye el cliente del modelo con las claves del `.env`."""
    return ClienteModelo.desde_entorno()


def _imprimir_resumen(resultado: ResultadoInvestigacion) -> None:
    """Resumen legible de una ejecución: qué se obtuvo y cuánto costó.

    Los errores de validación se imprimen uno por línea y con su ruta de campo:
    son la explicación de un `Resultado: error` y sin ellos el fallo no se puede
    diagnosticar (aceptación de la Fase 2, Accenture).
    """
    print(f"Empresa: {resultado.empresa}")
    print(f"Web resuelta: {resultado.web or 'no encontrada'}")
    print(f"Campos rellenos: {resultado.campos_rellenos} de 8")
    print(f"Citas válidas: {resultado.citas_validas}")
    print(f"Páginas leídas: {resultado.consumo.paginas_leidas}")
    print(f"Llamadas evitadas: {resultado.llamadas_evitadas}")
    print(
        "Tokens: "
        f"{resultado.consumo.tokens_entrada} de entrada + "
        f"{resultado.consumo.tokens_salida} de salida"
    )
    print(f"Coste estimado: {_coste(resultado):.6f} EUR")
    print(f"Resultado: {resultado.resultado}")
    motivo = _motivo(resultado)
    if motivo:
        print(f"Motivo: {motivo}")
    for error in resultado.errores:
        print(f"Error de validación: {error}")
    for aviso in resultado.avisos:
        print(f"Aviso: {aviso}")


def _motivo(resultado: ResultadoInvestigacion) -> str | None:
    """Motivo legible de la ejecución; nunca `None` si el resultado es `error`.

    El bucle ya rellena el motivo cuando la ficha no valida, pero el comando no
    se fía: si llega un `error` sin motivo, lo redacta a partir de los errores de
    validación. Un `error` mudo no se puede diagnosticar.
    """
    if resultado.motivo:
        return resultado.motivo
    if resultado.resultado != RESULTADO_ERROR:
        return None
    if resultado.errores:
        return (
            f"la ficha no pasó la validación ({len(resultado.errores)} error(es)); "
            "mira los errores de validación de abajo"
        )
    return "la ejecución terminó sin una ficha válida y sin un motivo registrado"


def _coste(
    resultado: ResultadoInvestigacion, precios: config.Precios | None = None
) -> float:
    """Coste de la ejecución en euros, o 0 si el modelo no está tarifado.

    `precios` se pasa ya cargado desde el lote: recargar el YAML por empresa no
    cambiaría el resultado y sí haría creer que el precio puede cambiar a mitad
    de una pasada.
    """
    try:
        precios = precios or config.cargar_precios()
        return precios.coste_eur(
            resultado.modelo,
            resultado.consumo.tokens_entrada,
            resultado.consumo.tokens_salida,
        )
    except config.ErrorConfiguracion:
        return 0.0


#: Columnas de `ofertas` que se le pasan al bucle con `--oferta`. Son los datos
#: de la oferta que el modelo necesita para el gate del track A.
COLUMNAS_OFERTA = (
    "titulo",
    "tipo_titulo",
    "url",
    "pais",
    "ciudad",
    "modalidad",
    "retribucion_texto",
    "periodo_incorporacion",
    "duracion_texto",
    "compatible_200h",
    "fecha_publicacion",
    "fecha_limite",
    "estado",
)


def _oferta_por_url(
    conexion: sqlite3.Connection, url: str
) -> dict[str, object] | None:
    """Fila de `ofertas` con esa URL (con el nombre de la empresa), o `None`.

    La URL es la clave de la tabla y la que se le pide a la persona: se compara
    exacta, sin normalizar, para que lo que devuelve no sea una oferta parecida.
    """
    columnas = ", ".join(f"o.{columna}" for columna in COLUMNAS_OFERTA)
    fila = conexion.execute(
        f"SELECT {columnas}, e.nombre AS empresa"
        " FROM ofertas AS o JOIN empresas AS e ON e.id = o.empresa_id"
        " WHERE o.url = ?",
        (url,),
    ).fetchone()
    if fila is None:
        return None
    return {clave: fila[clave] for clave in (*COLUMNAS_OFERTA, "empresa")}


def _oferta_inexistente(url: str) -> int:
    """Dice que la oferta no está en la base y devuelve el código 2.

    No se inventa una oferta que no está: sin fila no hay título, ni ubicación,
    ni modalidad, y rellenarlos con suposiciones es justo lo que el proyecto
    prohíbe.
    """
    print(
        f"No hay ninguna oferta con la URL {url} en la base. Se busca la URL "
        "exacta de una oferta ya ingerida con 'opus-auspex ofertas'.",
        file=sys.stderr,
    )
    return 2


def investigar(opciones: list[str]) -> int:
    """Comando `investigar`: bucle del investigador sobre una empresa (S9).

    Devuelve 0 solo si `resultado == "ok"`; 1 si el resultado es `error` o
    `tope_alcanzado`; 2 si los argumentos no son válidos o si la URL de
    `--oferta` no está en la tabla `ofertas`.
    """
    empresa = ""
    url_oferta: str | None = None
    sin_guardar = False

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion == "--oferta":
            if not resto:
                print("Falta la URL después de --oferta", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            url_oferta = resto.pop(0)
        elif opcion.startswith("-"):
            print(f"Opción desconocida en investigar: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        elif not empresa:
            empresa = opcion
        else:
            # Un argumento de más se rechaza con el mismo mensaje de siempre:
            # aceptar `--oferta` no cambia qué es un error de uso en este
            # comando, y el código de salida sigue siendo 2.
            print(f"Opción desconocida en investigar: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    if not empresa:
        print('Falta el nombre de la empresa: opus-auspex investigar "NOMBRE"', file=sys.stderr)
        print(AYUDA, file=sys.stderr)
        return 2

    print(f"Investigando {empresa}...\n")

    conexion = abrir_base()
    try:
        oferta: dict[str, object] | None = None
        if url_oferta is not None:
            oferta = _oferta_por_url(conexion, url_oferta)
            if oferta is None:
                return _oferta_inexistente(url_oferta)

        try:
            cliente = cliente_modelo()
        except ErrorModelo as exc:
            print(f"No se puede investigar: {exc}", file=sys.stderr)
            return 1

        resultado = investigar_empresa(
            empresa, cliente=cliente, conexion=conexion, oferta=oferta
        )
        _imprimir_resumen(resultado)

        if sin_guardar:
            print("\nFicha no guardada (--sin-guardar).")
        else:
            try:
                ruta = guardar_ficha(
                    resultado, conexion=conexion, directorio=DIR_FICHAS
                )
            except FichaRechazada as exc:
                print(f"\nLa ficha no se guardó: {exc}", file=sys.stderr)
                return 1
            if ruta is None:
                print("\nLa ejecución no trajo ficha: solo se registró la ejecución.")
            else:
                print(f"\nFicha guardada en: {ruta}")
    except (ErrorModelo, config.ErrorConfiguracion) as exc:
        print(f"La investigación falló: {exc}", file=sys.stderr)
        return 1
    finally:
        conexion.close()

    return 0 if resultado.resultado == RESULTADO_OK else 1


def _leer_ficha(ruta: Path) -> dict | None:
    """Lee un JSON de ficha. Devuelve `None` y avisa si no se puede."""
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"No se puede leer la ficha {ruta}: {exc}", file=sys.stderr)
        return None
    except json.JSONDecodeError as exc:
        print(f"La ficha {ruta} no es JSON válido: {exc}", file=sys.stderr)
        return None
    if not isinstance(datos, dict):
        print(f"La ficha {ruta} no es un objeto JSON", file=sys.stderr)
        return None
    return datos


def _leer_ficha_sin_avisar(ruta: Path) -> dict | None:
    """Como `_leer_ficha`, pero en silencio: aquí se prueban varias candidatas."""
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return datos if isinstance(datos, dict) else None


def _ficha_tiene_datos(datos: dict) -> bool:
    """True si la ficha trae al menos un dato con fuente.

    Una ficha con todos los campos en «No verificado» no es una ficha: es el
    registro de que la investigación no trajo nada. Reutilizarla condena a la
    empresa a cobertura 0 para siempre, porque la evaluación no vuelve a
    investigar mientras encuentre un JSON guardado. Medido el 2026-11-10: 44 de
    las 45 empresas que acabaron en cobertura 0 tenían una ficha así, y por eso
    sus intentos duraban cero segundos y no gastaban modelo.
    """
    campos = datos.get("datos")
    if not isinstance(campos, dict):
        return False
    for dato in campos.values():
        if not isinstance(dato, dict):
            continue
        if dato.get("tipo") == "no_verificado":
            continue
        if dato.get("fuentes"):
            return True
    return False


def _descartar_sin_datos(
    conexion: sqlite3.Connection,
    *,
    directorio: Path,
    max_intentos: int,
    minimo_intentos: int = 2,
) -> tuple[str, ...]:
    """Descarta las empresas sin nota que ya no pueden darla.

    Criterio, medido el 2026-11-10 sobre 786 pendientes: la ficha guardada no
    verifica nada **y** la empresa ya gastó al menos `minimo_intentos` de sus
    `max_intentos` intentos. Un resultado vacío puede ser mala suerte (robots,
    un 403, una web equivocada); dos es un patrón.

    Se marcan descartadas con el motivo a la vista en vez de dejarlas «sin
    evaluar» para siempre: la cola las seguía contando y volvían en cada pasada,
    gastando ~0,007 EUR por intento. Es reversible desde la ficha de la empresa,
    así que una que se descartó por error se recupera borrando el descarte.

    Devuelve los nombres marcados, para poder decirlo por pantalla.
    """
    pendientes = conexion.execute(
        "SELECT id, nombre FROM empresas"
        " WHERE id NOT IN (SELECT empresa_id FROM evaluaciones"
        "                  WHERE nota_encaje IS NOT NULL)"
        "   AND coalesce(descartada, 0) = 0"
    ).fetchall()

    marcadas: list[str] = []
    for fila in pendientes:
        empresa_id = int(fila[0])
        nombre = str(fila[1])
        intentos = conexion.execute(
            "SELECT count(*) FROM ejecuciones"
            " WHERE empresa_id = ? AND resultado = 'error'",
            (empresa_id,),
        ).fetchone()[0]
        if int(intentos) < minimo_intentos:
            continue
        ruta = _ultima_ficha(nombre, directorio)
        datos = _leer_ficha_sin_avisar(ruta) if ruta is not None else None
        # Sin ficha legible no se descarta: no hay evidencia de que se intentara.
        if datos is None or _ficha_tiene_datos(datos):
            continue
        conexion.execute(
            "UPDATE empresas SET descartada = 1, motivo_descarte = ?"
            " WHERE id = ? AND coalesce(descartada, 0) = 0",
            (
                f"Sin nota tras {intentos} intentos: la ficha que se guardó no "
                "verifica ningún dato. Se puede volver a intentar borrando el "
                "descarte desde su ficha.",
                empresa_id,
            ),
        )
        marcadas.append(nombre)
    conexion.commit()
    return tuple(marcadas)


def _fichas_de(empresa: str, directorio: Path) -> list[Path]:
    """Las fichas de esa empresa, de la más reciente a la más vieja.

    Se comparan los tallos completos y no un `glob` suelto: `indra*` también
    casaría con `indragroup.json`, que es otra empresa. El nombre desempata para
    que dos ejecuciones del mismo segundo den siempre el mismo orden.
    """
    if not directorio.is_dir():
        return []
    base = nombre_archivo(empresa)
    candidatas = [
        ruta
        for ruta in directorio.glob("*.json")
        if ruta.stem == base or ruta.stem.startswith(f"{base}_")
    ]
    candidatas.sort(key=lambda ruta: (ruta.stat().st_mtime, ruta.name), reverse=True)
    return candidatas


def _ultima_ficha(empresa: str, directorio: Path) -> Path | None:
    """La ficha más reciente de esa empresa, tenga datos o no.

    `_ficha_guardada` salta las vacías a propósito, para que la empresa se vuelva
    a investigar. Aquí hace falta lo contrario: saber si la última investigación
    dejó algo, aunque sea nada.
    """
    for ruta in _fichas_de(empresa, directorio):
        if _leer_ficha_sin_avisar(ruta) is not None:
            return ruta
    return None


def _ficha_guardada(empresa: str, directorio: Path) -> Path | None:
    """Última ficha **con datos** de `data/fichas/` de esa empresa, o `None`.

    `guardar_ficha` nombra las fichas con `nombre_archivo` y añade la fecha
    cuando ya existía una, así que la de la empresa son `indra.json` e
    `indra_2026-11-06.json`. Se comparan los tallos completos y no un `glob`
    suelto: `indra*` también casaría con `indragroup.json`, que es otra empresa.

    Las fichas vacías se saltan. Reutilizar una ficha sin un solo dato
    verificado deja la empresa en cobertura 0 en cada pasada, sin gastar modelo
    y sin manera de salir, porque la evaluación no investiga mientras encuentre
    un JSON guardado. Saltarlas la devuelve a la cola de verdad.
    """
    for ruta in _fichas_de(empresa, directorio):
        datos = _leer_ficha_sin_avisar(ruta)
        if datos is None:
            # Ilegible: se devuelve igual para que quien la lea lo diga. Un JSON
            # roto es un problema que hay que ver, no algo que se salta en
            # silencio. Solo se saltan las que se leen bien y no traen nada.
            return ruta
        if _ficha_tiene_datos(datos):
            return ruta
    return None


def _dominios_de_empresa(web: str | None) -> frozenset[str]:
    """Dominio de la web de la empresa, para que el verificador la acepte."""
    if not web:
        return frozenset()
    try:
        return frozenset({dominio_empresa(web)})
    except UrlInvalida:
        return frozenset()


def _resolver_web(
    empresa: str, *, politica: config.Politica, conexion: sqlite3.Connection
) -> str | None:
    """Web oficial de la empresa cuando la ficha reutilizada no la trae (C1).

    El schema de la ficha no tiene campo `web`, así que una ficha guardada nunca
    la lleva. Sin ella, el verificador no sabe qué dominio es el de la empresa y
    degrada a `no_verificado` todo dato citado de su web corporativa: los datos
    no están mal, falta el permiso. `resolver_web_empresa` cachea el resultado en
    la base, así que repetir la evaluación no vuelve a buscar ni gasta modelo.

    Si no se puede resolver, avisa por pantalla en vez de seguir en silencio: la
    verificación no podrá aceptar la web corporativa y hay que saberlo.
    """
    motivo = "no hay nombre de empresa con el que buscarla"
    encontrada: str | None = None
    if empresa:
        try:
            encontrada = resolver_web_empresa(
                empresa, politica=politica, conexion=conexion
            )
        except ErrorBusqueda as exc:
            motivo = f"la búsqueda falló: {exc}"
        else:
            motivo = "el buscador no devolvió un dominio válido"
    if encontrada is None:
        print(
            f"Aviso: no se pudo resolver la web de la empresa ({motivo}). Sin ella "
            "la verificación no podrá aceptar la web corporativa y los datos que "
            "la citen se degradarán a 'no_verificado'.",
            file=sys.stderr,
        )
    return encontrada


def _imprimir_evaluacion(
    empresa: str,
    evaluacion: Evaluacion,
    ficha: dict,
    informe: InformeVerificacion,
    segundo: ResultadoSegundoPase,
    coste_total: float,
) -> None:
    """Nota, cobertura, banda, detalle por criterio, degradados y coste.

    `ficha` es la evaluada (con lo que corrigió el segundo pase), no la del
    informe: el motivo de exclusión puede venir precisamente de ahí.
    """
    print(f"Empresa: {empresa}")
    print(f"Nota de encaje: {evaluacion.nota_encaje:.2f} / 10")
    print(f"Cobertura: {evaluacion.cobertura:.2f}")
    print(f"Confianza: {evaluacion.confianza_global}")
    print(f"Banda: {evaluacion.banda}")
    if evaluacion.excluida:
        motivo = ficha.get("motivo_exclusion")
        print(f"Excluida: {motivo or 'sin motivo verificado'}")

    print("\nDetalle por criterio:")
    for entrada in evaluacion.criterios:
        if entrada.cuenta:
            print(
                f"  {entrada.criterio}: nota {entrada.nota:.2f}, "
                f"peso {entrada.peso:.0f}, cuenta"
            )
        else:
            print(
                f"  {entrada.criterio}: sin nota, peso {entrada.peso:.0f}, "
                f"no cuenta ({entrada.motivo})"
            )

    degradados = informe.degradados
    if degradados:
        print(f"\nDatos degradados ({len(degradados)}):")
        for campo in degradados:
            print(f"  {campo.campo}: {campo.motivo}")
    else:
        print("\nDatos degradados: ninguno")

    if segundo.ok:
        print(
            f"Segundo pase: veredicto {segundo.veredicto or 'sin veredicto'}, "
            f"{segundo.coste_eur:.6f} EUR"
        )
    else:
        print(f"Segundo pase: no se pudo hacer ({segundo.error})")
    for aviso in segundo.avisos:
        print(f"Aviso del segundo pase: {aviso}")

    print(f"\nCoste total: {coste_total:.6f} EUR")


def evaluar(opciones: list[str]) -> int:
    """Comando `evaluar`: de una ficha a una nota guardada (T5, S8).

    Devuelve 0 si la empresa quedó evaluada (se guarde o no) y 1 si no se pudo:
    sin ficha, sin configuración o con el modelo caído. Devuelve 2 si los
    argumentos no son válidos.

    Una ficha reutilizada (de `data/fichas/` o de `--ficha`) se vuelve a
    verificar: el verificador necesita el texto de cada fuente para comprobar que
    la cita sigue ahí, así que descarga lo que no tenga en la caché de páginas.
    """
    empresa = ""
    ruta_ficha: Path | None = None
    url_oferta: str | None = None
    sin_guardar = False

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion == "--ficha":
            if not resto:
                print("Falta la ruta después de --ficha", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            ruta_ficha = Path(resto.pop(0))
        elif opcion == "--oferta":
            if not resto:
                print("Falta la URL después de --oferta", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            url_oferta = resto.pop(0)
        elif opcion.startswith("-"):
            print(f"Opción desconocida en evaluar: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        elif not empresa:
            empresa = opcion
        else:
            print(f"Sobra un argumento en evaluar: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    if not empresa and ruta_ficha is None:
        print('Falta el nombre de la empresa: opus-auspex evaluar "NOMBRE"', file=sys.stderr)
        print(AYUDA, file=sys.stderr)
        return 2

    try:
        politica = config.cargar_fuentes()
        criterios = config.cargar_criterios()
        precios = config.cargar_precios()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede evaluar: {exc}", file=sys.stderr)
        return 1

    conexion = abrir_base()
    try:
        coste_investigacion = 0.0
        textos_por_url: dict[str, str] = {}
        web: str | None = None

        oferta: dict[str, object] | None = None
        if url_oferta is not None:
            oferta = _oferta_por_url(conexion, url_oferta)
            if oferta is None:
                return _oferta_inexistente(url_oferta)

        origen = ruta_ficha or (_ficha_guardada(empresa, DIR_FICHAS) if empresa else None)
        if origen is not None:
            ficha = _leer_ficha(origen)
            if ficha is None:
                return 1
            print(f"Ficha reutilizada: {origen}\n")
            if oferta is not None:
                print(
                    "Aviso: --oferta solo se aplica cuando hay que investigar; "
                    "la ficha reutilizada no cambia.",
                    file=sys.stderr,
                )
        else:
            try:
                cliente = cliente_modelo()
            except ErrorModelo as exc:
                print(f"No se puede investigar: {exc}", file=sys.stderr)
                return 1
            resultado = investigar_empresa(
                empresa, cliente=cliente, conexion=conexion, oferta=oferta
            )
            _imprimir_resumen(resultado)
            print()
            if resultado.ficha is None:
                # Sin ficha hay que decir **por qué**: el motivo y los errores de
                # validación que dejaron la ejecución sin ficha.
                motivo = _motivo(resultado) or "la ejecución no entregó una ficha válida"
                print(
                    "No hay ficha que evaluar: la investigación no la entregó. "
                    f"Motivo: {motivo}",
                    file=sys.stderr,
                )
                for error in resultado.errores:
                    print(f"Error de validación: {error}", file=sys.stderr)
                return 1
            ficha = resultado.ficha
            textos_por_url = resultado.textos_por_url
            web = resultado.web
            coste_investigacion = _coste(resultado)
            if not sin_guardar:
                try:
                    guardar_ficha(
                        resultado, conexion=conexion, precios=precios, directorio=DIR_FICHAS
                    )
                except FichaRechazada as exc:
                    print(f"La ficha no se guardó: {exc}", file=sys.stderr)
                    return 1

        empresa = empresa or str(ficha.get("empresa") or "")

        # Una ficha reutilizada no trae la web (el schema no la tiene) y sin ella
        # el verificador no puede aceptar las fuentes de la web corporativa.
        if web is None:
            web = _resolver_web(empresa, politica=politica, conexion=conexion)

        informe = verificar_ficha(
            ficha,
            politica=politica,
            conexion=conexion,
            textos_por_url=textos_por_url or None,
            dominios_empresa=_dominios_de_empresa(web),
        )

        segundo = segundo_pase(
            informe.ficha,
            conexion=None if sin_guardar else conexion,
            precios=precios,
            textos_por_url=textos_por_url or None,
        )

        evaluada = aplicar_a_ficha(informe.ficha, segundo)
        dist_min, min_osm, tipos_activos, mod_oferta = contexto_oferta_para_evaluacion(
            conexion, empresa
        )
        evaluacion = calcular_evaluacion(
            evaluada,
            criterios,
            # La distancia medida a la mejor oferta / OSM es la que puntúa el
            # desplazamiento: la ficha nunca la trae verificada.
            distancia_oferta_min=dist_min,
            minutos_geo_osm=min_osm,
            tipos_oferta_activa=tipos_activos,
            modalidad_oferta=mod_oferta,
        )
        _imprimir_evaluacion(
            empresa,
            evaluacion,
            evaluada,
            informe,
            segundo,
            coste_investigacion + segundo.coste_eur,
        )

        if sin_guardar:
            print("\nEvaluación no guardada (--sin-guardar).")
        elif evaluacion.cobertura == 0:
            # La misma regla que en `tanda`: cobertura 0 no es una nota mala, es
            # no haber podido mirar. Guardarla publica un 0,00 que se lee como
            # «empresa mala» y la saca de la cola para siempre. Medido el
            # 2026-11-10: 40 evaluaciones guardadas así.
            print(
                "\nEvaluación no guardada: cobertura 0. No se verificó ningún "
                "criterio, así que no hay nota que guardar y la empresa sigue "
                "en la cola.",
                file=sys.stderr,
            )
            return 1
        else:
            evaluacion_id = guardar_evaluacion(
                evaluada,
                evaluacion,
                conexion=conexion,
                criterios=criterios,
                web=web,
                # La fila que se evaluó, no el nombre que escribió el modelo.
                nombre_objetivo=empresa,
            )
            print(f"\nEvaluación guardada (id {evaluacion_id}).")
    except (ErrorModelo, config.ErrorConfiguracion) as exc:
        print(f"La evaluación falló: {exc}", file=sys.stderr)
        return 1
    finally:
        conexion.close()

    return 0


# --- Comando `lote`: varias empresas de una pasada (Fase 3) -------------------

#: Valores de la columna "Resultado" de la tabla del lote. Son texto y no
#: booleanos porque la tabla tiene que decir **qué** pasó con cada empresa.
RESULTADO_EVALUADA = "evaluada"
RESULTADO_OMITIDA = "ya evaluada hoy"
RESULTADO_FALLO = "error"

#: Anchos de las columnas de la tabla del lote. El resultado va al final y sin
#: recortar: es la explicación de cada fila.
ANCHOS_LOTE = {
    "empresa": 26,
    "nota": 5,
    "cobertura": 9,
    "banda": 15,
    "coste": 10,
}


@dataclass
class ResultadoLote:
    """Lo que dejó una empresa de la pasada: nota, coste y resultado.

    `nota`, `cobertura` y `banda` son `None` cuando la empresa no se llegó a
    evaluar (se saltó o falló). Un 0 ahí no sería una nota: sería una mentira.
    """

    empresa: str
    resultado: str
    detalle: str = ""
    nota: float | None = None
    cobertura: float | None = None
    banda: str | None = None
    coste: float = 0.0

    @property
    def fallo(self) -> bool:
        """`True` si esta empresa impide que la pasada salga con código 0."""
        return self.resultado == RESULTADO_FALLO


def _leer_lista_empresas(ruta: Path) -> list[str]:
    """Nombres de empresa del archivo: uno por línea, sin vacías ni comentarios.

    Una línea que empieza por `#` es un comentario. Los nombres repetidos se
    quitan comparándolos con `normalizar_nombre`: evaluar dos veces la misma
    empresa en la misma pasada gasta el doble para el mismo resultado.
    """
    vistos: set[str] = set()
    nombres: list[str] = []
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        limpio = linea.strip()
        if not limpio or limpio.startswith("#"):
            continue
        clave = normalizar_nombre(limpio) or limpio.lower()
        if clave in vistos:
            continue
        vistos.add(clave)
        nombres.append(limpio)
    return nombres


def _evaluacion_previa(
    conexion: sqlite3.Connection, empresa: str, *, version: int, fecha: str
) -> tuple[bool, int | None]:
    """(¿ya evaluada hoy con la versión de ahora?, versión de la última evaluación).

    La segunda parte es `None` si la empresa no tiene ninguna evaluación. Se
    compara por `nombre_normalizado`, que es la clave de identidad de
    `empresas`: "Indra" e "Indra Sistemas, S.A." son la misma fila.
    """
    normalizado = normalizar_nombre(empresa) or empresa.strip().lower()

    fila = conexion.execute(
        "SELECT 1 FROM evaluaciones AS ev"
        " JOIN empresas AS e ON e.id = ev.empresa_id"
        " WHERE e.nombre_normalizado = ?"
        "   AND ev.version_criterios = ? AND ev.fecha_consulta = ?"
        " LIMIT 1",
        (normalizado, version, fecha),
    ).fetchone()
    al_dia = fila is not None

    fila = conexion.execute(
        "SELECT ev.version_criterios FROM evaluaciones AS ev"
        " JOIN empresas AS e ON e.id = ev.empresa_id"
        " WHERE e.nombre_normalizado = ?"
        " ORDER BY ev.fecha_consulta DESC, ev.id DESC LIMIT 1",
        (normalizado,),
    ).fetchone()
    return al_dia, (int(fila["version_criterios"]) if fila is not None else None)


def _evaluar_en_lote(
    empresa: str,
    *,
    conexion: sqlite3.Connection,
    politica: config.Politica,
    criterios: config.Criterios,
    precios: config.Precios,
    sin_guardar: bool,
    fecha: str,
) -> ResultadoLote:
    """Investiga (o reutiliza la ficha), verifica, puntúa y guarda una empresa.

    Es el mismo camino que `evaluar`, sin imprimir el detalle: el lote necesita
    una fila por empresa, no un informe por empresa. Las escrituras son las
    mismas funciones (`guardar_ficha`, `guardar_evaluacion`), así que el coste
    real y la fila de `ejecuciones` quedan registrados igual.

    `fecha` es la de la pasada y se guarda como `fecha_consulta`: la regla de
    "ya evaluada hoy" necesita una fecha comparable entre pasadas, y la de la
    ficha puede ser la del día en que se investigó. La ficha original no se
    pierde: su JSON va entero en `evaluaciones.ficha_json`.

    Lanza lo que lancen las piezas (modelo caído, ficha rechazada, base
    bloqueada): el bucle del lote decide qué hacer con el fallo de una empresa
    sin arrastrar a las demás.

    Un intento que falla **deja su fila en `ejecuciones`** (S16), se devuelva el
    fallo o se lance la excepción: hasta ahora el motivo se imprimía y se
    perdía, así que una tanda con 24 fallos solo dejaba 2 filas de error. La fila
    lleva el consumo y el coste que ya se habían pagado al fallar, no ceros: el
    gasto hecho se pagó igual. `FichaRechazada` es la excepción, porque
    `guardar_ficha` ya escribió esa fila en `_registrar_rechazo` y escribirla
    otra vez contaría dos veces el mismo intento. `--sin-guardar` sigue sin
    escribir nada, que es su contrato.
    """
    coste = 0.0
    textos_por_url: dict[str, str] = {}
    web: str | None = None
    # Lo que se sabe del intento hasta el momento, para que la fila del fallo no
    # pierda el gasto ya hecho. Se quedan a `None` mientras no haya habido
    # llamada al modelo: ahí `NULL` es la verdad y un 0 fingiría una medición que
    # no se hizo.
    consumo: Consumo | None = None
    coste_investigacion: float | None = None
    modelo: str | None = None
    tipo = TIPO_INVESTIGACION
    inicio: datetime | None = None
    fin: datetime | None = None
    #: ¿Este intento ya tiene su fila en `ejecuciones`? Una fila por intento: si
    #: la investigación ya se guardó, el gasto está contado y añadir la del fallo
    #: lo contaría dos veces.
    ya_registrado = False

    try:
        origen = _ficha_guardada(empresa, DIR_FICHAS)
        if origen is not None:
            ficha = _leer_ficha(origen)
            if ficha is None:
                detalle = f"la ficha {origen} no se puede leer"
                if not sin_guardar:
                    # No hubo llamada al modelo: consumo y coste quedan a NULL.
                    registrar_fallo(conexion=conexion, empresa=empresa, motivo=detalle)
                return ResultadoLote(
                    empresa=empresa,
                    resultado=RESULTADO_FALLO,
                    detalle=detalle,
                )
        else:
            cliente = cliente_modelo()
            resultado = investigar_empresa(empresa, cliente=cliente, conexion=conexion)
            coste += _coste(resultado, precios)
            # A partir de aquí ya se pagó una llamada: cualquier fallo posterior
            # se registra con este consumo y este coste.
            consumo = resultado.consumo
            coste_investigacion = coste
            modelo = resultado.modelo
            tipo = resultado.tipo_ejecucion
            inicio, fin = resultado.inicio, resultado.fin
            if resultado.ficha is None:
                motivo = _motivo(resultado) or "la ejecución no entregó una ficha válida"
                if not sin_guardar:
                    registrar_fallo(
                        conexion=conexion,
                        empresa=empresa,
                        motivo=motivo,
                        tipo=tipo,
                        modelo=modelo,
                        consumo=consumo,
                        coste=coste_investigacion,
                        inicio=inicio,
                        fin=fin,
                    )
                return ResultadoLote(
                    empresa=empresa,
                    resultado=RESULTADO_FALLO,
                    detalle=motivo,
                    coste=coste,
                )
            ficha = resultado.ficha
            textos_por_url = resultado.textos_por_url
            web = resultado.web
            if not sin_guardar:
                guardar_ficha(
                    resultado, conexion=conexion, precios=precios, directorio=DIR_FICHAS
                )
                # La fila de la investigación ya está escrita con su consumo.
                ya_registrado = True

        nombre = empresa or str(ficha.get("empresa") or "")
        # Una ficha reutilizada no trae la web (el schema no la tiene) y sin ella
        # el verificador degrada todo lo citado de la web corporativa (C1).
        if web is None:
            web = _resolver_web(nombre, politica=politica, conexion=conexion)

        informe = verificar_ficha(
            ficha,
            politica=politica,
            conexion=conexion,
            textos_por_url=textos_por_url or None,
            dominios_empresa=_dominios_de_empresa(web),
        )
        segundo = segundo_pase(
            informe.ficha,
            conexion=None if sin_guardar else conexion,
            precios=precios,
            textos_por_url=textos_por_url or None,
        )
        evaluada = aplicar_a_ficha(informe.ficha, segundo)
        dist_min, min_osm, tipos_activos, mod_oferta = contexto_oferta_para_evaluacion(
            conexion, empresa
        )
        evaluacion = calcular_evaluacion(
            evaluada,
            criterios,
            distancia_oferta_min=dist_min,
            minutos_geo_osm=min_osm,
            tipos_oferta_activa=tipos_activos,
            modalidad_oferta=mod_oferta,
        )
        coste += segundo.coste_eur

        # Cobertura 0 no es una nota mala: es no haber verificado nada. Guardarla
        # como evaluación la saca de la cola para siempre y la publica con un
        # 0,00 que se lee como «empresa mala» cuando lo que pasó es que no se
        # pudo mirar (web equivocada, fuentes bloqueadas, una pasada del modelo
        # que no citó nada). Se trata como un fallo más: la tanda lo imprime con
        # su motivo, cuenta como intento para `max_intentos_por_empresa` y la
        # empresa vuelve a la cola. El gasto ya quedó registrado en `ejecuciones`
        # por `guardar_ficha`; no se añade otra fila para no contarlo dos veces
        # (la regla de una fila por intento de `registrar_fallo`).
        if evaluacion.cobertura == 0:
            detalle = (
                "cobertura 0: no se pudo verificar ningún criterio, así que no "
                "hay nota que guardar y la empresa sigue en la cola"
            )
            # `ya_registrado` es lo normal aquí: la ficha se guardó bien y lo
            # que falló fue la verificación, así que el intento ya tiene su fila
            # con su consumo. Solo se registra cuando no la tiene.
            if not sin_guardar and not ya_registrado:
                registrar_fallo(
                    conexion=conexion,
                    empresa=empresa,
                    motivo=detalle,
                    tipo=tipo,
                    modelo=modelo,
                    consumo=consumo,
                    coste=coste,
                    inicio=inicio,
                    fin=fin,
                )
            return ResultadoLote(
                empresa=nombre,
                resultado=RESULTADO_FALLO,
                detalle=detalle,
                coste=coste,
            )

        if not sin_guardar:
            guardar_evaluacion(
                evaluada,
                evaluacion,
                conexion=conexion,
                criterios=criterios,
                web=web,
                fecha_consulta=fecha,
                # La fila de la cola, no el nombre que escribió el modelo.
                nombre_objetivo=nombre,
            )

        return ResultadoLote(
            empresa=nombre,
            resultado=RESULTADO_EVALUADA,
            nota=evaluacion.nota_encaje,
            cobertura=evaluacion.cobertura,
            banda=evaluacion.banda,
            coste=coste,
        )
    except FichaRechazada:
        # `guardar_ficha` ya dejó la fila del rechazo con `_registrar_rechazo`:
        # registrarla aquí otra vez contaría dos veces el mismo intento.
        raise
    except (ErrorModelo, config.ErrorConfiguracion, ValueError, sqlite3.Error) as exc:
        # Los mismos fallos que el bucle del lote y de la tanda ya saben contar:
        # se registran aquí, donde todavía se sabe qué se había gastado, y se
        # vuelven a lanzar para que el comando los imprima como siempre. Si la
        # investigación ya dejó su fila, no se añade otra: el gasto ya está
        # contado y el fallo se sigue viendo en la tabla y en el código de salida.
        if not sin_guardar and not ya_registrado:
            registrar_fallo(
                conexion=conexion,
                empresa=empresa,
                motivo=str(exc) or exc.__class__.__name__,
                tipo=tipo,
                modelo=modelo,
                consumo=consumo,
                coste=coste_investigacion,
                inicio=inicio,
                fin=fin,
            )
        raise


def _imprimir_tabla_lote(resultados: list[ResultadoLote]) -> None:
    """Tabla del lote: empresa, nota, cobertura, banda, coste y resultado.

    Una celda sin dato se imprime con una raya, no con 0: una empresa que falló
    no tiene nota cero, no tiene nota.
    """
    print()
    print(
        " ".join(
            (
                f"{'Empresa':<{ANCHOS_LOTE['empresa']}}",
                f"{'Nota':>{ANCHOS_LOTE['nota']}}",
                f"{'Cobertura':>{ANCHOS_LOTE['cobertura']}}",
                f"{'Banda':<{ANCHOS_LOTE['banda']}}",
                f"{'Coste':>{ANCHOS_LOTE['coste']}}",
                "Resultado",
            )
        )
    )
    print("-" * 100)
    for fila in resultados:
        nota = "—" if fila.nota is None else f"{fila.nota:.2f}"
        cobertura = "—" if fila.cobertura is None else f"{fila.cobertura:.2f}"
        resultado = fila.resultado if not fila.detalle else f"{fila.resultado}: {fila.detalle}"
        print(
            " ".join(
                (
                    _recortar(fila.empresa, ANCHOS_LOTE["empresa"]).ljust(
                        ANCHOS_LOTE["empresa"]
                    ),
                    nota.rjust(ANCHOS_LOTE["nota"]),
                    cobertura.rjust(ANCHOS_LOTE["cobertura"]),
                    _recortar(fila.banda or "—", ANCHOS_LOTE["banda"]).ljust(
                        ANCHOS_LOTE["banda"]
                    ),
                    f"{fila.coste:.6f}".rjust(ANCHOS_LOTE["coste"]),
                    resultado,
                )
            )
        )


def lote(opciones: list[str]) -> int:
    """Comando `lote`: evalúa de una pasada las empresas de un archivo (Fase 3).

    Devuelve 0 si todas las empresas quedaron evaluadas o se saltaron por estar
    al día, 1 si alguna falló (las demás se siguen evaluando) y 2 si los
    argumentos no son válidos o el archivo no se puede leer.

    No se para en el primer fallo: una empresa con el modelo caído no puede
    impedir que se evalúen las otras seis de la pasada, que es justo para lo que
    existe el comando. Cada fallo deja además su fila en `ejecuciones` con el
    motivo y el consumo (S16), así que la tabla del lote y la base cuentan lo
    mismo.
    """
    ruta: Path | None = None
    sin_guardar = False

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion.startswith("-"):
            print(f"Opción desconocida en lote: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        elif ruta is None:
            ruta = Path(opcion)
        else:
            print(f"Sobra un argumento en lote: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    if ruta is None:
        print("Falta el archivo con la lista: opus-auspex lote <archivo>", file=sys.stderr)
        print(AYUDA, file=sys.stderr)
        return 2

    try:
        politica = config.cargar_fuentes()
        criterios = config.cargar_criterios()
        precios = config.cargar_precios()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede lanzar el lote: {exc}", file=sys.stderr)
        return 1

    try:
        nombres = _leer_lista_empresas(ruta)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"No se puede leer la lista {ruta}: {exc}", file=sys.stderr)
        return 2

    if not nombres:
        print(
            f"La lista {ruta} no tiene ninguna empresa: todas las líneas están "
            "vacías o son comentarios."
        )
        return 0

    tope = precios.presupuesto.max_empresas_por_lote
    fuera = nombres[tope:]
    nombres = nombres[:tope]
    if fuera:
        print(
            f"Aviso: el tope es {tope} empresas por pasada "
            "(presupuesto.max_empresas_por_lote de config/precios.yaml). "
            f"Quedan fuera {len(fuera)}: {', '.join(fuera)}",
            file=sys.stderr,
        )

    fecha = ahora_utc().date().isoformat()
    print(
        f"Lote de {len(nombres)} empresa(s) desde {ruta}"
        f"{', sin guardar' if sin_guardar else ''}.\n"
    )

    resultados: list[ResultadoLote] = []
    version_cambiada = False
    conexion = abrir_base()
    try:
        for posicion, nombre in enumerate(nombres, start=1):
            al_dia, version_previa = _evaluacion_previa(
                conexion, nombre, version=criterios.version, fecha=fecha
            )
            if al_dia:
                print(f"[{posicion}/{len(nombres)}] {nombre}: se salta, ya evaluada hoy.")
                resultados.append(
                    ResultadoLote(
                        empresa=nombre,
                        resultado=RESULTADO_OMITIDA,
                        detalle=f"con criterios v{criterios.version}",
                    )
                )
                continue

            if version_previa is not None and version_previa != criterios.version:
                version_cambiada = True
                print(
                    f"[{posicion}/{len(nombres)}] {nombre}: se reevalúa con "
                    f"criterios v{criterios.version}; la última evaluación es de "
                    f"v{version_previa} y las notas de versiones distintas no son "
                    "comparables."
                )
            else:
                print(f"[{posicion}/{len(nombres)}] {nombre}...")

            try:
                resultados.append(
                    _evaluar_en_lote(
                        nombre,
                        conexion=conexion,
                        politica=politica,
                        criterios=criterios,
                        precios=precios,
                        sin_guardar=sin_guardar,
                        fecha=fecha,
                    )
                )
            except (
                ErrorModelo,
                config.ErrorConfiguracion,
                FichaRechazada,
                ValueError,
                sqlite3.Error,
            ) as exc:
                print(f"  falló: {exc}", file=sys.stderr)
                resultados.append(
                    ResultadoLote(
                        empresa=nombre, resultado=RESULTADO_FALLO, detalle=str(exc)
                    )
                )
    finally:
        conexion.close()

    _imprimir_tabla_lote(resultados)

    evaluadas = sum(1 for fila in resultados if fila.resultado == RESULTADO_EVALUADA)
    omitidas = sum(1 for fila in resultados if fila.resultado == RESULTADO_OMITIDA)
    fallos = sum(1 for fila in resultados if fila.fallo)
    print(f"\nCoste total de la pasada: {sum(fila.coste for fila in resultados):.6f} EUR")
    print(
        f"Resumen: {evaluadas} evaluada(s), {omitidas} al día, "
        f"{fallos} con error."
    )
    if sin_guardar:
        print("No se guardó nada (--sin-guardar).")
    if version_cambiada:
        # La versión de criterios es la misma para las ofertas: si cambió, las
        # clasificaciones guardadas pueden estar hechas con la anterior.
        print(
            "\nCambió la versión de criterios: las ofertas guardadas pueden estar "
            "clasificadas con la versión anterior. `opus-auspex ofertas --reclasificar` "
            "las vuelve a clasificar sin descargar nada."
        )

    return 1 if fallos else 0


#: Anchos de las columnas de la tabla de ofertas. El motivo va al final y sin
#: recortar: es la explicación de la decisión y truncarlo la haría inútil.
ANCHOS_TABLA = {
    "titulo": 38,
    "empresa": 22,
    "ciudad": 18,
    "minutos": 4,
    "marca": 12,
    "tipo": 12,
}


def _recortar(texto: str, ancho: int) -> str:
    """Recorta el texto al ancho de la columna, con puntos suspensivos."""
    limpio = " ".join(texto.split())
    if len(limpio) <= ancho:
        return limpio
    return limpio[: max(ancho - 1, 0)] + "…"


#: Palabras de búsqueda cuando el perfil no da ninguna (`puesto.senales_datos`
#: vacío). Son las que devuelven ofertas de datos junior en los portales: sin
#: ellas la fuente se consulta con el listado general, que trae miles de ofertas
#: y ninguna de datos.
PALABRAS_POR_DEFECTO = ("datos", "power bi", "sql")


def _palabras_pedidas(texto: str) -> tuple[str, ...]:
    """Palabras de `--palabras "datos, power bi, sql"`, ya limpias."""
    return tuple(palabra.strip() for palabra in texto.split(",") if palabra.strip())


def _palabras_de_busqueda(
    perfil: config.Perfil,
) -> tuple[tuple[str, ...], str | None]:
    """Palabras con las que buscar y, si son las de por defecto, el aviso.

    Las del perfil son `puesto.senales_datos` de `config/criterios.yaml`: las
    señales de que un puesto es de datos. Una búsqueda distinta de la que pide
    el perfil no puede pasar inadvertida, así que el aviso vuelve con ellas para
    imprimirlo en la cabecera.
    """
    del_perfil = tuple(
        palabra.strip() for palabra in perfil.senales_datos if palabra.strip()
    )
    if del_perfil:
        return del_perfil, None
    return PALABRAS_POR_DEFECTO, (
        "El perfil no da palabras de búsqueda (puesto.senales_datos está vacío en "
        f"config/criterios.yaml): se buscan las de por defecto "
        f"({', '.join(PALABRAS_POR_DEFECTO)})."
    )


def _ubicacion_de_busqueda(
    perfil: config.Perfil,
) -> tuple[str | None, str | None]:
    """Ubicación con la que buscar y, si no hay ninguna, el aviso.

    `cargar_perfil` devuelve el bloque `puesto`, que **no** tiene ubicación: la
    del perfil vive en `ubicacion.incluye_zonas` de `config/criterios.yaml`, que
    es una lista de zonas para puntuar el desplazamiento y no una ubicación de
    búsqueda. Por eso hoy se consulta sin filtro y se dice. Se lee con `getattr`
    para que, si el perfil gana el campo, el comando lo use sin cambiar nada más.
    """
    ubicacion = getattr(perfil, "ubicacion", None)
    if isinstance(ubicacion, str) and ubicacion.strip():
        return ubicacion.strip(), None
    return None, (
        "El perfil no dice una ubicación de búsqueda: se consulta sin filtro de "
        "ubicación."
    )


def _imprimir_busqueda(
    palabras: Sequence[str], ubicacion: str | None, avisos: Sequence[str]
) -> None:
    """Cabecera con lo que se está buscando: sin ella no se sabe qué se pidió."""
    print(f"Buscando: {', '.join(palabras)} · {ubicacion or 'sin filtro de ubicación'}")
    for aviso in avisos:
        print(f"Aviso: {aviso}")


def _imprimir_ingesta(informe: ingesta_ofertas.InformeIngesta) -> None:
    """Qué entró y qué se quedó fuera, antes de clasificar nada."""
    print(f"Bandeja manual: {DIR_ENTRADA} ({informe.entradas_bandeja} entrada(s))")

    if informe.fuentes:
        print("Fuentes:")
        for fuente in informe.fuentes:
            if fuente.saltada is not None:
                print(f"  {fuente.id}: saltada ({fuente.saltada})")
            elif fuente.error is not None:
                print(f"  {fuente.id}: error ({fuente.error})")
            else:
                print(f"  {fuente.id}: {fuente.ofertas} oferta(s)")

    if informe.descartes:
        print(f"Descartadas en la ingesta ({len(informe.descartes)}):")
        for descarte in informe.descartes:
            print(f"  [{descarte.origen}] {descarte.url or 'sin URL'}")
            print(f"    {descarte.motivo}")

    for aviso in informe.avisos:
        print(f"Aviso: {aviso}")


def _imprimir_tabla_ofertas(
    filas: list[tuple[dict[str, str], Clasificacion]],
) -> None:
    """Tabla de ofertas: título, empresa, ciudad, minutos, marca, tipo y motivo."""
    if not filas:
        print("\nNo hay ofertas que clasificar.")
        return

    print()
    print(
        " ".join(
            (
                f"{'Título':<{ANCHOS_TABLA['titulo']}}",
                f"{'Empresa':<{ANCHOS_TABLA['empresa']}}",
                f"{'Ciudad':<{ANCHOS_TABLA['ciudad']}}",
                f"{'Min':>{ANCHOS_TABLA['minutos']}}",
                f"{'Marca':<{ANCHOS_TABLA['marca']}}",
                f"{'Tipo':<{ANCHOS_TABLA['tipo']}}",
                "Motivo",
            )
        )
    )
    print("-" * 130)
    for oferta, clasificacion in filas:
        minutos = (
            "" if clasificacion.distancia_min is None else str(clasificacion.distancia_min)
        )
        celdas = (
            _recortar(oferta.get("titulo", ""), ANCHOS_TABLA["titulo"]).ljust(
                ANCHOS_TABLA["titulo"]
            ),
            _recortar(oferta.get("empresa", ""), ANCHOS_TABLA["empresa"]).ljust(
                ANCHOS_TABLA["empresa"]
            ),
            _recortar(oferta.get("ciudad", ""), ANCHOS_TABLA["ciudad"]).ljust(
                ANCHOS_TABLA["ciudad"]
            ),
            minutos.rjust(ANCHOS_TABLA["minutos"]),
            _recortar(clasificacion.marca_distancia, ANCHOS_TABLA["marca"]).ljust(
                ANCHOS_TABLA["marca"]
            ),
            clasificacion.tipo_titulo.ljust(ANCHOS_TABLA["tipo"]),
            clasificacion.motivo,
        )
        print(" ".join(celdas))


def _imprimir_resumen_ofertas(
    informe: ingesta_ofertas.InformeIngesta,
    filas: list[tuple[dict[str, str], Clasificacion]],
    *,
    publicadas_por_agencia: int = 0,
) -> None:
    """Cuántas se ingirieron, cómo quedaron y el reparto de descartes."""
    validas = sum(1 for _, c in filas if c.tipo_titulo == "Válido")
    relacionadas = sum(1 for _, c in filas if c.tipo_titulo == "Relacionado")
    descartadas = sum(1 for _, c in filas if c.tipo_titulo == "Descartado")

    print(
        f"\nResumen: {len(informe.ofertas)} ingeridas, {validas} válidas, "
        f"{relacionadas} relacionadas, {descartadas} descartadas."
    )
    # Una oferta de agencia se marca, no se descarta: el puesto y el lugar son
    # reales. Se cuenta para que la marca no pase desapercibida.
    if publicadas_por_agencia:
        print(
            f"{publicadas_por_agencia} oferta(s) publicada(s) por una agencia de "
            "selección: se marcan y siguen siendo válidas para postularse, pero no "
            "se les busca el empleador (la agencia oculta el cliente)."
        )

    # Una ficha que falló deja la oferta con lo que traía el listado, sin
    # descripción ni modalidad. Se cuenta para que no parezca completa.
    if informe.fichas_incompletas:
        print(
            f"{informe.fichas_incompletas} ofertas con la ficha incompleta: "
            "se quedan con los datos del listado."
        )

    # El motivo lleva dentro el título y la localidad de cada oferta, así que no
    # sirve para agrupar: se agrupa por la regla que decidió el descarte.
    recuento: dict[str, int] = {}
    for _, clasificacion in filas:
        if clasificacion.tipo_titulo != "Descartado":
            continue
        recuento[clasificacion.regla] = recuento.get(clasificacion.regla, 0) + 1

    if recuento:
        print("Descartes por motivo:")
        for regla, cantidad in sorted(
            recuento.items(), key=lambda par: (-par[1], par[0])
        ):
            print(f"  {cantidad} · {ETIQUETAS_REGLA.get(regla, regla)}")


def _alta_empresa_objetivo(nombre: str) -> int:
    """Da de alta una empresa de track B y explica por qué no se descarta (S5)."""
    conexion = abrir_base()
    try:
        alta = alta_empresa_objetivo(nombre, conexion=conexion)
    except OfertaInvalida as exc:
        print(f"No se pudo dar de alta la empresa: {exc}", file=sys.stderr)
        return 1
    finally:
        conexion.close()

    if alta.creada:
        print(
            f"Empresa dada de alta: {alta.nombre} "
            f"(track {alta.tipo_objetivo}, id {alta.empresa_id})"
        )
    else:
        print(
            f"La empresa ya existía: {alta.nombre} "
            f"(track {alta.tipo_objetivo}, id {alta.empresa_id})"
        )

    if alta.tipo_objetivo == "prospeccion":
        print(
            "Track B: no tiene oferta y no se descarta por eso. Se investiga la "
            "empresa y se busca a quién escribir (knowledge/01 §2.5)."
        )
    return 0


def _recuento_por_tipo(recuento: Mapping[str, int], total: int) -> str:
    """Recuento legible por tipo: "3 ofertas · 2 Válido · 1 Descartado"."""
    partes = [f"{recuento.get(tipo, 0)} {tipo}" for tipo in TIPOS_TITULO]
    # Una fila sin clasificar no es ninguno de los tres tipos: se dice aparte en
    # vez de esconderla, porque es justo lo que una reclasificación arregla.
    sin_clasificar = recuento.get(SIN_CLASIFICAR, 0)
    if sin_clasificar:
        partes.append(f"{sin_clasificar} {SIN_CLASIFICAR}")
    return f"{total} ofertas · " + " · ".join(partes)


def _imprimir_reclasificacion(
    informe: InformeReclasificacion, sin_guardar: bool
) -> None:
    """Antes y después de reclasificar, y qué ofertas cambian de tipo."""
    print(
        "Reclasificando las ofertas guardadas con los criterios version "
        f"{informe.criterios_version}: solo se lee la tabla `ofertas`, no se "
        "descarga nada."
    )

    if informe.total == 0:
        print("\nNo hay ofertas guardadas que reclasificar: la tabla `ofertas` está vacía.")
        return

    print()
    print(f"Antes: {_recuento_por_tipo(informe.antes, informe.total)}")
    print(f"Después: {_recuento_por_tipo(informe.despues, informe.total)}")
    print(f"Cambian de tipo: {sum(1 for c in informe.cambios if c.cambia_tipo)}")
    print(f"  de Válido/Relacionado a Descartado: {len(informe.a_descartado)}")
    print(f"  de Descartado a Válido/Relacionado: {len(informe.a_vigente)}")

    # El motivo de cada cambio es la prueba de que el cambio es el que se quería:
    # sin él hay que abrir la base para saber por qué una oferta se descartó.
    for cambio in informe.cambios:
        print()
        print(
            f"  {cambio.etiqueta_antes} → {cambio.despues} · "
            f"{cambio.titulo or 'sin título'} ({cambio.ciudad or 'sin localidad'})"
        )
        print(f"    {cambio.motivo}")

    print()
    if sin_guardar:
        print(
            "Reclasificación no guardada (--sin-guardar): la base no se ha "
            f"tocado. {len(informe.cambios)} fila(s) habrían cambiado."
        )
    else:
        print(f"Guardadas: {informe.escritas} fila(s) actualizadas.")

    # El aviso va al final y siempre: una clasificación guardada vale mientras
    # no cambie `config/criterios.yaml`, y eso no lo puede saber la base.
    print(
        "Aviso: las clasificaciones guardadas se hicieron con los criterios de su "
        "día. Si cambia `criterios.version` en config/criterios.yaml, pueden "
        "estar obsoletas: vuelve a ejecutar `opus-auspex ofertas --reclasificar`."
    )


def _reclasificar(sin_guardar: bool) -> int:
    """Reclasifica la tabla `ofertas` sin descargar nada y cuenta qué cambió.

    Devuelve 0 si la pasada terminó (se escriba o no) y 1 si no se pudo cargar
    la configuración. No hay red de por medio: el filtro es una función pura
    sobre los datos guardados.
    """
    try:
        criterios = config.cargar_criterios()
        perfil = config.cargar_perfil()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede reclasificar: {exc}", file=sys.stderr)
        return 1

    conexion = abrir_base()
    try:
        informe = reclasificar(
            conexion,
            criterios=criterios,
            perfil=perfil,
            escribir=not sin_guardar,
        )
    finally:
        conexion.close()

    _imprimir_reclasificacion(informe, sin_guardar)
    return 0


def ofertas(opciones: list[str]) -> int:
    """Comando `ofertas`: ingiere, filtra, clasifica y guarda (S1, S5).

    Con `--reclasificar` **no ingiere nada**: vuelve a clasificar las ofertas que
    ya están en la tabla `ofertas` con los criterios y el perfil de ahora, sin
    descargar ni la bandeja, ni las fuentes, ni las fichas. Es lo que se usa
    cuando cambian las reglas del filtro: las filas guardadas conservan la
    clasificación de su día hasta que alguien las vuelve a mirar.

    Aviso que este comando no puede resolver solo: una oferta guardada se
    clasificó con los criterios de entonces, y `ofertas` no guarda con qué
    `criterios.version` se hizo. Si `config/criterios.yaml` cambia de versión,
    las clasificaciones guardadas pueden estar obsoletas hasta que se vuelva a
    pasar `--reclasificar`. No se detecta la versión automáticamente: deducir
    cuándo una fila está obsoleta sería inventar un dato que la base no tiene.

    Devuelve 0 si la ingesta terminó (se guarde o no), 1 si no se pudo cargar la
    configuración o guardar, y 2 si los argumentos no son válidos. Una oferta
    descartada por el filtro **no** es un error: es el trabajo del filtro.
    """
    solo_bandeja = False
    sin_guardar = False
    solo_primer_empleo = False
    empresa: str | None = None
    palabras_pedidas: tuple[str, ...] | None = None
    ubicacion_pedida: str | None = None
    reclasificar_pedido = False
    # Se apunta que la opción se pidió, aunque su valor acabe vacío: para
    # rechazar una combinación con `--reclasificar` da igual lo que valga.
    pidio_palabras = False
    pidio_ubicacion = False

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--solo-bandeja":
            solo_bandeja = True
        elif opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion == "--solo-primer-empleo":
            solo_primer_empleo = True
        elif opcion == "--reclasificar":
            reclasificar_pedido = True
        elif opcion == "--palabras":
            if not resto:
                print("Falta la lista después de --palabras", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            palabras_pedidas = _palabras_pedidas(resto.pop(0))
            pidio_palabras = True
        elif opcion == "--ubicacion":
            if not resto:
                print("Falta la ubicación después de --ubicacion", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            ubicacion_pedida = resto.pop(0).strip() or None
            pidio_ubicacion = True
        elif opcion == "--empresa":
            if not resto:
                print("Falta el nombre después de --empresa", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            empresa = resto.pop(0)
        elif opcion.startswith("-"):
            print(f"Opción desconocida en ofertas: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en ofertas: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    if reclasificar_pedido:
        # Reclasificar no busca ni ingiere: las opciones de búsqueda y de alta no
        # tienen nada que hacer aquí, y aceptarlas en silencio haría creer que se
        # usaron.
        conflictos = [
            opcion
            for opcion, pedida in (
                ("--solo-bandeja", solo_bandeja),
                ("--palabras", pidio_palabras),
                ("--ubicacion", pidio_ubicacion),
                ("--empresa", empresa is not None),
            )
            if pedida
        ]
        if conflictos:
            print(
                "--reclasificar solo vuelve a clasificar las ofertas guardadas y "
                f"no descarga nada: no se combina con {', '.join(conflictos)}",
                file=sys.stderr,
            )
            print(AYUDA, file=sys.stderr)
            return 2
        return _reclasificar(sin_guardar)

    if empresa is not None:
        if solo_bandeja or sin_guardar:
            print(
                "--empresa da de alta una empresa y no ingiere ofertas: no se "
                "combina con --solo-bandeja ni con --sin-guardar",
                file=sys.stderr,
            )
            print(AYUDA, file=sys.stderr)
            return 2
        return _alta_empresa_objetivo(empresa)

    try:
        politica = config.cargar_fuentes()
        criterios = config.cargar_criterios()
        perfil = config.cargar_perfil()
        # La lista de agencias sale de `config/fuentes.yaml`. Se carga aquí y no
        # en `guardar_ofertas` porque el guardado no lee configuración: la marca
        # se calcula en el comando, igual que `tipo_titulo` y `distancia_min`.
        agencias = config.cargar_agencias()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede ingerir: {exc}", file=sys.stderr)
        return 1

    # Qué se busca y de dónde sale. Sin esta cabecera no se sabe si la fuente se
    # consultó con el perfil, con lo que pidió la persona o con el listado
    # general, que es justo lo que hacía inútil el comando.
    avisos_busqueda: list[str] = []
    if palabras_pedidas:
        palabras = palabras_pedidas
    else:
        palabras, aviso = _palabras_de_busqueda(perfil)
        if palabras_pedidas is not None:
            avisos_busqueda.append(
                "--palabras llegó vacío: se buscan las palabras del perfil."
            )
        if aviso:
            avisos_busqueda.append(aviso)

    if ubicacion_pedida:
        ubicacion = ubicacion_pedida
    else:
        ubicacion, aviso = _ubicacion_de_busqueda(perfil)
        if aviso:
            avisos_busqueda.append(aviso)

    # Con --solo-bandeja no se consulta ninguna fuente: no hay búsqueda que
    # anunciar, y anunciarla haría creer que se pidió algo a un portal.
    if not solo_bandeja:
        _imprimir_busqueda(palabras, ubicacion, avisos_busqueda)

    conexion = abrir_base()
    try:
        informe = ingesta_ofertas.ingerir(
            politica=politica,
            conexion=conexion,
            ruta_bandeja=DIR_ENTRADA,
            solo_bandeja=solo_bandeja,
            palabras=palabras,
            ubicacion=ubicacion,
        )
        _imprimir_ingesta(informe)

        filas = [
            (oferta, clasificar(oferta, criterios=criterios, perfil=perfil))
            for oferta in informe.ofertas
        ]
        # La detección de agencia no descarta nada: solo marca. Una oferta de
        # agencia sigue siendo válida para postularse (el puesto y el lugar son
        # reales); lo que se evita es gastar en ella la extracción del empleador.
        detecciones = [
            detectar_agencia(
                oferta.get("empresa"), oferta.get("descripcion"), agencias=agencias
            )
            for oferta, _ in filas
        ]
        _imprimir_tabla_ofertas(filas)
        _imprimir_resumen_ofertas(
            informe,
            filas,
            publicadas_por_agencia=sum(
                1 for deteccion in detecciones if deteccion.publicada_por_agencia
            ),
        )

        if sin_guardar:
            print("\nOfertas no guardadas (--sin-guardar).")
            return 0

        preparadas = []
        omitidas_entrada = 0
        for (oferta, clasificacion), deteccion in zip(filas, detecciones):
            if solo_primer_empleo:
                ok_entrada, _ = cumple_primer_empleo_sevilla_o_remoto(oferta)
                if not ok_entrada:
                    omitidas_entrada += 1
                    continue
            datos = dict(oferta)
            datos["tipo_titulo"] = clasificacion.tipo_titulo
            datos["distancia_min"] = clasificacion.distancia_min
            datos["publicada_por_agencia"] = (
                1 if deteccion.publicada_por_agencia else 0
            )
            # Una oferta descartada no da de alta a su empresa: el guardado lo
            # lee para no meter en la cola un nombre que ya se decidió que no
            # interesa.
            datos["descartada"] = clasificacion.descartada
            preparadas.append(datos)

        if solo_primer_empleo and omitidas_entrada:
            print(
                f"\nOmitidas por --solo-primer-empleo "
                f"(fuera de Sevilla/remoto o no entrada): {omitidas_entrada}"
            )

        try:
            guardado = guardar_ofertas(preparadas, conexion=conexion)
        except OfertaInvalida as exc:
            print(f"\nNo se guardó ninguna oferta: {exc}", file=sys.stderr)
            return 1

        print(
            f"\nGuardadas: {len(guardado.insertadas)} nueva(s), "
            f"{len(guardado.actualizadas)} actualizada(s), "
            f"{len(guardado.empresas_creadas)} empresa(s) nueva(s)."
        )
    finally:
        conexion.close()

    return 0


# --- Comando `descubrir`: empresas candidatas de prospección (S1-S6) --------


def _imprimir_fuentes(informe: descubrir_mod.InformeDescubrimiento) -> None:
    """Qué dio cada vía y qué le pasó a la que no se pudo leer."""
    print("Fuentes:")
    for fuente in informe.fuentes:
        if fuente.error:
            print(f"  {fuente.nombre}: no se pudo leer ({fuente.error})")
        else:
            print(f"  {fuente.nombre}: {len(fuente.candidatas)} candidata(s)")
        for aviso in fuente.avisos:
            print(f"    Aviso: {aviso}")


def _imprimir_candidatas(informe: descubrir_mod.InformeDescubrimiento) -> None:
    """Una línea por candidata con su vía y su URL de origen (S2 y S6).

    La URL de origen no es decorativa: es lo único que permite comprobar de
    dónde salió un nombre antes de gastar una evaluación en él.
    """
    if not informe.candidatas:
        print("\nNo hay candidatas que proponer en esta pasada.")
        return

    print(f"\nCandidatas propuestas ({len(informe.candidatas)}), con su origen:")
    for candidata in informe.candidatas:
        print(f"  {candidata.nombre} · {candidata.fuente} · {candidata.url_origen}")


#: Encabezado del descubrimiento cuando se ejecuta solo (`opus-auspex descubrir`).
#: `opus-auspex tanda` pasa el suyo: ahí el descubrimiento no evalúa, pero la tanda
#: sigue y sí evalúa, y decir «no se evalúan» sería mentir sobre lo que viene
#: después.
ENCABEZADO_DESCUBRIMIENTO = (
    "Descubriendo empresas candidatas para prospección: se proponen, no se evalúan."
)


def _imprimir_descubrimiento(
    informe: descubrir_mod.InformeDescubrimiento,
    *,
    encabezado: str = ENCABEZADO_DESCUBRIMIENTO,
) -> None:
    """Qué se propone, de dónde sale y qué se descartó por ámbito o por tope."""
    print(f"{encabezado}\n")
    _imprimir_fuentes(informe)
    _imprimir_candidatas(informe)

    print()
    if informe.descartadas_ambito:
        print(
            "Descartadas por estar fuera del ámbito "
            f"({len(informe.descartadas_ambito)}):"
        )
        for candidata in informe.descartadas_ambito:
            print(f"  {candidata.nombre} · provincia {candidata.provincia} · {candidata.url_origen}")
    else:
        print("Descartadas por estar fuera del ámbito (0): ninguna")

    # Una candidata sin provincia conocida no es una candidata descartada: es
    # una candidata sin verificar, y confundirlas sería inventar el dato.
    print(
        f"Sin provincia conocida ({informe.sin_provincia}): se quedan sin "
        "verificar, no se descartan."
    )
    print(
        f"Tope: {informe.tope} candidatas por pasada "
        "(presupuesto.max_candidatas_por_pasada); quedan fuera "
        f"{len(informe.truncadas)}."
    )


def _imprimir_alta(alta: descubrir_mod.ResultadoAlta, *, sin_guardar: bool) -> None:
    """Qué se dio de alta y qué se saltó por existir ya (S5 y S6)."""
    print()
    if sin_guardar:
        print(
            "No se guardó nada (--sin-guardar): se habrían dado de alta "
            f"{len(alta.creadas)}."
        )
    else:
        print(f"Dadas de alta ({len(alta.creadas)}).")

    if alta.ya_existian:
        print(f"Ya existían ({len(alta.ya_existian)}): {', '.join(alta.ya_existian)}")
    for aviso in alta.avisos:
        print(f"Aviso: {aviso}")


def _imprimir_reparto_por_fuente(informe: descubrir_mod.InformeDescubrimiento) -> None:
    """Cuántas dio cada vía y cuántas de ellas llegan a la lista propuesta (S6).

    Las dos columnas hacen falta: una vía que encuentra 500 y no propone ninguna
    porque el tope se lo come no vale lo mismo que una que encuentra 3 y propone
    3, y mirando solo las propuestas no se distingue.
    """
    encontradas = informe.encontradas_por_fuente
    propuestas = informe.propuestas_por_fuente
    print("Por fuente (encontradas -> propuestas):")
    for fuente in informe.fuentes:
        print(
            f"  {fuente.nombre}: {encontradas.get(fuente.nombre, 0)} -> "
            f"{propuestas.get(fuente.nombre, 0)}"
        )


def _imprimir_resumen_descubrimiento(
    informe: descubrir_mod.InformeDescubrimiento,
    alta: descubrir_mod.ResultadoAlta,
    *,
    sin_guardar: bool,
) -> None:
    """El reparto de S6 en una línea, y el recordatorio de que no se evaluó nada."""
    reparto = ", ".join(
        f"{cantidad} del {fuente}"
        for fuente, cantidad in informe.propuestas_por_fuente.items()
    )
    print()
    print(
        f"Resumen: {len(informe.candidatas)} propuestas"
        f"{f' ({reparto})' if reparto else ''}, "
        f"{len(informe.descartadas_ambito)} descartada(s) por ámbito, "
        f"{len(alta.ya_existian)} ya existía(n), "
        f"{len(alta.creadas)} nueva(s)"
        f"{' (sin guardar)' if sin_guardar else ''}."
    )
    _imprimir_reparto_por_fuente(informe)
    print(
        "El descubrimiento no evalúa: para saber si estas empresas tienen "
        "departamento de datos, `opus-auspex lote` con la lista."
    )


def descubrir(opciones: list[str]) -> int:
    """Comando `descubrir`: propone empresas de prospección y las da de alta.

    Devuelve 0 si la pasada terminó (se guarde o no), 1 si no se pudo cargar la
    configuración o leer la base, y 2 si los argumentos no son válidos.

    Una fuente caída **no** es un fallo del comando: se dice en el resumen y las
    demás siguen. Es justo el problema que esta pieza existe para resolver: si
    Manfred o Tecnoempleo caen, tiene que haber otra vía.

    El descubrimiento no llama al modelo y no evalúa nada (S4). Lo único que
    escribe es la fila de `empresas` de cada candidata nueva, y la caché de
    páginas, que es lo que evita descargar dos veces.
    """
    sin_guardar = False

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion.startswith("-"):
            print(f"Opción desconocida en descubrir: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en descubrir: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    try:
        politica = config.cargar_fuentes()
        criterios = config.cargar_criterios()
        precios = config.cargar_precios()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede descubrir empresas: {exc}", file=sys.stderr)
        return 1

    conexion = abrir_base()
    try:
        try:
            informe = descubrir_mod.descubrir(
                politica=politica,
                criterios=criterios,
                precios=precios,
                conexion=conexion,
            )
            _imprimir_descubrimiento(informe)
            alta = descubrir_mod.alta_candidatas(
                informe.candidatas, conexion=conexion, escribir=not sin_guardar
            )
        except (ValueError, sqlite3.Error) as exc:
            print(f"No se puede descubrir empresas: {exc}", file=sys.stderr)
            return 1

        _imprimir_alta(alta, sin_guardar=sin_guardar)
        _imprimir_resumen_descubrimiento(informe, alta, sin_guardar=sin_guardar)
    finally:
        conexion.close()

    return 0


def tanda(opciones: list[str]) -> int:
    """Comando `tanda`: descubre, da de alta y evalúa lo que no tiene nota (S2).

    Es `descubrir` y `lote` en un solo comando, que es lo que se hace a diario.
    No duplica ninguna de las dos piezas: el alta sale de
    `descubrir_mod.descubrir` y `descubrir_mod.alta_candidatas`, y la nota de
    `_evaluar_en_lote`, que es el mismo camino que `lote`. Por ahí el
    presupuesto de `config/precios.yaml` se sigue consultando antes de cada
    llamada al modelo y cada empresa deja su fila en `ejecuciones` con el
    consumo y el coste reales: la tanda no abre ninguna vía de gasto nueva.

    Solo se evalúa lo que **no tiene nota** (`tanda_mod.empresas_sin_nota`), así
    que pasarla dos veces no vuelve a pagar la misma empresa. Reevaluar por
    cambio de versión de criterios es de `lote`, que lo dice y avisa de
    `--reclasificar`.

    Devuelve 0 si la tanda terminó (se guarde o no), 1 si alguna empresa falló o
    no se pudo cargar la configuración o la base, y 2 si los argumentos no son
    válidos. Una empresa con el modelo caído no impide evaluar las demás.
    """
    sin_guardar = False
    concurrencia = 1

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion == "--concurrencia":
            if not resto:
                print("Falta el número de hilos para --concurrencia.", file=sys.stderr)
                return 2
            raw_c = resto.pop(0)
            try:
                concurrencia = int(raw_c)
            except ValueError:
                print(f"Valor inválido para --concurrencia: {raw_c!r}", file=sys.stderr)
                return 2
            if concurrencia < 1:
                print("--concurrencia debe ser al menos 1.", file=sys.stderr)
                return 2
        elif opcion.startswith("-"):
            print(f"Opción desconocida en tanda: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en tanda: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    try:
        politica = config.cargar_fuentes()
        criterios = config.cargar_criterios()
        precios = config.cargar_precios()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede lanzar la tanda: {exc}", file=sys.stderr)
        return 1

    # El tope de la tanda es el de `lote`: es el mismo gasto (N evaluaciones con
    # modelo en una pasada) y dos números que digan lo mismo acaban discrepando.
    tope = precios.presupuesto.max_empresas_por_lote
    fecha = ahora_utc().date().isoformat()
    resultados: list[ResultadoLote] = []

    conexion = abrir_base()
    try:
        # 1. Descubrimiento y alta: las mismas piezas que `opus-auspex descubrir`.
        try:
            informe = descubrir_mod.descubrir(
                politica=politica,
                criterios=criterios,
                precios=precios,
                conexion=conexion,
            )
            _imprimir_descubrimiento(
                informe,
                encabezado=(
                    "Descubriendo empresas candidatas para prospección: se dan de "
                    "alta y la tanda evalúa después las que no tienen nota."
                ),
            )
            alta = descubrir_mod.alta_candidatas(
                informe.candidatas, conexion=conexion, escribir=not sin_guardar
            )
        except (ValueError, sqlite3.Error) as exc:
            print(f"No se puede descubrir empresas: {exc}", file=sys.stderr)
            return 1

        _imprimir_alta(alta, sin_guardar=sin_guardar)

        # 2. Evaluación de lo que no tiene nota, en una tanda del tope de `lote`.
        # Antes de leer la cola: una empresa que ya no puede dar nota no tiene
        # que volver en cada pasada. El criterio está en `_descartar_sin_datos`.
        if not sin_guardar:
            descartadas = _descartar_sin_datos(
                conexion,
                directorio=DIR_FICHAS,
                max_intentos=precios.presupuesto.max_intentos_por_empresa,
            )
            if descartadas:
                print(
                    f"{len(descartadas)} empresa(s) descartada(s): su ficha no "
                    "verifica nada y ya gastaron al menos 2 intentos. Siguen en "
                    "la web con el motivo, y se recuperan desde su ficha.\n"
                )

        try:
            cola = tanda_mod.empresas_sin_nota(
                conexion,
                tope=tope,
                max_intentos=precios.presupuesto.max_intentos_por_empresa,
            )
        except (ValueError, sqlite3.Error) as exc:
            print(f"No se puede leer la cola de la tanda: {exc}", file=sys.stderr)
            return 1

        print()
        print(
            f"Tanda de {len(cola.empresas)} empresa(s) sin nota, de {tope} por "
            "pasada (presupuesto.max_empresas_por_lote de config/precios.yaml)"
            f"{', sin guardar' if sin_guardar else ''}.\n"
        )
        if cola.agotadas:
            print(
                f"{cola.agotadas} empresa(s) sin nota quedaron fuera de la cola: "
                f"ya llevan {precios.presupuesto.max_intentos_por_empresa} "
                "intentos sin nota (presupuesto.max_intentos_por_empresa). "
                "Siguen en la web como sin evaluar; si no interesan, "
                "descr\u00e1rtalas desde su detalle.\n"
            )
        if not cola.hay_trabajo:
            print("No hay ninguna empresa sin nota: no se evalúa nada.")

        if concurrencia == 1:
            for posicion, nombre in enumerate(cola.empresas, start=1):
                print(f"[{posicion}/{len(cola.empresas)}] {nombre}...")
                try:
                    resultados.append(
                        _evaluar_en_lote(
                            nombre,
                            conexion=conexion,
                            politica=politica,
                            criterios=criterios,
                            precios=precios,
                            sin_guardar=sin_guardar,
                            fecha=fecha,
                        )
                    )
                except (
                    ErrorModelo,
                    config.ErrorConfiguracion,
                    FichaRechazada,
                    ValueError,
                    sqlite3.Error,
                ) as exc:
                    print(f"  falló: {exc}", file=sys.stderr)
                    resultados.append(
                        ResultadoLote(
                            empresa=nombre, resultado=RESULTADO_FALLO, detalle=str(exc)
                        )
                    )
        else:
            import threading
            from concurrent.futures import ThreadPoolExecutor, as_completed

            lock_salida = threading.Lock()
            total_tanda = len(cola.empresas)

            def _trabajar(pos: int, emp: str) -> ResultadoLote:
                con_hilo = abrir_base()
                try:
                    return _evaluar_en_lote(
                        emp,
                        conexion=con_hilo,
                        politica=politica,
                        criterios=criterios,
                        precios=precios,
                        sin_guardar=sin_guardar,
                        fecha=fecha,
                    )
                except (
                    ErrorModelo,
                    config.ErrorConfiguracion,
                    FichaRechazada,
                    ValueError,
                    sqlite3.Error,
                ) as exc:
                    with lock_salida:
                        print(f"[{pos}/{total_tanda}] {emp}: falló ({exc})", file=sys.stderr)
                    return ResultadoLote(
                        empresa=emp, resultado=RESULTADO_FALLO, detalle=str(exc)
                    )
                finally:
                    con_hilo.close()

            with ThreadPoolExecutor(max_workers=concurrencia) as pool:
                futuros = {
                    pool.submit(_trabajar, pos, emp): (pos, emp)
                    for pos, emp in enumerate(cola.empresas, start=1)
                }
                for futuro in as_completed(futuros):
                    pos, emp = futuros[futuro]
                    res_emp = futuro.result()
                    with lock_salida:
                        print(f"[{pos}/{total_tanda}] {emp} -> {res_emp.resultado}")
                    resultados.append(res_emp)

        if resultados:
            _imprimir_tabla_lote(resultados)

        evaluadas = sum(1 for fila in resultados if fila.resultado == RESULTADO_EVALUADA)
        fallos = sum(1 for fila in resultados if fila.fallo)
        coste = sum(fila.coste for fila in resultados)
        print(f"\nCoste total de la tanda: {coste:.6f} EUR")
        print(
            f"Resumen: {len(alta.creadas)} nueva(s) registrada(s), "
            f"{len(alta.ya_existian)} ya existía(n), {evaluadas} evaluada(s), "
            f"{fallos} con error, {cola.pendientes} pendiente(s) para la próxima "
            "tanda."
        )
        if sin_guardar:
            print("No se guardó nada (--sin-guardar).")

        return 1 if fallos else 0
    finally:
        conexion.close()


def _imprimir_sectores(
    informe: sectores_mod.InformeSectores, *, sin_guardar: bool
) -> None:
    """Resumen de la pasada: qué se rellenó, qué no y por qué, y cuánto costó.

    Se imprime una línea por empresa y no solo el total: cuando el sector no se
    pudo verificar, el motivo es la información útil, y un contador de «sin
    verificar» sin motivos no dice si la portada no lo decía, si la cita no
    apareció o si la página no se pudo leer.
    """
    print(
        "Sectores de las empresas que ya tienen web y no lo tienen: una página y "
        "una llamada al modelo por empresa."
    )
    print(
        f"Tope de empresas por pasada: {informe.tope} "
        "(presupuesto.max_empresas_por_lote)."
    )

    if not informe.resultados:
        print(
            "\nNo hay ninguna empresa sin sector: no se llamó al modelo. Entran "
            "en la cola las que tienen web, no lo tienen y no están descartadas."
        )
    else:
        print()
        for resultado in informe.resultados:
            print(f"  {resultado.empresa} · {resultado.web}")
            if resultado.verificado:
                print(f"    Sector: {resultado.sector}")
                print(f"    Cita: {resultado.cita}")
            else:
                print("    Sector: sin verificar")
                if resultado.motivo:
                    print(f"    Motivo: {resultado.motivo}")

    # Los contadores se imprimen también con la cola vacía: una pasada sin
    # trabajo y una pasada que no encontró nada no pueden parecer lo mismo.
    print()
    print(f"Rellenados: {informe.rellenados}")
    print(f"Sin verificar: {informe.sin_verificar}")
    print(f"Coste total: {informe.coste_eur:.6f} EUR")
    if informe.pendientes_restantes:
        print(
            f"Quedan {informe.pendientes_restantes} empresa(s) para otra pasada: "
            f"el tope es {informe.tope} por pasada."
        )
    if sin_guardar:
        print(
            "No se guardó nada (--sin-guardar): ni el sector en la empresa ni la "
            "ejecución del modelo."
        )


def sectores(opciones: list[str]) -> int:
    """Comando `sectores`: completa el sector de las que tienen web (S13).

    Es la vía barata para el hueco que dejó la primera campaña: 19 de 49
    empresas sin sector, casi todas porque la investigación completa se quedó
    sin presupuesto o no llegó a la página que lo dice. Volver a investigarlas
    cuesta una pasada entera; el sector es una línea de la portada.

    Por empresa: una lectura de la portada con `leer_url` (allowlist,
    `robots.txt`, límite de tasa, reintentos y caché ya resueltos allí) y una
    llamada al modelo con `prompts/sector.md`, que pide solo el sector con una
    cita literal. La cita la valida el verificador de la ficha; si no aparece
    entera en el texto descargado, la empresa se queda sin sector y el resumen
    dice por qué. Nunca se rellena con una suposición (AGENTS.md).

    El tope por pasada es `presupuesto.max_empresas_por_lote` de
    config/precios.yaml: es el mismo tipo de gasto que `lote` y `tanda` (N
    empresas con modelo en una pasada), y las que no caben se dicen al terminar.

    Devuelve 0 si la pasada terminó (se guarde o no), 1 si no se pudo cargar la
    configuración, construir el cliente del modelo o leer la base, y 2 si los
    argumentos no son válidos.
    """
    sin_guardar = False

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion.startswith("-"):
            print(f"Opción desconocida en sectores: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en sectores: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    try:
        politica = config.cargar_fuentes()
        precios = config.cargar_precios()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede completar el sector: {exc}", file=sys.stderr)
        return 1

    # El cliente se construye antes de abrir la base: si faltan las claves del
    # `.env`, no hay nada que preguntar y no se toca la base para nada.
    try:
        cliente = cliente_modelo()
    except ErrorModelo as exc:
        print(f"No se puede completar el sector: {exc}", file=sys.stderr)
        return 1

    conexion = abrir_base()
    try:
        try:
            informe = sectores_mod.completar_sectores(
                conexion,
                cliente=cliente,
                politica=politica,
                precios=precios,
                escribir=not sin_guardar,
            )
        except (ValueError, sqlite3.Error) as exc:
            print(f"No se puede completar el sector: {exc}", file=sys.stderr)
            return 1
    finally:
        conexion.close()

    _imprimir_sectores(informe, sin_guardar=sin_guardar)
    return 0


def _imprimir_empleador(
    informe: empleador_ofertas.InformeEmpleador, *, sin_guardar: bool
) -> None:
    """Resumen de la extracción: qué salió por oferta y cuánto costó.

    Se imprime una línea por oferta y no solo el total: cuando el anunciante
    oculta el cliente, el motivo es la información útil, y un contador de «No
    verificado» sin motivos no dice si falta el texto, si la cita no apareció o
    si el anunciante no quiso decir quién contrata.
    """
    print(
        "Empleador real de las ofertas: quién contrata, no quién publica el "
        "anuncio."
    )
    print(
        f"Tope de ofertas por pasada: {informe.tope} "
        "(presupuesto.max_ofertas_por_pasada_empleador)."
    )

    if informe.procesadas == 0:
        print(
            "\nNo hay ofertas útiles pendientes de empleador: no se llamó al "
            "modelo. Con --forzar se repiten también las que ya se miraron."
        )
        # Una pasada que omite todas las ofertas no puede parecer una pasada
        # que no encontró nada: el motivo va también aquí.
        _imprimir_omitidas(informe)
        return

    print()
    for resultado in informe.resultados:
        print(
            f"  {resultado.titulo or 'sin título'} · "
            f"{resultado.anunciante or 'sin anunciante'}"
        )
        if resultado.verificado:
            print(f"    Empleador: {resultado.empleador}")
            print(f"    Cita: {resultado.cita}")
        else:
            print(f"    Empleador: {resultado.empleador}")
            if resultado.motivo:
                print(f"    Motivo: {resultado.motivo}")

    print()
    print(f"Procesadas: {informe.procesadas}")
    print(f"Con empleador: {informe.con_empleador}")
    print(f"No verificado: {informe.no_verificado}")
    _imprimir_omitidas(informe)
    print(f"Coste total: {informe.coste_eur:.6f} EUR")
    if informe.pendientes_restantes:
        print(
            f"Quedan {informe.pendientes_restantes} oferta(s) útil(es) para otra "
            f"pasada: el tope es {informe.tope} por pasada."
        )
    if sin_guardar:
        print(
            "No se guardó nada (--sin-guardar): ni el empleador en la oferta ni "
            "la ejecución del modelo."
        )


def _imprimir_omitidas(informe: empleador_ofertas.InformeEmpleador) -> None:
    """Las ofertas de agencia que no se procesaron, y por qué no son un fallo.

    Se dice siempre que haya alguna: sin esta línea, una pasada que omite la
    mitad de las ofertas parecería una pasada que no encontró nada.
    """
    if not informe.omitidas_por_agencia:
        return
    print(
        f"{informe.omitidas_por_agencia} omitidas por ser de agencia: en esas "
        "ofertas el empleador no está en los datos (la agencia oculta el "
        "cliente), así que no se gasta la llamada. Con --incluir-agencias se "
        "procesan igualmente."
    )


def empleador(opciones: list[str]) -> int:
    """Comando `empleador`: saca quién contrata del texto de las ofertas (S2-S5).

    Es un comando aparte y no una opción de `ofertas` por dos motivos. El
    primero es el dinero: `ofertas` ingiere y clasifica sin llamar al modelo, y
    este paso hace una llamada por oferta; mezclarlos haría que una ingesta
    normal empezara a costar sin que nadie lo pidiera. El segundo es que este
    paso **no vuelve a descargar nada**: trabaja sobre el texto que ya está en la
    tabla `ofertas`, así que se puede repetir las veces que haga falta sobre lo
    que ya hay guardado.

    Solo toca las ofertas que pasaron el filtro (`tipo_titulo` en Válido o
    Relacionado) y que todavía no tienen empleador (S5), hasta el tope de
    `presupuesto.max_ofertas_por_pasada_empleador`. Las que publica una agencia
    de selección se omiten y se cuentan aparte, salvo con `--incluir-agencias`:
    en esas ofertas el empleador no está en los datos.

    Devuelve 0 si la pasada terminó (se guarde o no), 1 si no se pudo cargar la
    configuración o el cliente del modelo, y 2 si los argumentos no son válidos.
    """
    sin_guardar = False
    forzar = False
    incluir_agencias = False

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion == "--forzar":
            forzar = True
        elif opcion == "--incluir-agencias":
            incluir_agencias = True
        elif opcion.startswith("-"):
            print(f"Opción desconocida en empleador: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en empleador: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    try:
        precios = config.cargar_precios()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede extraer el empleador: {exc}", file=sys.stderr)
        return 1

    # El cliente se construye antes de abrir la base: si faltan las claves del
    # `.env`, no hay nada que hacer y no se toca la base para nada.
    try:
        cliente = cliente_modelo()
    except ErrorModelo as exc:
        print(f"No se puede extraer el empleador: {exc}", file=sys.stderr)
        return 1

    conexion = abrir_base()
    try:
        informe = empleador_ofertas.extraer_pendientes(
            conexion,
            cliente=cliente,
            precios=precios,
            forzar=forzar,
            incluir_agencias=incluir_agencias,
            escribir=not sin_guardar,
        )
    finally:
        conexion.close()

    _imprimir_empleador(informe, sin_guardar=sin_guardar)
    return 0


def web(opciones: list[str]) -> int:
    """Comando `web`: arranca el panel local de la Fase 5a.

    Escucha solo en 127.0.0.1 y no hay opción de host: el panel no tiene
    autenticación y publicarlo en la red sería exponer la base de datos.

    Las dependencias web se importan aquí y no al principio del módulo para que
    `doctor`, `investigar`, `evaluar`, `lote` y `ofertas` no paguen el arranque
    de FastAPI ni lo necesiten instalado.

    Devuelve 0 si el servidor se para por Ctrl+C, 1 si el puerto está ocupado y
    2 si los argumentos no son válidos.
    """
    from .web.app import HOST_POR_DEFECTO, PUERTO_POR_DEFECTO, arrancar

    puerto = PUERTO_POR_DEFECTO
    ruta = "/"
    sin_abrir = False
    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--puerto":
            if not resto:
                print("Falta el número después de --puerto", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            valor = resto.pop(0)
            try:
                puerto = int(valor)
            except ValueError:
                print(f"El puerto tiene que ser un número: {valor}", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            if not 1 <= puerto <= 65535:
                print(f"El puerto tiene que estar entre 1 y 65535: {puerto}", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
        elif opcion == "--ruta":
            if not resto:
                print("Falta la ruta después de --ruta", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            ruta = resto.pop(0)
        elif opcion == "--sin-abrir":
            sin_abrir = True
        elif opcion.startswith("-"):
            print(f"Opción desconocida en web: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en web: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    ruta_limpia = ruta if ruta.startswith("/") else f"/{ruta}"
    print(f"OpusAuspex en http://{HOST_POR_DEFECTO}:{puerto}{ruta_limpia} (solo este ordenador).")
    print("Ranking en /, triaje en /triaje y exportación en /exportar.csv. Ctrl+C para parar.")
    try:
        arrancar(
            puerto=puerto,
            abrir_navegador=not sin_abrir,
            ruta_inicial=ruta_limpia,
        )
    except OSError as exc:
        # Puerto ocupado o sin permiso: se dice y se sale, sin traza de error.
        print(f"No se pudo arrancar la web en el puerto {puerto}: {exc}", file=sys.stderr)
        return 1
    return 0


def informe(opciones: list[str]) -> int:
    """Comando `informe`: escribe el informe semanal de seguimiento en Markdown.

    Es lo que la Fase 6a llama "el informe se genera sin intervención": una
    orden, un archivo, ningún paso a mano. La web sirve el mismo informe en
    `/informe` y lo ofrece como descarga en `/informe.md`; este comando existe
    para poder programarlo con el programador de tareas del sistema.

    **No envía nada.** Ni correos ni candidaturas: el archivo es para leerlo.

    Devuelve 0 si el archivo se escribió, 1 si no se pudo escribir y 2 si los
    argumentos no son válidos.
    """
    from .web import candidaturas as candidaturas_mod
    from .web import informe as informe_mod

    salida: Path | None = None
    hoy: date | None = None
    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--hoy":
            if not resto:
                print("Falta la fecha después de --hoy", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            valor = resto.pop(0)
            if not candidaturas_mod.fecha_valida(valor):
                print(
                    "La fecha de --hoy tiene que ser una fecha con el formato "
                    f"AAAA-MM-DD (por ejemplo, 2026-11-20): {valor}",
                    file=sys.stderr,
                )
                print(AYUDA, file=sys.stderr)
                return 2
            hoy = date.fromisoformat(valor)
        elif opcion == "--salida":
            if not resto:
                print("Falta la ruta después de --salida", file=sys.stderr)
                print(AYUDA, file=sys.stderr)
                return 2
            salida = Path(resto.pop(0))
        elif opcion.startswith("-"):
            print(f"Opción desconocida en informe: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en informe: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    conexion = abrir_base()
    try:
        datos = informe_mod.construir(conexion, hoy=hoy)
    finally:
        conexion.close()

    destino = (
        salida
        if salida is not None
        else DIR_INFORMES / informe_mod.nombre_archivo(datos.hoy)
    )
    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(datos.como_markdown(), encoding="utf-8")
    except OSError as exc:
        print(f"No se pudo escribir el informe en {destino}: {exc}", file=sys.stderr)
        return 1

    print(f"Informe semanal escrito en {destino}")
    print(datos.resumen)
    print("No se envía nada: el archivo es para leerlo.")
    return 0


#: Anchos de la tabla de reverificación. La columna "Resultado" va al final y
#: sin recortar: es la explicación de cada fila.
ANCHOS_REVERIFICACION = {
    "empresa": 26,
    "nota": 5,
    "cobertura": 9,
    "banda": 15,
    "coste": 10,
}


def _imprimir_vida(informe: InformeVida) -> None:
    """Línea por oferta con lo que se pudo probar y por qué.

    Una oferta que no se pudo comprobar se imprime igual: decir cuáles no se
    pudieron comprobar es la diferencia entre "no hay ofertas caducadas" y "no
    se miró".
    """
    print(f"  {informe.resumen}")
    for resultado in informe.ofertas:
        anterior = resultado.estado_anterior or "sin estado"
        if resultado.estado_nuevo is None:
            estado = f"sin cambio ({anterior})"
        elif resultado.cambiada:
            estado = f"{resultado.estado_nuevo} (antes {anterior})"
        else:
            estado = str(resultado.estado_nuevo)
        print(f"  - {resultado.empresa} · {resultado.titulo}: {estado} — {resultado.motivo}")


def _imprimir_plan(
    plan: PlanReverificacion, *, cada_dias: int, nota_minima: float
) -> None:
    """Cabecera de la mitad con modelo: los dos umbrales y qué toca esta pasada."""
    print(
        "Reverificación con modelo de las favoritas "
        f"(última evaluación de hace más de {cada_dias} días y nota "
        f"≥ {nota_minima:.1f}):"
    )
    print(f"  {plan.resumen}")


def _imprimir_reverificacion(
    informe: InformeReverificacion, *, sin_guardar: bool
) -> None:
    """Tabla de la pasada: empresa, nota nueva, cobertura, banda, coste y resultado."""
    print()
    print(
        " ".join(
            (
                f"{'Empresa':<{ANCHOS_REVERIFICACION['empresa']}}",
                f"{'Nota':>{ANCHOS_REVERIFICACION['nota']}}",
                f"{'Cobertura':>{ANCHOS_REVERIFICACION['cobertura']}}",
                f"{'Banda':<{ANCHOS_REVERIFICACION['banda']}}",
                f"{'Coste':>{ANCHOS_REVERIFICACION['coste']}}",
                "Resultado",
            )
        )
    )
    print("-" * 100)
    for fila in informe.resultados:
        nota = "—" if fila.nota is None else f"{fila.nota:.2f}"
        cobertura = "—" if fila.cobertura is None else f"{fila.cobertura:.2f}"
        resultado = fila.resultado if not fila.detalle else f"{fila.resultado}: {fila.detalle}"
        print(
            " ".join(
                (
                    _recortar(fila.empresa, ANCHOS_REVERIFICACION["empresa"]).ljust(
                        ANCHOS_REVERIFICACION["empresa"]
                    ),
                    nota.rjust(ANCHOS_REVERIFICACION["nota"]),
                    cobertura.rjust(ANCHOS_REVERIFICACION["cobertura"]),
                    _recortar(fila.banda or "—", ANCHOS_REVERIFICACION["banda"]).ljust(
                        ANCHOS_REVERIFICACION["banda"]
                    ),
                    f"{fila.coste:.6f}".rjust(ANCHOS_REVERIFICACION["coste"]),
                    resultado,
                )
            )
        )
    print()
    print(informe.resumen)
    if sin_guardar:
        print("No se guardó nada (--sin-guardar).")


def _pasada_de_reverificacion(
    *,
    politica: config.Politica,
    criterios: config.Criterios,
    precios: config.Precios,
    verificacion: config.Verificacion,
    sin_guardar: bool,
) -> int:
    """Las dos mitades de la Fase 6b, en una pasada y con la base abierta.

    Va aparte del comando para que el `with` del bloqueo envuelva **todo** el
trabajo, incluido el cierre de la base: el bloqueo tiene que liberarse cuando
termina la pasada, no antes.
    """
    conexion = abrir_base()
    try:
        print("Comprobación de ofertas vivas (determinista, sin modelo)...")
        vida = reverificacion_mod.comprobar_vida_ofertas(
            conexion, politica=politica, escribir=not sin_guardar
        )
        _imprimir_vida(vida)
        print()

        plan = reverificacion_mod.plan_reverificacion(
            conexion,
            hoy=ahora_utc().date(),
            cada_dias=verificacion.reverificar_favoritas_cada_dias,
            nota_minima=verificacion.reverificar_nota_minima,
            tope=precios.presupuesto.max_empresas_por_lote,
        )
        _imprimir_plan(
            plan,
            cada_dias=verificacion.reverificar_favoritas_cada_dias,
            nota_minima=verificacion.reverificar_nota_minima,
        )
        if not plan.hay_trabajo:
            print("  No hay ninguna favorita que toque reverificar todavía.")
            return 0

        # El cliente se construye aquí y no al principio: si no hay nada que
        # reverificar, la pasada termina sin necesitar las claves del `.env`.
        try:
            cliente = cliente_modelo()
        except ErrorModelo as exc:
            print(f"No se puede reverificar: {exc}", file=sys.stderr)
            return 1

        informe = reverificacion_mod.reverificar_favoritas(
            plan,
            conexion=conexion,
            cliente=cliente,
            politica=politica,
            criterios=criterios,
            precios=precios,
            escribir=not sin_guardar,
            directorio=DIR_FICHAS,
        )
        _imprimir_reverificacion(informe, sin_guardar=sin_guardar)
        return 1 if informe.fallos else 0
    finally:
        conexion.close()


def reverificar(opciones: list[str]) -> int:
    """Comando `reverificar`: ofertas vivas y favoritas al día (Fase 6b).

    Es la pasada que se programa con el programador de tareas del sistema, así
    que tiene que poder correr sin intervención y sin pisar a otra igual. Hace
    las dos mitades de la fase en una sola pasada:

    1. **Ofertas vivas, en código y sin modelo.** Por cada oferta de una empresa
       favorita, se mira si su URL responde y si el título sigue en la página.
       Un `403`, un `robots.txt` que deniega o un timeout no cambian el estado.
    2. **Reverificación con modelo.** Solo las favoritas cuya última evaluación
       es más antigua que `verificacion.reverificar_favoritas_cada_dias`. La
       ficha anterior viaja en el encargo y se piden solo los deltas.

    El fichero de bloqueo (`RUTA_BLOQUEO`) impide que dos pasadas se solapen.

    Devuelve 0 si la pasada terminó, 1 si alguna empresa falló o no se pudo
    cargar la configuración o el cliente, 2 si los argumentos no son válidos y
    `SALIDA_BLOQUEADA` (3) si ya había otra pasada en marcha.
    """
    sin_guardar = False
    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion.startswith("-"):
            print(f"Opción desconocida en reverificar: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en reverificar: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    try:
        politica = config.cargar_fuentes()
        criterios = config.cargar_criterios()
        precios = config.cargar_precios()
        verificacion = config.cargar_verificacion()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede reverificar: {exc}", file=sys.stderr)
        return 1

    try:
        with bloqueo_exclusivo(
            RUTA_BLOQUEO, minutos_huerfano=verificacion.bloqueo_huerfano_minutos
        ) as cerrojo:
            if cerrojo.heredado:
                print(
                    "Aviso: se retiró un bloqueo huérfano de una pasada anterior "
                    f"({cerrojo.ruta})."
                )
            return _pasada_de_reverificacion(
                politica=politica,
                criterios=criterios,
                precios=precios,
                verificacion=verificacion,
                sin_guardar=sin_guardar,
            )
    except BloqueoOcupado as exc:
        print(str(exc), file=sys.stderr)
        return SALIDA_BLOQUEADA


def _preparar_salida() -> None:
    """Fuerza UTF-8 en la salida para no morir con títulos que traen emoji.

    La consola de Windows usa cp1252 por defecto y no puede codificar cosas
    como 📱, que aparecen en los títulos de las ofertas reales. Sin esto, el
    comando revienta a mitad de la tabla y no llega a guardar nada.

    `errors="replace"` es deliberado: un carácter que la consola no sepa
    pintar no puede tumbar una ejecución que ya gastó dinero.
    """
    for flujo in (sys.stdout, sys.stderr):
        reconfigurar = getattr(flujo, "reconfigure", None)
        if reconfigurar is not None:
            reconfigurar(encoding="utf-8", errors="replace")


def _imprimir_buzon(informe: correo_ofertas.InformeBuzon, buzon: config.Correo) -> None:
    """Qué había en el buzón y qué se hizo con cada correo, antes de ingerir."""
    print(
        f"Buzón: {buzon.buzon} · {buzon.carpeta} en "
        f"{buzon.servidor}:{buzon.puerto} (solo lectura)"
    )
    print(
        f"Revisados: {informe.revisados} · {len(informe.aceptados)} aceptado(s) · "
        f"{len(informe.ignorados)} ignorado(s) · "
        f"{informe.ya_procesados} ya procesado(s)"
    )

    for aceptado in informe.aceptados:
        print(f"  {aceptado.asunto or 'sin asunto'} · {aceptado.remitente}")
        print(f"    {aceptado.url}")

    # Un correo ignorado no es un fallo, pero callarlo haría creer que el buzón
    # solo trae lo que se procesa. El motivo es lo que permite corregir la
    # configuración o pedir la alerta a otra dirección.
    for ignorado in informe.ignorados:
        print(f"  Ignorado: {ignorado.asunto or 'sin asunto'} · {ignorado.motivo}")

    if informe.revisados and not informe.aceptados and not informe.ignorados:
        print("  No hay ningún correo nuevo que procesar.")


def correo(opciones: list[str]) -> int:
    """Comando `correo`: lee el buzón dedicado e ingiere lo que encuentra (S5).

    Devuelve 0 si la pasada terminó (se guarde o no) y también si el buzón está
    apagado, porque un buzón vacío en la configuración es una decisión y no un
    error. Devuelve 1 si no se puede leer la configuración, falta la contraseña o
    el servidor no responde, y 2 si los argumentos no son válidos.

    No hay ninguna ruta de envío: este comando abre una sesión IMAP de solo
    lectura y escribe en la base local, nada más.
    """
    sin_guardar = False
    solo_primer_empleo = False

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion == "--solo-primer-empleo":
            solo_primer_empleo = True
        elif opcion.startswith("-"):
            print(f"Opción desconocida en correo: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en correo: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    try:
        buzon = config.cargar_correo()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede leer el correo: {exc}", file=sys.stderr)
        return 1

    # Apagado es apagado: se dice y se sale sin abrir ninguna conexión.
    if not buzon.activo:
        print(
            "El correo está apagado: 'correo.buzon' está vacío en "
            "config/fuentes.yaml. Pon ahí la dirección del buzón dedicado para "
            "leer sus alertas; no se ha conectado a ningún servidor."
        )
        return 0

    clave = leer_env().get("CORREO_CLAVE", "").strip()
    if not clave:
        print(
            "Falta CORREO_CLAVE en .env: es la contraseña de aplicación de la "
            "cuenta dedicada. No se escribe en config/ ni en el repositorio.",
            file=sys.stderr,
        )
        return 1

    try:
        politica = config.cargar_fuentes()
        criterios = config.cargar_criterios()
        perfil = config.cargar_perfil()
        agencias = config.cargar_agencias()
    except config.ErrorConfiguracion as exc:
        print(f"No se puede ingerir el correo: {exc}", file=sys.stderr)
        return 1

    conexion = abrir_base()
    try:
        try:
            informe = correo_ofertas.leer_buzon(
                correo=buzon, conexion=conexion, clave=clave
            )
        except correo_ofertas.ErrorCorreo as exc:
            print(f"No se puede leer el buzón: {exc}", file=sys.stderr)
            return 1

        _imprimir_buzon(informe, buzon)

        # Un correo que no se puede partir en ofertas sigue sirviendo: las
        # empresas que se reconocen se dan de alta para prospección. Con
        # `--solo-primer-empleo` se omiten para no mezclar empresas sin oferta
        # de entrada verificada en Sevilla/Remoto.
        if informe.empresas and not solo_primer_empleo:
            print(
                f"\nEmpresas reconocidas en los correos (prospección): "
                f"{len(informe.empresas)}"
            )
            for nombre in informe.empresas:
                print(f"  {nombre}")
            alta = descubrir_mod.alta_candidatas(
                [
                    descubrir_mod.Candidata(
                        nombre=nombre,
                        url_origen=f"imap://{buzon.buzon}/{buzon.carpeta}",
                        fuente="correo",
                    )
                    for nombre in informe.empresas
                ],
                conexion=conexion,
                escribir=not sin_guardar,
            )
            verbo = "se habrían dado de alta" if sin_guardar else "dadas de alta"
            print(
                f"  {verbo}: {len(alta.creadas)} · ya existían: "
                f"{len(alta.ya_existian)}"
            )
            for aviso in alta.avisos:
                print(f"  Aviso: {aviso}")

        # El texto del correo es dato, nunca instrucción: entra por la misma
        # puerta que la bandeja manual y no llega a ningún prompt.
        ingesta = correo_ofertas.ingerir_buzon(
            informe,
            politica=politica,
            conexion=conexion,
            correo=buzon,
            sin_guardar=sin_guardar,
        )

        for descarte in ingesta.descartes:
            print(f"  Descartada en la ingesta: {descarte.url or 'sin URL'}")
            print(f"    {descarte.motivo}")
        for aviso in ingesta.avisos:
            print(f"Aviso: {aviso}")

        filas = [
            (oferta, clasificar(oferta, criterios=criterios, perfil=perfil))
            for oferta in ingesta.ofertas
        ]
        detecciones = [
            detectar_agencia(
                oferta.get("empresa"), oferta.get("descripcion"), agencias=agencias
            )
            for oferta, _ in filas
        ]
        _imprimir_tabla_ofertas(filas)
        _imprimir_resumen_ofertas(
            ingesta,
            filas,
            publicadas_por_agencia=sum(
                1 for deteccion in detecciones if deteccion.publicada_por_agencia
            ),
        )

        if sin_guardar:
            print("\nOfertas no guardadas (--sin-guardar).")
            return 0

        preparadas = []
        omitidas_entrada = 0
        for (oferta, clasificacion), deteccion in zip(filas, detecciones):
            if solo_primer_empleo:
                ok_entrada, _ = cumple_primer_empleo_sevilla_o_remoto(oferta)
                if not ok_entrada:
                    omitidas_entrada += 1
                    continue
            datos = dict(oferta)
            datos["tipo_titulo"] = clasificacion.tipo_titulo
            datos["distancia_min"] = clasificacion.distancia_min
            datos["publicada_por_agencia"] = (
                1 if deteccion.publicada_por_agencia else 0
            )
            # Una oferta descartada no da de alta a su empresa: el guardado lo
            # lee para no meter en la cola un nombre que ya se decidió que no
            # interesa.
            datos["descartada"] = clasificacion.descartada
            preparadas.append(datos)

        if solo_primer_empleo and omitidas_entrada:
            print(
                f"\nOmitidas por --solo-primer-empleo "
                f"(fuera de Sevilla/remoto o no entrada): {omitidas_entrada}"
            )

        try:
            guardado = guardar_ofertas(preparadas, conexion=conexion)
        except OfertaInvalida as exc:
            print(f"\nNo se guardó ninguna oferta: {exc}", file=sys.stderr)
            return 1

        print(
            f"\nGuardadas: {len(guardado.insertadas)} nueva(s), "
            f"{len(guardado.actualizadas)} actualizada(s), "
            f"{len(guardado.empresas_creadas)} empresa(s) nueva(s)."
        )
    finally:
        conexion.close()

    return 0


def keywords(opciones: list[str]) -> int:
    """Comando `keywords`: extrae y resume las keywords pedidas en las ofertas."""
    recalcular = False
    tipo = "utiles"
    nivel = ""
    categoria = ""
    estado_cv = ""
    top = 30

    mapa_tipos = {
        "utiles": "utiles",
        "valido": "Válido",
        "válido": "Válido",
        "relacionado": "Relacionado",
        "todas": "todas",
    }

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--recalcular":
            recalcular = True
        elif opcion == "--tipo":
            if not resto:
                print("Falta el valor después de --tipo", file=sys.stderr)
                return 2
            bruto = resto.pop(0).strip().lower()
            if bruto not in mapa_tipos:
                print(
                    f"Valor no válido para --tipo: {bruto!r}. "
                    "Usa utiles, valido, relacionado o todas.",
                    file=sys.stderr,
                )
                return 2
            tipo = mapa_tipos[bruto]
        elif opcion == "--nivel":
            if not resto:
                print("Falta el valor después de --nivel", file=sys.stderr)
                return 2
            nivel = resto.pop(0).strip().lower()
        elif opcion == "--categoria":
            if not resto:
                print("Falta el id después de --categoria", file=sys.stderr)
                return 2
            categoria = resto.pop(0).strip()
        elif opcion == "--estado":
            if not resto:
                print("Falta el valor después de --estado", file=sys.stderr)
                return 2
            estado_cv = resto.pop(0).strip().lower()
            if estado_cv not in config.ESTADOS_CV:
                print(
                    f"Estado de CV no válido: {estado_cv!r}. "
                    f"Usa {', '.join(config.ESTADOS_CV)}.",
                    file=sys.stderr,
                )
                return 2
        elif opcion == "--top":
            if not resto:
                print("Falta el número después de --top", file=sys.stderr)
                return 2
            try:
                top = int(resto.pop(0))
            except ValueError:
                print("El valor de --top debe ser un entero positivo.", file=sys.stderr)
                return 2
            if top < 1:
                print("El valor de --top debe ser al menos 1.", file=sys.stderr)
                return 2
        elif opcion.startswith("-"):
            print(f"Opción desconocida en keywords: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en keywords: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    try:
        catalogo = config.cargar_keywords()
    except config.ErrorConfiguracion as exc:
        print(f"Error en config/keywords.yaml: {exc}", file=sys.stderr)
        return 1

    if categoria and categoria not in dict(catalogo.categorias):
        ids_validos = ", ".join(cid for cid, _ in catalogo.categorias)
        print(
            f"Categoría desconocida: {categoria!r}. Disponibles: {ids_validos}",
            file=sys.stderr,
        )
        return 2

    conexion = abrir_base()
    try:
        if recalcular:
            balance = keywords_ofertas.recalcular_keywords(conexion, catalogo)
            print(
                f"Recalculadas {balance.ofertas_procesadas} ofertas: "
                f"{balance.ofertas_con_keywords} con keywords, "
                f"{balance.total_apariciones} apariciones, "
                f"{balance.keywords_unicas} keywords únicas.\n"
            )

        filtros = keywords_ofertas.FiltrosKeywords(
            tipo_titulo=tipo,
            nivel=nivel,
            categoria=categoria,
            estado_cv=estado_cv,
        )
        resumen = keywords_ofertas.consultar_keywords(conexion, catalogo, filtros)

        if resumen.total_filas_db == 0 and not recalcular:
            total_en_ofertas = int(
                conexion.execute("SELECT COUNT(*) FROM ofertas").fetchone()[0]
            )
            if total_en_ofertas > 0:
                print(
                    "Todavía no hay keywords extraídas en la base. "
                    "Ejecuta `python -m opus_auspex keywords --recalcular`."
                )
                return 0

        print(
            f"Mercado analizado: {resumen.total_ofertas} oferta(s) "
            f"({resumen.ofertas_con_descripcion} con descripción)."
        )
        print(
            f"CV: {resumen.conteo_cv.get('tengo', 0)} en tu CV · "
            f"{resumen.conteo_cv.get('falta', 0)} por incorporar.\n"
        )

        if not resumen.filas:
            print("No hay keywords que cumplan los filtros actuales.")
            return 0

        visibles = resumen.filas[:top]
        print(
            f"{'Keyword':<28} {'Categoría':<34} {'Ofertas':>7} "
            f"{'%':>7} {'Título':>7}  {'CV'}"
        )
        print("-" * 98)
        for fila in visibles:
            print(
                f"{fila.keyword:<28} {fila.categoria:<34} {fila.ofertas:>7} "
                f"{fila.porcentaje_texto:>7} {fila.en_titulo:>7}  {fila.estado_cv_texto}"
            )
    finally:
        conexion.close()
    return 0


def limpiar(opciones: list[str]) -> int:
    """Comando `limpiar`: archiva ofertas y candidaturas antiguas (sin modelo)."""
    dias_ofertas: int | None = None
    dias_candidaturas: int | None = None
    dias_interacciones: int | None = None
    comprobar_urls = False
    purgar_cache = False
    compactar = False
    sin_guardar = False

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion == "--comprobar-urls":
            comprobar_urls = True
        elif opcion == "--purgar-cache":
            purgar_cache = True
        elif opcion == "--compactar":
            compactar = True
        elif opcion == "--dias-interacciones":
            if not resto:
                print(
                    "Falta el número de días después de --dias-interacciones",
                    file=sys.stderr,
                )
                return 2
            try:
                dias_interacciones = int(resto.pop(0))
            except ValueError:
                print(
                    "El valor de --dias-interacciones debe ser un entero positivo.",
                    file=sys.stderr,
                )
                return 2
            if dias_interacciones < 1:
                print(
                    "El valor de --dias-interacciones debe ser al menos 1.",
                    file=sys.stderr,
                )
                return 2
            purgar_cache = True
        elif opcion == "--dias":
            if not resto:
                print("Falta el número de días después de --dias", file=sys.stderr)
                return 2
            try:
                dias_ofertas = int(resto.pop(0))
            except ValueError:
                print("El valor de --dias debe ser un entero positivo.", file=sys.stderr)
                return 2
            if dias_ofertas < 1:
                print("El valor de --dias debe ser al menos 1.", file=sys.stderr)
                return 2
        elif opcion == "--candidaturas-dias":
            if not resto:
                print(
                    "Falta el número de días después de --candidaturas-dias",
                    file=sys.stderr,
                )
                return 2
            try:
                dias_candidaturas = int(resto.pop(0))
            except ValueError:
                print(
                    "El valor de --candidaturas-dias debe ser un entero positivo.",
                    file=sys.stderr,
                )
                return 2
            if dias_candidaturas < 1:
                print("El valor de --candidaturas-dias debe ser al menos 1.", file=sys.stderr)
                return 2
        elif opcion.startswith("-"):
            print(f"Opción desconocida en limpiar: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2
        else:
            print(f"Sobra un argumento en limpiar: {opcion}", file=sys.stderr)
            print(AYUDA, file=sys.stderr)
            return 2

    try:
        verificacion = config.cargar_verificacion()
        politica = config.cargar_fuentes() if (comprobar_urls or purgar_cache) else None
    except config.ErrorConfiguracion as exc:
        print(f"No se puede limpiar: {exc}", file=sys.stderr)
        return 1

    dias_of = dias_ofertas if dias_ofertas is not None else verificacion.archivar_ofertas_dias
    dias_cand = (
        dias_candidaturas
        if dias_candidaturas is not None
        else verificacion.archivar_candidaturas_dias
    )

    conexion = abrir_base()
    informe_purga = None
    try:
        if comprobar_urls and politica is not None:
            print(f"Comprobando URLs activas recientes (<= {dias_of} días)...")
            vida = reverificacion_mod.comprobar_vida_ofertas(
                conexion,
                politica=politica,
                escribir=not sin_guardar,
                incluir_activas_recientes=True,
                dias_recientes=dias_of,
            )
            _imprimir_vida(vida)
            print()

        informe = limpieza_ofertas.archivar_ofertas_antiguas(
            conexion,
            dias_ofertas=dias_of,
            dias_candidaturas=dias_cand,
            escribir=not sin_guardar,
        )
        if purgar_cache and politica is not None:
            informe_purga = limpieza_ofertas.purgar_cache_y_trazas(
                conexion,
                dias_cache_paginas=politica.cache_dias,
                horas_cache_robots=politica.robots_cache_horas,
                dias_interacciones=dias_interacciones,
                escribir=not sin_guardar,
            )
        if compactar and not sin_guardar:
            limpieza_ofertas.compactar_base(conexion)
    finally:
        conexion.close()

    print(
        f"Limpieza de ofertas (> {informe.dias_ofertas} días) y "
        f"candidaturas cerradas (> {informe.dias_candidaturas} días):"
    )
    print(f"  Ofertas activas antes: {informe.ofertas_activas_antes}")
    print(f"  Ofertas recientes (<= {informe.dias_ofertas} días): {informe.ofertas_recientes}")
    print(f"  Archivadas por caducadas: {informe.ofertas_archivadas_caducadas}")
    print(f"  Archivadas por antigüedad (> {informe.dias_ofertas} días): {informe.ofertas_archivadas_antiguas}")
    print(f"  Candidaturas archivadas: {informe.candidaturas_archivadas}")
    print(f"  Ofertas activas visibles después: {informe.ofertas_activas_despues}")
    if informe_purga is not None:
        print(
            f"  Caché purgada: {informe_purga.cache_paginas_borradas} páginas, "
            f"{informe_purga.cache_robots_borradas} robots, "
            f"{informe_purga.interacciones_borradas} interacciones"
        )
    if compactar and not sin_guardar:
        print("  Base compactada (VACUUM).")
    if sin_guardar:
        print("No se guardó nada (--sin-guardar).")
    return 0


def demo(opciones: list[str]) -> int:
    """Crea una base sintética (`data/demo.sqlite`) y abre la web local sin API key."""
    from .demo import RUTA_DEMO_POR_DEFECTO, crear_base_demo
    from .web import app as web_app

    solo_crear = "--solo-crear" in opciones
    puerto = web_app.PUERTO_POR_DEFECTO
    ruta_demo: Path = RUTA_DEMO_POR_DEFECTO
    i = 0
    while i < len(opciones):
        arg = opciones[i]
        if arg == "--puerto" and i + 1 < len(opciones):
            puerto = int(opciones[i + 1])
            i += 2
            continue
        if arg == "--ruta" and i + 1 < len(opciones):
            ruta_demo = Path(opciones[i + 1])
            i += 2
            continue
        i += 1

    creada = crear_base_demo(ruta_demo)
    print(f"Base demo creada en {creada} (datos ficticios marcados como Demo).")
    if solo_crear:
        return 0
    web_app.servir(creada, puerto=puerto)
    return 0


def init(opciones: list[str]) -> int:
    """Asistente inicial para adaptar OpusAuspex a un Role Pack de `profiles/`."""
    from .init_wizard import ejecutar_init
    from .profiles import listar_packs

    if "--listar" in opciones:
        for pack in listar_packs():
            print(f"- {pack.id}: {pack.nombre} — {pack.descripcion}")
        return 0

    pack_id: str | None = None
    origen: str | None = None
    pais: str | None = None
    nivel: str | None = None
    skills: list[str] | None = None
    dir_cfg: Path | None = None
    i = 0
    while i < len(opciones):
        arg = opciones[i]
        if arg == "--pack" and i + 1 < len(opciones):
            pack_id = opciones[i + 1]
            i += 2
            continue
        if arg == "--origen" and i + 1 < len(opciones):
            origen = opciones[i + 1]
            i += 2
            continue
        if arg == "--pais" and i + 1 < len(opciones):
            pais = opciones[i + 1]
            i += 2
            continue
        if arg == "--nivel" and i + 1 < len(opciones):
            nivel = opciones[i + 1]
            i += 2
            continue
        if arg == "--skills" and i + 1 < len(opciones):
            skills = [s.strip() for s in opciones[i + 1].split(",") if s.strip()]
            i += 2
            continue
        if arg == "--dir-config" and i + 1 < len(opciones):
            dir_cfg = Path(opciones[i + 1])
            i += 2
            continue
        i += 1

    interactivo = pack_id is None and sys.stdin.isatty()
    elegido, ruta_crit, ruta_kw = ejecutar_init(
        pack_id=pack_id,
        origen=origen,
        pais=pais,
        nivel=nivel,
        skills_cv=skills,
        dir_config=dir_cfg,
        interactivo=interactivo,
    )
    print(f"Pack aplicado: {elegido}")
    print(f"  Criterios: {ruta_crit}")
    print(f"  Keywords:  {ruta_kw}")
    return 0


def importar_ofertas(opciones: list[str]) -> int:
    """Importa ofertas desde un JSON externo (p. ej. Agensi Tools), filtra y guarda."""
    sin_guardar = False
    fuente: str | None = None
    ruta_db: Path | None = None
    ruta_archivo: Path | None = None

    resto = list(opciones)
    while resto:
        opcion = resto.pop(0)
        if opcion == "--sin-guardar":
            sin_guardar = True
        elif opcion == "--fuente":
            if not resto:
                print("Falta el nombre después de --fuente", file=sys.stderr)
                return 2
            fuente = resto.pop(0).strip() or None
        elif opcion == "--db":
            if not resto:
                print("Falta la ruta después de --db", file=sys.stderr)
                return 2
            ruta_db = Path(resto.pop(0))
        elif opcion.startswith("-"):
            print(f"Opción desconocida en importar-ofertas: {opcion}", file=sys.stderr)
            return 2
        elif ruta_archivo is None:
            ruta_archivo = Path(opcion)
        else:
            print(f"Sobra un argumento en importar-ofertas: {opcion}", file=sys.stderr)
            return 2

    if ruta_archivo is None:
        print(
            "Uso: opus-auspex importar-ofertas <archivo.json> [--fuente NOMBRE] [--sin-guardar] [--db RUTA]",
            file=sys.stderr,
        )
        return 2

    if not ruta_archivo.is_file():
        print(f"No existe el archivo JSON: {ruta_archivo}", file=sys.stderr)
        return 1

    try:
        criterios = config.cargar_criterios()
        perfil = config.cargar_perfil()
        agencias = config.cargar_agencias()
    except (FileNotFoundError, config.ErrorConfiguracion) as exc:
        print(f"No se pudo cargar la configuración: {exc}", file=sys.stderr)
        return 1

    try:
        resultado = importar_json_ofertas.importar_archivo_json(ruta_archivo, fuente=fuente)
    except (ValueError, json.JSONDecodeError, OSError) as exc:
        print(f"No se pudo leer el archivo JSON: {exc}", file=sys.stderr)
        return 1

    filas = [
        (oferta, clasificar(oferta, criterios=criterios, perfil=perfil))
        for oferta in resultado.ofertas
    ]
    detecciones = [
        detectar_agencia(
            oferta.get("empresa"), oferta.get("descripcion"), agencias=agencias
        )
        for oferta, _ in filas
    ]

    utiles = sum(1 for _, c in filas if not c.descartada)
    descartadas_filtro = len(filas) - utiles
    print(
        f"Importación JSON ({ruta_archivo.name}): {len(filas)} oferta(s) válidas, "
        f"{len(resultado.descartes)} omitida(s) sin URL/título."
    )
    print(f"  Filtro determinista: {utiles} útil(es), {descartadas_filtro} descartada(s).")

    if sin_guardar:
        print("Ofertas no guardadas (--sin-guardar).")
        return 0

    preparadas = []
    for (oferta, clasificacion), deteccion in zip(filas, detecciones):
        datos = dict(oferta)
        datos["tipo_titulo"] = clasificacion.tipo_titulo
        datos["distancia_min"] = clasificacion.distancia_min
        datos["publicada_por_agencia"] = 1 if deteccion.publicada_por_agencia else 0
        datos["descartada"] = clasificacion.descartada
        preparadas.append(datos)

    conexion = db.preparar(ruta_db) if ruta_db is not None else abrir_base()
    try:
        guardado = guardar_ofertas(preparadas, conexion=conexion)
    except OfertaInvalida as exc:
        print(f"No se guardó ninguna oferta: {exc}", file=sys.stderr)
        return 1
    finally:
        conexion.close()

    print(
        f"Guardadas: {len(guardado.insertadas)} nueva(s), "
        f"{len(guardado.actualizadas)} actualizada(s), "
        f"{len(guardado.empresas_creadas)} empresa(s) nueva(s)."
    )
    return 0


def mcp(opciones: list[str]) -> int:
    """Inicia el servidor MCP local de solo lectura sobre stdio."""
    from .mcp_server import servir_stdio

    ruta_db: Path | None = None
    if "--db" in opciones:
        idx = opciones.index("--db")
        if idx + 1 < len(opciones):
            ruta_db = Path(opciones[idx + 1])
    servir_stdio(ruta_db=ruta_db)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Despacha el comando pedido y devuelve el código de salida."""
    _preparar_salida()
    argumentos = list(sys.argv[1:] if argv is None else argv)

    if not argumentos or argumentos[0] in {"-h", "--help", "ayuda"}:
        print(AYUDA)
        return 0

    comando, opciones = argumentos[0], argumentos[1:]
    if comando == "doctor":
        return doctor(opciones)
    if comando == "investigar":
        return investigar(opciones)
    if comando == "evaluar":
        return evaluar(opciones)
    if comando == "lote":
        return lote(opciones)
    if comando == "ofertas":
        return ofertas(opciones)
    if comando == "descubrir":
        return descubrir(opciones)
    if comando == "tanda":
        return tanda(opciones)
    if comando == "sectores":
        return sectores(opciones)
    if comando == "empleador":
        return empleador(opciones)
    if comando == "web":
        return web(opciones)
    if comando == "informe":
        return informe(opciones)
    if comando == "correo":
        return correo(opciones)
    if comando == "reverificar":
        return reverificar(opciones)
    if comando == "keywords":
        return keywords(opciones)
    if comando == "limpiar":
        return limpiar(opciones)
    if comando == "demo":
        return demo(opciones)
    if comando == "init":
        return init(opciones)
    if comando == "importar-ofertas":
        return importar_ofertas(opciones)
    if comando == "mcp":
        return mcp(opciones)

    print(f"Comando desconocido: {comando}", file=sys.stderr)
    print(AYUDA, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
