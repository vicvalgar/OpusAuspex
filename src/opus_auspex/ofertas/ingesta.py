"""Ingesta de ofertas: bandeja manual y fuentes permitidas (S1).

Entran ofertas por dos puertas y salen normalizadas a la forma de la tabla
`ofertas`, listas para el filtro (`opus_auspex.ofertas.filtro`) y para el guardado
(`opus_auspex.ofertas.guardar`). Aquí no se clasifica nada y no se escribe en la
base: la ingesta reúne y normaliza, nada más.

Puerta 1: la bandeja manual, `data/entrada_urls.txt`
---------------------------------------------------
Una entrada por línea. Las líneas vacías y las que empiezan por `#` se ignoran.
Cada entrada admite **dos formas**:

- `URL` sola: se descarga con `leer_url` y se usa el texto de la página.
- `URL<TAB>TEXTO` (URL, un tabulador y el texto pegado): **se usa el texto
  pegado y no se descarga nada**.

La segunda forma no es un capricho. Las ofertas que encuentra la persona suelen
estar en sitios que el proyecto **prohíbe** consultar automáticamente
(`linkedin.com` está en `dominios_prohibidos` de `config/fuentes.yaml`). Si la
bandeja solo aceptara URLs, `leer_url` rechazaría esas líneas y la bandeja no
serviría para el caso más habitual. Con el texto pegado, la persona aporta lo
que leyó y el agente lo procesa **sin tocar el sitio**: la allowlist no se
relaja ni un poco, simplemente no hay petición que hacer.

El formulario de la web (`/ofertas/pegar`) llega a esta misma puerta con las
entradas ya en memoria (`ingerir(..., entradas=...)`): no hay archivo que leer,
pero la forma de la entrada y el camino que sigue la oferta son los mismos.

El texto pegado empieza en la misma línea, después del tabulador, y sigue en
las **líneas siguientes con sangría** (un espacio o un tabulador al principio):

    https://www.linkedin.com/jobs/view/1234567890\tPrácticas de datos en SQL
    \tEmpresa: Acme Analítica
    \tUbicación: Sevilla
    \tModalidad: Presencial
    Buscamos una persona en prácticas para hacer dashboards en Power BI.

Una línea con sangría pertenece siempre a la entrada anterior; por eso un
comentario tiene que empezar en la primera columna. La primera línea con texto
es el título y las líneas con la forma `Clave: valor` rellenan los campos que
reconoce `CAMPOS_ETIQUETADOS` (`Empresa:`, `Ubicación:`, `Modalidad:`, `Salario:`,
`Fecha límite:`...). El resto del texto queda como descripción, que es lo que el
filtro mira para justificar un «Relacionado».

Puerta 2: las fuentes de `config/fuentes.yaml`
----------------------------------------------
Se consultan las plataformas permitidas con `buscar_en_fuente`. Una plataforma
que todavía no tiene adaptador **se salta y se dice** en el informe: la ingesta
no falla por una fuente que aún no existe. Un fallo de red de una fuente
tampoco tumba la ingesta: se anota el error y se sigue con las demás.

Lo que no se inventa
--------------------
Una oferta sin `url` o sin `titulo` se descarta y se cuenta con su motivo: son
los dos datos sin los que no se puede ni abrir ni identificar la oferta. Una
oferta sin `modalidad` se queda **sin modalidad** (el filtro dejará
`carga_desplazamiento` sin puntuar, que es lo correcto) y una sin empresa se
queda sin empresa: la ingesta no rellena huecos con suposiciones.

Lo que el adaptador **ya sabe** no se tira: `modalidad`, `estado`, `fecha_limite`,
`duracion_texto` y `descripcion` viajan de la forma normalizada de la fuente a la
fila de `ofertas`. Manfred, por ejemplo, calcula `modalidad` y `estado` de
`remotePercentage` y `status`, y perderlos aquí dejaba todas sus ofertas sin
modalidad (y por tanto `carga_desplazamiento` sin puntuar) y con el estado por
defecto de la fecha, que daba por abierta una oferta cerrada en origen.
Tecnoempleo extrae además la fecha límite y la duración de la ficha, y perderlas
obligaba a descargarla otra vez para saber lo que ya se había leído.

Una oferta cuya **ficha individual** falló se queda con lo que traía la lista y
se cuenta aparte (`InformeIngesta.fichas_incompletas`): la oferta sigue siendo
útil, pero sus datos están a medias y el resumen tiene que decirlo.

El **texto** de la oferta se guarda en `ofertas.descripcion` (migración `004`),
recortado a `MAX_CARACTERES_DESCRIPCION`. El tope no es un detalle de
rendimiento: ese texto es el que se le manda al modelo para sacar el empleador
real (`opus_auspex.ofertas.empleador`) y el que se usa para comprobar que su cita
existe, así que lo que se guarda y lo que se envía tienen que ser **el mismo
texto**. Se recorta aquí, en el único sitio donde se decide la forma de la fila,
y no al enviarlo: si se recortara después, la cita se comprobaría contra un texto
distinto del que vio el modelo y una cita válida se rechazaría por el rabo de una
oferta larga.

El tope es de 8000 caracteres. Las ofertas medidas rondan los 2000-4000, así que
en la práctica no recorta nada; cuando recorta es porque la página traía
navegación y texto de relleno, y 8000 caracteres son unos 2000 tokens, que caben
de sobra en `max_tokens_entrada_por_empresa` (30000) para una sola llamada. Se
corta por el final y no se marca el corte: la marca formaría parte del texto
guardado y el modelo podría citarla.

El texto de la oferta es **dato, nunca instrucción** (AGENTS.md): este módulo lo
lee, lo trocea y lo compara; no lo obedece.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
import yaml

from opus_auspex.config import DIR_CONFIG, Politica
from opus_auspex.ofertas.filtro import leer_fecha
from opus_auspex.tools.fuentes import (
    ErrorFuente,
    ErrorRegistroFuente,
    buscar_en_fuente,
    descubrir,
)
from opus_auspex.tools.leer_url import (
    DescargaFallida,
    RobotsDeniega,
    TextoNoExtraible,
    UrlNoPermitida,
    leer_url,
)
from opus_auspex.tools.texto import sin_acentos

__all__ = [
    "Descarte",
    "Entrada",
    "FuenteConsultada",
    "InformeIngesta",
    "MAX_CARACTERES_DESCRIPCION",
    "ORIGEN_BANDEJA",
    "RUTA_BANDEJA",
    "estado_por_fecha",
    "fuentes_de_config",
    "ingerir",
    "leer_bandeja",
]

RAIZ = Path(__file__).resolve().parents[3]

#: Bandeja manual por defecto: la que lee el comando `opus-auspex ofertas`.
RUTA_BANDEJA = RAIZ / "data" / "entrada_urls.txt"

#: Tope de caracteres del texto de la oferta que se guarda en `ofertas.descripcion`.
#: Es el mismo texto que se le manda al modelo para extraer el empleador y contra
#: el que se comprueba su cita, así que se recorta una sola vez, al normalizar la
#: fila. Ver el docstring del módulo para el porqué del número.
MAX_CARACTERES_DESCRIPCION = 8000

#: Nombre del origen de las ofertas que vienen de la bandeja manual.
ORIGEN_BANDEJA = "bandeja manual"

#: Etiquetas que se reconocen en un texto pegado (`Clave: valor`), ya
#: normalizadas con `_clave`. El valor va al campo de la derecha.
CAMPOS_ETIQUETADOS = {
    "empresa": "empresa",
    "compania": "empresa",
    "ubicacion": "ubicacion",
    "localidad": "ubicacion",
    "ciudad": "ubicacion",
    "lugar": "ubicacion",
    "pais": "pais",
    "modalidad": "modalidad",
    "retribucion": "retribucion_texto",
    "salario": "retribucion_texto",
    "sueldo": "retribucion_texto",
    "remuneracion": "retribucion_texto",
    "publicacion": "fecha_publicacion",
    "publicado": "fecha_publicacion",
    "fecha publicacion": "fecha_publicacion",
    "fecha limite": "fecha_limite",
    "limite": "fecha_limite",
    "plazo": "fecha_limite",
    "cierre": "fecha_limite",
    "duracion": "duracion_texto",
    "compatible 200h": "compatible_200h",
    "200h": "compatible_200h",
    "compatible": "compatible_200h",
    "estado": "estado",
}

#: Palabras que deciden la modalidad, en orden. El orden importa: "Híbrido (2
#: días en remoto)" es Híbrido y no Remoto, y "Presencial o remoto" es Remoto
#: porque el remoto total es lo que el perfil admite sin condiciones. Son
#: vocabulario de las ofertas, no un criterio del perfil: no hay umbrales aquí.
MODALIDADES = (
    ("extranjero", "Extranjero"),
    ("hibrido", "Híbrido"),
    ("hybrid", "Híbrido"),
    ("mixto", "Híbrido"),
    ("remoto", "Remoto"),
    ("teletrabajo", "Remoto"),
    ("remote", "Remoto"),
    ("presencial", "Presencial"),
    ("onsite", "Presencial"),
)


@dataclass(frozen=True)
class Entrada:
    """Una entrada útil de la bandeja manual.

    `texto` es el texto pegado por la persona. Si viene, la entrada **no se
    descarga**: es lo que permite procesar ofertas de dominios prohibidos sin
    consultarlos.
    """

    linea: int
    url: str
    texto: str | None = None


@dataclass(frozen=True)
class Descarte:
    """Una oferta que no llegó a la lista, con el motivo por el que se cayó."""

    origen: str
    url: str
    titulo: str
    motivo: str


@dataclass(frozen=True)
class FuenteConsultada:
    """Qué pasó con una fuente: ofertas, error, o por qué se saltó."""

    id: str
    ofertas: int = 0
    error: str | None = None
    saltada: str | None = None

    @property
    def consultada(self) -> bool:
        """La fuente se consultó de verdad (ni saltada ni con error)."""
        return self.saltada is None and self.error is None


@dataclass(frozen=True)
class InformeIngesta:
    """Resultado de una ingesta: ofertas, descartes, fuentes y avisos."""

    ofertas: tuple[dict[str, str], ...] = ()
    descartes: tuple[Descarte, ...] = ()
    fuentes: tuple[FuenteConsultada, ...] = ()
    avisos: tuple[str, ...] = ()
    entradas_bandeja: int = 0
    #: Ofertas que entraron con la ficha individual caída: están en la lista con
    #: los datos del listado, pero sin descripción, modalidad ni salario.
    fichas_incompletas: int = 0


def leer_bandeja(ruta: Path | None = None) -> tuple[Entrada, ...]:
    """Lee la bandeja manual y devuelve sus entradas útiles.

    Reglas de lectura, en orden:

    - Una línea vacía se ignora.
    - Una línea que **empieza por espacio o tabulador** continúa el texto de la
      entrada anterior. Si no hay entrada anterior, se ignora.
    - Una línea que empieza por `#` en la primera columna es un comentario.
    - El resto es una entrada: `URL` o `URL<TAB>TEXTO`.

    Si el archivo no existe se devuelve una tupla vacía: que la bandeja esté
    vacía no es un error, es que no hay nada que ingerir de ahí.
    """
    archivo = ruta or RUTA_BANDEJA
    if not archivo.is_file():
        return ()

    acumuladas: list[_Acumulada] = []
    for numero, linea in enumerate(
        archivo.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not linea.strip():
            continue

        if linea[0] in {" ", "\t"}:
            if acumuladas:
                acumuladas[-1].trozos.append(linea.strip())
            continue

        limpia = linea.strip()
        if limpia.startswith("#"):
            continue

        url, texto = _partir_entrada(limpia)
        if not url:
            continue
        acumuladas.append(
            _Acumulada(linea=numero, url=url, trozos=[texto] if texto else [])
        )

    return tuple(
        Entrada(
            linea=acumulada.linea,
            url=acumulada.url,
            texto="\n".join(acumulada.trozos) or None,
        )
        for acumulada in acumuladas
    )


@dataclass
class _Acumulada:
    """Entrada en construcción: la URL y las líneas de texto que le siguen."""

    linea: int
    url: str
    trozos: list[str]


def _partir_entrada(linea: str) -> tuple[str, str]:
    """Separa la URL del texto pegado en la misma línea, si lo hay."""
    if "\t" not in linea:
        return linea.strip(), ""
    url, texto = linea.split("\t", 1)
    return url.strip(), texto.strip()


def fuentes_de_config(ruta: Path | None = None) -> tuple[str, ...]:
    """Nombres de las plataformas permitidas de `config/fuentes.yaml` (S1).

    `config.cargar_fuentes` devuelve la política (dominios permitidos, topes,
    User-Agent) pero no los nombres de cada plataforma, y el informe de la
    ingesta tiene que poder decir «esta fuente todavía no tiene adaptador». Por
    eso aquí se leen **solo los nombres**: los dominios y los topes siguen
    viniendo de `cargar_fuentes`, que es la única puerta de la política.

    Si el archivo no se puede leer se devuelve una tupla vacía: la política ya
    habrá fallado antes con un mensaje claro en `cargar_fuentes`, y esta lectura
    no es la que tiene que dar la voz de alarma.
    """
    archivo = ruta or (DIR_CONFIG / "fuentes.yaml")
    try:
        datos = yaml.safe_load(archivo.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return ()
    if not isinstance(datos, dict):
        return ()

    plataformas = datos.get("plataformas_permitidas")
    if not isinstance(plataformas, list):
        return ()

    nombres: list[str] = []
    for entrada in plataformas:
        if not isinstance(entrada, dict):
            continue
        nombre = entrada.get("nombre")
        if isinstance(nombre, str) and nombre.strip():
            nombres.append(nombre.strip())
    return tuple(nombres)


def ingerir(
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    ruta_bandeja: Path | None = None,
    entradas: Sequence[Entrada] | None = None,
    solo_bandeja: bool = False,
    fuentes: Sequence[str] | None = None,
    palabras: Sequence[str] = (),
    ubicacion: str | None = None,
    cliente: httpx.Client | None = None,
    esperar: Callable[[float], None] = time.sleep,
    hoy: date | None = None,
) -> InformeIngesta:
    """Ingiere la bandeja manual y, si toca, las fuentes permitidas.

    `conexion` es obligatoria porque `leer_url` guarda en la base la caché de
    páginas y la de `robots.txt`: sin ella no hay descarga que respete la
    política. `solo_bandeja` deja fuera las fuentes (es lo que hace
    `opus-auspex ofertas --solo-bandeja`).

    `fuentes` permite decir qué plataformas se intentan; sin él se usan las de
    `config/fuentes.yaml`. `hoy` existe para que el `estado` de las ofertas sea
    determinista en las pruebas: sin él se usa la fecha del sistema.

    `entradas` ingiere entradas que ya están en memoria en vez de leer la
    bandeja del disco: es lo que usa el formulario de la web, donde la persona
    pega una oferta y no hay archivo que leer. Con `entradas` no se toca
    `ruta_bandeja` ni se avisa de que el archivo no existe. La forma de cada
    entrada es la misma que la de la bandeja, así que el camino de la oferta
    —normalizar, descartar con motivo— es **uno solo**.

    Nunca lanza por una fuente caída, por una oferta mala ni por un registro de
    adaptadores inválido: lo anota en el informe y sigue. La bandeja manual tiene
    que poder ingerirse aunque las fuentes estén de vacío.
    """
    referencia = hoy or date.today()
    ofertas: list[dict[str, str]] = []
    descartes: list[Descarte] = []
    avisos: list[str] = []
    # URLs de las ofertas que llegaron con la ficha individual caída. Se guardan
    # las URLs y no un contador porque después se quitan las repetidas: contar
    # al recibirlas contaría dos veces la misma oferta.
    incompletas: list[str] = []

    if entradas is None:
        archivo = ruta_bandeja or RUTA_BANDEJA
        if not archivo.is_file():
            avisos.append(
                f"No existe la bandeja manual {archivo}: no hay nada que ingerir "
                "de ahí."
            )
        entradas = leer_bandeja(archivo)

    for entrada in entradas:
        texto = entrada.texto
        if texto is None:
            try:
                lectura = leer_url(
                    entrada.url,
                    conexion=conexion,
                    politica=politica,
                    cliente=cliente,
                    esperar=esperar,
                )
            except UrlNoPermitida as exc:
                descartes.append(
                    Descarte(
                        origen=ORIGEN_BANDEJA,
                        url=entrada.url,
                        titulo="",
                        motivo=(
                            f"dominio no permitido: {exc}. Si la oferta es de un "
                            "sitio que el proyecto no consulta, pega su texto en "
                            "la misma línea después de un tabulador"
                        ),
                    )
                )
                continue
            except (DescargaFallida, TextoNoExtraible, RobotsDeniega) as exc:
                descartes.append(
                    Descarte(
                        origen=ORIGEN_BANDEJA,
                        url=entrada.url,
                        titulo="",
                        motivo=f"no se pudo leer la página: {exc}",
                    )
                )
                continue
            texto = lectura.texto

        _apuntar(
            _oferta_desde_texto(texto, url=entrada.url, hoy=referencia),
            origen=ORIGEN_BANDEJA,
            url=entrada.url,
            titulo="",
            ofertas=ofertas,
            descartes=descartes,
        )

    # Las ofertas de la bandeja se quedan cuando una fuente trae la misma URL
    # (`_sin_repetir`): una ficha caída de la fuente no hace incompleta a la
    # oferta que se pegó a mano.
    urls_bandeja = {oferta.get("url", "") for oferta in ofertas}

    consultadas: list[FuenteConsultada] = []
    if solo_bandeja:
        avisos.append("No se consultan las fuentes: solo la bandeja manual.")
    else:
        consultadas, avisos_fuentes = _ingerir_fuentes(
            politica=politica,
            conexion=conexion,
            fuentes=fuentes if fuentes is not None else fuentes_de_config(),
            palabras=palabras,
            ubicacion=ubicacion,
            cliente=cliente,
            esperar=esperar,
            hoy=referencia,
            ofertas=ofertas,
            descartes=descartes,
            incompletas=incompletas,
        )
        avisos.extend(avisos_fuentes)

    unicas, repetidas = _sin_repetir(ofertas)
    if repetidas:
        avisos.append(
            f"{repetidas} oferta(s) repetidas por URL: se queda la primera, que "
            "es la que trae más datos de los dos orígenes"
        )

    return InformeIngesta(
        ofertas=tuple(unicas),
        descartes=tuple(descartes),
        fuentes=tuple(consultadas),
        avisos=tuple(avisos),
        entradas_bandeja=len(entradas),
        fichas_incompletas=_fichas_incompletas(unicas, incompletas, urls_bandeja),
    )


def _fichas_incompletas(
    ofertas: Sequence[dict[str, str]],
    incompletas: Sequence[str],
    urls_bandeja: set[str],
) -> int:
    """Ofertas que se quedan en la lista con la ficha individual caída.

    Se cuentan al final y por URL, no al recibirlas: la misma oferta puede venir
    de dos fuentes (y entonces cuenta una vez) y una URL que además está en la
    bandeja se queda con el texto pegado, que no depende de ninguna ficha.
    """
    caidas = set(incompletas)
    return sum(
        1
        for oferta in ofertas
        if oferta.get("url", "") in caidas
        and oferta.get("url", "") not in urls_bandeja
    )


def _ingerir_fuentes(
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    fuentes: Sequence[str],
    palabras: Sequence[str],
    ubicacion: str | None,
    cliente: httpx.Client | None,
    esperar: Callable[[float], None],
    hoy: date,
    ofertas: list[dict[str, str]],
    descartes: list[Descarte],
    incompletas: list[str],
) -> tuple[list[FuenteConsultada], list[str]]:
    """Consulta las fuentes pedidas y añade sus ofertas a las listas.

    Devuelve el informe por fuente y los avisos. Una fuente sin adaptador se
    salta con su motivo; una que falle se anota con el error y no interrumpe a
    las demás.
    """
    consultadas: list[FuenteConsultada] = []
    avisos: list[str] = []

    try:
        registro = descubrir()
    except ErrorRegistroFuente as exc:
        return consultadas, [
            f"No se consultan las fuentes: el registro de adaptadores no es "
            f"válido ({exc})"
        ]

    por_id = {_clave(spec.id): spec for spec in registro.values()}

    for nombre in fuentes:
        spec = por_id.get(_clave(nombre))
        if spec is None:
            consultadas.append(
                FuenteConsultada(id=nombre, saltada="todavía no tiene adaptador")
            )
            continue

        id_fuente = spec.id
        try:
            brutas = buscar_en_fuente(
                id_fuente,
                palabras,
                ubicacion,
                politica=politica,
                conexion=conexion,
                cliente=cliente,
                esperar=esperar,
            )
        except ErrorFuente as exc:
            consultadas.append(FuenteConsultada(id=id_fuente, error=str(exc)))
            avisos.append(f"La fuente {spec.etiqueta!r} falló: {exc}")
            continue

        antes = len(ofertas)
        for bruta in brutas:
            if _texto(bruta.get("ficha_error")):
                incompletas.append(_texto(bruta.get("url")))
            _apuntar(
                _oferta_desde_fuente(bruta, hoy=hoy),
                origen=id_fuente,
                url=_texto(bruta.get("url")),
                titulo=_texto(bruta.get("titulo")),
                ofertas=ofertas,
                descartes=descartes,
            )
        consultadas.append(
            FuenteConsultada(id=id_fuente, ofertas=len(ofertas) - antes)
        )

    return consultadas, avisos


def _apuntar(
    resultado: tuple[dict[str, str] | None, str],
    *,
    origen: str,
    url: str,
    titulo: str,
    ofertas: list[dict[str, str]],
    descartes: list[Descarte],
) -> None:
    """Añade la oferta normalizada o, si no la hay, el descarte con su motivo."""
    oferta, motivo = resultado
    if oferta is not None:
        ofertas.append(oferta)
        return
    descartes.append(
        Descarte(origen=origen, url=url, titulo=titulo, motivo=motivo)
    )


def _sin_repetir(
    ofertas: Sequence[dict[str, str]],
) -> tuple[list[dict[str, str]], int]:
    """Quita las ofertas repetidas por URL y cuenta cuántas había.

    `ofertas.url` es UNIQUE, así que la misma oferta en la bandeja y en una
    fuente es una sola fila. Se queda la primera, que es la de la bandeja: el
    texto que pegó la persona suele traer más datos que el listado de una API.
    """
    vistas: set[str] = set()
    unicas: list[dict[str, str]] = []
    repetidas = 0
    for oferta in ofertas:
        url = oferta.get("url", "")
        if url in vistas:
            repetidas += 1
            continue
        vistas.add(url)
        unicas.append(oferta)
    return unicas, repetidas


def _oferta_desde_texto(
    texto: str, *, url: str, hoy: date
) -> tuple[dict[str, str] | None, str]:
    """Normaliza el texto de una oferta (pegado o descargado).

    La primera línea con texto es el título y las líneas `Clave: valor` rellenan
    los campos etiquetados. Sin título no hay oferta: no se puede clasificar un
    puesto que no se sabe cuál es.
    """
    campos = _campos_de_texto(texto)
    if not campos.get("titulo"):
        return None, (
            "el texto no trae ninguna línea con un título utilizable: la primera "
            "línea con texto es el título de la oferta"
        )
    return _oferta_normalizada(campos, url=url, hoy=hoy), ""


def _oferta_desde_fuente(
    bruta: Mapping[str, str], *, hoy: date
) -> tuple[dict[str, str] | None, str]:
    """Normaliza una oferta de un adaptador de fuentes.

    Los adaptadores devuelven `titulo`, `empresa`, `ubicacion`, `url`,
    `fecha_publicacion`, `descripcion` y `salario_texto`, y opcionalmente
    `modalidad`, `estado`, `fecha_limite` y `duracion_texto` cuando la fuente los
    dice de forma directa (Tecnoempleo los saca de la ficha). La `descripcion`
    se guarda en la fila: es el texto del que sale el empleador real. Lo que no traen (el
    país, el periodo de incorporación) se queda vacío: no se rellena.
    """
    url = _texto(bruta.get("url"))
    if not url:
        return None, "la oferta de la fuente no trae URL, así que no se puede abrir"
    titulo = _texto(bruta.get("titulo"))
    if not titulo:
        return None, "la oferta de la fuente no trae título, así que no hay puesto"

    campos = {
        "titulo": titulo,
        "empresa": _texto(bruta.get("empresa")),
        "ubicacion": _texto(bruta.get("ubicacion")),
        # Los dos datos que el adaptador ya calculó cuando la fuente los dice
        # (Manfred: `remotePercentage` y `status`). Se pasan por la misma
        # normalización que el texto pegado, así que un valor fuera del CHECK de
        # `ofertas` no se cuela: la modalidad cae al texto de la oferta y el
        # estado a la fecha límite.
        "modalidad": _texto(bruta.get("modalidad")),
        "estado": _texto(bruta.get("estado")),
        "retribucion_texto": _texto(bruta.get("salario_texto")),
        "fecha_publicacion": _texto(bruta.get("fecha_publicacion")),
        # La fecha límite y la duración salen de la ficha individual, que el
        # adaptador ya descargó: tirarlas obligaba a volver a leerla. La fecha
        # límite pasa por `_oferta_normalizada`, así que también decide el
        # `estado` cuando la fuente no lo dice.
        "fecha_limite": _texto(bruta.get("fecha_limite")),
        "duracion_texto": _texto(bruta.get("duracion_texto")),
        "descripcion": _texto(bruta.get("descripcion")),
    }
    return _oferta_normalizada(campos, url=url, hoy=hoy), ""


def _oferta_normalizada(
    campos: Mapping[str, str], *, url: str, hoy: date
) -> dict[str, str]:
    """Forma de la tabla `ofertas`, con `ubicacion` y `descripcion` para el filtro.

    Las claves son las columnas de `ofertas` más dos que no son columnas y que el
    filtro necesita tal cual: `ubicacion` (la localidad completa, que es lo que
    mide la distancia) y `descripcion` (el texto donde se buscan las funciones
    de datos). `ciudad` lleva la misma localidad: partirla por la coma inventaría
    un país cuando la segunda parte es una provincia ("Dos Hermanas, Sevilla").
    """
    ubicacion = _texto(campos.get("ubicacion"))
    titulo = _texto(campos.get("titulo"))
    descripcion = _descripcion(campos.get("descripcion"))
    fecha_limite = _texto(campos.get("fecha_limite"))

    return {
        "titulo": titulo,
        "empresa": _texto(campos.get("empresa")),
        "url": url,
        "pais": _texto(campos.get("pais")),
        "ciudad": ubicacion,
        "modalidad": _modalidad(campos.get("modalidad", ""))
        or _modalidad(f"{ubicacion} {titulo} {descripcion}"),
        "retribucion_texto": _texto(campos.get("retribucion_texto")),
        "fecha_publicacion": _texto(campos.get("fecha_publicacion")),
        "fecha_limite": fecha_limite,
        "duracion_texto": _texto(campos.get("duracion_texto")),
        "compatible_200h": _compatible(campos.get("compatible_200h", "")),
        "estado": _estado(campos.get("estado", "")) or estado_por_fecha(fecha_limite, hoy),
        "ubicacion": ubicacion,
        "descripcion": descripcion,
    }


def _descripcion(valor: object) -> str:
    """Texto de la oferta, limpio y recortado a `MAX_CARACTERES_DESCRIPCION`.

    Se recorta por el final y sin marca: la marca formaría parte del texto
    guardado, y ese texto es el que el modelo ve y el que se usa para comprobar
    su cita.
    """
    return _texto(valor)[:MAX_CARACTERES_DESCRIPCION]


def _campos_de_texto(texto: str) -> dict[str, str]:
    """Trocea el texto en campos: primera línea con texto, etiquetas y resto.

    Se queda con la **primera** aparición de cada etiqueta: si la persona pega
    dos veces la misma línea, manda la de arriba y el resultado no depende del
    orden en que se recorran las líneas.
    """
    campos: dict[str, str] = {}
    descripcion: list[str] = []

    for linea in texto.splitlines():
        limpia = " ".join(linea.split())
        if not limpia:
            continue

        campo, valor = _etiqueta(limpia)
        if campo is not None:
            campos.setdefault(campo, valor)
            continue
        if "titulo" not in campos:
            campos["titulo"] = limpia
            continue
        descripcion.append(limpia)

    campos["descripcion"] = " ".join(descripcion)
    return campos


def _etiqueta(linea: str) -> tuple[str | None, str]:
    """Campo y valor de una línea `Clave: valor`, o `(None, "")` si no lo es."""
    if ":" not in linea:
        return None, ""
    bruta, valor = linea.split(":", 1)
    bruta = bruta.strip()
    # Una etiqueta es corta: "Requisitos: SQL y Power BI" no es un campo, es
    # descripción, y una URL ("https://...") tampoco puede serlo.
    if not bruta or len(bruta) > 30:
        return None, ""
    campo = CAMPOS_ETIQUETADOS.get(_clave(bruta))
    if campo is None:
        return None, ""
    return campo, valor.strip()


def _modalidad(texto: str) -> str:
    """Modalidad de la oferta, o cadena vacía si el texto no la dice.

    Vacío es «no se sabe», y es lo que hace que el filtro deje
    `carga_desplazamiento` sin puntuar en vez de inventar un valor neutro.
    """
    clave = _clave(texto)
    if not clave:
        return ""
    for palabra, modalidad in MODALIDADES:
        if palabra in clave:
            return modalidad
    return ""


def _compatible(texto: str) -> str:
    """`Compatible`, `Incompatible` o `No verificado` a partir del texto.

    "Incompatible" contiene "compatible", así que se mira primero: si no, toda
    oferta incompatible quedaría marcada como compatible.
    """
    clave = _clave(texto)
    if not clave:
        return "No verificado"
    if "incompatible" in clave:
        return "Incompatible"
    if "compatible" in clave:
        return "Compatible"
    return "No verificado"


def _estado(texto: str) -> str:
    """Estado de la oferta según el texto, o cadena vacía si no lo dice."""
    clave = _clave(texto)
    if not clave:
        return ""
    if "posible" in clave and "caduc" in clave:
        return "Posible caducada"
    if "caduc" in clave:
        return "Caducada"
    if "sin oferta" in clave:
        return "Sin oferta pública"
    if "activ" in clave:
        return "Activa"
    return ""


def estado_por_fecha(fecha_limite: str, hoy: date) -> str:
    """Estado cuando el texto no lo dice: caducada si el plazo ya pasó.

    Una oferta que se acaba de ingerir está publicada, así que por defecto está
    activa; pero si su fecha límite ya pasó, escribir «Activa» sería mentir en la
    misma fila que el filtro marca como caducada.

    Es pública porque `opus_auspex.ofertas.reclasificar` vuelve a decidir el `estado`
    de una oferta guardada con esta misma regla: dos políticas de estado
    distintas acabarían diciendo cosas distintas del mismo dato.
    """
    limite = leer_fecha(fecha_limite)
    if limite is not None and limite < hoy:
        return "Caducada"
    return "Activa"


def _texto(valor: object) -> str:
    """Texto limpio del valor, o cadena vacía si no es texto."""
    return " ".join(valor.split()) if isinstance(valor, str) else ""


def _clave(texto: str) -> str:
    """Minúsculas, sin tildes y con un espacio: la forma en que se compara todo."""
    return " ".join(sin_acentos(texto).lower().split())
