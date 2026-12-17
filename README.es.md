# OpusAuspex — Agente local de búsqueda y verificación de empleo en España

> *Auspex* (latín: observador de señales) + *Opus* (trabajo): herramienta local en Python y FastAPI que reúne, filtra, investiga y puntúa empresas y ofertas de empleo en **España** (Datos, Desarrollo de Software, Cloud/DevOps, Producto/Marketing, Diseño UX/UI o cualquier perfil y nivel que configures), exigiendo **citas literales verificadas en código**, puntuación determinista, análisis de keywords contra tu CV y un panel web claro y sin ruido.

**[Read in English (README.md)](README.md)**

---

## Qué lo hace distinto

- **Sin fuente no hay dato:** cada dato sensible exige URL, fecha y una **cita literal de 10–400 caracteres** comprobada en código contra el texto descargado. Si no aparece literalmente en la página, se degrada a `"No verificado"`.
- **Puntuación en código, nunca por el modelo:** el LLM solo aporta 3 subnotas con evidencia (`madurez_datos_y_stack`, `reputacion_y_conflictos`, `salud_financiera`). La nota final, la cobertura y la banda (`Prioridad alta`, `Candidatar`, `Reserva`, `Descartar`) se calculan en Python con `config/criterios.yaml`.
- **Control total de la persona:** nunca envía candidaturas ni correos. Tú revisas, haces triaje y aplicas a mano.
- **Pensado para España:** adaptadores para portales en España y remoto (`Manfred`, `Tecnoempleo`, `Himalayas`, `Jobicy`, `RemoteOK`, `Arbeitnow`), tablones ATS (`Greenhouse`, `Lever`), directorios de parques tecnológicos, puente opcional a LinkedIn vía **Monid** (`MONID_API_KEY`) y bandeja manual para pegar ofertas (`/ofertas/pegar`).

## Vistas del panel web (`127.0.0.1:8000`)

- **Explorar (`/`)**: buscador protagonista, chips rápidos de 1 clic y panel lateral deslizable con todas las fuentes y citas literales.
- **Triaje (`/triaje`)**: tarjetas con swipe real (ratón, táctil y teclado `←`, `→`, `↑`, `↓`, `E`) y modos rápidos adaptados a tu perfil configurado (`Mi perfil`, `Mi Primer Empleo`, `Sin senior`, `Prospección local`).
- **Preferencias laborales (`/preferencias`)**: elige entre 5 plantillas rápidas (*Datos/BI/IA*, *Desarrollo de Software*, *Cloud/DevOps/Ciberseguridad*, *Producto/Marketing/Negocio*, *Diseño UX/UI*) o introduce tus propios puestos y señales, define el nivel deseado (solo prácticas, prácticas/junior o todos los niveles incluyendo mid y senior), ciudad de origen, cualquiera de las **52 provincias de España**, tiempo máximo de desplazamiento y salario mínimo orientativo sin tocar el código.
- **Keywords y CV (`/keywords`)**: extracción determinista de habilidades técnicas desde las ofertas (coste 0). Sube o pega tu CV (`.pdf`, `.docx`, `.txt`, `.md`) para detectar qué keywords ya tienes y cuáles te faltan.
- **Candidaturas, Recordatorios e Informe (`/candidaturas`, `/recordatorios`, `/informe`)**: seguimiento manual e informe semanal en Markdown.
- **Comparador y Control de Coste (`/comparar`, `/ejecuciones`)**: comparativa de 2–4 empresas y topes estrictos de gasto (`config/precios.yaml`).

## Arranque rápido

```bash
git clone https://github.com/Grimauldus-7/OpusAuspex.git
cd OpusAuspex

python -m venv .venv
.venv\Scripts\activate      # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # Rellenar LLM_API_KEY (y opcionalmente MONID_API_KEY)

pytest -q
python -m opus_auspex web   # Abre http://127.0.0.1:8000
```

## Personalízalo para tu profesión y ciudad en España

1. **`/preferencias` en la web o `config/criterios.yaml`**: elige tu profesión/puestos, nivel (prácticas, junior o todos los niveles), ciudad de origen (`ubicacion.origen`) y cualquiera de las 52 provincias de España (`desplazamiento.ambito`).
2. **`/keywords` en la web**: sube tu CV para actualizar automáticamente `config/keywords.yaml`.
3. **`config/fuentes.yaml`**: activa/desactiva fuentes o configura tu buzón IMAP en solo lectura si quieres ingerir alertas por correo.
4. **`config/precios.yaml`**: fija tus topes máximos de tokens, búsquedas y páginas por empresa.

## Licencia

MIT
