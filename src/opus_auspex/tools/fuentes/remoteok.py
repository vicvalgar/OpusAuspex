"""Adaptador de RemoteOK: API JSON pública de ofertas (S8, T11).

Endpoint: `https://remoteok.com/api`
No necesita clave ni parámetros. Verificado el 2026-11-06: HTTP 200 y 100
elementos (el aviso legal más 99 ofertas).

`robots.txt` (comprobado el 2026-11-06 con el User-Agent del proyecto)
---------------------------------------------------------------------
La lectura a ojo de ese archivo es engañosa porque mezcla grupos: hay líneas
`Disallow: /` y líneas `Disallow:` vacías, pero **no están en el grupo que nos
rige**. Lo que dice, por grupos:

- `User-agent: *` → `Crawl-delay: 1`, `Allow: /` y un `Sitemap`. **Ningún
  `Disallow`**: para nosotros `/api` está permitido.
- Grupos con nombre propio (`AhrefsBot`, `SemrushBot`, `MJ12bot`, `dotbot`...)
  → `Disallow: /`. No nos aplican: nuestro User-Agent es `opus-auspex-personal/1.0`.
- Bloque de rastreadores de IA (`GPTBot`, `ClaudeBot`, `anthropic-ai`...) →
  permiten el listado y prohíben `/@` (perfiles), `/track-ad` y los endpoints
  AJAX (`/*?action=get_jobs`, `/*?url=`). Tampoco nos aplica, pero deja claro
  que `/api` no está en ninguna lista de prohibiciones.

Un `Disallow` suelto después de un `User-agent: X` pertenece a ese grupo, no al
`*`: por eso el archivo no se puede leer «por líneas» sino por grupos. La
comprobación se hizo también con el parser del proyecto (`robots.decidir`) y con
`urllib.robotparser`: los tres coinciden en que `/api` se puede consultar.

Ojo con el parser de la biblioteca estándar: `urllib.robotparser` **no aplica
bien los comodines** (convierte `*` en `%2A` al citar la ruta), así que un
`Disallow: /api/*` lo trata como permitido. Aquí no cambia nada —el grupo `*` de
RemoteOK no prohíbe nada—, pero es un motivo para no fiarse solo de él.

Mapeo confirmado contra la API real (2026-11-06)
-----------------------------------------------
La respuesta es una **lista** cuyo **primer elemento no es una oferta**: es el
aviso legal de la API (`last_updated` y `legal`). Se salta y no se cuenta como
oferta descartada, porque no lo es. Los demás elementos traen:

- `position`   → `titulo`
- `company`    → `empresa`
- `location`   → `ubicacion` (la sede que declara la empresa: `los angeles`,
  `Anywhere in the World`...)
- `url`        → `url` (`https://remoteOK.com/remote-jobs/<slug>`); `apply_url`
  trae la misma, y se usa de respaldo
- `date`       → `fecha_publicacion` (ISO con zona); de respaldo `epoch`
- `description`→ `descripcion`, convertida de HTML a texto
- `salary_min` + `salary_max` → `salario_texto` (enteros; **0 quiere decir «no
  indicado»**, no un salario de cero, y así se trata)
- `tags`, `logo`, `company_logo`, `slug`, `id`, `epoch`, `original`, `verified`
  → no se usan

`modalidad`: RemoteOK **solo publica ofertas en remoto** —es su razón de ser y
el aviso legal habla de «remote jobs»—, así que todas sus ofertas son `Remoto`.
No se deduce del texto de cada oferta: lo dice la fuente por el hecho de estar
en su tablón.

Las ofertas sin `url` o sin `position` se descartan y se cuentan: son los dos
datos sin los que no se puede ni abrir ni identificar la oferta, y no se
rellenan con suposiciones. Si la respuesta no es una lista, se lanza
`ErrorFuente` nombrando la fuente.

Atribución: el aviso legal de la API pide enlazar de vuelta a la URL de la
oferta y mencionar Remote OK como origen, «con follow y sin nofollow», y avisa
de que sin eso suspenden el acceso. Por eso `SPEC.atribucion.obligatoria` es
`True`: es una condición de uso, no una cortesía.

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
from opus_auspex.tools.fuentes import Atribucion, ErrorFuente, FuenteSpec, Oferta
from opus_auspex.tools.fuentes._comun import (
    a_texto,
    fecha_iso_desde_epoch,
    filtrar_ofertas,
    pedir_json_fuente,
    primer_texto,
)
from opus_auspex.tools.fuentes._html import texto_de_html
from opus_auspex.tools.limite import LimitadorPorDominio

ID = "remoteok"
URL_OFERTAS = "https://remoteok.com/api"
URL_PORTAL = "https://remoteok.com"

#: Clave que marca el aviso legal de la API, que no es una oferta.
CLAVE_AVISO = "legal"

#: Nombres de campo por dato normalizado. El primero es el confirmado; los
#: demás son respaldo barato si la API añade un alias.
CAMPOS = {
    "titulo": ("position", "title", "titulo", "name", "puesto"),
    "empresa": ("company", "company_name", "companyName", "empresa"),
    "ubicacion": ("location", "ubicacion", "city", "region"),
    "url": ("url", "apply_url", "applyUrl", "link"),
    "fecha_publicacion": ("date", "published_at", "publishedAt", "created_at"),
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
    """Consulta RemoteOK y devuelve ofertas normalizadas.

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
        for bruta in _lista_de_ofertas(cuerpo)
        if (normalizada := _normalizar(bruta)) is not None
    ]
    return filtrar_ofertas(ofertas, palabras, ubicacion)


def _lista_de_ofertas(cuerpo: object) -> list[dict]:
    """Ofertas del cuerpo, sin el aviso legal que la API pone en primer lugar.

    El aviso legal es un diccionario con `last_updated` y `legal` y sin
    `position`: no es una oferta, así que no se cuenta como descartada. Todo lo
    que no sea una lista de diccionarios es una forma inesperada y se dice.
    """
    if not isinstance(cuerpo, list):
        raise ErrorFuente(
            f"La fuente {ID!r} devolvió una respuesta con forma inesperada: se "
            f"esperaba una lista de ofertas y llegó {type(cuerpo).__name__}"
        )

    return [
        elemento
        for elemento in cuerpo
        if isinstance(elemento, dict) and not _es_aviso_legal(elemento)
    ]


def _es_aviso_legal(elemento: dict) -> bool:
    """El primer elemento de la respuesta es el aviso legal, no una oferta."""
    return bool(a_texto(elemento.get(CLAVE_AVISO))) and not primer_texto(
        elemento, *CAMPOS["titulo"]
    )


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
        "modalidad": "Remoto",
        "url": url,
        "fecha_publicacion": _fecha(bruta),
        "descripcion": texto_de_html(primer_texto(bruta, *CAMPOS["descripcion"])),
        "salario_texto": _salario(bruta),
        "fuente": ID,
    }


def _fecha(bruta: dict) -> str:
    """Fecha de publicación: la ISO de `date` o, si falta, la de `epoch`."""
    texto = primer_texto(bruta, *CAMPOS["fecha_publicacion"])
    if texto:
        return texto
    return fecha_iso_desde_epoch(bruta.get("epoch"))


def _salario(bruta: dict) -> str:
    """Texto de salario a partir de `salary_min` y `salary_max`."""
    desde = _entero(bruta.get("salary_min"))
    hasta = _entero(bruta.get("salary_max"))

    if desde and hasta:
        return f"{desde} - {hasta}"
    if desde:
        return f"Desde {desde}"
    if hasta:
        return f"Hasta {hasta}"
    return ""


def _entero(valor: object) -> int:
    """Entero positivo del valor, o 0 si no es un número utilizable."""
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return 0
    return max(0, int(valor))


SPEC = FuenteSpec(
    id=ID,
    etiqueta="RemoteOK",
    modo="json",
    dominios=("remoteok.com", "www.remoteok.com"),
    # Su API lo exige en el aviso legal que devuelve en el primer elemento del
    # listado: enlace de vuelta a la oferta y mención de Remote OK como origen.
    atribucion=Atribucion(
        nombre="Remote OK",
        url=URL_PORTAL,
        obligatoria=True,
    ),
    run=run,
)
