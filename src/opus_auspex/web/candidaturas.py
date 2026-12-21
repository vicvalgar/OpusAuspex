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

import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from urllib.parse import urlparse

from ..ofertas.keywords import MatchCV, keywords_de_ofertas, resumen_match_cv

#: Estados canónicos, los mismos del `CHECK` de `candidaturas.estado`.
ESTADOS = ("Pendiente", "Enviada", "Entrevista", "Oferta", "Descartada", "Sin respuesta")

#: Estado con el que nace una candidatura (`DEFAULT` de la tabla).
ESTADO_POR_DEFECTO = "Pendiente"

#: Canales sugeridos para trazabilidad de conversión (se admiten también libres).
CANALES = (
    "Web corporativa",
    "LinkedIn",
    "Tecnoempleo",
    "Manfred",
    "Portal universitario",
    "Referido",
    "Prospección directa",
    "Otro",
)

#: Tipos de evento permitidos en `candidatura_eventos` (mismo CHECK que migración 018).
TIPOS_EVENTO = (
    "creacion",
    "cambio_estado",
    "cv_enviado",
    "llamada_rrhh",
    "prueba_tecnica",
    "entrevista",
    "follow_up",
    "feedback",
    "nota",
)

ETIQUETAS_EVENTO = {
    "creacion": "Candidatura creada",
    "cambio_estado": "Cambio de estado",
    "cv_enviado": "CV enviado",
    "llamada_rrhh": "Llamada RRHH",
    "prueba_tecnica": "Prueba técnica",
    "entrevista": "Entrevista",
    "follow_up": "Follow-up",
    "feedback": "Feedback",
    "nota": "Nota",
}

#: Días sin movimiento tras enviar antes de avisar de seguimiento pendiente.
DIAS_SIN_RESPUESTA_AVISO = 10

#: Campos de texto libre que se pueden escribir desde la web.
CAMPOS_TEXTO = (
    "contacto",
    "proximo_paso",
    "notas",
    "cv_usado",
    "canal",
    "enlace_portal",
    "salario_ofrecido",
    "motivo_descarte_propio",
)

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
       c.cv_usado, c.canal, c.enlace_portal, c.salario_ofrecido,
       c.motivo_descarte_propio, c.actualizada_en,
       COALESCE(c.archivada, 0) AS archivada, c.archivada_en,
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
    archivada: bool = False
    archivada_en: str | None = None
    cv_usado: str | None = None
    canal: str | None = None
    enlace_portal: str | None = None
    salario_ofrecido: str | None = None
    motivo_descarte_propio: str | None = None
    actualizada_en: str | None = None

    @property
    def es_espontanea(self) -> bool:
        """Sin oferta asociada: es el caso normal en track `prospeccion`."""
        return self.oferta_id is None

    def dias_sin_movimiento(self, hoy: date | None = None) -> int | None:
        """Días desde el último contacto o actualización (solo para candidaturas abiertas)."""
        if self.archivada or self.estado not in ("Enviada", "Entrevista"):
            return None
        referencia = self.actualizada_en or self.fecha_contacto
        if not referencia or not fecha_valida(referencia[:10]):
            return None
        dia_hoy = hoy or date.today()
        return max((dia_hoy - date.fromisoformat(referencia[:10])).days, 0)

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
            "cv_usado": self.cv_usado or "",
            "canal": self.canal or "",
            "enlace_portal": self.enlace_portal or "",
            "salario_ofrecido": self.salario_ofrecido or "",
            "motivo_descarte_propio": self.motivo_descarte_propio or "",
        }


@dataclass(frozen=True)
class EventoCandidatura:
    """Un hito o transición registrado en el timeline de una candidatura."""

    id: int
    candidatura_id: int
    tipo: str
    estado_anterior: str | None
    estado_nuevo: str | None
    nota: str | None
    fecha: str
    creado_en: str

    @property
    def etiqueta(self) -> str:
        """Etiqueta legible del evento."""
        if self.tipo == "cambio_estado" and self.estado_nuevo:
            origen = self.estado_anterior or "—"
            return f"{origen} → {self.estado_nuevo}"
        return ETIQUETAS_EVENTO.get(self.tipo, self.tipo)


@dataclass(frozen=True)
class MetricasEmbudo:
    """Resumen cuantitativo del embudo de candidaturas."""

    total: int
    enviadas: int
    respuestas: int
    entrevistas: int
    ofertas: int
    pct_respuesta: float
    pct_entrevista: float
    pct_oferta: float


@dataclass(frozen=True)
class PreparacionCandidatura:
    """Hoja de preparación de entrevista/candidatura generada a coste 0 LLM."""

    candidatura: CandidaturaDetalle
    empresa_web: str | None
    sector: str | None
    nota_encaje: float | None
    cobertura: float | None
    banda: str | None
    justificacion: str | None
    citas_clave: tuple[dict[str, str], ...]
    datos_a_verificar: tuple[str, ...]
    notas_empresa: tuple[str, ...]
    match_cv: MatchCV | None
    keywords_tengo: tuple[str, ...]
    keywords_falta: tuple[str, ...]
    eventos: tuple[EventoCandidatura, ...]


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
        archivada=bool(fila["archivada"]),
        archivada_en=fila["archivada_en"],
        cv_usado=fila["cv_usado"],
        canal=fila["canal"],
        enlace_portal=fila["enlace_portal"],
        salario_ofrecido=fila["salario_ofrecido"],
        motivo_descarte_propio=fila["motivo_descarte_propio"],
        actualizada_en=fila["actualizada_en"],
    )


def leer_candidaturas(
    conexion: sqlite3.Connection, *, incluir_archivadas: bool = False
) -> list[CandidaturaDetalle]:
    """Las candidaturas registradas, ocultando las archivadas por defecto."""
    filtro = "" if incluir_archivadas else "WHERE COALESCE(c.archivada, 0) = 0 "
    return [_fila(fila) for fila in conexion.execute(SQL_CANDIDATURAS + filtro + SQL_ORDEN)]


def contar_archivadas(conexion: sqlite3.Connection) -> int:
    """Número de candidaturas archivadas."""
    fila = conexion.execute(
        "SELECT COUNT(*) FROM candidaturas WHERE COALESCE(archivada, 0) = 1"
    ).fetchone()
    return int(fila[0]) if fila else 0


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
    _validar_enlace_portal(textos.get("enlace_portal"), errores)

    if errores:
        return Resultado(errores=tuple(errores), valores=valores)

    hoy_iso = date.today().isoformat()
    ahora_iso = datetime.now(timezone.utc).isoformat()
    with conexion:
        cursor = conexion.execute(
            "INSERT INTO candidaturas (empresa_id, oferta_id, estado, fecha_contacto,"
            " contacto, proximo_paso, fecha_proximo_paso, notas,"
            " cv_usado, canal, enlace_portal, salario_ofrecido,"
            " motivo_descarte_propio, actualizada_en)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                empresa_id,
                oferta_id,
                estado,
                fechas["fecha_contacto"],
                textos["contacto"],
                textos["proximo_paso"],
                fechas["fecha_proximo_paso"],
                textos["notas"],
                textos["cv_usado"],
                textos["canal"],
                textos["enlace_portal"],
                textos["salario_ofrecido"],
                textos["motivo_descarte_propio"],
                hoy_iso,
            ),
        )
        candidatura_id = int(cursor.lastrowid)
        conexion.execute(
            "INSERT INTO candidatura_eventos (candidatura_id, tipo, estado_anterior,"
            " estado_nuevo, nota, fecha, creado_en)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                candidatura_id,
                "creacion",
                None,
                estado,
                f"Canal: {textos['canal']}" if textos.get("canal") else None,
                fechas["fecha_contacto"] or hoy_iso,
                ahora_iso,
            ),
        )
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
    if "enlace_portal" in cambios:
        _validar_enlace_portal(cambios["enlace_portal"], errores)  # type: ignore[arg-type]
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
        hoy_iso = date.today().isoformat()
        ahora_iso = datetime.now(timezone.utc).isoformat()
        cambios["actualizada_en"] = hoy_iso
        asignaciones = ", ".join(f"{campo} = ?" for campo in cambios)
        with conexion:
            conexion.execute(
                f"UPDATE candidaturas SET {asignaciones} WHERE id = ?",
                (*cambios.values(), candidatura_id),
            )
            nuevo_estado = cambios.get("estado")
            if isinstance(nuevo_estado, str) and nuevo_estado != actual.estado:
                conexion.execute(
                    "INSERT INTO candidatura_eventos (candidatura_id, tipo,"
                    " estado_anterior, estado_nuevo, nota, fecha, creado_en)"
                    " VALUES (?, 'cambio_estado', ?, ?, ?, ?, ?)",
                    (candidatura_id, actual.estado, nuevo_estado, None, hoy_iso, ahora_iso),
                )
    return Resultado(ok=True, candidatura=leer_candidatura(conexion, candidatura_id))


def _validar_enlace_portal(valor: str | None, errores: list[str]) -> None:
    """Si viene un enlace al portal, exige http:// o https://."""
    if not valor:
        return
    parsed = urlparse(valor)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        errores.append("El enlace del portal debe empezar por http:// o https://.")


def registrar_evento(
    conexion: sqlite3.Connection,
    candidatura_id: int,
    *,
    tipo: str,
    nota: str | None = None,
    fecha: str | None = None,
) -> EventoCandidatura | None:
    """Añade un hito manual al timeline y actualiza `actualizada_en`."""
    actual = leer_candidatura(conexion, candidatura_id)
    if actual is None:
        return None
    tipo_limpio = tipo.strip() if tipo else "nota"
    if tipo_limpio not in TIPOS_EVENTO:
        raise ValueError(f"Tipo de evento no válido: {tipo_limpio}")
    fecha_iso = fecha.strip() if fecha and fecha_valida(fecha.strip()) else date.today().isoformat()
    ahora_iso = datetime.now(timezone.utc).isoformat()
    nota_limpia = _texto(nota)
    with conexion:
        cursor = conexion.execute(
            "INSERT INTO candidatura_eventos (candidatura_id, tipo, estado_anterior,"
            " estado_nuevo, nota, fecha, creado_en)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (candidatura_id, tipo_limpio, None, None, nota_limpia, fecha_iso, ahora_iso),
        )
        conexion.execute(
            "UPDATE candidaturas SET actualizada_en = ? WHERE id = ?",
            (fecha_iso, candidatura_id),
        )
        evento_id = int(cursor.lastrowid)
    return EventoCandidatura(
        id=evento_id,
        candidatura_id=candidatura_id,
        tipo=tipo_limpio,
        estado_anterior=None,
        estado_nuevo=None,
        nota=nota_limpia,
        fecha=fecha_iso,
        creado_en=ahora_iso,
    )


def leer_eventos(
    conexion: sqlite3.Connection, candidatura_id: int
) -> list[EventoCandidatura]:
    """Devuelve el historial de una candidatura, del más reciente al más antiguo."""
    filas = conexion.execute(
        "SELECT id, candidatura_id, tipo, estado_anterior, estado_nuevo, nota, fecha, creado_en"
        " FROM candidatura_eventos"
        " WHERE candidatura_id = ?"
        " ORDER BY fecha DESC, id DESC",
        (candidatura_id,),
    ).fetchall()
    return [
        EventoCandidatura(
            id=int(f["id"]),
            candidatura_id=int(f["candidatura_id"]),
            tipo=str(f["tipo"]),
            estado_anterior=f["estado_anterior"],
            estado_nuevo=f["estado_nuevo"],
            nota=f["nota"],
            fecha=str(f["fecha"]),
            creado_en=str(f["creado_en"]),
        )
        for f in filas
    ]


def agrupar_por_estado(
    filas: Sequence[CandidaturaDetalle],
) -> list[tuple[str, list[CandidaturaDetalle]]]:
    """Agrupa candidaturas por columna Kanban en el orden canónico."""
    return [(estado, [f for f in filas if f.estado == estado]) for estado in ESTADOS]


def candidaturas_sin_respuesta(
    filas: Sequence[CandidaturaDetalle],
    *,
    dias_min: int = DIAS_SIN_RESPUESTA_AVISO,
    hoy: date | None = None,
) -> list[tuple[CandidaturaDetalle, int]]:
    """Devuelve `(candidatura, dias)` de procesos enviados sin movimiento >= `dias_min`."""
    alertas: list[tuple[CandidaturaDetalle, int]] = []
    for fila in filas:
        dias = fila.dias_sin_movimiento(hoy)
        if dias is not None and dias >= dias_min:
            alertas.append((fila, dias))
    return sorted(alertas, key=lambda par: (-par[1], par[0].id))


def calcular_embudo(filas: Sequence[CandidaturaDetalle]) -> MetricasEmbudo:
    """Calcula métricas de conversión sobre el conjunto de candidaturas."""
    total = len(filas)
    enviadas = sum(
        1 for f in filas if f.estado in ("Enviada", "Entrevista", "Oferta", "Descartada", "Sin respuesta")
    )
    respuestas = sum(1 for f in filas if f.estado in ("Entrevista", "Oferta", "Descartada"))
    entrevistas = sum(1 for f in filas if f.estado in ("Entrevista", "Oferta"))
    ofertas = sum(1 for f in filas if f.estado == "Oferta")
    pct = lambda num, den: round((num / den) * 100, 1) if den else 0.0
    return MetricasEmbudo(
        total=total,
        enviadas=enviadas,
        respuestas=respuestas,
        entrevistas=entrevistas,
        ofertas=ofertas,
        pct_respuesta=pct(respuestas, enviadas),
        pct_entrevista=pct(entrevistas, enviadas),
        pct_oferta=pct(ofertas, enviadas),
    )


def construir_preparacion(
    conexion: sqlite3.Connection, candidatura_id: int
) -> PreparacionCandidatura | None:
    """Arma la hoja de preparación de entrevista/candidatura (0 coste LLM)."""
    candidatura = leer_candidatura(conexion, candidatura_id)
    if candidatura is None:
        return None

    fila_emp = conexion.execute(
        "SELECT web, sector FROM empresas WHERE id = ?", (candidatura.empresa_id,)
    ).fetchone()
    fila_ev = conexion.execute(
        "SELECT ficha_json, nota_encaje, cobertura, banda"
        " FROM evaluaciones WHERE empresa_id = ?"
        " ORDER BY fecha_consulta DESC, id DESC LIMIT 1",
        (candidatura.empresa_id,),
    ).fetchone()

    citas_clave: list[dict[str, str]] = []
    datos_a_verificar: list[str] = []
    notas_empresa: list[str] = []
    justificacion: str | None = None
    if fila_ev and fila_ev["ficha_json"]:
        try:
            ficha = json.loads(fila_ev["ficha_json"])
        except ValueError:
            ficha = {}
        if isinstance(ficha, dict):
            justificacion = ficha.get("justificacion_nota") or None
            for item in ficha.get("datos_a_verificar_a_mano") or []:
                if isinstance(item, str) and item.strip():
                    datos_a_verificar.append(item.strip())
            for item in ficha.get("notas") or []:
                if isinstance(item, str) and item.strip():
                    notas_empresa.append(item.strip())
            datos_ficha = ficha.get("datos") or {}
            if isinstance(datos_ficha, dict):
                for campo, contenido in datos_ficha.items():
                    if not isinstance(contenido, dict):
                        continue
                    if contenido.get("tipo") == "no_verificado":
                        continue
                    fuentes = contenido.get("fuentes") or []
                    if fuentes and isinstance(fuentes[0], dict):
                        citas_clave.append(
                            {
                                "campo": str(campo),
                                "valor": str(contenido.get("valor") or ""),
                                "cita": str(fuentes[0].get("cita") or ""),
                                "url": str(fuentes[0].get("url") or ""),
                            }
                        )

    match_cv: MatchCV | None = None
    kw_tengo: list[str] = []
    kw_falta: list[str] = []
    if candidatura.oferta_id is not None:
        por_oferta = keywords_de_ofertas(conexion, [candidatura.oferta_id])
        kws = por_oferta.get(candidatura.oferta_id, ())
        match_cv = resumen_match_cv(kws)
        kw_tengo = [k.keyword for k in kws if k.estado_cv == "tengo"]
        kw_falta = [k.keyword for k in kws if k.estado_cv != "tengo"]

    return PreparacionCandidatura(
        candidatura=candidatura,
        empresa_web=fila_emp["web"] if fila_emp else None,
        sector=fila_emp["sector"] if fila_emp else None,
        nota_encaje=fila_ev["nota_encaje"] if fila_ev else None,
        cobertura=fila_ev["cobertura"] if fila_ev else None,
        banda=fila_ev["banda"] if fila_ev else None,
        justificacion=justificacion,
        citas_clave=tuple(citas_clave),
        datos_a_verificar=tuple(datos_a_verificar),
        notas_empresa=tuple(notas_empresa),
        match_cv=match_cv,
        keywords_tengo=tuple(kw_tengo),
        keywords_falta=tuple(kw_falta),
        eventos=tuple(leer_eventos(conexion, candidatura_id)),
    )


def _escapar_ics(texto: str) -> str:
    """Escapa caracteres especiales según RFC 5545."""
    return (
        texto.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def generar_ics(conexion: sqlite3.Connection, *, hoy: date | None = None) -> str:
    """Exporta próximos pasos de candidaturas y fechas límite de ofertas activas a `.ics`."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lineas = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//OpusAuspex//Candidaturas//ES",
        "CALSCALE:GREGORIAN",
        "X-WR-CALNAME:OpusAuspex Seguimiento",
    ]
    for cand in leer_candidaturas(conexion, incluir_archivadas=False):
        if cand.fecha_proximo_paso and fecha_valida(cand.fecha_proximo_paso):
            fecha_ics = cand.fecha_proximo_paso.replace("-", "")
            resumen_ev = f"{cand.empresa}: {cand.proximo_paso or cand.estado}"
            desc = f"Estado: {cand.estado}"
            if cand.oferta_titulo:
                desc += f" | Oferta: {cand.oferta_titulo}"
            if cand.contacto:
                desc += f" | Contacto: {cand.contacto}"
            lineas.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:opus-auspex-cand-{cand.id}@local",
                    f"DTSTAMP:{stamp}",
                    f"DTSTART;VALUE=DATE:{fecha_ics}",
                    f"SUMMARY:{_escapar_ics(resumen_ev)}",
                    f"DESCRIPTION:{_escapar_ics(desc)}",
                    "END:VEVENT",
                ]
            )

    hoy_iso = (hoy or date.today()).isoformat()
    ofertas_limite = conexion.execute(
        """
        SELECT o.id, o.titulo, o.fecha_limite, o.url, e.nombre AS empresa
        FROM ofertas AS o
        JOIN empresas AS e ON e.id = o.empresa_id
        WHERE o.estado = 'Activa'
          AND COALESCE(o.archivada, 0) = 0
          AND o.fecha_limite IS NOT NULL
          AND o.fecha_limite >= ?
          AND o.tipo_titulo IN ('Válido', 'Relacionado')
        ORDER BY o.fecha_limite ASC
        """,
        (hoy_iso,),
    ).fetchall()
    for oferta in ofertas_limite:
        fl = str(oferta["fecha_limite"])[:10]
        if not fecha_valida(fl):
            continue
        fecha_ics = fl.replace("-", "")
        lineas.extend(
            [
                "BEGIN:VEVENT",
                f"UID:opus-auspex-oferta-{oferta['id']}@local",
                f"DTSTAMP:{stamp}",
                f"DTSTART;VALUE=DATE:{fecha_ics}",
                f"SUMMARY:{_escapar_ics('Plazo: ' + str(oferta['empresa']) + ' - ' + str(oferta['titulo']))}",
                f"DESCRIPTION:{_escapar_ics(str(oferta['url'] or ''))}",
                "END:VEVENT",
            ]
        )

    lineas.append("END:VCALENDAR")
    return "\r\n".join(lineas) + "\r\n"


def _valores_con_lo_enviado(
    candidatura: CandidaturaDetalle, datos: Mapping[str, str]
) -> dict[str, str]:
    """Lo que hay en la base, pisado por lo que la persona acaba de enviar."""
    valores = candidatura.como_valores()
    for clave in CAMPOS_FORMULARIO:
        if clave in datos:
            valores[clave] = datos[clave]
    return valores
