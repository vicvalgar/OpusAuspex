"""La cola de una tanda: qué empresas toca evaluar y cuántas esperan (S2).

`opus-auspex tanda` encadena descubrimiento y evaluación en un solo comando. Las dos
mitades ya existen: el descubrimiento y el alta están en `descubrir.py`, y la
evaluación de una empresa está en `cli._evaluar_en_lote`, que es el mismo camino
que `lote` (investigar o reutilizar la ficha, verificar, segundo pase, puntuar y
guardar, con su `Presupuesto` por empresa consultado antes de cada llamada al
modelo y su fila en `ejecuciones`). Lo único que faltaba —y lo único que hay
aquí— es **la cola**: qué empresas todavía no tienen nota, en qué orden se
atienden y cuántas quedan fuera por el tope de la tanda.

Por qué la cola va en un módulo aparte y no dentro del comando: la regla «solo
se evalúa lo que no tiene nota» es la que hace idempotente la tanda, y una regla
así se lee mejor en una consulta con nombre que dentro de un `for` de doscientas
líneas. Es también la que evita el doble gasto: pasar `opus-auspex tanda` dos veces
seguidas no vuelve a pagar ninguna empresa.

Qué cuenta como «tener nota»
----------------------------
Cualquier fila de `evaluaciones` de esa empresa, sea de la versión de criterios
que sea. Una nota vieja sigue siendo una nota: reevaluar por cambio de criterios
es lo que hace `opus-auspex lote`, que lo dice en su resumen y avisa de
`opus-auspex ofertas --reclasificar`. Si la tanda reevaluara por eso, el comando del
día a día volvería a pagar cada empresa de la base en cada pasada, que es justo
lo contrario de lo que pide S2.

El orden es FIFO por `creada_en` (y por `id` a igualdad, que es lo que pasa
cuando el alta de una pasada crea varias a la vez). Se atienden primero las que
llevan más tiempo esperando: si se atendiera lo más nuevo primero, una cola más
larga que el tope dejaría a las empresas antiguas sin nota para siempre.

Cuándo una empresa sale de la cola sin nota
-------------------------------------------
Una empresa que falla **vuelve a la cola**: los fallos medidos son casi siempre
transitorios (cinco empresas que fallaron el 2026-11-08 se evaluaron enteras al
día siguiente) y reintentar es lo que las salva. Pero una que falla siempre se
pagaría en cada pasada para no dejar rastro, así que se le dan
`presupuesto.max_intentos_por_empresa` intentos y después sale de la cola. Esos
intentos se cuentan en `ejecuciones` (una fila por intento fallido), no en una
columna nueva, y se excluye `tipo = 'sector'`, que escribe el comando
`opus-auspex sectores` y no es un intento de evaluación.

Las que salen así **se cuentan** en `ColaTanda.agotadas`: una empresa que
desaparece de la cola sin que nadie lo diga es justo el tipo de silencio que
este proyecto no se permite.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

__all__ = ["SQL_SIN_NOTA", "ColaTanda", "empresas_sin_nota"]

#: Empresas sin ninguna evaluación, priorizando las que tienen oferta activa útil.
#:
#: `NOT EXISTS` y no `LEFT JOIN ... IS NULL`: con el `JOIN` una empresa con
#: varias evaluaciones aparecería varias veces y el tope se gastaría en
#: duplicados. La subconsulta se para en la primera fila que encuentra.
#:
#: `descartada = 0` no es un detalle: el descarte se marca desde el detalle de
#: la empresa en la web (`POST /empresa/<id>/descartar`, con su motivo) y es una
#: decisión de la persona. Evaluarla gasta una llamada al modelo en algo que ya
#: dijo que no, y como sigue sin nota volvería a la cola en cada pasada.
#:
#: Filtro Track A (Fase 4): si una empresa de track `oferta` ya tiene ofertas
#: registradas y **todas** están clasificadas como `Descartado`, no entra en la
#: cola (no se gastan tokens en algo que el filtro determinista ya rechazó).
#: Las empresas de `prospeccion` nunca se filtran por no tener oferta.
#:
#: Prioridad de cola: primero las empresas con al menos una oferta `Activa`
#: clasificada como `Válido` o `Relacionado`, y a igualdad se respeta el orden
#: FIFO por `creada_en ASC, id ASC`.
#:
#: `intentos` cuenta las filas de `ejecuciones` de esa empresa menos las de
#: `tipo = 'sector'`. Se cuenta en Python y no con un `HAVING` para poder decir
#: cuántas quedaron agotadas: una empresa que sale de la cola sin que nadie lo
#: diga es un silencio, y aquí los silencios se cuentan.
SQL_SIN_NOTA = """
SELECT e.nombre AS nombre,
       (
         SELECT COUNT(*) FROM ejecuciones AS ej
         WHERE ej.empresa_id = e.id AND ej.tipo <> 'sector'
       ) AS intentos
FROM empresas AS e
WHERE e.descartada = 0
  AND LOWER(TRIM(e.nombre)) NOT IN ('no verificado', 'desconocido', 'confidencial')
  AND NOT EXISTS (
    SELECT 1 FROM evaluaciones AS ev WHERE ev.empresa_id = e.id
  )
  AND NOT (
    e.tipo_objetivo = 'oferta'
    AND EXISTS (SELECT 1 FROM ofertas AS o WHERE o.empresa_id = e.id)
    AND NOT EXISTS (
      SELECT 1 FROM ofertas AS o
      WHERE o.empresa_id = e.id
        AND COALESCE(o.tipo_titulo, '') <> 'Descartado'
    )
  )
ORDER BY
  CASE WHEN EXISTS (
    SELECT 1 FROM ofertas AS o
    WHERE o.empresa_id = e.id
      AND o.estado = 'Activa'
      AND o.tipo_titulo IN ('Válido', 'Relacionado')
  ) THEN 0 ELSE 1 END ASC,
  CASE WHEN e.web IS NOT NULL AND TRIM(e.web) <> '' THEN 0 ELSE 1 END ASC,
  e.creada_en ASC,
  e.id ASC
"""


@dataclass(frozen=True)
class ColaTanda:
    """Lo que cabe en esta tanda y lo que queda para la siguiente.

    `pendientes` no es decorativo: es la única forma de saber si la cola avanza
    o se atasca contra el tope. Una tanda que siempre deja 200 fuera se ve en
    ese número, y sin él el comando parecería al día.
    """

    #: Empresas que se evalúan en esta pasada, en orden.
    empresas: tuple[str, ...]
    #: Empresas sin nota que no caben en esta pasada.
    pendientes: int
    #: Tope de empresas por tanda, tal como venía de la configuración.
    tope: int
    #: Empresas sin nota que ya agotaron sus intentos y salen de la cola. No
    #: son `pendientes`: no se van a evaluar en ninguna pasada futura.
    agotadas: int = 0

    @property
    def hay_trabajo(self) -> bool:
        """`True` si esta tanda tiene alguna empresa que evaluar."""
        return bool(self.empresas)


def empresas_sin_nota(
    conexion: sqlite3.Connection, *, tope: int, max_intentos: int
) -> ColaTanda:
    """Lee la cola de empresas sin nota y la corta en el tope de la tanda.

    El tope llega desde fuera (`presupuesto.max_empresas_por_lote` de
    `config/precios.yaml`) y aquí no se decide: es el mismo gasto que el de
    `lote` —N evaluaciones con modelo en una pasada— y dos números que digan lo
    mismo acaban discrepando. `max_intentos` viene del mismo bloque
    (`presupuesto.max_intentos_por_empresa`) y por la misma razón.
    """
    if tope < 0:
        raise ValueError(f"el tope de la tanda no puede ser negativo: {tope}")
    if max_intentos < 1:
        raise ValueError(
            "los intentos por empresa tienen que ser al menos 1: "
            f"{max_intentos}"
        )

    disponibles: list[str] = []
    agotadas = 0
    for fila in conexion.execute(SQL_SIN_NOTA):
        if int(fila["intentos"]) >= max_intentos:
            agotadas += 1
        else:
            disponibles.append(str(fila["nombre"]))

    return ColaTanda(
        empresas=tuple(disponibles[:tope]),
        pendientes=max(len(disponibles) - tope, 0),
        tope=tope,
        agotadas=agotadas,
    )
