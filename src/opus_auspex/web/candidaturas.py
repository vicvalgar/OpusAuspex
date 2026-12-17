"""Candidaturas: alta, edición y lectura desde la web (Fase 5c).

`docs/03_WEB_LOCAL.md` pide una vista de seguimiento (`/candidaturas`) y una
tabla editable por estado; `docs/04_PLAN_POR_FASES.md` (Fase 5c) lo llama
"candidaturas y edición".

Qué hace y qué **no** hace este módulo:

- **Anota** lo que la persona ya hizo: envió la candidatura, habló con alguien,
  tiene una entrevista. La web no envía nada (`AGENTS.md`: el agente no envía
  candidaturas ni correos) y aquí no hay ninguna llamada de red.
- **Valida antes de escribir.** Un estado que no está en el `CHECK` de la tabla,
  una fecha ilegible o una oferta que no es de esa empresa se rechazan con un
  mensaje en español y sin tocar la base. El `CHECK` sigue ahí como última
  barrera, pero la persona lee un error, no una excepción de SQLite.
- **Actualiza solo lo enviado.** El formulario rápido del listado manda solo el
  estado; el formulario completo manda todos los campos. Un campo que no viene
  en el cuerpo del `POST` no se toca, y uno que viene vacío se guarda como NULL:
  vaciar un campo es una acción deliberada de la persona, no un descuido.
- **No inventa recordatorios.** Aquí se guarda y se muestra la fecha del
  próximo paso, y nada más. El aviso de próximos pasos vencidos y el informe
  semanal son de la Fase 6a y viven en `informe.py`, que lee estas mismas
  candidaturas: la regla de qué está vencido se escribe una sola vez.

Todo lo que se escribe va a la tabla `candidaturas` de
`docs/02_ESQUEMA_DATOS.md`. Ninguna columna con `CHECK` recibe un valor que no
sea exactamente uno de los permitidos.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

#: Estados canónicos, los mismos del `CHECK` de `candidaturas.estado`.
ESTADOS = ("Pendiente", "Enviada", "Entrevista", "Oferta", "Descartada", "Sin respuesta")

#: Estado con el que nace una candidatura (`DEFAULT` de la tabla).
ESTADO_POR_DEFECTO = "Pendiente"

#: Campos de texto libre que se pueden escribir desde la web.
CAMPOS_TEXTO = ("contacto", "proximo_paso", "notas")

#: Campos de fecha. Se guardan como texto `AAAA-MM-DD`, igual que el resto de
#: fechas de la base, para que ordenar como texto ordene como fecha.
CAMPOS_FECHA = ("fecha_contacto", "fecha_proximo_paso")

#: Cómo se llama cada fecha en el mensaje de error.
ETIQUETAS_FECHA = {
    "fecha_contacto": "La fecha de contacto",
    "fecha_proximo_paso": "La fecha del próximo paso",
}

#: Campos que el formulario de edición puede enviar. Es la lista blanca de
#: columnas que se pueden escribir: el SQL se construye con estos nombres y
#: nunca con texto que venga de la petición.
CAMPOS_FORMULARIO = ("oferta_id", "estado", *CAMPOS_TEXTO, *CAMPOS_FECHA)

#: Texto del estado vacío, con la misma voz que el resto de la web.
VACIO = (
    "Todavía no hay candidaturas. Crea la primera con el enlace de arriba o "
    "desde el detalle de una empresa."
)

#: Una fecha de la base es `AAAA-MM-DD` o no es una fecha.
PATRON_FECHA = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SQL_CANDIDATURAS = """
SELECT c.id, c.empresa_id, c.oferta_id, c.estado, c.fecha_contacto, c.contacto,
       c.proximo_paso, c.fecha_proximo_paso, c.notas,
       e.nombre AS empresa, o.titulo AS oferta_titulo
FROM candidaturas AS c
JOIN empresas AS e ON e.id = c.empresa_id
LEFT JOIN ofertas AS o ON o.id = c.oferta_id
"""

# Lo que hay que atender antes va primero: la fecha del próximo paso más
# cercana, y al final las que no tienen fecha. `date()` devuelve NULL con una
# fecha ilegible, así que esa fila tampoco se cuela por orden alfabético.
SQL_ORDEN = """
ORDER BY
  CASE WHEN date(c.fecha_proximo_paso) IS NULL THEN 1 ELSE 0 END,
  date(c.fecha_proximo_paso),
  c.id DESC
"""

SQL_OFERTAS = """
SELECT id, titulo, estado
FROM ofertas
WHERE empresa_id = ?
ORDER BY
  CASE WHEN estado = 'Activa' THEN 0 ELSE 1 END,
  date(fecha_limite) IS NULL,
  date(fecha_limite),
  id DESC
"""


@dataclass(frozen=True)
class EmpresaOpcion:
    """Una empresa en un desplegable: su id y su nombre."""

    id: int
    nombre: str


@dataclass(frozen=True)
class OfertaOpcion:
    """Una oferta que se puede asociar a una candidatura."""

    id: int
    titulo: str
    estado: str | None = None

    @property
    def etiqueta(self) -> str:
        """Título y estado: es lo que distingue dos ofertas del mismo puesto."""
        return f"{self.titulo} ({self.estado})" if self.estado else self.titulo


@dataclass(frozen=True)
class CandidaturaDetalle:
    """Una fila de `candidaturas` con el nombre de su empresa y de su oferta."""

    id: int
    empresa_id: int
    empresa: str
    estado: str
    oferta_id: int | None = None
    oferta_titulo: str | None = None
    fecha_contacto: str | None = None
    contacto: str | None = None
    proximo_paso: str | None = None
    fecha_proximo_paso: str | None = None
    notas: str | None = None

    @property
    def es_espontanea(self) -> bool:
        """Sin oferta asociada: es el caso normal en track `prospeccion`."""
        return self.oferta_id is None

    def como_valores(self) -> dict[str, str]:
        """Los campos como texto, para rellenar el formulario de edición."""
        return {
            "empresa_id": str(self.empresa_id),
            "oferta_id": "" if self.oferta_id is None else str(self.oferta_id),
            "estado": self.estado,
            "fecha_contacto": self.fecha_contacto or "",
            "contacto": self.contacto or "",
            "proximo_paso": self.proximo_paso or "",
            "fecha_proximo_paso": self.fecha_proximo_paso or "",
            "notas": self.notas or "",
        }


@dataclass(frozen=True)
class Resultado:
    """Qué pasó al guardar: si se escribió, qué se escribió o por qué no.

    `valores` lleva lo que la persona había escrito para volver a pintar el
    formulario con el error: perder lo tecleado por una fecha mal puesta sería
    la peor forma de rechazar un formulario.
    """

    ok: bool = False
    errores: tuple[str, ...] = ()
    valores: dict[str, str] = field(default_factory=dict)
    candidatura: CandidaturaDetalle | None = None
    no_encontrada: bool = False


# --- Lectura ----------------------------------------------------------------


def _fila(fila: sqlite3.Row) -> CandidaturaDetalle:
    """Una fila de la consulta como objeto de la vista."""
    return CandidaturaDetalle(
        id=int(fila["id"]),
        empresa_id=int(fila["empresa_id"]),
        empresa=str(fila["empresa"]),
        estado=str(fila["estado"]),
        oferta_id=fila["oferta_id"],
        oferta_titulo=fila["oferta_titulo"],
        fecha_contacto=fila["fecha_contacto"],
        contacto=fila["contacto"],
        proximo_paso=fila["proximo_paso"],
        fecha_proximo_paso=fila["fecha_proximo_paso"],
        notas=fila["notas"],
    )


def leer_candidaturas(conexion: sqlite3.Connection) -> list[CandidaturaDetalle]:
    """Todas las candidaturas, con lo que hay que atender antes primero."""
    return [_fila(fila) for fila in conexion.execute(SQL_CANDIDATURAS + SQL_ORDEN)]


def leer_de_empresa(
    conexion: sqlite3.Connection, empresa_id: int
) -> list[CandidaturaDetalle]:
    """Las candidaturas de una empresa, para el panel de seguimiento del detalle."""
    return [
        _fila(fila)
        for fila in conexion.execute(
            SQL_CANDIDATURAS + "WHERE c.empresa_id = ?" + SQL_ORDEN, (empresa_id,)
        )
    ]


def leer_candidatura(
    conexion: sqlite3.Connection, candidatura_id: int
) -> CandidaturaDetalle | None:
    """Una candidatura por su id, o `None` si no existe."""
    fila = conexion.execute(
        SQL_CANDIDATURAS + "WHERE c.id = ?", (candidatura_id,)
    ).fetchone()
    return None if fila is None else _fila(fila)


def leer_empresa(conexion: sqlite3.Connection, empresa_id: int) -> EmpresaOpcion | None:
    """Una empresa por su id, o `None` si no existe."""
    fila = conexion.execute(
        "SELECT id, nombre FROM empresas WHERE id = ?", (empresa_id,)
    ).fetchone()
    if fila is None:
        return None
    return EmpresaOpcion(id=int(fila["id"]), nombre=str(fila["nombre"]))


def empresas(conexion: sqlite3.Connection) -> list[EmpresaOpcion]:
    """Todas las empresas, por nombre, para elegir a cuál va la candidatura."""
    return [
        EmpresaOpcion(id=int(fila["id"]), nombre=str(fila["nombre"]))
        for fila in conexion.execute(
            "SELECT id, nombre FROM empresas ORDER BY nombre COLLATE NOCASE"
        )
    ]


def ofertas_de_empresa(
    conexion: sqlite3.Connection, empresa_id: int
) -> list[OfertaOpcion]:
    """Las ofertas de esa empresa, primero las activas.

    Solo se ofrecen las de la propia empresa: una candidatura no puede apuntar a
    la oferta de otra, y el filtro se hace en la consulta y se vuelve a
    comprobar al escribir.
    """
    return [
        OfertaOpcion(
            id=int(fila["id"]), titulo=str(fila["titulo"]), estado=fila["estado"]
        )
        for fila in conexion.execute(SQL_OFERTAS, (empresa_id,))
    ]


def resumen(filas: Sequence[CandidaturaDetalle]) -> str:
    """Frase con el recuento por estado, como pide `docs/06`: una frase, no tarjetas."""
    if not filas:
        return VACIO
    total = len(filas)
    cuenta = [
        f"{sum(1 for fila in filas if fila.estado == estado)} {estado}"
        for estado in ESTADOS
        if any(fila.estado == estado for fila in filas)
    ]
    cola = cuenta[0] if len(cuenta) == 1 else ", ".join(cuenta[:-1]) + " y " + cuenta[-1]
    nombre = "candidatura" if total == 1 else "candidaturas"
    return f"{total} {nombre}: {cola}."


# --- Validación -------------------------------------------------------------


def entero(valor: str | None) -> int | None:
    """Entero de un campo de formulario, o `None` si viene vacío o no es un número."""
    texto = (valor or "").strip()
    if not texto:
        return None
    try:
        return int(texto)
    except ValueError:
        return None


def _texto(valor: str | None) -> str | None:
    """Texto limpio, o `None` si viene vacío. Vacío es NULL, no cadena vacía."""
    limpio = (valor or "").strip()
    return limpio or None


def fecha_valida(texto: str) -> bool:
    """¿Es una fecha `AAAA-MM-DD` que existe en el calendario?

    Se exige el formato exacto antes de `fromisoformat`, que también acepta
    `20261110`: guardar esa variante rompería el orden por texto y la
    comparación con `date()` de SQLite.
    """
    if not PATRON_FECHA.match(texto):
        return False
    try:
        date.fromisoformat(texto)
    except ValueError:
        return False
    return True


def _oferta_de_empresa(
    conexion: sqlite3.Connection, oferta_id: int, empresa_id: int
) -> bool:
    """¿La oferta existe y es de esa empresa?"""
    fila = conexion.execute(
        "SELECT id FROM ofertas WHERE id = ? AND empresa_id = ?",
        (oferta_id, empresa_id),
    ).fetchone()
    return fila is not None


def _empresa_existe(conexion: sqlite3.Connection, empresa_id: int) -> bool:
    """¿Existe la empresa? Una candidatura siempre cuelga de una."""
    fila = conexion.execute("SELECT id FROM empresas WHERE id = ?", (empresa_id,)).fetchone()
    return fila is not None


def _oferta_validada(
    conexion: sqlite3.Connection,
    valor: str | None,
    empresa_id: int | None,
    errores: list[str],
) -> int | None:
    """Id de la oferta elegida, `None` si no se eligió ninguna, o error."""
    if _texto(valor) is None:
        return None
    oferta_id = entero(valor)
    if oferta_id is None:
        errores.append("La oferta elegida no es válida: elige una de la lista.")
        return None
    if empresa_id is not None and not _oferta_de_empresa(conexion, oferta_id, empresa_id):
        errores.append("La oferta elegida no es de esa empresa: elige una de su lista.")
        return None
    return oferta_id


def _fecha_validada(campo: str, valor: str | None, errores: list[str]) -> str | None:
    """Fecha limpia o error con el nombre del campo que la persona ve."""
    texto = _texto(valor)
    if texto is None:
        return None
    if not fecha_valida(texto):
        errores.append(
            f"{ETIQUETAS_FECHA[campo]} tiene que ser una fecha con el formato "
            "AAAA-MM-DD (por ejemplo, 2026-11-20)."
        )
        return None
    return texto


def _estado_validado(valor: str | None, errores: list[str]) -> str:
    """Estado canónico o error con la lista de los permitidos."""
    estado = _texto(valor) or ESTADO_POR_DEFECTO
    if estado not in ESTADOS:
        errores.append(
            "El estado tiene que ser uno de estos: " + ", ".join(ESTADOS) + "."
        )
    return estado


def _valores_de(datos: Mapping[str, str]) -> dict[str, str]:
    """Lo enviado, tal cual, para volver a pintar el formulario."""
    return {clave: datos.get(clave, "") for clave in ("empresa_id", *CAMPOS_FORMULARIO)}


# --- Escritura --------------------------------------------------------------


def crear(conexion: sqlite3.Connection, datos: Mapping[str, str]) -> Resultado:
    """Da de alta una candidatura. Valida todo antes de escribir una sola fila."""
    errores: list[str] = []
    valores = _valores_de(datos)

    empresa_id = entero(datos.get("empresa_id"))
    if empresa_id is None or not _empresa_existe(conexion, empresa_id):
        errores.append(
            "Elige una empresa de la lista: la candidatura tiene que ir "
            "asociada a una empresa."
        )
        empresa_id = None

    estado = _estado_validado(datos.get("estado"), errores)
    oferta_id = _oferta_validada(conexion, datos.get("oferta_id"), empresa_id, errores)
    textos = {campo: _texto(datos.get(campo)) for campo in CAMPOS_TEXTO}
    fechas = {campo: _fecha_validada(campo, datos.get(campo), errores) for campo in CAMPOS_FECHA}

    if errores:
        return Resultado(errores=tuple(errores), valores=valores)

    with conexion:
        cursor = conexion.execute(
            "INSERT INTO candidaturas (empresa_id, oferta_id, estado, fecha_contacto,"
            " contacto, proximo_paso, fecha_proximo_paso, notas)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                empresa_id,
                oferta_id,
                estado,
                fechas["fecha_contacto"],
                textos["contacto"],
                textos["proximo_paso"],
                fechas["fecha_proximo_paso"],
                textos["notas"],
            ),
        )
        candidatura_id = int(cursor.lastrowid)
    return Resultado(ok=True, candidatura=leer_candidatura(conexion, candidatura_id))


def actualizar(
    conexion: sqlite3.Connection, candidatura_id: int, datos: Mapping[str, str]
) -> Resultado:
    """Actualiza **solo los campos enviados** y no toca los que no vienen.

    El formulario rápido del listado manda únicamente `estado`; el formulario
    completo manda todos los campos. Los dos usan esta misma función.
    """
    actual = leer_candidatura(conexion, candidatura_id)
    if actual is None:
        return Resultado(no_encontrada=True)

    errores: list[str] = []
    cambios: dict[str, object] = {}

    if "estado" in datos:
        estado = _estado_validado(datos.get("estado"), errores)
        if estado in ESTADOS:
            cambios["estado"] = estado
    if "oferta_id" in datos:
        if _texto(datos.get("oferta_id")) is None:
            cambios["oferta_id"] = None
        else:
            oferta_id = _oferta_validada(
                conexion, datos.get("oferta_id"), actual.empresa_id, errores
            )
            if oferta_id is not None:
                cambios["oferta_id"] = oferta_id
    for campo in CAMPOS_TEXTO:
        if campo in datos:
            cambios[campo] = _texto(datos.get(campo))
    for campo in CAMPOS_FECHA:
        if campo in datos:
            if _texto(datos.get(campo)) is None:
                cambios[campo] = None
            else:
                fecha = _fecha_validada(campo, datos.get(campo), errores)
                if fecha is not None:
                    cambios[campo] = fecha

    if errores:
        return Resultado(
            errores=tuple(errores),
            valores=_valores_con_lo_enviado(actual, datos),
            candidatura=actual,
        )

    if cambios:
        asignaciones = ", ".join(f"{campo} = ?" for campo in cambios)
        with conexion:
            conexion.execute(
                f"UPDATE candidaturas SET {asignaciones} WHERE id = ?",
                (*cambios.values(), candidatura_id),
            )
    return Resultado(ok=True, candidatura=leer_candidatura(conexion, candidatura_id))


def _valores_con_lo_enviado(
    candidatura: CandidaturaDetalle, datos: Mapping[str, str]
) -> dict[str, str]:
    """Lo que hay en la base, pisado por lo que la persona acaba de enviar."""
    valores = candidatura.como_valores()
    for clave in CAMPOS_FORMULARIO:
        if clave in datos:
            valores[clave] = datos[clave]
    return valores
