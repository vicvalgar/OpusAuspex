"""Reclasificación de las ofertas ya guardadas, sin volver a descargarlas (S5).

Cuando cambian las reglas del filtro (`config/criterios.yaml`) o el perfil, las
filas de la tabla `ofertas` **conservan la clasificación vieja**: nadie las
vuelve a mirar hasta que una búsqueda las trae de nuevo, y las que ya no salen
en ninguna búsqueda se quedan con su `tipo_titulo` de entonces para siempre. Pasó
de verdad: tras añadir la regla de ámbito geográfico, la base seguía contando 54
ofertas útiles cuando en realidad eran 43, porque once ofertas de Madrid,
Barcelona y Valencia no remotas se ingirieron antes de la regla y nadie las
volvió a clasificar.

Este módulo hace una sola cosa: leer la tabla `ofertas` y volver a aplicar
`opus_auspex.ofertas.filtro.clasificar` con los criterios y el perfil de ahora. **No
descarga nada**: ni bandeja, ni fuentes, ni fichas. La clasificación es una
función pura sobre los datos guardados, así que no hace falta red para repetirla.

Dos límites que conviene tener presentes, porque son de los datos guardados y no
de este módulo:

- El texto de la oferta se lee de `ofertas.descripcion`, que existe desde la
  migración `004`. Las ofertas ingeridas **antes** de esa migración se quedaron
  sin texto y no hay forma de recuperarlo sin volver a descargarlas, así que la
  regla 11 del filtro (funciones de datos en la descripción, knowledge/01 §2.2)
  no puede dispararse en ellas: una oferta que era `Relacionado` solo por su
  descripción puede quedar `Descartado` al reclasificar. Es el precio de no
  volver a descargar.
- `estado` no se reescribe a ciegas. Solo se recalcula desde `fecha_limite`
  cuando la fila no traía un estado que la fecha no puede deducir (`Caducada`,
  `Posible caducada`, `Sin oferta pública` se conservan): esos valores son
  evidencia de la fuente o una duda que el plazo no resuelve, y pisarlos sería
  perder información.

La escritura va en **una sola transacción**: o se actualizan todas las filas que
cambian, o ninguna. `escribir=False` calcula y devuelve el mismo informe sin
tocar la base, que es lo que usa `--sin-guardar`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date

from opus_auspex.config import Criterios, Perfil
from opus_auspex.ofertas.filtro import clasificar
from opus_auspex.ofertas.filtro import nivel_de_titulo
from opus_auspex.ofertas.ingesta import estado_por_fecha

__all__ = [
    "CambioOferta",
    "InformeReclasificacion",
    "reclasificar",
    "SIN_CLASIFICAR",
]

#: Etiqueta de las filas cuyo `tipo_titulo` está vacío: nunca se clasificaron.
SIN_CLASIFICAR = "Sin clasificar"

#: Tipos que cuentan como "oferta que se investiga". El paso de uno de estos a
#: `Descartado` es el que crea las ofertas fantasma que este módulo viene a
#: quitar, y el contrario es el que recupera ofertas que el filtro dejó fuera.
VIGENTES = ("Válido", "Relacionado")

#: Estados que la fecha límite **no** puede deducir. Se conservan tal cual: son
#: evidencia de la fuente (`Caducada`, `Sin oferta pública`) o una duda que el
#: plazo no resuelve (`Posible caducada`).
ESTADOS_CONSERVADOS = ("Caducada", "Posible caducada", "Sin oferta pública")

#: Columnas de `ofertas` que el filtro necesita para volver a clasificar. Son
#: las únicas que se leen: `ciudad` es la localidad completa que mide la
#: distancia (la ingesta guarda ahí el mismo valor que `ubicacion`).
COLUMNAS_LECTURA = (
    "id",
    "url",
    "titulo",
    "ciudad",
    "modalidad",
    "descripcion",
    "fecha_limite",
    "estado",
    "tipo_titulo",
    "distancia_min",
    "nivel",
)


@dataclass(frozen=True)
class CambioOferta:
    """Una oferta guardada cuyo `tipo_titulo`, distancia o estado cambia."""

    url: str
    titulo: str
    ciudad: str
    #: Clasificación guardada antes de esta pasada (`None` si nunca se clasificó).
    antes: str | None
    #: Clasificación que sale de aplicar las reglas de ahora.
    despues: str
    #: Motivo de la clasificación nueva: dice *por qué* cambia.
    motivo: str
    #: Regla que decidió la clasificación nueva (clave de `ETIQUETAS_REGLA`).
    regla: str
    distancia_antes: int | None = None
    distancia_despues: int | None = None
    estado_antes: str | None = None
    estado_despues: str = ""
    nivel_antes: str | None = None
    nivel_despues: str | None = None

    @property
    def cambia_tipo(self) -> bool:
        """La oferta cambia de `Válido`/`Relacionado`/`Descartado`."""
        return self.antes != self.despues

    @property
    def cambia(self) -> bool:
        """Cambia algo que se escribe: el tipo, la distancia, el estado o el nivel.

        El nivel entra aquí desde la migración 007: las ofertas que ya estaban en
        la base lo tienen en NULL, y si no contara como cambio se quedarían sin
        nivel hasta que se reingiriera su URL.
        """
        return (
            self.cambia_tipo
            or self.distancia_antes != self.distancia_despues
            or self.estado_antes != self.estado_despues
            or self.nivel_antes != self.nivel_despues
        )

    @property
    def etiqueta_antes(self) -> str:
        """Tipo de antes, con `Sin clasificar` cuando la fila no lo traía."""
        return self.antes or SIN_CLASIFICAR


@dataclass(frozen=True)
class InformeReclasificacion:
    """Antes y después de reclasificar: cuántas había de cada tipo y qué cambió."""

    total: int
    #: Recuento por tipo **antes** de esta pasada (con `Sin clasificar`).
    antes: Mapping[str, int] = field(default_factory=dict)
    #: Recuento por tipo **después** de aplicar las reglas de ahora.
    despues: Mapping[str, int] = field(default_factory=dict)
    cambios: tuple[CambioOferta, ...] = ()
    #: Filas escritas de verdad. Con `escribir=False` es 0 aunque haya cambios.
    escritas: int = 0
    #: `criterios.version` con la que se reclasificó: es lo que permite avisar de
    #: que una clasificación guardada puede estar obsoleta.
    criterios_version: int = 0

    @property
    def a_descartado(self) -> tuple[CambioOferta, ...]:
        """Ofertas que dejan de investigarse: las fantasma que hay que ver."""
        return tuple(
            cambio
            for cambio in self.cambios
            if cambio.antes in VIGENTES and cambio.despues == "Descartado"
        )

    @property
    def a_vigente(self) -> tuple[CambioOferta, ...]:
        """Ofertas descartadas que las reglas de ahora sí aceptan."""
        return tuple(
            cambio
            for cambio in self.cambios
            if cambio.antes not in VIGENTES and cambio.despues in VIGENTES
        )


def reclasificar(
    conexion: sqlite3.Connection,
    *,
    criterios: Criterios,
    perfil: Perfil,
    hoy: date | None = None,
    escribir: bool = True,
) -> InformeReclasificacion:
    """Vuelve a clasificar las ofertas de la tabla `ofertas` (S5).

    Lee cada fila y le aplica `clasificar` con los criterios y el perfil que se
    le pasan, así que el resultado es el mismo que daría una ingesta nueva con
    los datos que hay guardados. `hoy` existe para que la prueba sea determinista;
    sin él se usa la fecha del sistema, que es lo único que no depende de la
    oferta.

    Se actualizan `tipo_titulo`, `distancia_min` y `estado`, y **solo** de las
    filas en las que algo cambia: reescribir las demás no cambiaría nada y
    ensuciaría la base. Con `escribir=False` no se escribe nada y el informe
    sirve para ver qué pasaría.

    Qué se le pasa al filtro desde la base: `titulo`, `ciudad` (como
    `ubicacion`), `modalidad`, `descripcion`, `fecha_limite` y el `estado`
    **guardado**. La descripción existe desde la migración `004`; las ofertas
    ingeridas antes de ella la tienen a NULL y se clasifican sin ella, que es el
    límite de no volver a descargar.

    El `estado` que se le pasa al filtro es el de la fila, no el recalculado: la
    regla 4 del filtro descarta porque «la fuente marca la oferta como cerrada»,
    y decir eso de un estado que hemos deducido de la fecha sería mentir en el
    motivo. Una oferta con el plazo vencido se descarta igual, por la regla 5,
    que es la que habla de fechas. El `estado` recalculado solo se escribe.
    """
    referencia = hoy or date.today()
    filas = conexion.execute(
        f"SELECT {', '.join(COLUMNAS_LECTURA)} FROM ofertas ORDER BY id"
    ).fetchall()

    antes: dict[str, int] = {}
    despues: dict[str, int] = {}
    cambios: list[CambioOferta] = []
    escrituras: list[tuple[object, ...]] = []

    for fila in filas:
        estado_guardado = _texto(fila["estado"]) or None
        fecha_limite = _texto(fila["fecha_limite"])
        estado_nuevo = _estado_revisado(estado_guardado, fecha_limite, referencia)

        oferta = {
            "titulo": _texto(fila["titulo"]),
            "ubicacion": _texto(fila["ciudad"]),
            "ciudad": _texto(fila["ciudad"]),
            "modalidad": _texto(fila["modalidad"]),
            "fecha_limite": fecha_limite,
            # El estado guardado, no el recalculado: la regla 4 del filtro habla
            # de lo que dice la fuente, y el recalculado sale de la fecha.
            "estado": estado_guardado or "",
            # Vacía en las ofertas ingeridas antes de la migración `004`.
            "descripcion": _texto(fila["descripcion"]),
        }
        clasificacion = clasificar(
            oferta, criterios=criterios, perfil=perfil, hoy=referencia
        )

        tipo_antes = _texto(fila["tipo_titulo"]) or None
        etiqueta_antes = tipo_antes or SIN_CLASIFICAR
        antes[etiqueta_antes] = antes.get(etiqueta_antes, 0) + 1
        despues[clasificacion.tipo_titulo] = (
            despues.get(clasificacion.tipo_titulo, 0) + 1
        )

        cambio = CambioOferta(
            url=_texto(fila["url"]),
            titulo=oferta["titulo"],
            ciudad=oferta["ciudad"],
            antes=tipo_antes,
            despues=clasificacion.tipo_titulo,
            motivo=clasificacion.motivo,
            regla=clasificacion.regla,
            distancia_antes=fila["distancia_min"],
            distancia_despues=clasificacion.distancia_min,
            estado_antes=estado_guardado,
            estado_despues=estado_nuevo,
            nivel_antes=fila["nivel"],
            nivel_despues=nivel_de_titulo(fila["titulo"]),
        )
        if not cambio.cambia:
            continue

        cambios.append(cambio)
        escrituras.append(
            (
                clasificacion.tipo_titulo,
                clasificacion.distancia_min,
                estado_nuevo,
                cambio.nivel_despues,
                int(fila["id"]),
            )
        )

    if escribir and escrituras:
        with conexion:
            conexion.executemany(
                "UPDATE ofertas SET tipo_titulo = ?, distancia_min = ?, estado = ?,"
                " nivel = ? WHERE id = ?",
                escrituras,
            )

    return InformeReclasificacion(
        total=len(filas),
        antes=antes,
        despues=despues,
        cambios=tuple(cambios),
        escritas=len(escrituras) if escribir else 0,
        criterios_version=criterios.version,
    )


def _estado_revisado(estado: str | None, fecha_limite: str, hoy: date) -> str:
    """Estado de la fila tras la pasada: el de la fuente, o el que da la fecha.

    Un estado que la fecha no puede deducir se conserva: `Caducada` y `Sin
    oferta pública` son evidencia de la fuente y `Posible caducada` es una duda
    que el plazo no resuelve. Para el resto (`Activa` o vacío) manda la fecha
    límite, con la misma regla que usa la ingesta.
    """
    if estado in ESTADOS_CONSERVADOS:
        return estado
    return estado_por_fecha(fecha_limite, hoy)


def _texto(valor: object) -> str:
    """Texto limpio del valor, o cadena vacía si no es texto."""
    return " ".join(valor.split()) if isinstance(valor, str) else ""
