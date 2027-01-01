"""Adaptador de Arbeitnow: API JSON pública de ofertas (S8, T11).

Endpoint: `https://www.arbeitnow.com/api/job-board-api`
No necesita clave. Verificado el 2026-11-06: HTTP 200 y 300 ofertas en la
primera página. Su `robots.txt` tiene `Disallow:` vacío (permite todo), así que
no hay nada que esquivar.

Mapeo confirmado contra la API real (2026-11-06)
-----------------------------------------------
La respuesta es un **objeto** con tres claves: `data` (la lista de ofertas),
`links` (paginación) y `meta` (página actual, total y condiciones de uso). Cada
oferta trae:

- `title`        → `titulo`
- `company_name` → `empresa`
- `location`     → `ubicacion` (`Berlin, with travel across DACH`, `Homeoffice`...)
- `url`          → `url` (`https://www.arbeitnow.com/jobs/companies/<empresa>/<slug>`)
- `created_at`   → `fecha_publicacion` (entero de segundos; se convierte a fecha
  ISO, que es lo que entiende `leer_fecha`, en vez de dejar un número ilegible)
- `description`  → `descripcion`, convertida de HTML a texto
- `remote`       → `modalidad` (ver más abajo)
- `slug`, `tags`, `job_types` → no se usan

`modalidad`: Arbeitnow **no es un tablón solo de remoto**, aunque su nombre y su
categoría lo sugieran. Medido el 2026-11-06 sobre las 300 ofertas de la primera
página: 17 traían `remote: true` y 283 `remote: false`. Por eso la modalidad
sale del campo `remote` y no se da por remota:

- `remote: true`  → `Remoto`
- `remote: false` → `Presencial`. El campo es booleano y no distingue
  presencial de híbrido, así que se elige el valor canónico que la fuente sí
  afirma («no es remota»). No cambia ningún descarte: por ubicación solo
  descarta estar en una provincia fuera del ámbito, y eso pasa igual con
  `Presencial` que con `Híbrido`.
- el campo no viene → cadena vacía, que es «no se sabe». No se pone `Remoto`
  por defecto: en este tablón sería una suposición y la mayoría de sus ofertas
  no lo son.

`estado` no se rellena: la API solo publica ofertas vivas y no da un campo de
estado, así que la ingesta decide con la fecha límite, que tampoco trae.

Solo se lee la **primera página** (300 ofertas, las más recientes: la API ordena
por `created_at` y actualiza cada hora). Seguir la paginación multiplicaría las
peticiones sin cambiar lo que el perfil necesita, y el tope de peticiones por
dominio es de una por segundo.

Las ofertas sin `url` o sin `title` se descartan y se cuentan: son los dos datos
sin los que no se puede ni abrir ni identificar la oferta, y no se rellenan con
suposiciones (la URL no se reconstruye a partir del slug: el patrón real lleva
el nombre de la empresa y adivinarlo daría enlaces rotos). Si la respuesta no
trae `data` con una lista, se lanza `ErrorFuente` nombrando la fuente.

Atribución: su API pide enlazar de vuelta a la web, pero como recomendación
(«I would appreciate linking back»), no como condición de acceso, así que
`SPEC.atribucion.obligatoria` es `False`. `config/fuentes.yaml` solo la exige
para Remotive y RemoteOK.

Filtrado: la API devuelve el tablón entero y no acepta búsqueda, así que
`palabras` y `ubicacion` se aplican en código. `palabras` casa por **cualquiera**
de los términos, no por todos (ver `_filtrar`).
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Sequence

import httpx

from opus_auspex.config import Politica
from opus_auspex.tools.fuentes import Atribucion, FuenteSpec, Oferta
from opus_auspex.tools.fuentes._comun import (
    extraer_lista_clave,
    fecha_iso_desde_epoch,
    filtrar_ofertas,
    pedir_json_fuente,
    primer_texto,
)
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.limite import LimitadorPorDominio

ID = "arbeitnow"
URL_OFERTAS = "https://www.arbeitnow.com/api/job-board-api"
URL_PORTAL = "https://www.arbeitnow.com"

#: Clave donde la API envuelve la lista de ofertas.
CLAVE_LISTA = "data"

#: Nombres de campo por dato normalizado. El primero es el confirmado; los
#: demás son respaldo barato si la API añade un alias.
CAMPOS = {
    "titulo": ("title", "position", "titulo", "name", "puesto"),
    "empresa": ("company_name", "company", "companyName", "empresa"),
    "ubicacion": ("location", "ubicacion", "city", "region"),
    "url": ("url", "apply_url", "link"),
    "fecha_publicacion": ("created_at", "date", "published_at", "publishedAt"),
    "descripcion": ("description", "descripcion", "body", "summary"),
}


def run(
    *,
    politica: Politica,
    conexion: sqlite3.Connection | None = None,
    palabras: Sequence[str] = (),
    ubicacion: str | None = None,
    cliente: httpx.Client | None = None,
    limitador: LimitadorPorDominio | None = None,
    esperar: Callable[[float], None] = time.sleep,
) -> list[Oferta]:
    """Consulta Arbeitnow y devuelve ofertas normalizadas.

    `conexion` se acepta por uniformidad con los adaptadores HTML, pero una API
    JSON no necesita caché de página: aquí se ignora.
    """
    del conexion
    cuerpo = pedir_json_fuente(
        ID,
        URL_OFERTAS,
        politica=politica,
        cliente=cliente,
        limitador=limitador,
        esperar=esperar,
    )
    ofertas = [
        normalizada
        for bruta in extraer_lista_clave(ID, cuerpo, CLAVE_LISTA)
        if (normalizada := _normalizar(bruta)) is not None
    ]
    return filtrar_ofertas(ofertas, palabras, ubicacion)


def _normalizar(bruta: dict) -> Oferta | None:
    """Convierte una oferta cruda en la forma normalizada, o `None` si no sirve."""
    titulo = primer_texto(bruta, *CAMPOS["titulo"])
    url = primer_texto(bruta, *CAMPOS["url"])
    if not titulo or not url:
        return None

    return {
        "titulo": titulo,
        "empresa": primer_texto(bruta, *CAMPOS["empresa"]),
        "ubicacion": primer_texto(bruta, *CAMPOS["ubicacion"]),
        "modalidad": _modalidad(bruta),
        "url": url,
        "fecha_publicacion": fecha_iso_desde_epoch(bruta.get("created_at")),
        "descripcion": texto_de_html(primer_texto(bruta, *CAMPOS["descripcion"])),
        "salario_texto": "",
        "fuente": ID,
    }


def _modalidad(bruta: dict) -> str:
    """Modalidad canónica de `ofertas.modalidad` según el campo `remote`."""
    valor = bruta.get("remote")
    if valor is True:
        return "Remoto"
    if valor is False:
        return "Presencial"
    return ""


SPEC = FuenteSpec(
    id=ID,
    etiqueta="Arbeitnow",
    modo="json",
    dominios=("arbeitnow.com", "www.arbeitnow.com"),
    # Su API pide enlazar de vuelta como recomendación, no como condición, y
    # config/fuentes.yaml solo exige atribución para Remotive y RemoteOK.
    atribucion=Atribucion(
        nombre="Arbeitnow",
        url=URL_PORTAL,
        obligatoria=False,
    ),
    run=run,
)
