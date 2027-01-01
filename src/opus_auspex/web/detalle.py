"""Lectura del detalle de una empresa: ficha con fuentes, subnotas y ofertas.

Fase 5b de `docs/04_PLAN_POR_FASES.md`. Es la pieza que hace distinto a este
proyecto: cada dato de la ficha se muestra con su `tipo`, su `confianza` y las
fuentes que lo respaldan, cada una con su URL, su fecha y **la cita literal**.

De dónde sale cada cosa, sin inventar nada:

- La empresa y su track, de `empresas`.
- La nota, la cobertura, la confianza, la banda y la ficha completa, de la
  **última** `evaluaciones` de esa empresa (mismo criterio que `v_resumen`:
  `fecha_consulta` descendente y, a igualdad, `id` descendente).
- El desglose por criterio, de `subnotas` (que guarda el peso usado, para que
  una evaluación antigua se lea con los pesos con los que se calculó).
- Las fuentes con su cita y el resultado de la comprobación, de `fuentes`.
  `cita_encontrada = 0` significa que la cita **no** aparece en la página
  descargada: se pinta distinto, no se esconde (`docs/02_ESQUEMA_DATOS.md`).
- Las ofertas, de `ofertas`, con su **empleador real** y su cita (migración
  `004`) y la marca de **publicada por una agencia** (migración `005`).

Un dato `no_verificado` se lee de la ficha y se muestra como tal. No se rellena
con suposiciones ni se le adjunta una cita que no tiene: el schema prohíbe que
un dato `no_verificado` lleve fuentes.

**El empleador de una oferta de agencia no está en los datos**, y eso no es un
fallo: la agencia lo oculta por diseño («Contratación directamente en cliente
final»). Medido sobre la base real, la extracción del empleador corrió sobre 20
ofertas útiles y dio 0 con empleador y 20 en `No verificado`. Por eso la vista
distingue tres casos y no los mezcla: empleador con su cita, oferta de agencia
(el empleador no se publica) y anunciante directo sin empleador (no se pudo
verificar). Escribir «No verificado» a secas en los tres haría parecer una
avería del sistema lo que en el segundo caso es información.

Las fuentes se leen de la tabla `fuentes`, no del JSON de la ficha, porque es la
tabla la que guarda el resultado de la verificación (`cita_encontrada`,
`verificada`), que es justo lo que la vista tiene que enseñar.

Este módulo no sabe nada de FastAPI: devuelve objetos ya resueltos y se prueba
sin abrir un puerto.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..ofertas.keywords import KeywordDetectada, keywords_de_ofertas
from .ranking import CLASES_BANDA, NO_VERIFICADO, ficha_de

#: Los 8 campos del MVP, en el orden de `docs/02_ESQUEMA_DATOS.md`, con el
#: nombre que entiende una persona (el mismo de la cabecera del CSV, acortado
#: donde el paréntesis del CSV es una lista de valores y aquí sobra).
CAMPOS: tuple[tuple[str, str], ...] = (
    ("sector", "Sector"),
    ("n_empleados", "Nº empleados (aprox.)"),
    ("sede_local", "Sede en zona objetivo"),
    ("modalidad", "Modalidad"),
    ("distancia_min_coche", "Distancia estimada (min en coche)"),
    ("madurez_datos", "Madurez de datos"),
    ("practicas_programa", "Prácticas: oferta o programa"),
    ("titulo_puesto", "Título exacto del puesto"),
)

#: Nombre legible de cada valor de `dato.tipo`.
TIPO_TEXTO = {
    "confirmado": "Confirmado",
    "estimacion": "Estimación",
    "no_verificado": NO_VERIFICADO,
}

#: Nombre legible de cada criterio de `subnotas`.
CRITERIOS_TEXTO = {
    "madurez_datos_y_stack": "Madurez de datos y stack",
    "acceso_junior_y_practicas": "Acceso junior y prácticas",
    "carga_desplazamiento": "Carga de desplazamiento",
    "escala_y_solidez": "Escala y solidez",
    "salud_financiera": "Salud financiera",
    "reputacion_y_conflictos": "Reputación y conflictos",
}

SQL_EMPRESAS = """
SELECT id, nombre, sector, subsector, web, tipo_objetivo, favorita, descartada,
       motivo_descarte
FROM empresas
WHERE id IN ({marcas})
"""

# El orden es el de `v_resumen`: solo se recupera la última evaluación de cada empresa.
SQL_EVALUACIONES = """
SELECT id, empresa_id, fecha_consulta, version_criterios, ficha_json, excluida,
       nota_encaje, cobertura, confianza_global, banda
FROM (
  SELECT id, empresa_id, fecha_consulta, version_criterios, ficha_json, excluida,
         nota_encaje, cobertura, confianza_global, banda,
         ROW_NUMBER() OVER (PARTITION BY empresa_id ORDER BY fecha_consulta DESC, id DESC) AS rn
  FROM evaluaciones
  WHERE empresa_id IN ({marcas})
)
WHERE rn = 1
"""

SQL_SUBNOTAS = """
SELECT evaluacion_id, criterio, nota, peso, evidencia, no_verificado
FROM subnotas
WHERE evaluacion_id IN ({marcas})
ORDER BY peso DESC, criterio
"""

SQL_FUENTES = """
SELECT evaluacion_id, campo, url, fecha, cita, http_status, cita_encontrada,
       verificada
FROM fuentes
WHERE evaluacion_id IN ({marcas})
ORDER BY id
"""

# Ofertas: primero las activas, después la fecha límite más próxima y, si no
# hay fecha legible, la última que se vio. Una fecha ilegible no se compara
# como texto: quedaría por delante de una fecha real por puro orden alfabético.
SQL_OFERTAS = """
SELECT id, empresa_id, titulo, tipo_titulo, url, ciudad, modalidad,
       distancia_min, estado, fecha_publicacion, fecha_limite,
       empleador, empleador_cita, publicada_por_agencia,
       COALESCE(archivada, 0) AS archivada
FROM ofertas
WHERE empresa_id IN ({marcas})
ORDER BY
  COALESCE(archivada, 0) ASC,
  CASE WHEN estado = 'Activa' THEN 0 ELSE 1 END,
  date(fecha_limite) IS NULL,
  date(fecha_limite),
  id DESC
"""


def _decimal(valor: float | None, decimales: int = 2) -> str:
    """Número con coma decimal, como se lee en español; `No verificado` si falta."""
    if valor is None:
        return NO_VERIFICADO
    return f"{valor:.{decimales}f}".replace(".", ",")


def _texto_valor(valor: Any) -> str:
    """Valor de la ficha como texto. Un número entero no se pinta con decimales."""
    if valor is None:
        return NO_VERIFICADO
    if isinstance(valor, bool):
        return "Sí" if valor else "No"
    if isinstance(valor, float) and valor.is_integer():
        return str(int(valor))
    return str(valor)


@dataclass(frozen=True)
class FuenteDetalle:
    """Una fuente con su cita y el resultado de la comprobación de la cita."""

    url: str
    fecha: str
    cita: str
    cita_encontrada: bool
    verificada: bool
    http_status: int | None = None

    @property
    def estado_texto(self) -> str:
        """Qué se pudo comprobar de esta fuente, en una frase."""
        if not self.cita_encontrada:
            return "La cita no aparece en la página descargada"
        if not self.verificada:
            return "La cita aparece, pero la fuente no se dio por verificada"
        return "Cita comprobada en la página"

    @property
    def clase(self) -> str:
        """Clase CSS: una cita no encontrada tiene que verse distinta."""
        if not self.cita_encontrada:
            return "fuente-sin-cita"
        if not self.verificada:
            return "fuente-sin-verificar"
        return "fuente-verificada"


@dataclass(frozen=True)
class DatoDetalle:
    """Un campo de la ficha con su tipo, su confianza y sus fuentes."""

    campo: str
    etiqueta: str
    valor: str
    tipo: str
    confianza: str
    nota: str | None = None
    fuentes: tuple[FuenteDetalle, ...] = ()

    @property
    def verificado(self) -> bool:
        """¿El dato tiene valor respaldado? `no_verificado` no lo tiene."""
        return self.tipo in ("confirmado", "estimacion")

    @property
    def tipo_texto(self) -> str:
        """`Confirmado` / `Estimación` / `No verificado`."""
        return TIPO_TEXTO.get(self.tipo, self.tipo)

    @property
    def clase(self) -> str:
        """Clase CSS del dato: lo no verificado no se puede confundir con lo demás."""
        return "dato-verificado" if self.verificado else "dato-no-verificado"

    @property
    def evidencia(self) -> str:
        """Estado de la espina de evidencia: tres estados, no dos.

        `confirmado` y `estimacion` se distinguen porque no valen lo mismo: una
        estimación es un dato con respaldo parcial. `sin-verificar` es la
        ausencia de respaldo, y se dibuja punteada.
        """
        if self.tipo in ("confirmado", "estimacion"):
            return self.tipo
        return "sin-verificar"


@dataclass(frozen=True)
class SubnotaDetalle:
    """Un criterio del desglose: su nota, su peso y lo que aporta a la nota final."""

    criterio: str
    etiqueta: str
    nota: float | None
    peso: float
    evidencia: str | None = None
    cuenta: bool = True

    @property
    def nota_texto(self) -> str:
        """Nota con dos decimales, o `No verificado` si el criterio no puntúa."""
        return _decimal(self.nota)

    @property
    def peso_texto(self) -> str:
        """Peso en porcentaje entero: `35 %`."""
        return f"{self.peso:g} %"

    @property
    def contribucion(self) -> float | None:
        """Puntos que aporta a la nota final: `peso * nota / 100`."""
        if not self.cuenta or self.nota is None:
            return None
        return self.peso * self.nota / 100

    @property
    def contribucion_texto(self) -> str:
        """Contribución con dos decimales, o `No cuenta` si el criterio no puntúa."""
        if not self.cuenta:
            return "No cuenta"
        return _decimal(self.contribucion)


@dataclass(frozen=True)
class OfertaDetalle:
    """Una oferta de la empresa, tal y como está en `ofertas`.

    `empleador` es **quien contrata**, que en una oferta de agencia no es
    `empresa_id` (quien publica). `empleador_cita` es el fragmento literal del
    texto de la oferta que respalda ese nombre: sin cita no hay dato, así que
    `opus_auspex.ofertas.empleador` solo guarda un nombre cuando la encontró.
    """

    id: int
    titulo: str
    url: str
    ciudad: str | None = None
    modalidad: str | None = None
    distancia_min: int | None = None
    tipo_titulo: str | None = None
    estado: str | None = None
    fecha_publicacion: str | None = None
    fecha_limite: str | None = None
    empleador: str | None = None
    empleador_cita: str | None = None
    publicada_por_agencia: bool = False
    archivada: bool = False
    keywords: tuple[KeywordDetectada, ...] = ()

    @property
    def modalidad_texto(self) -> str:
        """Modalidad o `No verificado`: nunca se supone presencial."""
        return self.modalidad or NO_VERIFICADO

    @property
    def distancia_texto(self) -> str:
        """Distancia en minutos o `No verificado`."""
        if self.distancia_min is None:
            return NO_VERIFICADO
        return f"{self.distancia_min} min"

    @property
    def tiene_empleador(self) -> bool:
        """¿Hay un nombre de empleador, y no el marcador de que no lo hay?

        `ofertas.empleador` guarda `No verificado` cuando la extracción no pudo
        afirmar quién contrata, así que ese texto no es un nombre de empresa.
        """
        return bool(self.empleador) and self.empleador != NO_VERIFICADO

    @property
    def empleador_texto(self) -> str:
        """Empleador real o la frase que explica por qué no está.

        Tres casos, y cada uno dice lo suyo: un empleador con su nombre, una
        oferta de agencia (el empleador no se publica, y eso es cómo trabajan
        las agencias) y un anunciante directo donde no se pudo verificar. Los
        dos últimos no se escriben igual porque no significan lo mismo.
        """
        if self.tiene_empleador:
            return str(self.empleador)
        if self.publicada_por_agencia:
            return "Publicada por una agencia de selección: el empleador no se publica."
        return "No se pudo verificar el empleador en el texto de la oferta."

    @property
    def empleador_estado(self) -> str:
        """Qué se pudo comprobar de la cita del empleador, en una frase.

        No hay columna con el resultado de la comprobación, como sí la hay para
        las fuentes de la ficha: `opus_auspex.ofertas.empleador` solo escribe el
        nombre cuando la cita aparece en el texto guardado de la oferta. Si hay
        nombre y no hay cita, la fila es anterior a esa regla y se dice.
        """
        if self.empleador_cita:
            return "Cita comprobada en el texto de la oferta"
        return "Sin cita registrada: el empleador no se pudo comprobar"


@dataclass(frozen=True)
class DetalleEmpresa:
    """Todo lo que pinta `/empresa/{id}`: empresa, última evaluación y ofertas."""

    empresa_id: int
    empresa: str
    tipo_objetivo: str
    sector: str | None = None
    subsector: str | None = None
    web: str | None = None
    favorita: bool = False
    descartada: bool = False
    motivo_descarte: str | None = None
    evaluacion_id: int | None = None
    fecha_consulta: str | None = None
    version_criterios: int | None = None
    nota_encaje: float | None = None
    cobertura: float | None = None
    confianza_global: str | None = None
    banda: str | None = None
    excluida: bool = False
    motivo_exclusion: str | None = None
    justificacion: str | None = None
    notas: tuple[str, ...] = ()
    a_verificar: tuple[str, ...] = ()
    datos: tuple[DatoDetalle, ...] = ()
    subnotas: tuple[SubnotaDetalle, ...] = ()
    ofertas: tuple[OfertaDetalle, ...] = ()
    #: Ficha completa por si alguna vista futura necesita más que los 8 campos.
    ficha: Mapping[str, Any] = field(default_factory=dict)

    # --- Estado --------------------------------------------------------------

    @property
    def evaluada(self) -> bool:
        """¿Tiene evaluación? Sin ella no hay nota, ni desglose, ni fuentes."""
        return self.evaluacion_id is not None

    @property
    def es_prospeccion(self) -> bool:
        """Track B: no hay oferta publicada que evaluar."""
        return self.tipo_objetivo == "prospeccion"

    # --- Texto de cabecera ---------------------------------------------------

    @property
    def nota_texto(self) -> str:
        """Nota con dos decimales y coma, o `No verificado`."""
        return _decimal(self.nota_encaje)

    @property
    def cobertura_porcentaje(self) -> int | None:
        """Cobertura en porcentaje entero (0-100), o `None` si no hay nota."""
        if self.cobertura is None:
            return None
        return round(self.cobertura * 100)

    @property
    def cobertura_texto(self) -> str:
        """Cobertura en porcentaje entero, o `No verificado`."""
        porcentaje = self.cobertura_porcentaje
        if porcentaje is None:
            return NO_VERIFICADO
        return f"{porcentaje} %"

    @property
    def banda_clase(self) -> str:
        """Clase CSS de la banda; una banda desconocida no se colorea a ciegas."""
        return CLASES_BANDA.get(self.banda or "", "banda-sin-color")

    @property
    def track_texto(self) -> str:
        """Nombre del track que entiende la persona, no el valor de la base."""
        return "Prospección" if self.es_prospeccion else "Oferta"

    @property
    def sector_texto(self) -> str:
        """`Sector / Subsector` cuando hay subsector, como en el CSV."""
        if self.sector and self.subsector:
            return f"{self.sector} / {self.subsector}"
        return self.sector or NO_VERIFICADO

    @property
    def datos_verificados(self) -> int:
        """Cuántos de los 8 campos tienen valor respaldado."""
        return sum(1 for dato in self.datos if dato.verificado)

    @property
    def resumen_datos(self) -> str:
        """`5 de 8 datos verificados`, que es lo que mide la cobertura de verdad."""
        return f"{self.datos_verificados} de {len(self.datos)} datos verificados"

    @property
    def criterios_que_cuentan(self) -> int:
        """Cuántos criterios entran en la nota."""
        return sum(1 for subnota in self.subnotas if subnota.cuenta)


def _fuente(fila: sqlite3.Row) -> FuenteDetalle:
    """Una fila de `fuentes` como objeto de la vista."""
    return FuenteDetalle(
        url=str(fila["url"]),
        fecha=str(fila["fecha"]),
        cita=str(fila["cita"]),
        cita_encontrada=bool(fila["cita_encontrada"]),
        verificada=bool(fila["verificada"]),
        http_status=fila["http_status"],
    )


def _datos_de_ficha(
    ficha: Mapping[str, Any], fuentes_por_campo: Mapping[str, Sequence[FuenteDetalle]]
) -> tuple[DatoDetalle, ...]:
    """Los 8 campos de la ficha, en orden, cada uno con sus fuentes.

    La ficha guardada en `evaluaciones.ficha_json` lleva los 8 campos dentro de
    `datos` (es la forma del schema v2). Se acepta también la forma plana, que
    es la que usan los datos de ejemplo antiguos, para no perder datos por un
    cambio de forma.
    """
    datos = ficha.get("datos")
    plano: Mapping[str, Any] = datos if isinstance(datos, Mapping) else ficha

    resultado: list[DatoDetalle] = []
    for campo, etiqueta in CAMPOS:
        bruto = plano.get(campo)
        dato = bruto if isinstance(bruto, Mapping) else {}
        tipo = str(dato.get("tipo") or "no_verificado")
        valor = NO_VERIFICADO if tipo == "no_verificado" else _texto_valor(dato.get("valor"))
        nota = dato.get("nota")
        resultado.append(
            DatoDetalle(
                campo=campo,
                etiqueta=etiqueta,
                valor=valor,
                tipo=tipo,
                confianza=str(dato.get("confianza") or NO_VERIFICADO),
                nota=str(nota) if isinstance(nota, str) and nota.strip() else None,
                fuentes=tuple(fuentes_por_campo.get(campo, ())),
            )
        )
    return tuple(resultado)


def _subnotas(filas: Iterable[sqlite3.Row]) -> tuple[SubnotaDetalle, ...]:
    """Las filas de `subnotas` como objetos del desglose.

    `subnotas.nota` es `NOT NULL`: un criterio que no cuenta se guarda con 0 y
    `no_verificado = 1`. Ese 0 no es una nota, es el hueco del criterio que no
    puntúa, así que aquí se convierte en `None` y se marca `cuenta = False`.
    """
    resultado: list[SubnotaDetalle] = []
    for fila in filas:
        criterio = str(fila["criterio"])
        no_verificado = bool(fila["no_verificado"])
        resultado.append(
            SubnotaDetalle(
                criterio=criterio,
                etiqueta=CRITERIOS_TEXTO.get(criterio, criterio),
                nota=None if no_verificado else float(fila["nota"]),
                peso=float(fila["peso"]),
                evidencia=fila["evidencia"],
                cuenta=not no_verificado,
            )
        )
    return tuple(resultado)


def _ofertas(
    filas: Iterable[sqlite3.Row],
    keywords_por_oferta: Mapping[int, tuple[KeywordDetectada, ...]] = (),
) -> tuple[OfertaDetalle, ...]:
    """Las filas de `ofertas` como objetos de la vista, en el orden de la consulta."""
    mapa_kw = keywords_por_oferta if isinstance(keywords_por_oferta, Mapping) else {}
    return tuple(
        OfertaDetalle(
            id=int(fila["id"]),
            titulo=str(fila["titulo"]),
            url=str(fila["url"]),
            ciudad=fila["ciudad"],
            modalidad=fila["modalidad"],
            distancia_min=fila["distancia_min"],
            tipo_titulo=fila["tipo_titulo"],
            estado=fila["estado"],
            fecha_publicacion=fila["fecha_publicacion"],
            fecha_limite=fila["fecha_limite"],
            empleador=fila["empleador"],
            empleador_cita=fila["empleador_cita"],
            publicada_por_agencia=bool(fila["publicada_por_agencia"]),
            archivada=bool(fila["archivada"]),
            keywords=mapa_kw.get(int(fila["id"]), ()),
        )
        for fila in filas
    )


def _lista_de_texto(valor: Any) -> tuple[str, ...]:
    """Lista de textos de la ficha, sin entradas vacías."""
    if not isinstance(valor, list):
        return ()
    return tuple(str(entrada).strip() for entrada in valor if str(entrada).strip())


def _montar(
    empresa: sqlite3.Row,
    evaluacion: sqlite3.Row | None,
    filas_subnotas: Sequence[sqlite3.Row],
    filas_fuentes: Sequence[sqlite3.Row],
    filas_ofertas: Sequence[sqlite3.Row],
    keywords_por_oferta: Mapping[int, tuple[KeywordDetectada, ...]],
) -> DetalleEmpresa:
    """Junta las cuatro lecturas en el objeto que pinta la plantilla."""
    ficha = ficha_de(evaluacion["ficha_json"]) if evaluacion is not None else {}

    fuentes_por_campo: dict[str, list[FuenteDetalle]] = defaultdict(list)
    for fila in filas_fuentes:
        fuentes_por_campo[str(fila["campo"] or "")].append(_fuente(fila))

    return DetalleEmpresa(
        empresa_id=int(empresa["id"]),
        empresa=str(empresa["nombre"]),
        tipo_objetivo=str(empresa["tipo_objetivo"]),
        sector=empresa["sector"],
        subsector=empresa["subsector"],
        web=empresa["web"],
        favorita=bool(empresa["favorita"]),
        descartada=bool(empresa["descartada"]),
        motivo_descarte=empresa["motivo_descarte"],
        evaluacion_id=int(evaluacion["id"]) if evaluacion is not None else None,
        fecha_consulta=evaluacion["fecha_consulta"] if evaluacion is not None else None,
        version_criterios=evaluacion["version_criterios"] if evaluacion is not None else None,
        nota_encaje=evaluacion["nota_encaje"] if evaluacion is not None else None,
        cobertura=evaluacion["cobertura"] if evaluacion is not None else None,
        confianza_global=evaluacion["confianza_global"] if evaluacion is not None else None,
        banda=evaluacion["banda"] if evaluacion is not None else None,
        excluida=bool(evaluacion["excluida"]) if evaluacion is not None else False,
        motivo_exclusion=ficha.get("motivo_exclusion"),
        justificacion=ficha.get("justificacion_nota"),
        notas=_lista_de_texto(ficha.get("notas")),
        a_verificar=_lista_de_texto(ficha.get("datos_a_verificar_a_mano")),
        datos=_datos_de_ficha(ficha, fuentes_por_campo),
        subnotas=_subnotas(filas_subnotas),
        ofertas=_ofertas(filas_ofertas, keywords_por_oferta),
        ficha=ficha,
    )


def _marcas(cantidad: int) -> str:
    """Marcadores `?, ?, ?` para un `IN`. El SQL no lleva nunca texto de fuera."""
    return ", ".join("?" for _ in range(cantidad))


def leer_detalles(
    conexion: sqlite3.Connection, empresa_ids: Iterable[int]
) -> dict[int, DetalleEmpresa]:
    """Lee el detalle de varias empresas con cuatro consultas en total.

    Devuelve solo las que existen: el llamante decide qué hacer con el resto
    (la ruta de detalle responde 404). Se leen en bloque porque el Excel
    necesita el desglose y las fuentes de todas las filas del ranking a la vez.
    """
    ids = list(dict.fromkeys(int(empresa_id) for empresa_id in empresa_ids))
    if not ids:
        return {}

    marcas = _marcas(len(ids))
    empresas = {
        int(fila["id"]): fila
        for fila in conexion.execute(SQL_EMPRESAS.format(marcas=marcas), ids)
    }
    if not empresas:
        return {}

    # La primera fila de cada empresa es su última evaluación: la consulta ya
    # viene ordenada como `v_resumen`.
    evaluaciones: dict[int, sqlite3.Row] = {}
    for fila in conexion.execute(SQL_EVALUACIONES.format(marcas=marcas), ids):
        evaluaciones.setdefault(int(fila["empresa_id"]), fila)

    subnotas: dict[int, list[sqlite3.Row]] = defaultdict(list)
    fuentes: dict[int, list[sqlite3.Row]] = defaultdict(list)
    ids_evaluacion = [int(fila["id"]) for fila in evaluaciones.values()]
    if ids_evaluacion:
        marcas_evaluacion = _marcas(len(ids_evaluacion))
        for fila in conexion.execute(
            SQL_SUBNOTAS.format(marcas=marcas_evaluacion), ids_evaluacion
        ):
            subnotas[int(fila["evaluacion_id"])].append(fila)
        for fila in conexion.execute(
            SQL_FUENTES.format(marcas=marcas_evaluacion), ids_evaluacion
        ):
            fuentes[int(fila["evaluacion_id"])].append(fila)

    ofertas: dict[int, list[sqlite3.Row]] = defaultdict(list)
    ids_ofertas: list[int] = []
    for fila in conexion.execute(SQL_OFERTAS.format(marcas=marcas), ids):
        ofertas[int(fila["empresa_id"])].append(fila)
        ids_ofertas.append(int(fila["id"]))

    keywords_por_oferta = keywords_de_ofertas(conexion, ids_ofertas)

    detalles: dict[int, DetalleEmpresa] = {}
    for empresa_id, empresa in empresas.items():
        evaluacion = evaluaciones.get(empresa_id)
        evaluacion_id = int(evaluacion["id"]) if evaluacion is not None else None
        detalles[empresa_id] = _montar(
            empresa,
            evaluacion,
            subnotas.get(evaluacion_id or -1, []),
            fuentes.get(evaluacion_id or -1, []),
            ofertas.get(empresa_id, []),
            keywords_por_oferta,
        )
    return detalles


def leer_detalle(
    conexion: sqlite3.Connection, empresa_id: int
) -> DetalleEmpresa | None:
    """Detalle de una empresa, o `None` si ese id no existe."""
    return leer_detalles(conexion, [empresa_id]).get(int(empresa_id))
