"""Informe semanal de seguimiento (Fase 6a de `docs/04_PLAN_POR_FASES.md`).

La Fase 6a pide dos cosas: el **aviso de próximos pasos vencidos** y el
**informe semanal**, en la web y en un archivo Markdown. `docs/03_WEB_LOCAL.md`
pone el aviso en la vista de candidaturas; el informe no aparece en su tabla de
rutas porque es posterior, y se sirve en `/informe` (página) y `/informe.md`
(descarga).

Qué cuenta el informe y con qué regla:

- **Próximos pasos vencidos**: candidaturas abiertas con `fecha_proximo_paso`
  anterior a hoy. El día del paso todavía no es un retraso.
- **Próximos pasos de las dos próximas semanas**: los que caen entre hoy y hoy
  más `DIAS_HORIZONTE` días, que es la ventana de 14 días de la aceptación.
- **Ofertas que cierran en las dos próximas semanas**: `ofertas.fecha_limite`
  dentro de la misma ventana. Es la otra "fecha límite" del sistema y la que
  evita que se pase un plazo por mirar solo las candidaturas.
- **Candidaturas pendientes**: las que están abiertas, con su estado.
- **Sin respuesta desde hace 21 días o más**: enviadas hace mucho y todavía sin
  contestación; es la lista de a quién hay que escribir o dar por perdida.
- **Candidaturas abiertas sin próximo paso**: las que no tienen fecha, que es
  un hueco de seguimiento y no un dato que se pueda inventar.

Reglas que no se rompen aquí:

- **La web no envía nada.** Este módulo lee SQLite y escribe texto. No hay
  ninguna llamada de red: ni correos, ni avisos, ni candidaturas.
- **Nada de fechas inventadas.** Una fecha que falta o no se puede leer no
  cuenta como hoy: no aparece en ninguna sección y no rompe el informe.
- **La fecha de hoy es un parámetro.** `hoy=` con valor por defecto
  `date.today()` en todas las funciones: sin eso, las pruebas dependerían del
  día en que se ejecutan.
- **Sin ORM.** Se lee con las consultas de `candidaturas.py` y una consulta
  propia para las ofertas.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from . import candidaturas as candidaturas_mod

#: Días que mira el informe hacia delante. `docs/04_PLAN_POR_FASES.md` fija la
#: aceptación en "las fechas límite de los próximos 14 días".
DIAS_HORIZONTE = 14

#: Días tras los cuales se considera que una candidatura enviada "lleva mucho
#: sin respuesta". Tres semanas: el plazo en el que una empresa que iba a
#: contestar ya lo ha hecho. No vive en `config/` porque allí no hay bloque de
#: seguimiento y esta fase no puede tocar la configuración.
DIAS_SIN_RESPUESTA = 21

#: Estados en los que la candidatura ya no se atiende. No se avisa de ellas:
#: una candidatura descartada con el paso vencido no es un pendiente.
ESTADOS_CERRADOS = ("Descartada", "Sin respuesta")

#: Títulos de las secciones. Los comparten la página y el Markdown, para que
#: las dos versiones del informe digan lo mismo.
TITULO_VENCIDOS = "Próximos pasos vencidos"
TITULO_PROXIMOS = "Próximos pasos de las dos próximas semanas"
TITULO_OFERTAS = "Ofertas que cierran en las dos próximas semanas"
TITULO_PENDIENTES = "Candidaturas pendientes"
TITULO_SIN_RESPUESTA = f"Sin respuesta desde hace {DIAS_SIN_RESPUESTA} días o más"
TITULO_SIN_PASO = "Candidaturas abiertas sin próximo paso"

#: Qué se dice cuando una sección no tiene nada. Se dice, no se esconde: un
#: informe que omite las secciones vacías no se distingue de uno incompleto.
VACIO_VENCIDOS = "Ninguna candidatura tiene el próximo paso vencido."
VACIO_PROXIMOS = "Ninguna candidatura tiene el próximo paso en las dos próximas semanas."
VACIO_OFERTAS = "Ninguna oferta activa cierra en las dos próximas semanas."
VACIO_PENDIENTES = "No hay candidaturas pendientes."
VACIO_SIN_RESPUESTA = (
    f"Ninguna candidatura enviada lleva {DIAS_SIN_RESPUESTA} días o más sin respuesta."
)
VACIO_SIN_PASO = "Todas las candidaturas abiertas tienen un próximo paso anotado."

SQL_OFERTAS_QUE_CIERRAN = """
SELECT o.empresa_id, e.nombre AS empresa, o.titulo, o.url, o.fecha_limite
FROM ofertas AS o
JOIN empresas AS e ON e.id = o.empresa_id
WHERE o.fecha_limite >= ?
  AND o.fecha_limite <= ? || 'Z'
  AND date(o.fecha_limite) BETWEEN date(?) AND date(?)
  AND (o.estado IS NULL OR o.estado = 'Activa')
  AND e.descartada = 0
ORDER BY date(o.fecha_limite), e.nombre COLLATE NOCASE
"""


@dataclass(frozen=True)
class Paso:
    """Una candidatura con la cuenta de días que toca en su sección.

    `dias` siempre es positivo: en los vencidos son días de retraso, en los
    próximos son días que faltan y en los que esperan son días desde el
    contacto. `texto` es la frase ya redactada, para no repetir el singular y
    el plural en la plantilla y en el Markdown.
    """

    candidatura: candidaturas_mod.CandidaturaDetalle
    dias: int
    texto: str


@dataclass(frozen=True)
class OfertaQueCierra:
    """Una oferta con `fecha_limite` dentro de la ventana del informe."""

    empresa_id: int
    empresa: str
    titulo: str
    url: str
    fecha_limite: str
    dias: int

    @property
    def texto_falta(self) -> str:
        """«Cierra hoy» / «Faltan 5 días»."""
        return _texto_falta(self.dias)


@dataclass(frozen=True)
class InformeSemanal:
    """Todo lo que dice el informe, ya calculado y ordenado."""

    hoy: date
    vencidos: tuple[Paso, ...]
    proximos_pasos: tuple[Paso, ...]
    ofertas: tuple[OfertaQueCierra, ...]
    pendientes: tuple[candidaturas_mod.CandidaturaDetalle, ...]
    sin_respuesta: tuple[Paso, ...]
    sin_proximo_paso: tuple[candidaturas_mod.CandidaturaDetalle, ...]

    @property
    def hasta(self) -> date:
        """Último día de la ventana de fechas límite."""
        return self.hoy + timedelta(days=DIAS_HORIZONTE)

    @property
    def resumen(self) -> str:
        """Frase con los datos clave, como la cabecera del ranking."""
        abiertas = _cuenta(
            len(self.pendientes), "candidatura abierta", "candidaturas abiertas"
        )
        ofertas = _cuenta(len(self.ofertas), "oferta cierra", "ofertas cierran")
        return (
            f"{abiertas}: {len(self.vencidos)} con el próximo paso vencido, "
            f"{len(self.proximos_pasos)} con el paso en las dos próximas semanas "
            f"y {len(self.sin_respuesta)} sin respuesta desde hace "
            f"{DIAS_SIN_RESPUESTA} días o más. "
            f"{ofertas} en las dos próximas semanas."
        )

    def como_markdown(self) -> str:
        """El informe en Markdown, listo para guardar como archivo."""
        lineas = [
            "# Informe semanal de seguimiento",
            "",
            f"Fecha del informe: {self.hoy.isoformat()}.",
            (
                "Ventana de fechas límite: del "
                f"{self.hoy.isoformat()} al {self.hasta.isoformat()}."
            ),
            "",
            self.resumen,
            "",
        ]
        lineas += _seccion_markdown(
            TITULO_VENCIDOS,
            ("Empresa", "Estado", "Próximo paso", "Fecha", "Retraso"),
            [
                [
                    paso.candidatura.empresa,
                    paso.candidatura.estado,
                    paso.candidatura.proximo_paso or "",
                    paso.candidatura.fecha_proximo_paso or "",
                    paso.texto,
                ]
                for paso in self.vencidos
            ],
            VACIO_VENCIDOS,
        )
        lineas += _seccion_markdown(
            TITULO_PROXIMOS,
            ("Empresa", "Estado", "Próximo paso", "Fecha", "Falta"),
            [
                [
                    paso.candidatura.empresa,
                    paso.candidatura.estado,
                    paso.candidatura.proximo_paso or "",
                    paso.candidatura.fecha_proximo_paso or "",
                    paso.texto,
                ]
                for paso in self.proximos_pasos
            ],
            VACIO_PROXIMOS,
        )
        lineas += _seccion_markdown(
            TITULO_OFERTAS,
            ("Empresa", "Oferta", "Fecha límite", "Falta", "Enlace"),
            [
                [
                    oferta.empresa,
                    oferta.titulo,
                    oferta.fecha_limite,
                    oferta.texto_falta,
                    oferta.url,
                ]
                for oferta in self.ofertas
            ],
            VACIO_OFERTAS,
        )
        lineas += _seccion_markdown(
            TITULO_PENDIENTES,
            ("Empresa", "Estado", "Próximo paso", "Fecha", "Contacto"),
            [
                [
                    candidatura.empresa,
                    candidatura.estado,
                    candidatura.proximo_paso or "",
                    candidatura.fecha_proximo_paso or "",
                    candidatura.contacto or "",
                ]
                for candidatura in self.pendientes
            ],
            VACIO_PENDIENTES,
        )
        lineas += _seccion_markdown(
            TITULO_SIN_RESPUESTA,
            ("Empresa", "Contacto", "Fecha de contacto", "Espera"),
            [
                [
                    paso.candidatura.empresa,
                    paso.candidatura.contacto or "",
                    paso.candidatura.fecha_contacto or "",
                    paso.texto,
                ]
                for paso in self.sin_respuesta
            ],
            VACIO_SIN_RESPUESTA,
        )
        lineas += _seccion_markdown(
            TITULO_SIN_PASO,
            ("Empresa", "Estado", "Notas"),
            [
                [
                    candidatura.empresa,
                    candidatura.estado,
                    candidatura.notas or "",
                ]
                for candidatura in self.sin_proximo_paso
            ],
            VACIO_SIN_PASO,
        )
        return "\n".join(lineas).rstrip("\n") + "\n"


# --- Conteo de días ---------------------------------------------------------


def _dia(fecha: str | None) -> date | None:
    """La fecha de la base como `date`, o `None` si falta o no es legible.

    Se exige el formato `AAAA-MM-DD` con `candidaturas.fecha_valida` antes de
    convertir: `date.fromisoformat` acepta variantes como `20261120`, y una
    fecha guardada así no se compararía bien con el resto.
    """
    if not fecha or not candidaturas_mod.fecha_valida(fecha):
        return None
    return date.fromisoformat(fecha)


def dias_desde(fecha: str | None, hoy: date) -> int | None:
    """Días transcurridos desde `fecha` hasta `hoy`: 0 hoy, 1 ayer, -1 mañana.

    Devuelve `None` si no hay fecha legible. No se devuelve un cero: un cero
    diría "hoy" de un dato que no existe.
    """
    dia = _dia(fecha)
    return None if dia is None else (hoy - dia).days


def dias_hasta(fecha: str | None, hoy: date) -> int | None:
    """Días que faltan hasta `fecha`: 0 hoy, 1 mañana, -1 ayer."""
    dias = dias_desde(fecha, hoy)
    return None if dias is None else -dias


def _hoy(hoy: date | None) -> date:
    """La fecha inyectada o, si no se pasó ninguna, la del sistema."""
    return date.today() if hoy is None else hoy


def _texto_retraso(dias: int) -> str:
    """«Vencido hace 1 día» / «Vencido hace 3 días»."""
    return f"Vencido hace {_cuenta(dias, 'día', 'días')}"


def _texto_falta(dias: int) -> str:
    """«Es hoy» / «Falta 1 día» / «Faltan 5 días»."""
    if dias == 0:
        return "Es hoy"
    if dias == 1:
        return "Falta 1 día"
    return f"Faltan {dias} días"


def _texto_espera(dias: int) -> str:
    """«Sin respuesta desde hace 31 días»."""
    return f"Sin respuesta desde hace {_cuenta(dias, 'día', 'días')}"


def _cuenta(cantidad: int, singular: str, plural: str) -> str:
    """«1 día» / «3 días»: el número con la palabra que le toca."""
    return f"{cantidad} {singular if cantidad == 1 else plural}"


def _abierta(candidatura: candidaturas_mod.CandidaturaDetalle) -> bool:
    """¿La candidatura sigue viva? Las descartadas y las cerradas, no."""
    return candidatura.estado not in ESTADOS_CERRADOS


# --- Lectura ----------------------------------------------------------------


def vencidos(
    conexion: sqlite3.Connection,
    hoy: date | None = None,
    *,
    candidaturas: Sequence[candidaturas_mod.CandidaturaDetalle] | None = None,
) -> list[Paso]:
    """Próximos pasos ya pasados, del más atrasado al menos.

    Una candidatura cerrada no se avisa aunque su fecha haya pasado: no hay
    nada que hacer con ella.
    """
    dia = _hoy(hoy)
    filas = (
        candidaturas
        if candidaturas is not None
        else candidaturas_mod.leer_candidaturas(conexion)
    )
    pasos: list[Paso] = []
    for candidatura in filas:
        if not _abierta(candidatura):
            continue
        retraso = dias_desde(candidatura.fecha_proximo_paso, dia)
        if retraso is None or retraso < 1:
            continue
        pasos.append(Paso(candidatura, retraso, _texto_retraso(retraso)))
    return sorted(pasos, key=lambda paso: (-paso.dias, paso.candidatura.empresa.casefold()))


def proximos_pasos(
    conexion: sqlite3.Connection,
    hoy: date | None = None,
    *,
    candidaturas: Sequence[candidaturas_mod.CandidaturaDetalle] | None = None,
) -> list[Paso]:
    """Próximos pasos entre hoy y el final de la ventana, del más cercano al más lejano."""
    dia = _hoy(hoy)
    filas = (
        candidaturas
        if candidaturas is not None
        else candidaturas_mod.leer_candidaturas(conexion)
    )
    pasos: list[Paso] = []
    for candidatura in filas:
        if not _abierta(candidatura):
            continue
        faltan = dias_hasta(candidatura.fecha_proximo_paso, dia)
        if faltan is None or faltan < 0 or faltan > DIAS_HORIZONTE:
            continue
        pasos.append(Paso(candidatura, faltan, _texto_falta(faltan)))
    return sorted(pasos, key=lambda paso: (paso.dias, paso.candidatura.empresa.casefold()))


def sin_respuesta(
    conexion: sqlite3.Connection,
    hoy: date | None = None,
    *,
    candidaturas: Sequence[candidaturas_mod.CandidaturaDetalle] | None = None,
) -> list[Paso]:
    """Enviadas hace `DIAS_SIN_RESPUESTA` días o más y todavía sin contestación.

    Solo las que están en estado `Enviada`: en cuanto la persona la marca como
    `Sin respuesta` o `Descartada` ya ha tomado la decisión y no se le insiste.
    """
    dia = _hoy(hoy)
    filas = (
        candidaturas
        if candidaturas is not None
        else candidaturas_mod.leer_candidaturas(conexion)
    )
    pasos: list[Paso] = []
    for candidatura in filas:
        if candidatura.estado != "Enviada":
            continue
        espera = dias_desde(candidatura.fecha_contacto, dia)
        if espera is None or espera < DIAS_SIN_RESPUESTA:
            continue
        pasos.append(Paso(candidatura, espera, _texto_espera(espera)))
    return sorted(pasos, key=lambda paso: (-paso.dias, paso.candidatura.empresa.casefold()))


def pendientes(
    conexion: sqlite3.Connection,
    *,
    candidaturas: Sequence[candidaturas_mod.CandidaturaDetalle] | None = None,
) -> list[candidaturas_mod.CandidaturaDetalle]:
    """Candidaturas abiertas, con lo que hay que atender antes primero."""
    filas = (
        candidaturas
        if candidaturas is not None
        else candidaturas_mod.leer_candidaturas(conexion)
    )
    return [candidatura for candidatura in filas if _abierta(candidatura)]


def sin_proximo_paso(
    conexion: sqlite3.Connection,
    *,
    candidaturas: Sequence[candidaturas_mod.CandidaturaDetalle] | None = None,
) -> list[candidaturas_mod.CandidaturaDetalle]:
    """Candidaturas abiertas sin fecha de próximo paso.

    Es un hueco de seguimiento, no un dato que se pueda rellenar: se dice y se
    deja que la persona lo anote.
    """
    return [
        candidatura
        for candidatura in pendientes(conexion, candidaturas=candidaturas)
        if _dia(candidatura.fecha_proximo_paso) is None
    ]


def ofertas_que_cierran(
    conexion: sqlite3.Connection, hoy: date | None = None
) -> list[OfertaQueCierra]:
    """Ofertas activas con `fecha_limite` dentro de la ventana del informe.

    Se descartan las de empresas descartadas: si la empresa está fuera del
    proceso, su plazo no es una tarea pendiente.
    """
    dia = _hoy(hoy)
    limite = dia + timedelta(days=DIAS_HORIZONTE)
    inicio_iso = dia.isoformat()
    fin_iso = limite.isoformat()
    ofertas: list[OfertaQueCierra] = []
    for fila in conexion.execute(
        SQL_OFERTAS_QUE_CIERRAN, (inicio_iso, fin_iso, inicio_iso, fin_iso)
    ):
        faltan = dias_hasta(fila["fecha_limite"], dia)
        if faltan is None:
            # La consulta ya filtra por `date()`, pero una fecha que no se puede
            # leer no se convierte en un cero: se queda fuera.
            continue
        ofertas.append(
            OfertaQueCierra(
                empresa_id=int(fila["empresa_id"]),
                empresa=str(fila["empresa"]),
                titulo=str(fila["titulo"]),
                url=str(fila["url"]),
                fecha_limite=str(fila["fecha_limite"]),
                dias=faltan,
            )
        )
    return ofertas


def construir(
    conexion: sqlite3.Connection, hoy: date | None = None
) -> InformeSemanal:
    """Todo el informe de una vez, con la misma fecha para todas las secciones."""
    dia = _hoy(hoy)
    todas_candidaturas = candidaturas_mod.leer_candidaturas(conexion)
    return InformeSemanal(
        hoy=dia,
        vencidos=tuple(vencidos(conexion, hoy=dia, candidaturas=todas_candidaturas)),
        proximos_pasos=tuple(
            proximos_pasos(conexion, hoy=dia, candidaturas=todas_candidaturas)
        ),
        ofertas=tuple(ofertas_que_cierran(conexion, hoy=dia)),
        pendientes=tuple(pendientes(conexion, candidaturas=todas_candidaturas)),
        sin_respuesta=tuple(
            sin_respuesta(conexion, hoy=dia, candidaturas=todas_candidaturas)
        ),
        sin_proximo_paso=tuple(
            sin_proximo_paso(conexion, candidaturas=todas_candidaturas)
        ),
    )


# --- Texto ------------------------------------------------------------------


def aviso_vencidos(pasos: Sequence[Paso]) -> str | None:
    """Frase del aviso de la cabecera del ranking, o `None` si no hay ninguno.

    Es un enlace, así que la frase entera se puede pulsar: el aviso no dice
    "hay 2" y deja que la persona busque dónde.
    """
    if not pasos:
        return None
    if len(pasos) == 1:
        return "1 próximo paso vencido en las candidaturas"
    return f"{len(pasos)} próximos pasos vencidos en las candidaturas"


def nombre_archivo(hoy: date) -> str:
    """`informe_AAAA-MM-DD.md`, el nombre del archivo que escribe el comando."""
    return f"informe_{hoy.isoformat()}.md"


def _seccion_markdown(
    titulo: str,
    cabeceras: Sequence[str],
    filas: Sequence[Sequence[str]],
    vacio: str,
) -> list[str]:
    """Una sección del Markdown: título, tabla o la frase de que no hay nada."""
    lineas = [f"## {titulo}", ""]
    if not filas:
        return [*lineas, vacio, ""]
    lineas.append("| " + " | ".join(cabeceras) + " |")
    lineas.append("| " + " | ".join("---" for _ in cabeceras) + " |")
    for fila in filas:
        lineas.append("| " + " | ".join(_celda(valor) for valor in fila) + " |")
    lineas.append("")
    return lineas


def _celda(valor: str) -> str:
    """Texto de una celda: una sola línea y con las barras escapadas.

    Sin escapar, un `|` en el nombre de una empresa partiría la tabla en dos
    columnas y el informe se leería mal justo donde hay un dato raro.
    """
    return " ".join(str(valor).split()).replace("|", "\\|")
