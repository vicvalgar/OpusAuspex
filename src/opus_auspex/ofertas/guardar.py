"""Escritura de ofertas y alta de empresas objetivo en la base (S1, S5).

Dos escrituras, las dos dentro de **una sola transacción** por llamada:

- `guardar_ofertas` escribe en `ofertas` sin duplicar por `url`. `url` es UNIQUE
  en el esquema, así que la misma oferta vista dos veces es **una fila**: la
  segunda vez se actualizan `visto_ultima_vez`, `estado` y los campos que hayan
  cambiado, y **no se toca `visto_primera_vez`**, que es la memoria de cuándo se
  vio la oferta por primera vez.
- `alta_empresa_objetivo` da de alta una empresa del **track B** (`prospeccion`)
  sin oferta. Una empresa de prospección **no se descarta por no tener oferta**
  (knowledge/01 §2.5, S5): es justo el caso de golpear la puerta para las
  prácticas curriculares. La fila se crea con `tipo_objetivo = 'prospeccion'` y
  `descartada = 0`.

La empresa de una oferta se busca por `nombre_normalizado`, con la misma
normalización que usa la evaluación (`opus_auspex.agente.guardar.normalizar_nombre`):
si cada módulo normalizara a su manera, "Indra Sistemas, S.A." y "indra sistemas"
acabarían en dos filas y el historial de la empresa quedaría partido.

Una oferta sin empresa no se descarta —la ingesta solo descarta lo que no tiene
`url` o `titulo`—, pero `ofertas.empresa_id` es `NOT NULL`. Se guarda bajo la
empresa `No verificado`, que es el marcador que el proyecto usa para el dato que
no existe (AGENTS.md): no se inventa un nombre de empresa.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from opus_auspex.agente.guardar import normalizar_nombre
from opus_auspex.config import cargar_keywords
from opus_auspex.ofertas.filtro import TIPOS_TITULO, nivel_de_titulo
from opus_auspex.ofertas.keywords import actualizar_keywords_oferta
from opus_auspex.tools.cache import ahora_utc, marca

__all__ = [
    "AltaEmpresa",
    "EMPRESA_DESCONOCIDA",
    "MODALIDADES",
    "OfertaInvalida",
    "ResultadoGuardado",
    "alta_empresa_objetivo",
    "deducir_fuente_de_url",
    "guardar_ofertas",
]

#: Nombre con el que se guarda una oferta cuya empresa no se conoce. Es el
#: marcador del proyecto para el dato que no existe, no un nombre inventado.
EMPRESA_DESCONOCIDA = "No verificado"

#: Valores que admite el CHECK de `ofertas.modalidad`.
MODALIDADES = ("Presencial", "Híbrido", "Remoto", "Extranjero")

#: Valores que admite el CHECK de `ofertas.compatible_200h`.
COMPATIBILIDADES = ("Compatible", "Incompatible", "No verificado")

#: Valores que admite el CHECK de `ofertas.estado`.
ESTADOS = ("Activa", "Caducada", "Posible caducada", "Sin oferta pública")

#: Columnas de texto de `ofertas` que se actualizan al volver a ver la oferta.
#: `visto_primera_vez` no está: es la memoria de la primera vez. `empleador` y
#: `empleador_cita` tampoco: los escribe `opus_auspex.ofertas.empleador`, y una
#: ingesta nueva no puede borrar una extracción que ya se pagó.
COLUMNAS_ACTUALIZABLES = (
    "titulo",
    "pais",
    "ciudad",
    "modalidad",
    "descripcion",
    "retribucion_texto",
    "periodo_incorporacion",
    "duracion_texto",
    "compatible_200h",
    "fecha_publicacion",
    "fecha_limite",
    "estado",
    "fuente",
)

#: Reglas para traducir el dominio de una URL a un nombre legible de fuente.
_DOMINIOS_FUENTE: tuple[tuple[str, str], ...] = (
    ("getmanfred.com", "Manfred"),
    ("tecnoempleo.com", "Tecnoempleo"),
    ("linkedin.com", "LinkedIn (Correo)"),
    ("glassdoor.", "Glassdoor (Correo)"),
    ("indeed.", "Indeed (Correo)"),
    ("arbeitnow.", "Arbeitnow"),
    ("remoteok.com", "RemoteOK"),
    ("remotive.com", "Remotive"),
    ("spanishtoptechcompanies.com", "SpanishTopTech"),
    ("sevillatechpark.es", "Sevilla Tech Park"),
    ("pctcartuja.es", "Sevilla Tech Park"),
    ("aeropolis.es", "Aerópolis"),
    ("jobteaser.com", "JobTeaser"),
    ("greenhouse.io", "Greenhouse (ATS)"),
    ("ashbyhq.com", "Ashby (ATS)"),
    ("myworkdayjobs.com", "Workday (ATS)"),
    ("workday.com", "Workday (ATS)"),
    ("lever.co", "Lever (ATS)"),
    ("smartrecruiters.com", "SmartRecruiters (ATS)"),
    ("teamtailor.com", "Teamtailor (ATS)"),
    ("recruitee.com", "Recruitee (ATS)"),
    ("workable.com", "Workable (ATS)"),
    ("breezy.hr", "Breezy (ATS)"),
    ("jibeapply.com", "Jibe (ATS)"),
)


def deducir_fuente_de_url(url: str | None) -> str | None:
    """Deduce un nombre legible de fuente a partir del dominio de una URL."""
    if not url:
        return None
    try:
        host = (urlsplit(url).hostname or "").lower()
    except Exception:
        return None
    if not host:
        return None
    if host.startswith("www."):
        host = host[4:]
    for patron, etiqueta in _DOMINIOS_FUENTE:
        if patron in host:
            return etiqueta
    return host


class OfertaInvalida(Exception):
    """La oferta no se puede escribir: le falta un dato o trae un valor ilegal."""


@dataclass(frozen=True)
class ResultadoGuardado:
    """Qué escribió `guardar_ofertas`: URLs insertadas, actualizadas y empresas."""

    insertadas: tuple[str, ...] = ()
    actualizadas: tuple[str, ...] = ()
    empresas_creadas: tuple[str, ...] = ()

    @property
    def total(self) -> int:
        """Ofertas escritas (insertadas más actualizadas)."""
        return len(self.insertadas) + len(self.actualizadas)


@dataclass(frozen=True)
class AltaEmpresa:
    """Resultado de dar de alta una empresa objetivo de track B."""

    empresa_id: int
    nombre: str
    creada: bool
    tipo_objetivo: str


def guardar_ofertas(
    ofertas: Sequence[Mapping[str, object]],
    *,
    conexion: sqlite3.Connection,
    ahora: datetime | None = None,
) -> ResultadoGuardado:
    """Escribe las ofertas en la tabla `ofertas` sin duplicar por `url`.

    Cada oferta es un diccionario con la forma que produce
    `opus_auspex.ofertas.ingesta` (las columnas de `ofertas` más `ubicacion`, que no es
    columna y aquí se ignora) y, opcionalmente, `tipo_titulo`, `distancia_min` y
    `publicada_por_agencia`, que las calculan el filtro y la detección de
    agencias. `descripcion` sí es columna desde la migración `004`: es el texto
    del que se extrae el empleador real.

    El `nivel` de la oferta (migración `007`) **no** se recibe en el diccionario:
    se deduce del `titulo` con `opus_auspex.ofertas.filtro.nivel_de_titulo`, la misma
    función que usa el filtro. Así el nivel guardado no puede contradecir al
    título guardado y no hay dos listas de palabras que mantener.

    Si la `url` ya está en la tabla se **actualiza** la fila: `visto_ultima_vez`,
    `estado` y los campos que hayan cambiado. Un campo que llega vacío **no
    borra** lo que ya había: una fuente que no trae salario no debe vaciar el
    salario que la persona pegó a mano. `visto_primera_vez` no se toca nunca.

    Todo va en una transacción: si una oferta es inválida, no se escribe ninguna.
    """
    momento = ahora or ahora_utc()
    visto = marca(momento)
    catalogo_keywords = cargar_keywords()

    insertadas: list[str] = []
    actualizadas: list[str] = []
    creadas: list[str] = []

    with conexion:
        for oferta in ofertas:
            url = _texto(oferta.get("url"))
            titulo = _texto(oferta.get("titulo"))
            if not url:
                raise OfertaInvalida(
                    "Una oferta sin 'url' no se puede guardar: es la clave de la "
                    "tabla y sin ella no hay forma de volver a encontrarla"
                )
            if not titulo:
                raise OfertaInvalida(
                    f"La oferta {url} no trae 'titulo': sin título no hay puesto "
                    "que guardar"
                )

            valores = _valores(oferta, url=url, titulo=titulo)

            fuente = _texto(valores.get("fuente")) or deducir_fuente_de_url(url)
            valores["fuente"] = fuente

            empresa = _texto(oferta.get("empresa")) or EMPRESA_DESCONOCIDA
            if oferta.get("descartada"):
                # Una oferta que el filtro ya descartó no da de alta a su
                # empresa: no es un objetivo de prospección, y darla de alta la
                # mete en la cola de evaluación, donde cuesta ~0,007 EUR por
                # intento y tiene tres. Medido el 2026-11-10: 868 ofertas
                # descartadas dieron de alta 236 empresas, y de ahí salieron
                # `elAbogado` (un directorio de abogados) y `Backmarket` (un
                # marketplace). La oferta se guarda igual, para no volver a
                # clasificarla, pero colgada del nombre genérico.
                empresa = EMPRESA_DESCONOCIDA
            empresa_id, empresa_creada = _asegurar_empresa(
                conexion,
                empresa,
                momento,
                fuente_origen=fuente if empresa != EMPRESA_DESCONOCIDA else None,
            )
            if empresa_creada and empresa != EMPRESA_DESCONOCIDA:
                creadas.append(empresa)

            if _existe(conexion, url):
                _actualizar(conexion, empresa_id, valores, visto)
                fila_actual = conexion.execute(
                    "SELECT id, titulo, descripcion FROM ofertas WHERE url = ?",
                    (url,),
                ).fetchone()
                if fila_actual is not None:
                    actualizar_keywords_oferta(
                        conexion,
                        int(fila_actual["id"]),
                        fila_actual["titulo"],
                        fila_actual["descripcion"],
                        catalogo_keywords,
                    )
                actualizadas.append(url)
            else:
                oferta_id = _insertar(conexion, empresa_id, valores, visto)
                actualizar_keywords_oferta(
                    conexion,
                    oferta_id,
                    str(valores["titulo"]),
                    valores["descripcion"] if isinstance(valores["descripcion"], str) else None,
                    catalogo_keywords,
                )
                insertadas.append(url)

    return ResultadoGuardado(
        insertadas=tuple(insertadas),
        actualizadas=tuple(actualizadas),
        empresas_creadas=tuple(creadas),
    )


def alta_empresa_objetivo(
    nombre: str,
    *,
    conexion: sqlite3.Connection,
    ahora: datetime | None = None,
    fuente_origen: str | None = None,
) -> AltaEmpresa:
    """Da de alta una empresa de track B (prospección) sin oferta (S5).

    Si la empresa ya existe se devuelve **su** fila sin tocar el
    `tipo_objetivo`: una empresa que ya está en track `oferta` no se degrada a
    prospección por pedirla aquí, porque eso cambiaría cómo se evalúa.

    La fila se crea con `descartada = 0` y `tipo_objetivo = 'prospeccion'`: en
    prospección la empresa **no se descarta por no tener oferta** (knowledge/01
    §2.5). El descarte, cuando toca, es una decisión explícita de la persona y
    lleva motivo.
    """
    limpio = _texto(nombre)
    if not limpio:
        raise OfertaInvalida(
            "El nombre de la empresa no puede estar vacío: sin nombre no hay "
            "fila que crear"
        )

    momento = ahora or ahora_utc()
    normalizado = normalizar_nombre(limpio) or limpio.lower()
    fuente_limpia = _texto(fuente_origen) or None

    with conexion:
        fila = conexion.execute(
            "SELECT id, tipo_objetivo, fuente_origen FROM empresas WHERE nombre_normalizado = ?",
            (normalizado,),
        ).fetchone()
        if fila is not None:
            if fuente_limpia and not fila["fuente_origen"]:
                conexion.execute(
                    "UPDATE empresas SET fuente_origen = ? WHERE id = ?",
                    (fuente_limpia, int(fila["id"])),
                )
            return AltaEmpresa(
                empresa_id=int(fila["id"]),
                nombre=limpio,
                creada=False,
                tipo_objetivo=str(fila["tipo_objetivo"]),
            )

        cursor = conexion.execute(
            "INSERT INTO empresas"
            " (nombre, nombre_normalizado, tipo_objetivo, fuente_origen, creada_en)"
            " VALUES (?, ?, 'prospeccion', ?, ?)",
            (limpio, normalizado, fuente_limpia, marca(momento)),
        )

    return AltaEmpresa(
        empresa_id=int(cursor.lastrowid or 0),
        nombre=limpio,
        creada=True,
        tipo_objetivo="prospeccion",
    )


def _valores(
    oferta: Mapping[str, object], *, url: str, titulo: str
) -> dict[str, object]:
    """Valores validados de las columnas de `ofertas` para una oferta.

    Los enums se comprueban aquí y no solo en el CHECK de SQLite para poder dar
    un mensaje que diga qué oferta y qué campo fallan: un CHECK de SQLite dice
    «constraint failed» y no ayuda a arreglar nada.
    """
    valores: dict[str, object] = {"url": url, "titulo": titulo}
    for columna in COLUMNAS_ACTUALIZABLES:
        if columna == "titulo":
            continue
        # Un dato que no existe se guarda como NULL, no como cadena vacía: los
        # CHECK de `ofertas` distinguen `IS NULL` de un valor, y "" no es
        # ninguno de los valores admitidos.
        valores[columna] = _texto(oferta.get(columna)) or None

    _exigir_enum(valores, "modalidad", MODALIDADES, url=url)
    _exigir_enum(valores, "compatible_200h", COMPATIBILIDADES, url=url)
    _exigir_enum(valores, "estado", ESTADOS, url=url)

    tipo_titulo = _texto(oferta.get("tipo_titulo"))
    if tipo_titulo and tipo_titulo not in TIPOS_TITULO:
        raise OfertaInvalida(
            f"La oferta {url} trae tipo_titulo {tipo_titulo!r}; los valores "
            f"admitidos son {list(TIPOS_TITULO)}"
        )
    valores["tipo_titulo"] = tipo_titulo or None

    valores["distancia_min"] = _minutos(oferta.get("distancia_min"), url=url)
    # El nivel (migración `007`) se deduce del **título guardado**, no se acepta
    # de fuera: es la misma función que usa el filtro (`nivel_de_titulo`), así
    # que el nivel de la fila no puede contradecir su propio título. `None` es
    # la respuesta honesta cuando el título no declara nivel.
    valores["nivel"] = nivel_de_titulo(titulo)
    # La marca la calcula `opus_auspex.ofertas.agencia` en el comando `ofertas`, igual
    # que `tipo_titulo` y `distancia_min` los calcula el filtro: aquí solo se
    # escribe, y se comprueba que sea 0 o 1 para poder decir qué oferta falla.
    valores["publicada_por_agencia"] = _bandera(
        oferta.get("publicada_por_agencia"), url=url
    )
    return valores


def _exigir_enum(
    valores: dict[str, object], columna: str, admitidos: Sequence[str], *, url: str
) -> None:
    """Comprueba que el valor esté vacío o en la lista; si no, falla nombrando la oferta."""
    valor = valores.get(columna)
    if valor and valor not in admitidos:
        raise OfertaInvalida(
            f"La oferta {url} trae {columna} {valor!r}; los valores admitidos "
            f"son {list(admitidos)}"
        )


def _minutos(valor: object, *, url: str) -> int | None:
    """Distancia en minutos, o `None` si no hay distancia medida."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise OfertaInvalida(
            f"La oferta {url} trae distancia_min {valor!r}; tiene que ser un "
            "número entero de minutos o quedarse vacío"
        )
    if valor < 0:
        raise OfertaInvalida(
            f"La oferta {url} trae distancia_min {valor}; no puede ser negativa"
        )
    return valor


def _bandera(valor: object, *, url: str) -> int:
    """Marca de 0/1 de la oferta, con 0 cuando no viene.

    Se acepta también un booleano porque la detección devuelve uno; lo que no se
    acepta es cualquier otro número, que el CHECK de SQLite rechazaría con un
    mensaje que no dice qué oferta es.
    """
    if valor is None or valor == "":
        return 0
    if isinstance(valor, bool):
        return 1 if valor else 0
    if isinstance(valor, int) and valor in (0, 1):
        return valor
    raise OfertaInvalida(
        f"La oferta {url} trae publicada_por_agencia {valor!r}; solo admite 0 o 1"
    )


def _existe(conexion: sqlite3.Connection, url: str) -> bool:
    """¿Hay ya una fila con esa `url`? Es UNIQUE, así que como mucho una."""
    fila = conexion.execute("SELECT 1 FROM ofertas WHERE url = ?", (url,)).fetchone()
    return fila is not None


def _insertar(
    conexion: sqlite3.Connection,
    empresa_id: int,
    valores: Mapping[str, object],
    visto: str,
) -> int:
    """Inserta la oferta con la misma marca en `visto_primera_vez` y la última."""
    columnas = [
        "empresa_id",
        *COLUMNAS_ACTUALIZABLES,
        "tipo_titulo",
        "nivel",
        "distancia_min",
        "publicada_por_agencia",
    ]
    cursor = conexion.execute(
        f"INSERT INTO ofertas ({', '.join(columnas)}, url,"
        " visto_primera_vez, visto_ultima_vez)"
        f" VALUES ({', '.join('?' for _ in columnas)}, ?, ?, ?)",
        (
            empresa_id,
            *(valores[columna] for columna in COLUMNAS_ACTUALIZABLES),
            valores["tipo_titulo"],
            valores["nivel"],
            valores["distancia_min"],
            valores["publicada_por_agencia"],
            valores["url"],
            visto,
            visto,
        ),
    )
    return int(cursor.lastrowid or 0)


def _actualizar(
    conexion: sqlite3.Connection,
    empresa_id: int,
    valores: Mapping[str, object],
    visto: str,
) -> None:
    """Actualiza la oferta ya vista sin tocar `visto_primera_vez`.

    Un texto que llega vacío no borra lo que ya había (`COALESCE(NULLIF(...))`):
    una fuente que no trae salario no debe vaciar el salario que se pegó a mano.
    `tipo_titulo`, `nivel`, `distancia_min` y `publicada_por_agencia` sí se
    reescriben con lo que traiga la nueva pasada, porque son el resultado de
    aplicar las reglas a los datos de ahora y no un dato de la fuente.

    `nivel` se escribe **sin** `COALESCE`, al revés que los campos de la fuente:
    el nivel sale del título, así que si el título nuevo ya no dice «junior» el
    nivel viejo es mentira y se borra. Conservarlo sería quedarse con una
    etiqueta que la oferta dejó de merecer.
    """
    asignaciones = ", ".join(
        f"{columna} = COALESCE(NULLIF(?, ''), {columna})"
        for columna in COLUMNAS_ACTUALIZABLES
    )
    conexion.execute(
        f"UPDATE ofertas SET empresa_id = ?, {asignaciones},"
        " tipo_titulo = COALESCE(?, tipo_titulo),"
        " nivel = ?,"
        " distancia_min = COALESCE(?, distancia_min),"
        " publicada_por_agencia = ?,"
        " visto_ultima_vez = ?"
        " WHERE url = ?",
        (
            empresa_id,
            *(valores[columna] for columna in COLUMNAS_ACTUALIZABLES),
            valores["tipo_titulo"],
            valores["nivel"],
            valores["distancia_min"],
            valores["publicada_por_agencia"],
            visto,
            valores["url"],
        ),
    )


def _asegurar_empresa(
    conexion: sqlite3.Connection,
    nombre: str,
    momento: datetime,
    *,
    fuente_origen: str | None = None,
) -> tuple[int, bool]:
    """Id de la empresa, creándola si no existe. Devuelve `(id, creada)`."""
    normalizado = normalizar_nombre(nombre) or nombre.lower()
    fuente_limpia = _texto(fuente_origen) or None

    fila = conexion.execute(
        "SELECT id, fuente_origen FROM empresas WHERE nombre_normalizado = ?",
        (normalizado,),
    ).fetchone()
    if fila is not None:
        if fuente_limpia and not fila["fuente_origen"]:
            conexion.execute(
                "UPDATE empresas SET fuente_origen = ? WHERE id = ?",
                (fuente_limpia, int(fila["id"])),
            )
        return int(fila["id"]), False

    cursor = conexion.execute(
        "INSERT INTO empresas (nombre, nombre_normalizado, fuente_origen, creada_en)"
        " VALUES (?, ?, ?, ?)",
        (nombre, normalizado, fuente_limpia, marca(momento)),
    )
    return int(cursor.lastrowid or 0), True


def _texto(valor: object) -> str:
    """Texto limpio del valor, o cadena vacía si no es texto."""
    return " ".join(valor.split()) if isinstance(valor, str) else ""
