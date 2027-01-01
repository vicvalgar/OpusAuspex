"""Lectura del ranking desde `v_resumen`, filtros de la URL y formato de celdas.

Todo lo que la plantilla pinta sale de aquí ya resuelto: la plantilla no calcula
nada. Así el formato de la nota, el color de la banda y el texto del track se
prueban sin abrir un navegador.

Los datos salen de `v_resumen` (migración 003), que ya trae la última evaluación
de cada empresa, su mejor oferta y su candidatura. El único dato que la vista no
expone es la ficha completa, y el CSV la necesita: se une por `evaluacion_id`
para no repetir en Python la regla de "última evaluación".

De esa misma ficha sale `justificacion_nota`, que el ranking enseña recortada
bajo el nombre de la empresa (S18). El porqué de la nota tiene que ser el de la
evaluación que `v_resumen` ya eligió, no el de una segunda regla de «última» que
podría señalar otra: por eso se lee de esta unión y no de una consulta aparte.

La marca de **publicada por una agencia** (migración `005`) tampoco la expone la
vista, y se une por `oferta_id`: la regla de "mejor oferta" se queda donde está,
en `v_resumen`, y aquí solo se lee la marca de esa misma oferta. En una oferta de
agencia el empleador no está en los datos, y el ranking lo dice en su columna en
vez de dejar creer que la empresa que publica es la que contrata.

El orden no se reimplementa: se delega en `ordenar_evaluaciones`, que es la
función que `docs/04_PLAN_POR_FASES.md` reserva para el ranking. Su regla es nota
descendente con un margen de empate (`puntuacion.desempate_margen`, 0,3 hoy) y,
dentro del empate, gana la mayor cobertura. Un orden estrictamente numérico
pondría por delante una nota alta apoyada en dos datos sobre una nota casi igual
respaldada por todos, que es justo lo que el proyecto decidió no hacer.

**El filtro por ubicación mira todas las ofertas de la empresa.** `v_resumen`
solo expone la ciudad de la mejor oferta, y la persona quiere ver las ofertas de
fuera de España sin descartarlas (S10): una empresa con una oferta en Sevilla y
otra en «United States» tiene que salir al buscar cualquiera de las dos. Por eso
las ciudades se leen aparte, en `_ciudades_por_empresa`, en vez de repetir en
Python la regla de «mejor oferta». Las equivalencias entre lo que se escribe y
lo que dice el dato («usa» → «United States») son configuración
(`filtros.alias_de_ubicacion`), no código.

**Por defecto el ranking esconde las empresas sin evaluar.** La ingesta crea una
fila en `empresas` por cada nombre que aparece en una oferta, y `v_resumen` hace
`LEFT JOIN` desde `empresas`: en la base real eso son 653 filas de las que 643
no tienen nota. Una lista así no es un ranking, es un volcado. Las pendientes
siguen accesibles con `sin_evaluar=1`, porque son la cola de trabajo real, y la
cabecera dice cuántas quedan fuera para que nadie crea que su lista está
completa.
"""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any

from ..agente.puntuacion import Evaluacion, ordenar_evaluaciones
from ..config import AliasDeUbicacion
from ..datos.db import firma_db
from ..ofertas.keywords import MatchCV, match_cv_de_ofertas
from ..ofertas.limpieza import es_oferta_reciente

#: Valores que se aceptan como «sí» en un parámetro booleano de la URL.
VERDADEROS = ("1", "true", "si", "sí", "yes", "on")

#: Valor que `docs/02_ESQUEMA_DATOS.md` manda escribir cuando no hay dato.
NO_VERIFICADO = "No verificado"

#: Valor de `titulo_puesto` en track B: no hay oferta que evaluar.
NO_APLICA = "No aplica"

#: Caracteres que se ven de `justificacion_nota` en el ranking (S18). Cabe en
#: las dos líneas que la celda de empresa permite sin estirar la fila.
LARGO_JUSTIFICACION = 180

#: Marca de que el texto sigue. Es una elipsis y no tres puntos: es un solo
#: carácter, así que no se parte entre líneas ni se cuenta como tres.
ELIPSIS = "…"

#: Valores canónicos de `banda` (los mismos de `config/criterios.yaml`).
BANDAS = ("Prioridad alta", "Candidatar", "Reserva", "Descartar", "Excluida")

#: Valores canónicos de `tipo_objetivo`.
TRACKS = ("oferta", "prospeccion")

#: Valores canónicos de `modalidad`.
MODALIDADES = ("Presencial", "Híbrido", "Remoto", "Extranjero")

#: Clase CSS de cada banda. El color va en el CSS, no en el HTML: así el color
#: de banda se cambia en un sitio y siempre acompaña al texto de la banda.
CLASES_BANDA = {
    "Prioridad alta": "banda-prioridad-alta",
    "Candidatar": "banda-candidatar",
    "Reserva": "banda-reserva",
    "Descartar": "banda-descartar",
    "Excluida": "banda-excluida",
}

#: Clase CSS de una fila sin banda. La pastilla cae a `--tinta-suave`, que es
#: lo que ya hacía la tabla cuando una fila no tenía banda.
CLASE_SIN_BANDA = "banda-sin-color"

#: Nombre del grupo que recoge las filas sin banda: las que aún no se han
#: evaluado. No es una banda de decisión, es la cola de trabajo.
SIN_EVALUAR = "Sin evaluar"

#: Texto de la etiqueta del **nivel** de la oferta (migración `007`, S2).
#: Inicial mayúscula y nada más: `docs/06_DISENO_UI.md` prohíbe las mayúsculas
#: sostenidas en las etiquetas, y un emoji no es texto. Los valores canónicos
#: son los de `workia.ofertas.filtro.NIVELES`; un nivel que no esté aquí no
#: pinta etiqueta, porque la plantilla no inventa texto.
ETIQUETAS_NIVEL = {
    "junior": "Junior",
    "becario": "Becario",
    "practicas": "Prácticas",
    "trainee": "Trainee",
}

#: Valor del filtro de nivel en la URL para agrupar los cuatro niveles de entrada.
NIVEL_ENTRADA = "entrada"

#: Valor del filtro de nivel en la URL para filtrar solo prácticas, becas y trainee.
NIVEL_PRACTICAS = "practicas"

#: Niveles que cuentan como prácticas/beca/trainee (excluye `junior`).
NIVELES_PRACTICAS = ("becario", "practicas", "trainee")

#: Valores admitidos en el filtro de nivel de la URL.
NIVELES_FILTRO = (NIVEL_ENTRADA, NIVEL_PRACTICAS)


def clase_de_banda(banda: str | None) -> str:
    """Clase CSS de una banda. Una banda desconocida no se colorea a ciegas."""
    return CLASES_BANDA.get(banda or "", CLASE_SIN_BANDA)


#: Campos de la ficha que el CSV necesita y que `v_resumen` no expone.
CAMPOS_FICHA = (
    "n_empleados",
    "sede_local",
    "modalidad",
    "distancia_min_coche",
    "madurez_datos",
    "practicas_programa",
    "titulo_puesto",
)

#: Ciudades de **todas** las ofertas de cada empresa, para el filtro por
#: ubicación (S11). `v_resumen` solo trae la de la mejor oferta y el filtro tiene
#: que encontrar la empresa por cualquiera de las suyas.
SQL_CIUDADES = """
SELECT empresa_id, ciudad
FROM ofertas
WHERE ciudad IS NOT NULL AND TRIM(ciudad) <> ''
"""

_SQL_RANKING_COMUN = """
  v.*,
  o.publicada_por_agencia AS oferta_publicada_por_agencia,
  o.visto_primera_vez AS oferta_visto_primera_vez,
  COALESCE(o.archivada, 0) AS oferta_archivada
"""

_SQL_RANKING_JOINS = """
FROM v_resumen AS v
LEFT JOIN evaluaciones AS e
  ON e.id = v.evaluacion_id
LEFT JOIN ofertas AS o
  ON o.id = v.oferta_id
"""

SQL_RANKING = f"""
SELECT
  {_SQL_RANKING_COMUN},
  e.ficha_json AS ficha_json
{_SQL_RANKING_JOINS}
"""

SQL_RANKING_LIGERO = f"""
SELECT
  {_SQL_RANKING_COMUN},
  json_extract(e.ficha_json, '$.justificacion_nota') AS justificacion_json,
  json_extract(e.ficha_json, '$.datos.modalidad.valor') AS ficha_modalidad,
  COALESCE(
    json_extract(e.ficha_json, '$.datos.distancia_min_coche.valor'),
    json_extract(e.ficha_json, '$.datos.distancia_min_origen.valor')
  ) AS ficha_distancia
{_SQL_RANKING_JOINS}
"""


def _normalizar(texto: str) -> str:
    """Minúsculas y sin tildes, para buscar como escribe una persona."""
    descompuesto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in descompuesto if not unicodedata.combining(c)).casefold()


def ficha_de(texto: str | None) -> dict[str, Any]:
    """Ficha de la evaluación como diccionario. Un JSON roto no tumba la web."""
    if not texto:
        return {}
    try:
        datos = json.loads(texto)
    except json.JSONDecodeError:
        return {}
    return datos if isinstance(datos, dict) else {}


def justificacion_de(ficha: Mapping[str, Any]) -> str | None:
    """`justificacion_nota` de la ficha, limpia, o `None` si no dice nada.

    Es el mismo campo y la misma forma que lee la vista de detalle
    (`detalle.py`), para no tener dos nociones de «por qué tiene esta nota».
    Los saltos de línea se convierten en espacios porque el HTML los colapsa
    igual al pintar: así el recorte cuenta los caracteres que se ven de verdad.
    """
    valor = ficha.get("justificacion_nota")
    if not isinstance(valor, str):
        return None
    limpio = " ".join(valor.split())
    return limpio or None


def recortar(texto: str, largo: int = LARGO_JUSTIFICACION) -> str:
    """Recorta a `largo` caracteres contando la elipsis, y la añade si corta.

    Se recorta aquí y no solo con CSS porque el `title` lleva el texto completo:
    lo que se ve y lo que se lee al pasar el ratón son dos cosas distintas y
    ninguna depende de que el navegador aplique el estilo.
    """
    if len(texto) <= largo:
        return texto
    return texto[: largo - 1].rstrip() + ELIPSIS


def dato_de_ficha(ficha: Mapping[str, Any], campo: str) -> Mapping[str, Any]:
    """Un campo de la ficha, con su `valor`, `tipo`, `confianza` y `fuentes`.

    La ficha que guarda `guardar_evaluacion` lleva los 8 campos dentro de
    `datos`, que es la forma del schema v2. Se acepta también la forma plana
    (`ficha[campo]`), que es la de los datos de ejemplo antiguos y la de las
    pruebas de la Fase 5a: leer solo una de las dos formas deja la ficha real
    en «No verificado» sin que nadie se entere.
    """
    anidados = ficha.get("datos")
    plano: Mapping[str, Any] = anidados if isinstance(anidados, Mapping) else ficha
    dato = plano.get(campo)
    return dato if isinstance(dato, Mapping) else {}


@dataclass(frozen=True)
class FilaRanking:
    """Una fila del ranking: la empresa, su última evaluación y su mejor oferta."""

    empresa_id: int
    empresa: str
    sector: str | None
    subsector: str | None
    tipo_objetivo: str
    nota_encaje: float | None
    cobertura: float | None
    confianza_global: str | None
    banda: str | None
    excluida: bool
    num_ofertas: int
    num_ofertas_activas: int
    oferta_titulo: str | None
    #: Nivel deducido del título (migración `007`): `junior`, `becario`,
    #: `practicas`, `trainee` o `None` cuando el título no lo dice.
    oferta_nivel: str | None
    oferta_url: str | None
    oferta_estado: str | None
    oferta_modalidad: str | None
    oferta_distancia_min: int | None
    oferta_fecha_limite: str | None
    version_criterios: int | None
    #: La mejor oferta la publica una agencia de selección (migración `005`).
    #: No cambia la nota: el puesto y el lugar son reales. Solo avisa de que el
    #: empleador no está en los datos, para no confundir quien publica con
    #: quien contrata.
    oferta_publicada_por_agencia: bool = False
    #: Decisiones de la persona (Fase 5c). Viven en `empresas` y ninguna
    #: evaluación las sobrescribe, así que el ranking las muestra tal cual.
    favorita: bool = False
    descartada: bool = False
    motivo_descarte: str | None = None
    #: Ciudades de todas sus ofertas, tal como están guardadas. Es lo que mira
    #: el filtro por ubicación: no solo la ciudad de la mejor oferta.
    ciudades: tuple[str, ...] = ()
    #: `justificacion_nota` de su última evaluación (S18): por qué tiene esa
    #: nota. Sale de la misma ficha que `v_resumen` ya elige, no de una segunda
    #: regla de «última».
    justificacion: str | None = None
    ficha: Mapping[str, Any] = field(default_factory=dict)
    oferta_fecha_publicacion: str | None = None
    oferta_visto_primera_vez: str | None = None
    oferta_archivada: bool = False
    oferta_id: int | None = None
    match_cv: MatchCV | None = None

    def es_reciente(self, *, dias: int = 14, hoy: date | None = None) -> bool:
        """¿Tiene mejor oferta activa, no archivada y de los últimos `dias` días?"""
        if self.oferta_archivada or self.oferta_estado != "Activa":
            return False
        return es_oferta_reciente(
            self.oferta_fecha_publicacion,
            self.oferta_visto_primera_vez,
            dias=dias,
            hoy=hoy,
        )

    # --- Valores de la ficha -------------------------------------------------

    def valor_ficha(self, campo: str) -> str | None:
        """Valor de un campo de la ficha, o `None` si no está verificado.

        Se lee `valor` y nada más: `tipo` y `confianza` son de la vista de
        detalle (Fase 5b). Un dato `no_verificado` nunca llega aquí con valor,
        porque el schema obliga a escribir "No verificado" y sin fuentes.
        """
        dato = dato_de_ficha(self.ficha, campo)
        valor = dato.get("valor")
        if valor is None or valor == NO_VERIFICADO:
            return None
        return str(valor)

    # --- Texto de las celdas -------------------------------------------------

    @property
    def nota_texto(self) -> str:
        """Nota con dos decimales y coma, como se lee en español."""
        if self.nota_encaje is None:
            return NO_VERIFICADO
        return f"{self.nota_encaje:.2f}".replace(".", ",")

    @property
    def iniciales(self) -> str:
        """Dos letras para el monograma de la fila.

        Dos palabras dan sus iniciales ("Norvia Datos" -> "ND") y una sola da
        sus dos primeras letras ("Tecnoguadal" -> "TE"). Es decorativo: el
        nombre completo va al lado, así que la plantilla lo oculta a los
        lectores de pantalla.
        """
        palabras = [palabra for palabra in self.empresa.split() if palabra]
        if not palabras:
            return "?"
        if len(palabras) >= 2:
            return (palabras[0][0] + palabras[1][0]).upper()
        return palabras[0][:2].upper()

    @property
    def cobertura_porcentaje(self) -> int | None:
        """Cobertura en porcentaje entero (0-100), o `None` si no hay nota."""
        if self.cobertura is None:
            return None
        return round(self.cobertura * 100)

    @property
    def cobertura_texto(self) -> str:
        """Cobertura en porcentaje entero, o "No verificado" si no hay nota."""
        porcentaje = self.cobertura_porcentaje
        if porcentaje is None:
            return NO_VERIFICADO
        return f"{porcentaje} %"

    @property
    def nivel_texto(self) -> str | None:
        """Texto de la etiqueta del nivel, o `None` si la oferta no declara nivel.

        Va al lado del título de la oferta y no es una banda: el nivel no es una
        decisión del proyecto, es un dato del puesto. Por eso la plantilla lo
        pinta con la etiqueta neutra y no con la pastilla de banda.
        """
        return ETIQUETAS_NIVEL.get(self.oferta_nivel or "")

    @property
    def sector_texto(self) -> str:
        """`Sector / Subsector` cuando hay subsector, como pide `docs/02`."""
        if self.sector and self.subsector:
            return f"{self.sector} / {self.subsector}"
        return self.sector or NO_VERIFICADO

    @property
    def banda_clase(self) -> str:
        """Clase CSS de la banda. Una banda desconocida no se colorea a ciegas."""
        return clase_de_banda(self.banda)

    @property
    def track_texto(self) -> str:
        """Nombre que entiende la persona, no el valor de la base."""
        return "Prospección" if self.tipo_objetivo == "prospeccion" else "Oferta"

    @property
    def agencia_texto(self) -> str:
        """Marca de agencia con el nombre del anunciante, o vacío si no lo es.

        El anunciante es la propia empresa de la fila (`ofertas.empresa_id`):
        por eso aquí basta el nombre que ya se está pintando al lado.
        """
        return f"Agencia: {self.empresa}" if self.oferta_publicada_por_agencia else ""

    @property
    def justificacion_texto(self) -> str | None:
        """Justificación recortada para la celda de empresa, o `None`.

        `None` y no cadena vacía: la plantilla no pinta un `span` vacío ni un
        separador suelto cuando la empresa no tiene nada que explicar.
        """
        if self.justificacion is None:
            return None
        return recortar(self.justificacion)

    @property
    def modalidad(self) -> str | None:
        """Modalidad del puesto: la de la ficha y, si falta, la de la oferta."""
        return self.valor_ficha("modalidad") or self.oferta_modalidad

    @property
    def distancia_min(self) -> int | None:
        """Distancia en coche: la de la ficha y, si falta, la de la oferta."""
        valor = (
            self.valor_ficha("distancia_min_origen")
            or self.valor_ficha("distancia_min_coche")
            or self.valor_ficha("distancia_min_coche_espartinas")
        )
        if valor is not None:
            try:
                return int(float(valor))
            except ValueError:
                return None
        return self.oferta_distancia_min

    def evaluacion(self) -> Evaluacion:
        """La fila como `Evaluacion`, para ordenarla con la función del proyecto.

        `v_resumen` guarda exactamente los cinco campos que `Evaluacion` necesita
        para ordenar; el detalle por criterio es de la Fase 5b y aquí no se usa.
        """
        return Evaluacion(
            nota_encaje=float(self.nota_encaje or 0.0),
            cobertura=float(self.cobertura or 0.0),
            confianza_global=self.confianza_global or "",
            banda=self.banda or "",
            excluida=self.excluida,
        )


def _ciudades_por_empresa(
    conexion: sqlite3.Connection,
) -> dict[int, tuple[str, ...]]:
    """Ciudades de todas las ofertas, agrupadas por empresa.

    Una sola consulta para todo el ranking: pedir las ciudades empresa a empresa
    sería una consulta por fila y la vista ya lee la base entera de una vez.
    """
    ciudades: dict[int, list[str]] = {}
    for fila in conexion.execute(SQL_CIUDADES):
        ciudades.setdefault(int(fila["empresa_id"]), []).append(str(fila["ciudad"]))
    return {empresa_id: tuple(vistas) for empresa_id, vistas in ciudades.items()}


def _fila_de_resumen(
    fila: sqlite3.Row,
    ciudades: Mapping[int, tuple[str, ...]],
    matches_cv: Mapping[int, MatchCV] | None = None,
    *,
    incluir_ficha: bool = True,
) -> FilaRanking:
    """Una fila de `SQL_RANKING` como `FilaRanking`."""
    if incluir_ficha:
        ficha = ficha_de(fila["ficha_json"])
        justificacion = justificacion_de(ficha)
    else:
        datos_minimos: dict[str, Any] = {}
        mod = fila["ficha_modalidad"]
        if mod is not None:
            datos_minimos["modalidad"] = {"valor": mod}
        dist = fila["ficha_distancia"]
        if dist is not None:
            datos_minimos["distancia_min_coche"] = {"valor": dist}
        ficha = {"datos": datos_minimos} if datos_minimos else {}
        just_raw = fila["justificacion_json"]
        justificacion = (
            " ".join(just_raw.split())
            if isinstance(just_raw, str) and just_raw.strip()
            else None
        )
    oferta_id = int(fila["oferta_id"]) if fila["oferta_id"] is not None else None
    match_cv = (matches_cv or {}).get(oferta_id) if oferta_id is not None else None
    return FilaRanking(
        empresa_id=int(fila["empresa_id"]),
        empresa=str(fila["empresa"]),
        sector=fila["sector"],
        subsector=fila["subsector"],
        tipo_objetivo=str(fila["tipo_objetivo"]),
        nota_encaje=fila["nota_encaje"],
        cobertura=fila["cobertura"],
        confianza_global=fila["confianza_global"],
        banda=fila["banda"],
        excluida=bool(fila["excluida"]),
        num_ofertas=int(fila["num_ofertas"] or 0),
        num_ofertas_activas=int(fila["num_ofertas_activas"] or 0),
        oferta_titulo=fila["oferta_titulo"],
        oferta_nivel=fila["oferta_nivel"],
        oferta_url=fila["oferta_url"],
        oferta_estado=fila["oferta_estado"],
        oferta_modalidad=fila["oferta_modalidad"],
        oferta_distancia_min=fila["oferta_distancia_min"],
        oferta_fecha_limite=fila["oferta_fecha_limite"],
        version_criterios=fila["version_criterios"],
        oferta_publicada_por_agencia=bool(fila["oferta_publicada_por_agencia"]),
        favorita=bool(fila["favorita"]),
        descartada=bool(fila["descartada"]),
        motivo_descarte=fila["motivo_descarte"],
        ciudades=ciudades.get(int(fila["empresa_id"]), ()),
        justificacion=justificacion,
        ficha=ficha,
        oferta_fecha_publicacion=fila["oferta_fecha_publicacion"],
        oferta_visto_primera_vez=fila["oferta_visto_primera_vez"],
        oferta_archivada=bool(fila["oferta_archivada"]),
        oferta_id=oferta_id,
        match_cv=match_cv,
    )


_RANKING_CACHE: dict[tuple[object, ...], list[FilaRanking]] = {}
_RANKING_CACHE_MAX = 8


def leer_ranking(
    conexion: sqlite3.Connection,
    *,
    margen: float | None = None,
    incluir_ficha: bool = True,
) -> list[FilaRanking]:
    """Lee el ranking completo de `v_resumen` y lo devuelve ya ordenado."""
    firma = firma_db(conexion)
    clave_cache: tuple[object, ...] | None = (
        (firma, margen, incluir_ficha) if firma is not None else None
    )
    if clave_cache is not None:
        hit = _RANKING_CACHE.get(clave_cache)
        if hit is not None:
            return list(hit)

    ciudades = _ciudades_por_empresa(conexion)
    sql = SQL_RANKING if incluir_ficha else SQL_RANKING_LIGERO
    crudas = conexion.execute(sql).fetchall()
    oferta_ids = [int(f["oferta_id"]) for f in crudas if f["oferta_id"] is not None]
    try:
        matches_cv = match_cv_de_ofertas(conexion, oferta_ids)
    except Exception:
        matches_cv = {}
    filas = [
        _fila_de_resumen(fila, ciudades, matches_cv, incluir_ficha=incluir_ficha)
        for fila in crudas
    ]
    ordenadas = ordenar(filas, margen=margen)
    if clave_cache is not None:
        if len(_RANKING_CACHE) >= _RANKING_CACHE_MAX:
            _RANKING_CACHE.clear()
        _RANKING_CACHE[clave_cache] = list(ordenadas)
    return ordenadas


def ordenar(filas: Sequence[FilaRanking], *, margen: float | None = None) -> list[FilaRanking]:
    """Ordena con `ordenar_evaluaciones` y deja al final las que no tienen nota.

    `ordenar_evaluaciones` trabaja sobre `Evaluacion`, no sobre filas, así que se
    construye una por fila y se recupera la fila original por identidad del
    objeto. Es el pegamento mínimo para no duplicar la regla de desempate.
    """
    con_nota = [fila for fila in filas if fila.nota_encaje is not None]
    sin_nota = sorted(
        (fila for fila in filas if fila.nota_encaje is None),
        key=lambda fila: _normalizar(fila.empresa),
    )

    evaluaciones = [fila.evaluacion() for fila in con_nota]
    fila_de = {id(evaluacion): fila for evaluacion, fila in zip(evaluaciones, con_nota)}
    return [fila_de[id(evaluacion)] for evaluacion in ordenar_evaluaciones(evaluaciones, margen=margen)] + sin_nota


def _texto(parametros: Mapping[str, str], clave: str) -> str | None:
    """Valor limpio de un parámetro de la URL, o `None` si viene vacío."""
    valor = (parametros.get(clave) or "").strip()
    return valor or None


def _numero(parametros: Mapping[str, str], clave: str) -> float | None:
    """Número de un parámetro. Un valor ilegible se ignora, no rompe la página."""
    valor = _texto(parametros, clave)
    if valor is None:
        return None
    try:
        return float(valor.replace(",", "."))
    except ValueError:
        return None


def _booleano(parametros: Mapping[str, str], clave: str) -> bool:
    """Parámetro de casilla: presente y con un valor de «sí».

    Una casilla marcada llega como `1`; también se aceptan las formas que una
    persona escribe a mano en la URL. Lo que no esté en `VERDADEROS` es «no»:
    una errata no debe activar un filtro que esconde o muestra filas.
    """
    valor = _texto(parametros, clave)
    return valor is not None and valor.casefold() in VERDADEROS


@dataclass(frozen=True)
class Filtros:
    """Filtros del ranking, todos en la URL para poder enlazar una vista."""

    track: str | None = None
    sector: str | None = None
    banda: str | None = None
    modalidad: str | None = None
    #: Nivel de entrada de la oferta de la empresa: admite `entrada` (todos
    #: los de entrada) o `practicas` (solo becario, prácticas o trainee).
    nivel: str | None = None
    nota_min: float | None = None
    cobertura_min: float | None = None
    texto: str | None = None
    #: Texto que tiene que aparecer en la ciudad de alguna oferta de la empresa
    #: (S11). Las equivalencias tipo «usa» → «United States» salen de
    #: `config/criterios.yaml`, no de aquí.
    ubicacion: str | None = None
    sin_evaluar: bool = False
    solo_activas: bool = False
    recientes: bool = False

    @classmethod
    def desde_parametros(cls, parametros: Mapping[str, str]) -> Filtros:
        """Construye los filtros desde la query string.

        Un valor que no está en la lista canónica se ignora en vez de dar error:
        la URL la escribe la persona a mano y una errata no debe dejar la página
        en blanco. Los desplegables solo ofrecen valores válidos.
        """
        track = _texto(parametros, "track")
        banda = _texto(parametros, "banda")
        modalidad = _texto(parametros, "modalidad")
        nivel = _texto(parametros, "nivel")
        return cls(
            track=track if track in TRACKS else None,
            sector=_texto(parametros, "sector"),
            banda=banda if banda in BANDAS else None,
            modalidad=modalidad if modalidad in MODALIDADES else None,
            nivel=nivel if nivel in NIVELES_FILTRO else None,
            nota_min=_numero(parametros, "nota_min"),
            cobertura_min=_numero(parametros, "cobertura_min"),
            texto=_texto(parametros, "q"),
            ubicacion=_texto(parametros, "ubicacion"),
            sin_evaluar=_booleano(parametros, "sin_evaluar"),
            solo_activas=_booleano(parametros, "solo_activas"),
            recientes=_booleano(parametros, "recientes"),
        )

    def activos(self) -> bool:
        """¿Hay algún filtro puesto? Sirve para redactar el estado vacío.

        `sin_evaluar` cuenta como filtro: cambia lo que se ve, y el enlace al
        CSV tiene que arrastrarlo.
        """
        if self.sin_evaluar or self.solo_activas or self.recientes:
            return True
        return any(
            valor is not None
            for valor in (
                self.track,
                self.sector,
                self.banda,
                self.modalidad,
                self.nivel,
                self.nota_min,
                self.cobertura_min,
                self.texto,
                self.ubicacion,
            )
        )

    @property
    def avanzados_activos(self) -> int:
        """Cuántos filtros secundarios (plegados en `Más filtros`) están activos."""
        total = sum(
            1
            for valor in (
                self.track,
                self.sector,
                self.modalidad,
                self.ubicacion,
                self.nota_min,
                self.cobertura_min,
            )
            if valor is not None
        )
        if self.sin_evaluar:
            total += 1
        if self.solo_activas:
            total += 1
        if self.recientes:
            total += 1
        return total

    def como_parametros(self) -> list[tuple[str, str]]:
        """Los filtros activos como pares de query string, para el enlace al CSV."""
        pares: list[tuple[str, str]] = []
        for clave, valor in (
            ("track", self.track),
            ("sector", self.sector),
            ("banda", self.banda),
            ("modalidad", self.modalidad),
            ("nivel", self.nivel),
            ("nota_min", self.nota_min),
            ("cobertura_min", self.cobertura_min),
            ("q", self.texto),
            ("ubicacion", self.ubicacion),
        ):
            if valor is None:
                continue
            pares.append((clave, f"{valor:g}" if isinstance(valor, float) else valor))
        if self.sin_evaluar:
            pares.append(("sin_evaluar", "1"))
        if self.solo_activas:
            pares.append(("solo_activas", "1"))
        if self.recientes:
            pares.append(("recientes", "1"))
        return pares


def filtrar(
    filas: Sequence[FilaRanking],
    filtros: Filtros,
    *,
    alias_de_ubicacion: AliasDeUbicacion,
    hoy: date | None = None,
    dias_recientes: int = 14,
) -> list[FilaRanking]:
    """Aplica los filtros activos. Se combinan entre sí (todos a la vez).

    `alias_de_ubicacion` es configuración y no un valor por defecto: un
    diccionario vacío dejaría el filtro por ubicación funcionando a medias (solo
    con coincidencias literales) sin que nadie se enterara.
    """
    resultado = list(filas)
    # Lo primero, porque es la regla que decide qué es el ranking: una empresa
    # sin nota no se puede comparar con las demás. `sin_evaluar=1` la devuelve.
    if not filtros.sin_evaluar:
        resultado = [fila for fila in resultado if fila.nota_encaje is not None]
    if filtros.track is not None:
        resultado = [fila for fila in resultado if fila.tipo_objetivo == filtros.track]
    if filtros.sector is not None:
        sector = _normalizar(filtros.sector)
        resultado = [
            fila
            for fila in resultado
            if fila.sector is not None and _normalizar(fila.sector) == sector
        ]
    if filtros.banda is not None:
        resultado = [fila for fila in resultado if fila.banda == filtros.banda]
    if filtros.modalidad is not None:
        resultado = [fila for fila in resultado if fila.modalidad == filtros.modalidad]
    if filtros.nivel == NIVEL_PRACTICAS:
        resultado = [
            fila for fila in resultado if fila.oferta_nivel in NIVELES_PRACTICAS
        ]
    elif filtros.nivel == NIVEL_ENTRADA:
        resultado = [
            fila for fila in resultado if fila.oferta_nivel in ETIQUETAS_NIVEL
        ]
    if filtros.solo_activas:
        resultado = [
            fila for fila in resultado if fila.num_ofertas_activas > 0
        ]
    if filtros.recientes:
        resultado = [
            fila
            for fila in resultado
            if fila.es_reciente(dias=dias_recientes, hoy=hoy)
        ]
    if filtros.nota_min is not None:
        resultado = [
            fila
            for fila in resultado
            if fila.nota_encaje is not None and fila.nota_encaje >= filtros.nota_min
        ]
    if filtros.cobertura_min is not None:
        # La URL usa porcentaje (0-100) porque es lo que se lee en la tabla.
        minimo = filtros.cobertura_min / 100
        resultado = [
            fila
            for fila in resultado
            if fila.cobertura is not None and fila.cobertura >= minimo
        ]
    if filtros.texto is not None:
        buscado = _normalizar(filtros.texto)
        resultado = [
            fila
            for fila in resultado
            if buscado in _normalizar(fila.empresa)
            or buscado in _normalizar(fila.oferta_titulo or "")
            or buscado in _normalizar(fila.sector_texto)
        ]
    if filtros.ubicacion is not None:
        # Aditivo: lo escrito y sus alias del archivo. La ciudad se compara
        # normalizada porque el dato guardado trae sus mayúsculas y tildes.
        terminos = [
            _normalizar(termino)
            for termino in alias_de_ubicacion.terminos(filtros.ubicacion)
        ]
        resultado = [
            fila
            for fila in resultado
            if any(
                termino in _normalizar(ciudad)
                for ciudad in fila.ciudades
                for termino in terminos
            )
        ]
    return resultado


@dataclass(frozen=True)
class GrupoBanda:
    """Una banda del ranking con sus filas, tal como se pinta.

    La plantilla no decide ni el orden ni qué grupos existen: recorre esta lista
    y pinta lo que hay. El título, la cuenta y el `caption` de la tabla salen de
    aquí para que se puedan probar sin abrir un navegador.
    """

    banda: str
    clase: str
    filas: list[FilaRanking]

    @property
    def total(self) -> int:
        """Cuántas filas tiene el grupo: la cuenta que va en el título."""
        return len(self.filas)

    @property
    def caption(self) -> str:
        """Qué es esta tabla, para el `caption` oculto que pide la guía."""
        if self.banda == SIN_EVALUAR:
            return f"Empresas sin evaluar: {self.total} en total, por nombre."
        return (
            f"Empresas en {self.banda}: {self.total} en total, ordenadas por "
            "nota; a igual nota, primero la de mayor cobertura."
        )


def grupos(filas: Sequence[FilaRanking]) -> list[GrupoBanda]:
    """Agrupa las filas por banda en el orden de `BANDAS`, sin grupos vacíos.

    El orden lo fija `BANDAS` (el de `config/criterios.yaml`), no el orden en
    que lleguen las filas: es el orden en el que se trabaja la lista. Las filas
    sin banda —las que todavía no se han evaluado— van al final, en un grupo
    propio, y solo si hay alguna. Una banda que no esté en `BANDAS` cae ahí
    también: es preferible un grupo de más a una fila que desaparece.
    """
    por_banda: dict[str, list[FilaRanking]] = {}
    for fila in filas:
        clave = fila.banda if fila.banda in CLASES_BANDA else SIN_EVALUAR
        por_banda.setdefault(clave, []).append(fila)
    return [
        GrupoBanda(banda=banda, clase=clase_de_banda(banda), filas=por_banda[banda])
        for banda in (*BANDAS, SIN_EVALUAR)
        if banda in por_banda
    ]


def sectores(filas: Sequence[FilaRanking]) -> list[str]:
    """Sectores distintos para el desplegable, en orden alfabético."""
    return sorted({fila.sector for fila in filas if fila.sector}, key=_normalizar)


def pendientes(
    filas: Sequence[FilaRanking],
    filtros: Filtros,
    *,
    alias_de_ubicacion: AliasDeUbicacion,
) -> int:
    """Cuántas empresas sin evaluar quedan fuera con los filtros puestos.

    Se cuentan sobre los mismos filtros con `sin_evaluar` forzado: así la frase
    de la cabecera dice la verdad tanto si las pendientes están escondidas como
    si se están viendo. Contar todas las pendientes de la base cuando hay un
    filtro de sector puesto sería un número que no sirve para nada.
    """
    visibles = filtrar(
        filas, replace(filtros, sin_evaluar=True), alias_de_ubicacion=alias_de_ubicacion
    )
    return sum(1 for fila in visibles if fila.nota_encaje is None)


def _plural(cantidad: int, singular: str, plural: str) -> str:
    """`1 empresa` / `2 empresas`, sin "1 empresas" en la frase superior."""
    return f"{cantidad} {singular if cantidad == 1 else plural}"


def _cierra_esta_semana(fecha_limite: str | None, hoy: date, dias: int = 7) -> bool:
    """¿La oferta cierra entre hoy y dentro de `dias` días?"""
    if not fecha_limite:
        return False
    try:
        limite = date.fromisoformat(fecha_limite)
    except ValueError:
        return False
    return 0 <= (limite - hoy).days <= dias


def resumen(
    filas: Sequence[FilaRanking],
    *,
    cobertura_minima: float,
    pendientes: int = 0,
    hoy: date | None = None,
) -> str:
    """Frase con los datos clave, como pide `docs/06`: una frase, no tarjetas.

    Empieza por «N empresas evaluadas · M sin evaluar»: si la lista está
    filtrada, la persona tiene que saberlo sin adivinarlo. `pendientes` son las
    que quedan fuera del ranking con los filtros puestos (`pendientes()`).
    """
    referencia = hoy or date.today()
    evaluadas = sum(1 for fila in filas if fila.nota_encaje is not None)
    prioridad = sum(1 for fila in filas if fila.banda == "Prioridad alta")
    cierran = sum(1 for fila in filas if _cierra_esta_semana(fila.oferta_fecha_limite, referencia))
    poca_cobertura = sum(
        1
        for fila in filas
        if fila.cobertura is not None and fila.cobertura < cobertura_minima
    )
    partes = [_plural(evaluadas, "empresa evaluada", "empresas evaluadas")]
    if pendientes:
        partes.append(f"{pendientes} sin evaluar")
    partes.extend(
        (
            f"{prioridad} en Prioridad alta",
            f"{_plural(cierran, 'oferta cierra', 'ofertas cierran')} esta semana",
            f"{poca_cobertura} con cobertura baja",
        )
    )
    return " · ".join(partes)


def aviso_versiones(filas: Sequence[FilaRanking]) -> str | None:
    """Aviso de `docs/02` si conviven notas de versiones de criterios distintas."""
    versiones = sorted(
        {fila.version_criterios for fila in filas if fila.version_criterios is not None}
    )
    if len(versiones) < 2:
        return None
    lista = ", ".join(str(version) for version in versiones)
    return (
        f"Hay notas de {len(versiones)} versiones de criterios distintas "
        f"(versión {lista}): no son comparables entre sí."
    )
