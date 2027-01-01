"""Guardado de la ejecución del investigador y de la evaluación (S2, S3, S8, S10).

Dos escrituras distintas, con dos funciones distintas:

- `guardar_ficha` guarda **la investigación**: una fila en `ejecuciones` con el
  consumo real, el coste, el resultado y el motivo del corte; una fila en
  `interacciones_modelo` con la respuesta cruda, para poder auditar qué contestó
  el modelo (S10); y el JSON de la ficha en `data/fichas/`, que es el entregable
  que lee la persona. `empresa_id` se rellena **si la empresa ya existe** en
  `empresas` (lo normal: viene de `descubrir` o de una oferta); si es nueva y la
  crea después `guardar_evaluacion`, queda `NULL`. Sin ese vínculo no se puede
  saber cuánto costó una empresa concreta ni diagnosticar por qué falló su
  investigación, que es justo lo que hacía falta.
- `guardar_evaluacion` guarda **la nota**: `empresas`, `evaluaciones`,
  `subnotas` y `fuentes`, en una sola transacción. Es la primera vez que se
  escribe en `evaluaciones`, y ahora sí hay nota que escribir: la calcula
  `puntuacion.calcular_evaluacion`, nunca el modelo.

Las dos comparten la idea de que **sin cita no hay fuente** (S8): `guardar_ficha`
valida la ficha entera antes de escribir nada, y `guardar_evaluacion` solo copia
fuentes de datos que sobrevivieron al verificador.

**Sin cita no hay fuente (S8).** Antes de escribir nada se valida la ficha con
`validar_ficha`, que aplica el schema y las dos reglas de la cita: un dato
`confirmado` o `estimacion` necesita al menos una cita, y la cita tiene que
aparecer en el texto descargado de su URL. Si algo falla, se lanza
`FichaRechazada` y **no se escribe ni una fila**.

Orden de escritura: primero la base (en una transacción) y después el archivo.
Si el archivo fallara, quedaría una ejecución registrada sin ficha, que es
recuperable; al revés quedaría una ficha sin rastro de la ejecución que la pagó.

**Un intento que falla deja rastro (S16).** `registrar_fallo` es la única
función que escribe la fila de un intento fallido: `resultado = 'error'`, el
motivo en `error` y el consumo y el coste reales. La comparten el rechazo de
validación de `guardar_ficha` y los caminos de `_evaluar_en_lote` que antes
devolvían el fallo sin escribir nada. Duplicar el INSERT en cada uno de esos
sitios es cómo se acaba con columnas distintas según por dónde falló.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from opus_auspex.agente.bucle import TIPO_INVESTIGACION, ResultadoInvestigacion
from opus_auspex.agente.presupuesto import Consumo
from opus_auspex.agente.puntuacion import DetalleCriterio, Evaluacion
from opus_auspex.agente.validador import TIPOS_CON_CITA_OBLIGATORIA, validar_ficha
from opus_auspex.config import (
    CRITERIO_ACCESO,
    CRITERIO_DESPLAZAMIENTO,
    CRITERIO_ESCALA,
    Criterios,
    Precios,
    cargar_criterios,
    cargar_precios,
)
from opus_auspex.tools.cache import ahora_utc, marca
from opus_auspex.tools.texto import palabras

__all__ = [
    "DIR_FICHAS",
    "FichaRechazada",
    "SUFIJOS_SOCIETARIOS",
    "guardar_evaluacion",
    "guardar_ficha",
    "nombre_archivo",
    "normalizar_nombre",
    "registrar_fallo",
]

RAIZ = Path(__file__).resolve().parents[3]

#: Directorio por defecto de las fichas. Se crea si falta.
DIR_FICHAS = RAIZ / "data" / "fichas"

#: Rol con el que se registra la interacción del investigador en la base.
ROL_INVESTIGADOR = "investigador"

#: Valor con el que la ficha dice «no hay dato» (AGENTS.md). No es un sector:
#: escribirlo en `empresas.sector` lo haría pasar por uno de verdad.
NO_VERIFICADO = "No verificado"

#: Sufijos societarios que `normalizar_nombre` quita del final. La lista es de
#: **tokens** ya normalizados por `palabras`, que parte por puntuación: "S.A."
#: llega como `["s", "a"]`, no como `"sa"`. Por eso están las dos formas.
SUFIJOS_SOCIETARIOS = frozenset(
    {
        "s",
        "a",
        "l",
        "u",
        "sa",
        "sl",
        "sau",
        "slu",
        "sociedad",
        "anonima",
        "anonimas",
        "limitada",
        "limitadas",
        "unipersonal",
    }
)


class FichaRechazada(Exception):
    """La ficha no cumple el schema o la regla de la cita; no se guarda nada."""

    def __init__(self, errores: Sequence[str]) -> None:
        self.errores = list(errores)
        super().__init__(
            "La ficha no se guarda porque no cumple el schema o la regla de la "
            "cita: " + "; ".join(self.errores)
        )


def normalizar_nombre(empresa: str) -> str:
    """Clave de búsqueda de una empresa en `empresas.nombre_normalizado`.

    Minúsculas, sin tildes, sin puntuación, con los espacios colapsados y sin los
    sufijos societarios del final: "Indra Sistemas, S.A." y "indra sistemas"
    tienen que ser la misma fila, porque son la misma empresa y duplicarlas
    partiría sus evaluaciones en dos historiales.

    Solo se quitan los sufijos **del final** y como tokens completos: "Sacyr" no
    se toca, y "Grupo S.A. de Inversiones" conserva "de inversiones". Si al
    quitar sufijos no queda nada (el nombre era solo "S.L."), se devuelve el
    nombre normalizado completo para no quedarse con una clave vacía.
    """
    trozos = palabras(empresa)
    completo = " ".join(trozos)
    while trozos and trozos[-1] in SUFIJOS_SOCIETARIOS:
        trozos.pop()
    return " ".join(trozos) or completo


def nombre_archivo(empresa: str) -> str:
    """Nombre de archivo de una empresa: minúsculas, sin tildes y con guiones.

    "Indra Sistemas, S.L." queda como `indra-sistemas-s-l`, que es legible en el
    explorador de archivos y no depende de la puntuación que escribió la persona.
    """
    trozos = palabras(empresa)
    base = "-".join(trozos) if trozos else "empresa"
    return re.sub(r"-{2,}", "-", base).strip("-") or "empresa"


def guardar_ficha(
    resultado: ResultadoInvestigacion,
    *,
    conexion: sqlite3.Connection,
    precios: Precios | None = None,
    directorio: Path | None = None,
) -> Path | None:
    """Persiste la ejecución y devuelve la ruta de la ficha escrita.

    Devuelve `None` cuando la ejecución no trae ficha (un corte por presupuesto
    antes del primer turno o un error del modelo): en ese caso solo se registra
    la ejecución.

    Lanza `FichaRechazada` si la ficha no pasa la validación; entonces no se
    escribe nada, ni fila ni archivo.
    """
    precios = precios or cargar_precios()

    if resultado.ficha is not None:
        errores = validar_ficha(
            resultado.ficha, textos_por_url=resultado.textos_por_url
        )
        if errores:
            # El intento se registra antes de rechazar: si no, un fallo de
            # validación no dejaba ni fila ni motivo y el comando decía «1
            # error» sin decir cuál. La ficha no se guarda; el intento sí.
            _registrar_rechazo(conexion, resultado, precios, errores)
            raise FichaRechazada(errores)

    coste = precios.coste_eur(
        resultado.modelo,
        resultado.consumo.tokens_entrada,
        resultado.consumo.tokens_salida,
    )

    with conexion:
        empresa_id = _empresa_por_nombre(conexion, resultado.empresa)
        ejecucion_id = _insertar_ejecucion(conexion, resultado, coste, empresa_id)
        if resultado.respuesta_cruda is not None:
            _insertar_interaccion(conexion, ejecucion_id, resultado)

    if resultado.ficha is None:
        return None
    return _escribir_ficha(resultado, directorio or DIR_FICHAS)


def guardar_evaluacion(
    ficha: Mapping[str, Any],
    evaluacion: Evaluacion,
    *,
    conexion: sqlite3.Connection,
    criterios: Criterios | None = None,
    web: str | None = None,
    fecha_consulta: str | None = None,
    estados_por_url: Mapping[str, int] | None = None,
    ahora: datetime | None = None,
    nombre_objetivo: str | None = None,
) -> int:
    """Guarda la evaluación de una ficha verificada y devuelve su id (S3).

    Escribe cuatro tablas dentro de **una sola transacción**:

    - `empresas`: alta o búsqueda por `nombre_normalizado`. `web` es UNIQUE, así
      que si ya hay otra fila con esa web se reutiliza esa fila en vez de
      reventar: dos nombres para la misma web son la misma empresa. `sector` se
      copia de `datos.sector.valor` cuando el dato está verificado (S12),
      porque `v_resumen` lee la columna y el dato se perdía en `ficha_json`.
    - `evaluaciones`: la nota, la cobertura, la confianza, la banda y la ficha
      verificada serializada. El `UNIQUE (empresa_id, fecha_consulta,
      version_criterios)` se resuelve con un *upsert*: reevaluar el mismo día con
      la misma versión **actualiza** la fila, no falla ni duplica.
    - `subnotas`: una fila por criterio, con su peso y `no_verificado`.
    - `fuentes`: una fila por fuente de cada dato que sobrevivió al verificador.
      Un dato degradado no aporta fuentes: su `fuentes` está vacío, y copiar las
      que tenía sería resucitar un respaldo que el verificador tumbó.

    `estados_por_url` permite anotar el `http_status` de cada URL; lo que no
    esté ahí queda `NULL`, que es la verdad: el verificador no lo guarda. Los
    `fuentes` que se escriben son de datos verificados, así que van con
    `cita_encontrada = 1` y `verificada = 1`.

    Si algo falla, la transacción se deshace y no queda media evaluación.
    """
    criterios = criterios or cargar_criterios()
    momento = ahora or ahora_utc()

    # `nombre_objetivo` es el nombre de la fila que se está evaluando, que no
    # siempre coincide con el que el modelo escribe en la ficha: la cola puede
    # tener «CATEC, Centro Avanzado de Tecnologías Aeroespaciales» y la ficha
    # decir «CATEC». Sin él, `_asegurar_empresa` no encontraba la fila y creaba
    # una empresa nueva, así que la cola no bajaba nunca: se evaluaba una y se
    # creaba otra. Medido el 2026-11-10: 26 empresas pendientes tenían ya una
    # hermana evaluada con el nombre de la ficha.
    nombre = (nombre_objetivo or str(ficha.get("empresa") or "")).strip()
    if not nombre:
        raise ValueError(
            "La ficha no trae 'empresa': no se puede guardar una evaluación sin "
            "saber de quién es"
        )

    fecha = (fecha_consulta or str(ficha.get("fecha_consulta") or "")).strip()
    if not fecha:
        fecha = momento.date().isoformat()

    with conexion:
        empresa_id = _asegurar_empresa(conexion, ficha, nombre, web, momento)
        evaluacion_id = _guardar_fila_evaluacion(
            conexion, empresa_id, ficha, evaluacion, criterios, fecha
        )
        # La evaluación puede existir ya: se reescribe su detalle para que
        # reevaluar no deje subnotas o fuentes de la pasada anterior.
        conexion.execute("DELETE FROM subnotas WHERE evaluacion_id = ?", (evaluacion_id,))
        conexion.execute("DELETE FROM fuentes WHERE evaluacion_id = ?", (evaluacion_id,))
        _insertar_subnotas(conexion, evaluacion_id, ficha, evaluacion)
        _insertar_fuentes(conexion, evaluacion_id, ficha, estados_por_url or {})

    return evaluacion_id


def _asegurar_empresa(
    conexion: sqlite3.Connection,
    ficha: Mapping[str, Any],
    nombre: str,
    web: str | None,
    momento: datetime,
) -> int:
    """Devuelve el id de la empresa, creándola si no existe.

    Orden de búsqueda: primero por `nombre_normalizado` (la clave de identidad) y
    después por `web`, que es UNIQUE. Si el nombre es nuevo pero la web ya está
    en otra fila, se devuelve **esa** fila: la web identifica a la empresa mejor
    que el nombre que escribió la persona.

    El `sector` se rellena con el de la ficha cuando la columna está vacía y se
    deja lo que ya hubiera: un sector escrito a mano manda sobre el de una
    evaluación, igual que pasa con `web`.
    """
    normalizado = normalizar_nombre(nombre) or nombre.strip().lower()
    sector = _sector_de_la_ficha(ficha)

    fila = conexion.execute(
        "SELECT id, web FROM empresas WHERE nombre_normalizado = ?", (normalizado,)
    ).fetchone()
    if fila is not None:
        empresa_id = int(fila["id"])
        if web and not fila["web"] and not _web_ocupada(conexion, web, empresa_id):
            conexion.execute(
                "UPDATE empresas SET web = ? WHERE id = ?", (web, empresa_id)
            )
        if sector is not None:
            _rellenar_sector(conexion, empresa_id, sector)
        return empresa_id

    if web:
        fila = conexion.execute(
            "SELECT id FROM empresas WHERE web = ?", (web,)
        ).fetchone()
        if fila is not None:
            empresa_id = int(fila["id"])
            if sector is not None:
                _rellenar_sector(conexion, empresa_id, sector)
            return empresa_id

    tipo = ficha.get("tipo_objetivo")
    tipo = tipo if tipo in {"oferta", "prospeccion"} else "oferta"
    cursor = conexion.execute(
        "INSERT INTO empresas"
        " (nombre, nombre_normalizado, sector, web, tipo_objetivo, creada_en)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (nombre, normalizado, sector, web, tipo, marca(momento)),
    )
    return int(cursor.lastrowid or 0)


def _sector_de_la_ficha(ficha: Mapping[str, Any]) -> str | None:
    """Sector verificado de la ficha, o `None` si no hay respuesta que copiar.

    El sector viaja dentro de `ficha_json` y hasta la migración 008 se perdía al
    guardar: `v_resumen` lee `empresas.sector` y devolvía vacío en las 49 fichas,
    así que el filtro por sector de la web no tenía nada que ofrecer (S12).

    Un dato `no_verificado` **no** se copia, y tampoco un valor vacío o el texto
    "No verificado": escribir eso en la columna lo haría pasar por un sector de
    verdad. La columna se queda a `NULL` y la web dice «sin verificar», que es la
    respuesta honesta (AGENTS.md).
    """
    datos = ficha.get("datos")
    if not isinstance(datos, Mapping):
        return None
    dato = datos.get("sector")
    if not isinstance(dato, Mapping):
        return None
    if dato.get("tipo") == "no_verificado":
        return None
    valor = dato.get("valor")
    if not isinstance(valor, str):
        return None
    valor = valor.strip()
    if not valor or valor == NO_VERIFICADO:
        return None
    return valor


def _rellenar_sector(
    conexion: sqlite3.Connection, empresa_id: int, sector: str
) -> None:
    """Escribe el sector solo si la columna está vacía, como se hace con `web`."""
    conexion.execute(
        "UPDATE empresas SET sector = ? WHERE id = ? AND COALESCE(sector, '') = ''",
        (sector, empresa_id),
    )


def _web_ocupada(conexion: sqlite3.Connection, web: str, empresa_id: int) -> bool:
    """¿Otra empresa distinta ya usa esa web? `web` es UNIQUE en el esquema."""
    fila = conexion.execute(
        "SELECT 1 FROM empresas WHERE web = ? AND id <> ?", (web, empresa_id)
    ).fetchone()
    return fila is not None


def _guardar_fila_evaluacion(
    conexion: sqlite3.Connection,
    empresa_id: int,
    ficha: Mapping[str, Any],
    evaluacion: Evaluacion,
    criterios: Criterios,
    fecha: str,
) -> int:
    """Inserta o actualiza la fila de `evaluaciones` y devuelve su id."""
    conexion.execute(
        "INSERT INTO evaluaciones"
        " (empresa_id, fecha_consulta, version_criterios, ficha_json, excluida,"
        "  nota_encaje, cobertura, confianza_global, banda)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (empresa_id, fecha_consulta, version_criterios) DO UPDATE SET"
        "  ficha_json = excluded.ficha_json,"
        "  excluida = excluded.excluida,"
        "  nota_encaje = excluded.nota_encaje,"
        "  cobertura = excluded.cobertura,"
        "  confianza_global = excluded.confianza_global,"
        "  banda = excluded.banda",
        (
            empresa_id,
            fecha,
            criterios.version,
            # `sort_keys` para que la misma ficha produzca el mismo texto: así
            # dos evaluaciones del mismo día se pueden comparar byte a byte.
            json.dumps(dict(ficha), ensure_ascii=False, sort_keys=True),
            1 if evaluacion.excluida else 0,
            evaluacion.nota_encaje,
            evaluacion.cobertura,
            evaluacion.confianza_global,
            evaluacion.banda,
        ),
    )
    fila = conexion.execute(
        "SELECT id FROM evaluaciones"
        " WHERE empresa_id = ? AND fecha_consulta = ? AND version_criterios = ?",
        (empresa_id, fecha, criterios.version),
    ).fetchone()
    return int(fila["id"])


def _insertar_subnotas(
    conexion: sqlite3.Connection,
    evaluacion_id: int,
    ficha: Mapping[str, Any],
    evaluacion: Evaluacion,
) -> None:
    """Una fila por criterio. Un criterio que no cuenta va con `no_verificado = 1`.

    `subnotas.nota` es `NOT NULL` y con CHECK de 0 a 10, así que un criterio sin
    nota se guarda con 0 y `no_verificado = 1`. El 0 no es una nota: es el hueco
    que deja el criterio que no puntúa, y quien lea la tabla tiene que mirar el
    flag, no el número.
    """
    for entrada in evaluacion.criterios:
        conexion.execute(
            "INSERT INTO subnotas"
            " (evaluacion_id, criterio, nota, peso, evidencia, no_verificado)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                evaluacion_id,
                entrada.criterio,
                entrada.nota if entrada.nota is not None else 0.0,
                entrada.peso,
                _evidencia(ficha, entrada),
                0 if entrada.cuenta else 1,
            ),
        )


def _evidencia(ficha: Mapping[str, Any], entrada: DetalleCriterio) -> str | None:
    """Evidencia del criterio: la del modelo o, si no cuenta, el motivo.

    El desplazamiento no lo puntúa el modelo, así que no tiene evidencia textual:
    se anota de dónde sale la nota, que es lo que hace auditable la fila.
    """
    if entrada.criterio == CRITERIO_DESPLAZAMIENTO:
        return (
            "calculada en código desde 'modalidad' y distancia "
            "(ficha, OpenStreetMap/OSRM u oferta) con config/criterios.yaml"
        )
    if entrada.criterio in (CRITERIO_ESCALA, CRITERIO_ACCESO):
        return entrada.motivo or f"calculada en código ({entrada.criterio})"
    subnotas = ficha.get("subnotas")
    if isinstance(subnotas, Mapping):
        bruta = subnotas.get(entrada.criterio)
        if isinstance(bruta, Mapping):
            evidencia = bruta.get("evidencia")
            if isinstance(evidencia, str) and evidencia.strip():
                return evidencia.strip()
    return entrada.motivo


def _insertar_fuentes(
    conexion: sqlite3.Connection,
    evaluacion_id: int,
    ficha: Mapping[str, Any],
    estados_por_url: Mapping[str, int],
) -> None:
    """Una fila por fuente de cada dato que sobrevivió al verificador.

    Un dato `no_verificado` no aporta fuentes: el verificador lo degradó y le
    vació la lista, y las que traía ya no respaldan nada.
    """
    datos = ficha.get("datos")
    if not isinstance(datos, Mapping):
        return

    filas_pendientes: list[tuple[str, str, str, str]] = []
    urls_sin_estado: set[str] = set()
    for campo, dato in datos.items():
        if not isinstance(dato, Mapping):
            continue
        if dato.get("tipo") not in TIPOS_CON_CITA_OBLIGATORIA:
            continue
        fuentes = dato.get("fuentes")
        if not isinstance(fuentes, list):
            continue
        for fuente in fuentes:
            if not isinstance(fuente, Mapping):
                continue
            url = fuente.get("url")
            fecha = fuente.get("fecha")
            cita = fuente.get("cita")
            if not all(isinstance(valor, str) and valor.strip() for valor in (url, fecha, cita)):
                continue
            filas_pendientes.append((str(campo), url, fecha, cita))
            if url not in estados_por_url:
                urls_sin_estado.add(url)

    estados_cache: dict[str, int] = {}
    if urls_sin_estado:
        lista_urls = list(urls_sin_estado)
        marcas = ",".join("?" for _ in lista_urls)
        for fila_cache in conexion.execute(
            f"SELECT url, http_status FROM cache_paginas WHERE url IN ({marcas}) AND http_status IS NOT NULL",
            lista_urls,
        ):
            estados_cache[str(fila_cache[0])] = int(fila_cache[1])

    for campo, url, fecha, cita in filas_pendientes:
        http_status = estados_por_url.get(url)
        if http_status is None:
            http_status = estados_cache.get(url)
        conexion.execute(
            "INSERT INTO fuentes"
            " (evaluacion_id, campo, url, fecha, cita, http_status,"
            "  cita_encontrada, verificada)"
            " VALUES (?, ?, ?, ?, ?, ?, 1, 1)",
            (
                evaluacion_id,
                campo,
                url,
                fecha,
                cita,
                http_status,
            ),
        )


def registrar_fallo(
    *,
    conexion: sqlite3.Connection,
    empresa: str,
    motivo: str,
    tipo: str = TIPO_INVESTIGACION,
    modelo: str | None = None,
    consumo: Consumo | None = None,
    coste: float | None = None,
    inicio: datetime | None = None,
    fin: datetime | None = None,
) -> int:
    """Deja constancia de un intento de evaluación que falló (S16).

    Medido el 2026-11-08: una tanda de seis pasadas imprimió **24 fallos** y
    `ejecuciones` solo tenía 2 filas de error de ese día. Los fallos se imprimían
    y se perdían, así que no se podía saber por qué falla una de cada cinco ni
    cuánto cuesta fallar. Esta es la única función que escribe esa fila: la usan
    el rechazo de validación (`_registrar_rechazo`) y los dos caminos de
    `_evaluar_en_lote` que devolvían `RESULTADO_FALLO` sin escribir nada.

    `consumo` y `coste` son opcionales a propósito: cuando no hubo llamada al
    modelo (una ficha guardada que no se puede leer) las columnas quedan a NULL.
    Escribir 0 sería fingir una medición que no se hizo. `inicio` y `fin` se
    rellenan con el momento actual si no se conocen, porque `ejecuciones.inicio`
    es `NOT NULL` y una fila sin fecha no se puede ordenar.

    Devuelve el id de la fila escrita.
    """
    momento = fin or inicio or ahora_utc()
    arranque = inicio or momento

    with conexion:
        empresa_id = _empresa_por_nombre(conexion, empresa)
        cursor = conexion.execute(
            "INSERT INTO ejecuciones"
            " (inicio, fin, tipo, empresa_id, modelo, tokens_entrada, tokens_salida,"
            "  busquedas, paginas_leidas, coste_estimado_eur, resultado, error)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'error', ?)",
            (
                marca(arranque),
                marca(momento),
                tipo,
                empresa_id,
                modelo,
                None if consumo is None else consumo.tokens_entrada,
                None if consumo is None else consumo.tokens_salida,
                None if consumo is None else consumo.busquedas,
                None if consumo is None else consumo.paginas_leidas,
                coste,
                motivo,
            ),
        )
    return int(cursor.lastrowid or 0)


def _registrar_rechazo(
    conexion: sqlite3.Connection,
    resultado: ResultadoInvestigacion,
    precios: Precios,
    errores: Sequence[str],
) -> None:
    """Deja constancia del rechazo de validación, con su coste y sus errores.

    La validación ocurre antes de escribir nada, así que hasta ahora un rechazo
    no dejaba rastro: ni fila de ejecución, ni coste atribuible, ni el detalle de
    qué cita no verificó. Se guarda el intento con `resultado = 'error'`; la
    ficha y las interacciones siguen sin escribirse, porque no hay ficha válida.
    """
    registrar_fallo(
        conexion=conexion,
        empresa=resultado.empresa,
        motivo=(
            f"la ficha no pasó la validación ({len(errores)} error(es)): "
            + "; ".join(errores)
        ),
        tipo=resultado.tipo_ejecucion,
        modelo=resultado.modelo,
        consumo=resultado.consumo,
        coste=precios.coste_eur(
            resultado.modelo,
            resultado.consumo.tokens_entrada,
            resultado.consumo.tokens_salida,
        ),
        inicio=resultado.inicio,
        fin=resultado.fin,
    )


def _empresa_por_nombre(
    conexion: sqlite3.Connection, nombre: str
) -> int | None:
    """Id de `empresas` para `nombre`, o `None` si todavía no existe.

    Solo busca, no crea: la fila de una empresa nueva la escribe
    `guardar_evaluacion`, que es la que tiene la ficha para decidir el track.
    """
    normalizado = normalizar_nombre(nombre) or nombre.strip().lower()
    fila = conexion.execute(
        "SELECT id FROM empresas WHERE nombre_normalizado = ?", (normalizado,)
    ).fetchone()
    return int(fila["id"]) if fila is not None else None


def _insertar_ejecucion(
    conexion: sqlite3.Connection,
    resultado: ResultadoInvestigacion,
    coste: float,
    empresa_id: int | None = None,
) -> int:
    """Escribe la fila de `ejecuciones` y devuelve su id.

    `tipo` sale del resultado y no de una constante: una reverificación (Fase 6b)
    es una ejecución distinta de una investigación, y el coste de las dos se
    quiere poder comparar en `ejecuciones`.
    """
    cursor = conexion.execute(
        "INSERT INTO ejecuciones"
        " (inicio, fin, tipo, empresa_id, modelo, tokens_entrada, tokens_salida,"
        "  busquedas, paginas_leidas, coste_estimado_eur, resultado, error)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            marca(resultado.inicio),
            marca(resultado.fin),
            resultado.tipo_ejecucion,
            empresa_id,
            resultado.modelo,
            resultado.consumo.tokens_entrada,
            resultado.consumo.tokens_salida,
            resultado.consumo.busquedas,
            resultado.consumo.paginas_leidas,
            coste,
            resultado.resultado,
            _motivo(resultado),
        ),
    )
    return int(cursor.lastrowid or 0)


def _insertar_interaccion(
    conexion: sqlite3.Connection,
    ejecucion_id: int,
    resultado: ResultadoInvestigacion,
) -> None:
    """Escribe la respuesta cruda del modelo en `interacciones_modelo` (S10)."""
    conexion.execute(
        "INSERT INTO interacciones_modelo"
        " (ejecucion_id, rol, modelo, prompt_hash, respuesta_cruda, herramienta,"
        "  url, http_status, creado_en)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            ejecucion_id,
            ROL_INVESTIGADOR,
            resultado.modelo,
            resultado.prompt_hash,
            resultado.respuesta_cruda,
            resultado.herramienta,
            resultado.url,
            resultado.http_status,
            marca(resultado.fin),
        ),
    )


def _motivo(resultado: ResultadoInvestigacion) -> str | None:
    """Texto de `ejecuciones.error`: el motivo del corte o los errores de validación."""
    partes = [parte for parte in (resultado.motivo, *resultado.errores) if parte]
    return "; ".join(partes) if partes else None


def _escribir_ficha(
    resultado: ResultadoInvestigacion, directorio: Path
) -> Path:
    """Escribe el JSON de la ficha sin pisar una anterior y devuelve su ruta."""
    directorio.mkdir(parents=True, exist_ok=True)
    base = nombre_archivo(resultado.empresa)
    fecha = resultado.inicio.strftime("%Y-%m-%d")

    destino = directorio / f"{base}.json"
    if destino.exists():
        # Ya hay una ficha de esta empresa: se le pone la fecha para no pisarla.
        destino = directorio / f"{base}_{fecha}.json"
        repeticion = 2
        while destino.exists():
            destino = directorio / f"{base}_{fecha}_{repeticion}.json"
            repeticion += 1

    destino.write_text(
        json.dumps(resultado.ficha, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return destino
