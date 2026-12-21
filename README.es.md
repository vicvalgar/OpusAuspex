# OpusAuspex

**Agente local y basado en evidencia para buscar, verificar y puntuar empleo en España.**

🇬🇧 [Read in English](README.md) · 🇪🇸 **Español**

[![CI](https://github.com/Grimaldus-7/OpusAuspex/actions/workflows/ci.yml/badge.svg)](https://github.com/Grimaldus-7/OpusAuspex/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Jinja2%20%2B%20CSS-009688?logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-v__resumen-003B57?logo=sqlite&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)

> *Auspex* (latín: observador de señales) + *Opus* (trabajo): herramienta local en Python y FastAPI que reúne, filtra, investiga y puntúa empresas y ofertas de empleo en **España** (Datos, Desarrollo de Software, Cloud/DevOps, Producto/Marketing, Diseño UX/UI o cualquier perfil y nivel que configures), exigiendo **citas literales verificadas en código**, puntuación determinista, cruce de keywords contra tu CV, limpieza automática cada 14 días y un panel web claro y sin ruido.

---

## Por qué nació este proyecto

Buscar prácticas o un primer empleo entre decenas de portales genera ruido enseguida: resúmenes inventados por modelos, afirmaciones sin fuente, vacantes ya ocupadas que siguen saliendo como activas semanas después y miles de ofertas antiguas tapando las pocas publicadas en los últimos 14 días. Quería una herramienta local y auditable donde **cada dato apunte a una cita literal en una página real**, la nota la calcule Python y no el modelo, y el propio desarrollo me sirviera para aprender a construir agentes fiables y con presupuesto acotado.

---

## Funcionalidades principales

| Módulo / Vista | Qué hace | Ruta / Archivo |
| :--- | :--- | :--- |
| **Explorar y Ranking** | Buscador protagonista, bandas de decisión, chips rápidos (`Últimos 14 días`) y panel lateral con fuentes y citas | `/`, `web/ranking.py` |
| **Triaje rápido** | Tarjetas con swipe táctil/teclado, contador de ofertas `≤14d`, modos rápidos por perfil y botón **Ya cerrada** en 1 clic | `/triaje`, `web/triaje.py` |
| **Preferencias laborales** | 5 plantillas de profesión o títulos propios, nivel deseado, ciudad de origen, 52 provincias y umbrales sin tocar código | `/preferencias`, `web/preferencias.py` |
| **Keywords y CV** | Extracción determinista de habilidades desde las descripciones (coste 0) y subida de CV (`.pdf`, `.docx`, `.txt`, `.md`) | `/keywords`, `ofertas/keywords.py` |
| **Limpieza cada 2 semanas** | Archivado determinista de ofertas >14 días o caducadas (`limpiar`) + detección de avisos de puesto ocupado en HTTP 200 | `ofertas/limpieza.py`, `cli.py` |
| **Candidaturas e Informes** | Seguimiento manual con archivado de cerradas, recordatorios vencidos e informe semanal en Markdown | `/candidaturas`, `/informe`, `/recordatorios` |
| **Comparador y Coste** | Comparativa lado a lado (2–4 empresas) y control estricto de tokens/peticiones por empresa (`config/precios.yaml`) | `/comparar`, `/ejecuciones` |
| **Exportación** | CSV UTF-8 con BOM (`;`) y Excel de 3 hojas listo para Power BI | `/exportar.csv`, `/exportar.xlsx` |

---

## Arquitectura

```mermaid
flowchart LR
  F["Portales en España y remoto + Bandeja"] --> D["Filtro determinista (reglas YAML)"]
  D --> L["Limpieza y archivado cada 14 días (limpieza.py)"]
  D --> I["Agente investigador (LLM OpenAI-compatible + Presupuesto)"]
  I --> V["Verificador en código (Allowlist + robots.txt RFC 9309 + Cita literal)"]
  V --> P["Scoring determinista (Pesos + Cobertura)"]
  P --> DB[("SQLite + v_resumen")]
  L --> DB
  DB --> W["Panel local FastAPI (127.0.0.1)"]
  DB --> E["CSV / Excel (3 hojas)"]
```

---

## Conectar con tu agente de IA

OpusAuspex puede usarse tanto con su **propio bucle investigador** como **operado desde fuera por otro agente** (Antigravity, Claude Code, Cursor, Codex, Hermes/OpenClaw o scripts propios):

- **Mapa compacto para LLMs**: [`llms.txt`](llms.txt) resume comandos CLI, tablas SQLite/`v_resumen`, rutas web e invariantes.
- **Guía de integración**: [`docs/07_CONEXION_AGENTES.md`](docs/07_CONEXION_AGENTES.md) ([English](docs/07_AGENT_INTEGRATION.md)) explica:
  1. Cómo apuntar `.env` a Mistral, cualquier endpoint OpenAI-compatible o un servidor local (**Ollama** / **llama-server**) y verificarlo con `python -m opus_auspex doctor`.
  2. Cómo operar OpusAuspex desde un agente externo por CLI (`ofertas`, `limpiar`, `tanda`, `evaluar --sin-guardar`, `keywords`, `informe`) y consultar `v_resumen` en solo lectura.
  3. Reglas de seguridad no negociables: allowlist de dominios, `robots.txt` *fail-closed*, citas literales verificables y cero envíos automáticos.

---

## Decisiones y qué he aprendido

| Decisión | Compromiso (*Trade-off*) | Qué he aprendido |
| :--- | :--- | :--- |
| **Intérprete RFC 9309 propio para `robots.txt` en lugar de `urllib.robotparser` (`tools/robots.py`)** | Más código que mantener y bloqueo *fail-closed* si no se puede leer `robots.txt` | Al explorar los `robots.txt` reales de los portales comprobé que la librería estándar se quedaba corta: **InfoJobs** prohíbe las páginas de listado y oferta; **Remotive** responde HTTP 200 en `/api/remote-jobs` pero su `robots.txt` declara `Disallow: /api/*` (comodín que `urllib.robotparser` no aplicaba); y **Tecnoempleo** permite `*` pero bloquea por nombre a varios bots de IA. Aprendí que un `200 OK` no equivale a permiso y construí un parser RFC 9309 con comodines `*`, `$`, desempate por regla más larga y caché de 24 h |
| **Cita literal obligatoria (10–400 chars) + filtro soft-404 (`verificador.py`, `leer_url.py`, `confirmador.md`)** | Descarta datos reales si el modelo parafrasea en vez de copiar literalmente, bajando la cobertura hasta reevaluar | En pruebas reales, `databay.com` respondió **HTTP 200** con `"404: This page could not be found"` y el modelo lo citó como fuente; además las SPAs devolvían menos de 2.000 caracteres útiles. Comprobar solo el código HTTP da falsa confianza: verificar la cita normalizada contra el texto descargado y confirmar la identidad del dominio por contenido evita alucinaciones |
| **Puntuación renormalizada + cobertura visible frente a neutro de `5` (`puntuacion.py`)** | Obliga a leer dos cifras (`nota` + `cobertura %`) y fuerza a `Reserva` por debajo del 40 % | Poner un `5` neutro a los criterios sin verificar premiaba la opacidad frente a empresas con datos flojos pero reales. Renormalizar solo sobre criterios verificados y publicar siempre la `cobertura` hace visible qué parte de la nota tiene respaldo |
| **Detectar agencias de selección en código (`ofertas/agencia.py`)** | El cliente final queda oculto en ofertas de agencia en lugar de reintentar con el LLM | Al ejecutar la extracción de empleador con modelo sobre 20 ofertas reales de agencia dio **0/20**: la agencia oculta el cliente por diseño. Marcar `publicada_por_agencia` en código ahorra llamadas al modelo y muestra un aviso claro en vez de parecer un fallo |
| **Archivado cada 14 días + detección de puesto ocupado (`ofertas/limpieza.py`, `agente/reverificacion.py`)** | Las ofertas antiguas salen del triaje/ranking activo salvo que tengan candidatura abierta o fecha límite futura | Sin caducidad se acumulaban más de **2.000** ofertas marcadas como `"Activa"` cuando solo ~5 % tenían menos de dos semanas, y enlaces con HTTP 200 mostraban *"este puesto ya está ocupado"*. Combinar archivado a 14 días por `fecha_publicacion`/`visto_primera_vez`, marcadores de vacante cerrada, contador `≤14d` y botón **Ya cerrada** mantiene la cola limpia |

---

## Arranque rápido

```bash
git clone https://github.com/Grimaldus-7/OpusAuspex.git
cd OpusAuspex

python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / macOS:
source .venv/bin/activate

pip install -e ".[dev]"
cp .env.example .env          # Rellenar LLM_API_KEY (y opcionalmente MONID_API_KEY)

pytest -q
python -m opus_auspex limpiar # Archiva ofertas caducadas o >14 días (coste 0)
python -m opus_auspex web     # Abre http://127.0.0.1:8000
```

### Comandos útiles

```bash
python -m opus_auspex doctor --sin-red            # Valida configuración, schema y BD sin red
python -m opus_auspex ofertas                     # Ingiere y clasifica ofertas de fuentes permitidas
python -m opus_auspex limpiar --comprobar-urls    # Comprueba URLs recientes (404/cerrada) y archiva >14d
python -m opus_auspex investigar "Empresa"        # Investiga una empresa con citas verificadas
python -m opus_auspex lote data/urls.txt          # Investiga en lote dentro de los topes de gasto
python -m opus_auspex keywords --recalcular       # Recalcula keywords de mercado contra tu CV
python -m opus_auspex web                         # Abre el panel local en 127.0.0.1:8000
```

---

## Personalízalo para tu profesión y ciudad en España

1. **`/preferencias` en la web o `config/criterios.yaml`**: elige profesión/puestos, nivel (prácticas, junior o todos los niveles), ciudad de origen (`ubicacion.origen`), cualquiera de las **52 provincias** (`desplazamiento.ambito`) y los días de archivado (`verificacion.archivar_ofertas_dias: 14`).
2. **`/keywords` o `config/keywords.yaml`**: sube tu CV en `/keywords` para actualizar automáticamente `mi_cv.tengo`.
3. **`config/fuentes.yaml`**: configura la allowlist de dominios, políticas de descarga y el buzón IMAP opcional en solo lectura (`correo`).
4. **`config/precios.yaml`**: fija tus topes de tokens, búsquedas y páginas por empresa.

---

## Garantías de seguridad y privacidad

- Servidor web estrictamente local (`127.0.0.1`, sin exposición externa).
- Allowlist de dominios aplicada en código antes de cada descarga HTTP.
- Política `robots.txt` *fail-closed* con límite de 1 petición/segundo por dominio.
- El texto descargado de webs y ofertas se aísla como dato no fiable frente a *prompt injection*.
- Nunca hace scraping directo de LinkedIn ni Indeed; nunca envía correos ni candidaturas.

---

## Licencia

MIT
