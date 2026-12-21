# Cómo conectar OpusAuspex con tu agente de IA

OpusAuspex está pensado para funcionar tanto con su **propio bucle investigador** (configurando un proveedor LLM en `.env`) como **operado desde fuera por otro agente** (Claude Code, Antigravity, Cursor, Codex, OpenClaw/Hermes o tus propios scripts).

Para una referencia técnica compacta pensada para LLMs, consulta [`llms.txt`](../llms.txt) en la raíz del repositorio.

---

## 1. Conectar OpusAuspex a tu modelo / proveedor LLM (`.env`)

OpusAuspex usa un cliente compatible con la API de OpenAI (`src/opus_auspex/agente/modelo.py`). Por defecto apunta a Mistral, pero puedes usar cualquier proveedor OpenAI-compatible (OpenRouter, Groq, OpenAI o un servidor local como **Ollama** o **llama-server**).

1. Copia la plantilla y rellena tus credenciales (nunca subas `.env` a Git):

   ```bash
   cp .env.example .env
   ```

2. Ajusta las variables en `.env`:

   ```ini
   # Ejemplo con Mistral (por defecto)
   LLM_API_KEY=tu_clave_aqui
   LLM_BASE_URL=https://api.mistral.ai/v1
   LLM_MODEL_EXTRACCION=mistral-small-latest
   LLM_MODEL_VERIFICACION=mistral-large-latest
   ```

   Para un servidor local compatible con OpenAI (por ejemplo Ollama en el puerto `11434`):

   ```ini
   LLM_API_KEY=ollama
   LLM_BASE_URL=http://127.0.0.1:11434/v1
   LLM_MODEL_EXTRACCION=qwen2.5:14b
   LLM_MODEL_VERIFICACION=qwen2.5:14b
   ```

3. Si cambias de modelo, actualiza sus tarifas en [`config/precios.yaml`](../config/precios.yaml) para que el cálculo de `coste_estimado_eur` en `/ejecuciones` sea exacto.
4. Verifica la conexión sin modificar la base de datos:

   ```bash
   python -m opus_auspex doctor
   # O sin gastar tokens:
   python -m opus_auspex doctor --sin-red
   ```

---

## 2. Conectar tu agente externo (Antigravity, Claude Code, Cursor, Hermes, etc.)

### Paso 1: Dale el contexto del repositorio

Apunta tu agente a estos archivos al inicio de la sesión:

1. [`llms.txt`](../llms.txt) — mapa rápido de comandos, tablas SQLite, rutas web e invariantes.
2. [`config/criterios.yaml`](../config/criterios.yaml) — perfil, puestos válidos, provincias y umbrales de frescura (`archivar_ofertas_dias: 14`).
3. [`docs/01_ARQUITECTURA.md`](01_ARQUITECTURA.md) y [`docs/02_ESQUEMA_DATOS.md`](02_ESQUEMA_DATOS.md) — arquitectura y esquema de datos.

### Paso 2: Usa la CLI como interfaz de herramientas

El agente no necesita escribir SQL a mano; dispone de comandos deterministas e idempotentes:

| Necesidad del agente | Comando recomendado | Coste LLM |
|---|---|---|
| Comprobar configuración y entorno | `python -m opus_auspex doctor --sin-red` | 0 € |
| Ingerir ofertas de fuentes públicas y bandeja | `python -m opus_auspex ofertas` | 0 € |
| Leer alertas del buzón IMAP (solo lectura) | `python -m opus_auspex correo` | 0 € |
| Archivar ofertas >14 días o caducadas | `python -m opus_auspex limpiar` | 0 € |
| Comprobar si URLs recientes siguen abiertas y limpiar | `python -m opus_auspex limpiar --comprobar-urls` | 0 € |
| Cruzar keywords técnicas con el CV | `python -m opus_auspex keywords --recalcular` | 0 € |
| Evaluar empresas pendientes (con presupuesto) | `python -m opus_auspex tanda` (o `--sin-guardar`) | Acotado en `config/precios.yaml` |
| Evaluar una empresa concreta | `python -m opus_auspex evaluar "Nombre"` | Acotado |
| Generar informe semanal en Markdown | `python -m opus_auspex informe` | 0 € |
| Abrir panel local (`127.0.0.1:8000`) | `python -m opus_auspex web` | 0 € |

> Consejo: cuando pruebes cambios con un agente, añade `--sin-guardar` a `ofertas`, `limpiar`, `tanda`, `evaluar` o `reverificar` para simular sin escribir en `data/agente.sqlite`.

### Paso 3: Consultar resultados en SQLite (solo lectura)

El agente puede consultar `data/agente.sqlite` en **solo lectura** (preferiblemente sobre `v_resumen`):

```sql
-- Empresas mejor valoradas con oferta activa y no archivada
SELECT empresa, banda, nota_encaje, cobertura, oferta_titulo, oferta_url, oferta_fecha_publicacion
FROM v_resumen
WHERE descartada = 0 AND num_ofertas_activas > 0
ORDER BY nota_encaje DESC, cobertura DESC
LIMIT 15;
```

```sql
-- Ofertas activas publicadas o vistas en los últimos 14 días
SELECT e.nombre, o.titulo, o.ciudad, o.modalidad, o.url,
       COALESCE(NULLIF(substr(TRIM(o.fecha_publicacion), 1, 10), ''), substr(TRIM(o.visto_primera_vez), 1, 10)) AS fecha
FROM ofertas AS o
JOIN empresas AS e ON e.id = o.empresa_id
WHERE o.archivada = 0
  AND o.estado = 'Activa'
  AND fecha >= date('now', '-14 days')
ORDER BY fecha DESC;
```

---

## 3. Reglas obligatorias para cualquier agente conectado

1. **Nunca enviar candidaturas ni correos automáticamente**: OpusAuspex es estrictamente *human-in-the-loop*.
2. **Respetar `config/fuentes.yaml` y `robots.txt`**: no hacer scraping de LinkedIn, Indeed ni portales prohibidos. Si una URL externa indica que el puesto ya está cubierto o cerrado, archívala (`opus-auspex limpiar --comprobar-urls` o desde `/triaje` con **Ya cerrada**).
3. **Nunca inventar datos ni citas**: cualquier dato confirmado exige una `cita` literal verificada en el texto descargado. Sin evidencia, queda `"No verificado"`.
4. **No exponer el panel en red ni subir secretos**: `opus-auspex web` escucha solo en `127.0.0.1` y `.env` / `data/*.sqlite` nunca se suben al repositorio.
