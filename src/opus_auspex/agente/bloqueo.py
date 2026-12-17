"""Fichero de bloqueo para que dos pasadas no se pisen (Fase 6b).

`opus-auspex reverificar` está pensado para el programador de tareas del sistema, y
un programador de tareas **lanza otra vez aunque la anterior no haya terminado**:
basta con que una pasada tarde más de lo previsto. Dos pasadas a la vez sobre la
misma base se pisan (las dos escriben `ofertas.estado` y las dos gastan modelo
sobre las mismas empresas) y, además, duplican la factura sin que nadie lo note.

El mecanismo es el clásico y el más simple que es atómico en cualquier sistema de
archivos: **crear el archivo con `O_CREAT | O_EXCL`**. Esa llamada falla con
`FileExistsError` si el archivo ya existe, y esa comprobación y la creación son
una sola operación del sistema operativo: no hay ventana entre "miro si existe" y
"lo creo". Un `if ruta.exists(): ...` seguido de `write_text` sí la tendría, y es
justo la ventana en la que dos procesos entran los dos.

**La liberación va en un `try/finally`.** El bloqueo se expone como un
*context manager* (`bloqueo_exclusivo`), que por dentro es exactamente eso: el
`finally` del `with` retira el archivo aunque el cuerpo lance (modelo caído,
Ctrl+C, base bloqueada). Sin él, un fallo a mitad dejaría el bloqueo puesto y la
siguiente pasada no correría nunca.

**Un bloqueo huérfano no puede bloquear para siempre.** Si el proceso muere de
golpe (corte de luz, `taskkill /F`, un `kill -9`), el `finally` no llega a
ejecutarse y el archivo se queda. Se resuelve **por antigüedad**: si el archivo
tiene más de `verificacion.bloqueo_huerfano_minutos` minutos, se considera de un
proceso muerto, se retira y se toma el bloqueo, diciéndolo por pantalla. Por qué
por antigüedad y no por PID:

- Comprobar si un PID sigue vivo no es portable. En Windows `os.kill(pid, 0)`
  **no** es una consulta: `os.kill` en Windows solo admite `CTRL_C_EVENT` y
  `CTRL_BREAK_EVENT`, y cualquier otro valor termina el proceso indicado. Una
  comprobación de "¿está vivo?" no puede arriesgarse a matar nada.
- Un PID se recicla: el proceso que ahora tiene ese número puede ser otro, y el
  bloqueo se daría por vivo para siempre.

El umbral es holgado a propósito (180 minutos por defecto): una pasada real de 7
empresas tarda minutos, así que un bloqueo de tres horas no es una pasada en
curso, es un proceso que ya no está.

Uso típico:

    try:
        with bloqueo_exclusivo(ruta, minutos_huerfano=180) as cerrojo:
            hacer_la_pasada()
    except BloqueoOcupado as exc:
        print(exc)
        return 3
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from opus_auspex.tools.cache import ahora_utc

__all__ = [
    "BloqueoOcupado",
    "Cerrojo",
    "bloqueo_exclusivo",
    "esta_huerfano",
]

#: Nombre del programa que se escribe dentro del bloqueo, para poder saber quién
#: lo dejó cuando alguien lo encuentra a mano.
PROGRAMA = "opus-auspex reverificar"


class BloqueoOcupado(Exception):
    """Ya hay otra pasada en marcha con este mismo fichero de bloqueo."""


@dataclass(frozen=True)
class Cerrojo:
    """Un bloqueo ya adquirido: dónde está el archivo y desde cuándo es nuestro.

    `heredado` dice si el bloqueo que habia era de un proceso muerto y se retiró
    para poder seguir. Se cuenta por pantalla: una pasada que empieza retirando un
    bloqueo huérfano es una pasada que conviene mirar.
    """

    ruta: Path
    pid: int
    desde: datetime
    heredado: bool = False


def esta_huerfano(
    ruta: Path,
    *,
    minutos: int,
    momento: datetime | None = None,
) -> bool:
    """¿El bloqueo es tan antiguo que su proceso ya no puede estar vivo?

    Se mira la fecha de modificación del archivo, que es lo que deja el sistema
    de archivos al crearlo. Un archivo que no se puede leer (permisos, o
    desapareció entre la comprobación y la lectura) **no** se da por huérfano: se
    trata como ocupado y se dice, que es la decisión conservadora. Una fecha en
    el futuro (reloj movido) tampoco es huérfana: no se puede medir su edad.
    """
    instante = momento or ahora_utc()
    try:
        modificado = datetime.fromtimestamp(ruta.stat().st_mtime, tz=timezone.utc)
    except OSError:
        return False
    edad = instante - modificado
    return timedelta(0) <= edad and edad > timedelta(minutes=minutos)


def _contenido(cerrojo: Cerrojo) -> str:
    """Texto que se escribe dentro del bloqueo, legible por una persona."""
    return (
        json.dumps(
            {
                "programa": PROGRAMA,
                "pid": cerrojo.pid,
                "desde": cerrojo.desde.isoformat(),
            },
            ensure_ascii=False,
        )
        + "\n"
    )


def _crear(ruta: Path, cerrojo: Cerrojo) -> bool:
    """Intenta crear el bloqueo en exclusiva. `False` si ya existía."""
    try:
        descriptor = os.open(ruta, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(descriptor, "w", encoding="utf-8") as archivo:
        archivo.write(_contenido(cerrojo))
    return True


def _es_nuestro(ruta: Path, pid: int) -> bool:
    """¿El bloqueo que hay en disco lo escribió este mismo proceso?

    Se comprueba antes de retirarlo para no borrar el bloqueo de otra pasada que
    lo tomó justo después de que el nuestro se diera por huérfano. Un archivo
    ilegible cuenta como nuestro: si no se puede leer, no hay otro proceso al que
    respetar.
    """
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not isinstance(datos, dict) or datos.get("pid") in (None, pid)


def _retirar(ruta: Path) -> None:
    """Borra el archivo de bloqueo. Nunca lanza."""
    try:
        ruta.unlink(missing_ok=True)
    except OSError:
        # Un bloqueo que no se puede retirar no puede tumbar una pasada que ya
        # terminó: se queda puesto y la siguiente pasada lo verá como huérfano.
        pass


def _liberar(ruta: Path, pid: int) -> None:
    """Retira el bloqueo si sigue siendo nuestro. Nunca lanza."""
    if _es_nuestro(ruta, pid):
        _retirar(ruta)


@contextmanager
def bloqueo_exclusivo(
    ruta: Path,
    *,
    minutos_huerfano: int,
    ahora: Callable[[], datetime] = ahora_utc,
) -> Iterator[Cerrojo]:
    """Toma el bloqueo de `ruta`, lo cede y lo retira al salir.

    Lanza `BloqueoOcupado` si ya hay una pasada en marcha y el bloqueo no es
    huérfano. Si es huérfano, lo retira, lo dice en el mensaje del cerrojo
    (`Cerrojo.heredado`) y sigue: un bloqueo de un proceso muerto no puede
    impedir que la pasada programada de hoy se ejecute.

    El `finally` de este `with` es lo que garantiza que el bloqueo se libere
    aunque el cuerpo lance.
    """
    momento = ahora()
    ruta.parent.mkdir(parents=True, exist_ok=True)
    cerrojo = Cerrojo(ruta=ruta, pid=os.getpid(), desde=momento)

    heredado = False
    if not _crear(ruta, cerrojo):
        if not esta_huerfano(ruta, minutos=minutos_huerfano, momento=momento):
            raise BloqueoOcupado(
                f"Ya hay una pasada de `{PROGRAMA}` en marcha: existe el fichero "
                f"de bloqueo {ruta} y no es huérfano. No se hace nada para no "
                "duplicar el gasto ni pisar la base. Si estás seguro de que no "
                "hay ninguna pasada corriendo, borra ese archivo."
            )
        heredado = True
        _retirar(ruta)
        if not _crear(ruta, cerrojo):
            raise BloqueoOcupado(
                f"El fichero de bloqueo {ruta} era huérfano, se retiró, y otra "
                "pasada lo tomó antes que esta. No se hace nada."
            )

    cerrojo = replace(cerrojo, heredado=heredado)
    try:
        yield cerrojo
    finally:
        _liberar(ruta, cerrojo.pid)
