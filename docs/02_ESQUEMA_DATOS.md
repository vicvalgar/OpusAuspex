# Esquema de datos

## Ficha de empresa (salida del investigador)

Definida en `schemas/ficha_empresa.schema.json`, versión 2. Un ejemplo ficticio está en `data/ejemplo_ficha_FICTICIA.json`.

Cada dato sensible tiene esta forma:

```json
{
  "valor": "Alta",
  "tipo": "confirmado | estimacion | no_verificado",
  "confianza": "Alta | Media | Baja",
  "fuentes": [
    {
      "url": "https://...",
      "fecha": "2026-11-05",
      "cita": "Extracto literal de la página que respalda el valor"
    }
  ],
  "nota": "opcional"
}
```

Reglas, todas comprobadas por el schema o por el código:

- Si no hay dato: `valor = "No verificado"`, `tipo = "no_verificado"`, `fuentes = []`. El schema lo impone con un `if/then`: no se puede escribir "No verificado" y adjuntar fuentes.
- Si hay dato (`confirmado` o `estimacion`): **al menos una fuente**, y cada fuente lleva `cita` obligatoria (10-400 caracteres). Sin cita no hay respaldo comprobable.
- Si un dato es una estimación (rotación, relevo, continuidad), `tipo = "estimacion"` y se indica el proxy usado en `nota`.
- Si dos fuentes se contradicen, ambas van en `fuentes` y se explica en `notas` de la ficha.

### La cita, y por qué es obligatoria

El diseño anterior pedía al verificador comprobar "que el texto citado aparece en la página", pero el schema no tenía ningún campo con ese texto. El código no podía saber qué buscar, así que la única comprobación posible era que la URL devolviera 200 — que no prueba nada sobre la afirmación. Un verificador que dice "verificado" tras un `HTTP 200` es peor que no tener verificador: genera confianza injustificada.

Con `cita`, la verificación es trivial y determinista: `normalizar(cita) in normalizar(texto_descargado)`. Si no aparece, el dato se degrada a `no_verificado` y se registra en `fuentes.cita_encontrada = 0`.

### Los 8 campos del MVP

| Campo de la ficha | Columna del CSV |
|---|---|
| `sector` | Sector |
| `n_empleados` | Nº empleados (aprox.) |
| `sede_local` | Sede en zona objetivo |
| `modalidad` | Modalidad (Presencial/Híbrido/Remoto/Extranjero) |
| `distancia_min_coche` | Distancia estimada (min en coche) |
| `madurez_datos` | Madurez de datos |
| `practicas_programa` | Prácticas: oferta o programa (Sí/No/Desconocido) |
| `titulo_puesto` | Título exacto del puesto (Válido/Relacionado/No aplica/No verificado) |

Campos que **no** van en la ficha porque son deterministas o derivados:

| Dato | Dónde vive | Quién lo calcula |
|---|---|---|
| `estado_oferta`, `fecha_limite`, `fecha_publicacion` | tabla `ofertas` | filtro de ofertas |
| `duracion_compatibilidad_200h` | tabla `ofertas` | filtro de ofertas |
| `enlace_ofertas` | tabla `ofertas` | filtro de ofertas |
| `descripcion` | tabla `ofertas` | la ingesta, recortada a `MAX_CARACTERES_DESCRIPCION` |
| `empleador`, `empleador_cita` | tabla `ofertas` | `opus-auspex empleador`: una llamada al modelo, y sin cita no se guarda |
| `publicada_por_agencia` | tabla `ofertas` | detección en **código** (`opus_auspex.ofertas.agencia`), sin modelo |
| `subsector` | `empresas.subsector` | el modelo lo propone; se guarda en `empresas` |
| `carga_desplazamiento` | `subnotas` | **código**, desde la matriz de `criterios.yaml` |
| `nota_encaje`, `cobertura`, `banda`, `confianza_global` | `evaluaciones` | **código** |

Los criterios que el modelo puntúa son exactamente tres: `madurez_datos_y_stack`, `reputacion_y_conflictos`, `salud_financiera`. `carga_desplazamiento` la calcula el código y el schema la rechaza si el modelo intenta puntuarla.

### CSV de exportación (12 columnas)

```
Empresa; Sector; Nº empleados (aprox.); Sede en zona objetivo; Modalidad (Presencial/Híbrido/Remoto/Extranjero); Distancia estimada (min en coche); Madurez de datos; Prácticas: oferta o programa (Sí/No/Desconocido); Título exacto del puesto (Válido/Relacionado/No aplica/No verificado); Puntuación de encaje; Cobertura de la nota (%); Banda
```

Separador `;`, UTF-8 con BOM. Una fila por empresa. `subsector` se concatena a `Sector` como `"Sector / Subsector"` cuando existe: antes se capturaba y se perdía en la exportación.

Las fuentes con su cita van a la hoja `Fuentes` del Excel y a la vista de detalle, no al CSV: son demasiado largas para una columna.

**Los cuatro valores de `titulo_puesto`, y cuándo se usa cada uno:**

| Valor | Cuándo |
|---|---|
| `Válido` | Track A, el título está en la lista de válidos de `criterios.yaml` |
| `Relacionado` | Track A, el título está en la lista de relacionados |
| `No verificado` | Track A, pero no se encontró ninguna oferta verificable |
| `No aplica` | Track B (prospección): no hay oferta que evaluar |

**Sobre `modalidad`.** `Extranjero` es un valor propio, no un caso de `Remoto`: una oferta de verano fuera de España no tiene distancia y su `carga_desplazamiento` es 10. Sin este valor, el código no podía distinguir una oferta de verano en Suecia de una remota desde España.

**Dónde vive el seguimiento de candidaturas.** `Estado de mi candidatura` y `Fecha de contacto` ya no son columnas del CSV: viven en la tabla `candidaturas` y se ven y editan en la vista `/candidaturas` de la web. El CSV es una foto del ranking, no la herramienta de seguimiento.

## Base de datos SQLite (`data/agente.sqlite`)

Los valores canónicos de los enums se comprueban con `CHECK` en la migración `001_inicial.sql`. Si un valor no coincide exactamente (tildes incluidas), la inserción falla en vez de guardar una variante silenciosa. Esto es lo que evita que `Híbrido` y `Hibrido` convivan en la misma base.

### Versionado del esquema

```sql
PRAGMA user_version = 1;
```

Cada cambio de esquema sube `user_version` y añade una migración en `src/datos/migraciones/`. Sin esto, el primer cambio de schema obliga a borrar la base. `evaluaciones.version_criterios` versiona los **criterios**; `user_version` versiona la **estructura**. Son dos cosas distintas.

### Tablas

```sql
CREATE TABLE empresas (
  id                 INTEGER PRIMARY KEY,
  nombre             TEXT NOT NULL,
  nombre_normalizado TEXT NOT NULL UNIQUE,   -- minúsculas, sin S.A./S.L., sin tildes
  sector             TEXT,
  subsector          TEXT,
  web                TEXT UNIQUE,            -- dominio canónico; NULL si no se conoce
  tipo_objetivo      TEXT NOT NULL DEFAULT 'oferta',  -- oferta | prospeccion
  favorita           INTEGER NOT NULL DEFAULT 0,
  descartada         INTEGER NOT NULL DEFAULT 0,
  motivo_descarte    TEXT,
  creada_en          TEXT NOT NULL
);

CREATE TABLE empresa_alias (
  alias      TEXT PRIMARY KEY,               -- "Santander", "Banco Santander", "Grupo Santander"
  empresa_id INTEGER NOT NULL REFERENCES empresas(id)
);

CREATE TABLE evaluaciones (
  id                INTEGER PRIMARY KEY,
  empresa_id        INTEGER NOT NULL REFERENCES empresas(id),
  fecha_consulta    TEXT NOT NULL,
  version_criterios INTEGER NOT NULL,
  ficha_json        TEXT NOT NULL,           -- ficha completa validada: fuente de verdad inmutable
  excluida          INTEGER NOT NULL DEFAULT 0,
  nota_encaje       REAL,                    -- NULL si excluida
  cobertura         REAL NOT NULL,           -- 0.0 - 1.0
  confianza_global  TEXT NOT NULL,           -- Alta / Media / Baja
  banda             TEXT NOT NULL,           -- Prioridad alta / Candidatar / Reserva / Descartar / Excluida
  UNIQUE (empresa_id, fecha_consulta, version_criterios)
);

CREATE TABLE subnotas (
  evaluacion_id INTEGER NOT NULL REFERENCES evaluaciones(id),
  criterio      TEXT NOT NULL,
  nota          REAL NOT NULL,
  peso          REAL NOT NULL,               -- peso usado, para reproducibilidad histórica
  evidencia     TEXT,
  no_verificado INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (evaluacion_id, criterio)
);

CREATE TABLE fuentes (
  id             INTEGER PRIMARY KEY,
  evaluacion_id  INTEGER REFERENCES evaluaciones(id),
  campo          TEXT,
  url            TEXT NOT NULL,
  fecha          TEXT NOT NULL,
  cita           TEXT NOT NULL,
  http_status    INTEGER,
  cita_encontrada INTEGER NOT NULL DEFAULT 0,  -- 1 = la cita aparece en el texto descargado
  verificada     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE ofertas (
  id                    INTEGER PRIMARY KEY,
  empresa_id            INTEGER NOT NULL REFERENCES empresas(id),
  titulo                TEXT NOT NULL,
  tipo_titulo           TEXT,                -- Válido / Relacionado / Descartado
  nivel                 TEXT,                -- migración 007: junior / becario / practicas / trainee, o NULL
  url                   TEXT NOT NULL UNIQUE,
  pais                  TEXT,
  ciudad                TEXT,
  modalidad             TEXT,                -- Presencial / Híbrido / Remoto / Extranjero
  distancia_min         INTEGER,
  retribucion_texto     TEXT,
  periodo_incorporacion TEXT,
  duracion_texto        TEXT,
  compatible_200h       TEXT,                -- Compatible / Incompatible / No verificado
  fecha_publicacion     TEXT,
  fecha_limite          TEXT,
  estado                TEXT,                -- Activa / Caducada / Posible caducada / Sin oferta pública
  visto_primera_vez     TEXT NOT NULL,
  visto_ultima_vez      TEXT NOT NULL,
  descripcion           TEXT,                -- texto de la oferta (migración 004)
  empleador             TEXT,                -- quién contrata, o 'No verificado' (004)
  empleador_cita        TEXT,                -- fragmento literal que lo respalda (004)
  publicada_por_agencia INTEGER NOT NULL DEFAULT 0, -- 0 / 1 (migración 005)
  archivada             INTEGER NOT NULL DEFAULT 0, -- 0 / 1 (migración 017)
  archivada_en          TEXT                 -- timestamp UTC de archivado (migración 017)
);

CREATE TABLE candidaturas (
  id                 INTEGER PRIMARY KEY,
  empresa_id         INTEGER NOT NULL REFERENCES empresas(id),
  oferta_id          INTEGER REFERENCES ofertas(id),   -- NULL en track prospeccion
  estado             TEXT NOT NULL DEFAULT 'Pendiente',
  fecha_contacto     TEXT,
  contacto           TEXT,
  proximo_paso       TEXT,
  fecha_proximo_paso TEXT,
  notas              TEXT,
  archivada          INTEGER NOT NULL DEFAULT 0, -- 0 / 1 (migración 017)
  archivada_en       TEXT                 -- timestamp UTC de archivado (migración 017)
);

CREATE TABLE ejecuciones (
  id                 INTEGER PRIMARY KEY,
  inicio             TEXT NOT NULL,
  fin                TEXT,
  tipo               TEXT NOT NULL,          -- investigacion / verificacion / reverificacion / ingesta
  empresa_id         INTEGER REFERENCES empresas(id),
  modelo             TEXT,
  tokens_entrada     INTEGER,
  tokens_salida      INTEGER,
  busquedas          INTEGER,
  paginas_leidas     INTEGER,
  coste_estimado_eur REAL,                   -- calculado con config/precios.yaml
  resultado          TEXT,                   -- ok / error / tope_alcanzado
  error              TEXT
);

CREATE TABLE interacciones_modelo (
  id             INTEGER PRIMARY KEY,
  ejecucion_id   INTEGER NOT NULL REFERENCES ejecuciones(id),
  rol            TEXT NOT NULL,              -- investigador / verificador
  modelo         TEXT NOT NULL,
  prompt_hash    TEXT NOT NULL,
  respuesta_cruda TEXT,                      -- lo que devolvió el modelo, sin validar
  herramienta    TEXT,
  url            TEXT,
  http_status    INTEGER,
  creado_en      TEXT NOT NULL
);

CREATE TABLE cache_paginas (
  url           TEXT PRIMARY KEY,
  descargado_en TEXT NOT NULL,
  http_status   INTEGER NOT NULL,
  content_type  TEXT,
  texto         TEXT,
  bytes         INTEGER,
  paginas_candidatas TEXT   -- migración 006: JSON, o NULL
);

CREATE INDEX idx_cache_fecha ON cache_paginas(descargado_en);
```

### El empleador real y la marca de agencia (migraciones 004 y 005)

`ofertas.empresa_id` es **quien publica** el anuncio, no **quien contrata**. En
una oferta de una agencia de selección las dos cosas son distintas, y evaluar a
la agencia no dice nada de la empresa donde se trabajaría. Medido sobre la base
real: de 643 empresas sin evaluar, 18 tenían ofertas útiles y ninguna tenía web
ni sector, porque eran Michael Page, Digital Talent Agency, Baoss, PANEL
Sistemas.

Cuatro columnas —tres admiten `NULL` y la cuarta es una bandera `0`/`1`— y
ninguna sustituye a `empresa_id`:

| Columna | Qué es | Por qué existe |
|---|---|---|
| `descripcion` | El texto de la oferta, recortado a `MAX_CARACTERES_DESCRIPCION` | El adaptador de Tecnoempleo ya lo extraía y se perdía al no haber columna. Sin texto no hay de dónde sacar el empleador, y es el texto contra el que se comprueba su cita |
| `empleador` | El nombre de la empresa que contrata, sacado del texto de la oferta | Es el dato que `empresa_id` no da cuando publica una agencia. `NULL` si todavía no se ha extraído; `No verificado` si se intentó y no se pudo afirmar |
| `empleador_cita` | El fragmento **literal** del texto que respalda ese nombre | Sin cita no hay dato (`AGENTS.md`). Un empleador sin cita no se guarda: se guarda `No verificado` |
| `publicada_por_agencia` | `0` / `1`, con `CHECK` | Marca las ofertas de agencia para no gastar en ellas la extracción del empleador. **No las descarta**: el puesto y el lugar son reales y la oferta sirve para postularse |

**El empleador de una oferta de agencia no está en los datos.** No es un fallo
del código: la agencia lo oculta por diseño. La del Junior Data Analyst decía
literalmente «Contratación directamente en cliente final» y su
`hiringOrganization` era Michael Page. La extracción del empleador corrió sobre
20 ofertas útiles y dio **0 con empleador y 20 en `No verificado`**; gastar una
llamada al modelo en un nombre que no existe es tirar dinero. Por eso se marca
en vez de perseguirlo, y por eso la web lo dice con sus palabras («publicada por
una agencia; el empleador no se publica») en lugar de un «No verificado» a
secas, que se lee como una avería del sistema cuando en realidad es información.

`publicada_por_agencia` es `NOT NULL DEFAULT 0` y no una columna opcional: las
filas que ya estaban se quedan en 0, que es lo honesto —no se puede marcar hacia
atrás sin volver a mirar la oferta— y se marcan en la siguiente ingesta de la
misma URL, que recalcula la marca con los datos de ahora.

**Estas columnas no cambian el CSV.** El CSV tiene las 12 columnas fijadas más
arriba y `docs/02` no contempla ninguna de estas cuatro, así que la marca de
agencia se ve en el ranking y en el detalle de la web, no en la exportación. El
CSV no se toca por conveniencia.

### Las páginas candidatas de la portada (migración 006)

`cache_paginas.paginas_candidatas` guarda, en JSON, las páginas de "quiénes
somos" o empleo que se dedujeron al leer la **raíz** de un sitio: los enlaces de
la portada más las líneas `Sitemap:` de su `robots.txt`. Se guardan junto a la
página porque solo se pueden calcular con el HTML delante — después de extraer
el texto los enlaces ya no están, así que una lectura servida desde la caché no
podría volver a deducirlas. Es `NULL` cuando la página no es la raíz del sitio.

No es una fuente citable: es una pista para el agente sobre qué leer después, y
el tope lo pone `politica.max_paginas_candidatas` de `config/fuentes.yaml`.

### Por qué existen `interacciones_modelo` y `cache_paginas`

**`interacciones_modelo`**: se guarda la ficha validada, pero no la respuesta cruda del modelo. Cuando una ficha salga mal no hay forma de saber si el modelo alucinó, si el validador dejó pasar o si la página cambió. Para un proyecto cuya propuesta de valor es "no inventar datos", archivar la evidencia cruda es obligatorio, no opcional.

**`cache_paginas`**: `docs/05` prometía caché de páginas y no había ni tabla, ni directorio, ni módulo. Es la palanca de coste más grande: sin ella, cada reverificación vuelve a descargar las mismas webs corporativas. Desde la migración 006 también conserva las páginas candidatas, que de otro modo se perderían en cada reverificación.

### Correcciones respecto de la versión 1

| Antes | Problema | Ahora |
|---|---|---|
| `empresas.nombre UNIQUE` | "Santander", "Banco Santander" y "Grupo Santander" eran tres filas | `nombre_normalizado UNIQUE` + tabla `empresa_alias` |
| `UNIQUE (empresa_id, fecha_consulta)` | Reevaluar la misma empresa el mismo día fallaba | `UNIQUE (empresa_id, fecha_consulta, version_criterios)` |
| Sin `schema_version` | El primer cambio de esquema obligaba a borrar la base | `PRAGMA user_version` + migraciones |
| `modalidad` sin "Extranjero" | Los filtros web ya lo usaban | Añadido |
| `tipo_titulo` con "Descartado" vs ficha con "No verificado" | Dos enums para el mismo concepto | `Valido / Relacionado / Descartado` en `ofertas`; `Válido / Relacionado / No aplica` en la ficha |
| `estado` con "Sin oferta pública" vs "Posible caducada" | Enums mezclados | Un solo enum de cuatro valores |
| `banda` sin "Excluida" | `docs/03` la usaba como banda y `docs/02` no la tenía | Añadida a `criterios.yaml` y a la columna |

## Vista para exportación

```sql
CREATE VIEW v_resumen AS ...
```

Une **la última evaluación de cada empresa** (por `fecha_consulta` y luego `id`), **su mejor oferta** y **su candidatura**.

Regla de "mejor oferta", que antes no estaba definida:

1. La oferta `Activa` con `fecha_limite` más próxima y futura.
2. Si no hay, la `Activa` más reciente por `fecha_publicacion`.
3. Si no hay, la de `visto_ultima_vez` más reciente.
4. En track `prospeccion` no hay oferta: los campos de oferta salen `NULL`.

La vista expone `version_criterios` y `cobertura`. Si en el resultado hay más de una `version_criterios` distinta, la web avisa: las notas de versiones distintas no son comparables entre sí.

### El nivel de la oferta (migración 007)

`ofertas.nivel` guarda el nivel que **declara el título**: `junior`, `becario`,
`practicas` o `trainee`, y `NULL` cuando el título no dice ninguno. Lo lee
`opus_auspex.ofertas.filtro.nivel_de_titulo`, una función pura sobre el título, y
`v_resumen` lo publica como `oferta_nivel` para que el ranking lo muestre.

Es un dato **aparte** de `tipo_titulo`, a propósito: una oferta puede ser un
puesto de datos válido y una beca al mismo tiempo, y mezclarlos obligaría a
elegir cuál de los dos datos se pierde. La precedencia, cuando el título dice
varios, es `becario > practicas > trainee > junior`: la beca es el contrato
concreto y «junior» solo describe el nivel.

Las ofertas que ya estaban en la base se quedan en `NULL` hasta que se
reingieren o se corre `opus-auspex ofertas --reclasificar`, que desde la misma
migración escribe también el nivel.

