"""Presupuesto de una ejecución: el acumulado que se consulta ANTES de gastar (S1).

El contrato de `docs/01_ARQUITECTURA.md` dice que el código consulta el
presupuesto **antes** de cada llamada a herramienta y que, si la siguiente
llamada lo excedería, no se hace y se corta el bucle. Por eso los métodos
`puede_*` no devuelven un booleano pelado: devuelven una `Decision` que dice si
cabe y, cuando no cabe, **qué** tope se agotó. El bucle necesita ese motivo para
escribirlo en la ficha (`datos_a_verificar_a_mano`) y en `ejecuciones.error`.

Los topes no están aquí: salen de `config.Presupuesto`, que se carga de
`config/precios.yaml`. Este módulo solo lleva la cuenta y compara.

Uso típico:

    presupuesto = Presupuesto.desde_config()
    decision = presupuesto.puede_leer_pagina()
    if not decision:
        cortar(decision.motivo)
    lectura = leer_url(url, conexion=conexion)
    presupuesto.registrar_pagina()

El acumulado es lo que se registra en `ejecuciones` al terminar: tokens de
entrada y salida, búsquedas, páginas leídas e iteraciones.
"""

from __future__ import annotations

import dataclasses
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from opus_auspex.config import ErrorConfiguracion, Precios, cargar_precios
from opus_auspex.config import Presupuesto as TopesPresupuesto
from opus_auspex.tools.cache import marca

__all__ = [
    "RECURSO_BUSQUEDAS",
    "RECURSO_ITERACIONES",
    "RECURSO_PAGINAS",
    "RECURSO_TOKENS_ENTRADA",
    "RECURSO_TOKENS_SALIDA",
    "Consumo",
    "Decision",
    "Presupuesto",
]

#: Nombres de recurso. Son estables porque acaban en la ficha y en la base.
RECURSO_TOKENS_ENTRADA = "tokens_entrada"
RECURSO_TOKENS_SALIDA = "tokens_salida"
RECURSO_BUSQUEDAS = "busquedas"
RECURSO_PAGINAS = "paginas"
RECURSO_ITERACIONES = "iteraciones"


@dataclass(frozen=True)
class Decision:
    """Si la siguiente llamada cabe y, si no cabe, qué tope se agotó.

    Se puede usar como condición (`if not presupuesto.puede_buscar()`), pero el
    motivo se lee del campo `motivo`: es lo que se cuenta al usuario.
    """

    permitido: bool
    recurso: str | None = None
    motivo: str | None = None

    def __bool__(self) -> bool:
        return self.permitido


@dataclass(frozen=True)
class Consumo:
    """Acumulado real de una ejecución. Es lo que se guarda en `ejecuciones`."""

    tokens_entrada: int = 0
    tokens_salida: int = 0
    busquedas: int = 0
    paginas_leidas: int = 0
    iteraciones: int = 0


def _cabe(
    consumido: int,
    tope: int,
    recurso: str,
    etiqueta: str,
    pedido: int,
    reservado: int = 0,
) -> Decision:
    """Compara el acumulado más lo pedido contra el tope y explica el resultado.

    `reservado` son unidades apartadas para el turno de cierre: cuentan como
    gastadas al decidir si cabe una llamada de trabajo y dejan de contar cuando
    el cierre las pide. Sin esa reserva el cierre nunca cabe, porque siempre
    pide más que la llamada que acaba de no caber.
    """
    if consumido + pedido + reservado <= tope:
        return Decision(permitido=True)
    apartado = f" ({reservado} reservados para el cierre)" if reservado else ""
    return Decision(
        permitido=False,
        recurso=recurso,
        motivo=(
            f"tope de {etiqueta} alcanzado: {consumido} de {tope}{apartado}; "
            f"la siguiente llamada pedía {pedido} más"
        ),
    )


class Presupuesto:
    """Acumulado y topes de **una** ejecución (una empresa, una pasada).

    No es compartido entre empresas: cada ejecución construye el suyo, porque
    los topes de `config/precios.yaml` son por empresa.
    """

    def __init__(self, topes: TopesPresupuesto) -> None:
        self.topes = topes
        self._consumo = Consumo()

    @classmethod
    def desde_config(cls) -> Presupuesto:
        """Construye el presupuesto con los topes reales de `config/precios.yaml`."""
        return cls(cargar_precios().presupuesto)

    @classmethod
    def desde_precios(cls, precios: Precios) -> Presupuesto:
        """Igual que `desde_config`, cuando los precios ya están cargados."""
        return cls(precios.presupuesto)

    @property
    def consumo(self) -> Consumo:
        """Copia del acumulado: quien lo lea no puede alterar la cuenta."""
        return dataclasses.replace(self._consumo)

    # --- Consultas: se hacen ANTES de cada llamada -----------------------

    def puede_leer_pagina(self) -> Decision:
        """¿Cabe una página más? Se consulta antes de llamar a `leer_url`."""
        return _cabe(
            self._consumo.paginas_leidas,
            self.topes.max_paginas_leidas_por_empresa,
            RECURSO_PAGINAS,
            "páginas leídas",
            1,
        )

    def puede_buscar(self) -> Decision:
        """¿Cabe una búsqueda más? Se consulta antes de `buscar_en_fuente`."""
        return _cabe(
            self._consumo.busquedas,
            self.topes.max_busquedas_por_empresa,
            RECURSO_BUSQUEDAS,
            "búsquedas",
            1,
        )

    def puede_iterar(self, reservar: int = 0) -> Decision:
        """¿Cabe un turno más del modelo? Se consulta antes de llamarlo.

        `reservar` aparta turnos para el cierre: el bucle trabaja con uno
        reservado y `_intentar_cierre` lo pide sin reserva. Con un tope de 1 no
        se aparta nada, porque no quedaría turno de trabajo.
        """
        if reservar < 0:
            raise ValueError("la reserva no puede ser negativa")
        tope = self.topes.max_iteraciones_agente
        return _cabe(
            self._consumo.iteraciones,
            tope,
            RECURSO_ITERACIONES,
            "iteraciones",
            1,
            reservar if tope > reservar else 0,
        )

    def puede_gastar_tokens(
        self, entrada: int = 0, salida: int = 0, reservar: int = 0
    ) -> Decision:
        """¿Caben estos tokens? Se consulta antes de cada llamada al modelo.

        El primer argumento posicional son los tokens de **entrada**, que es lo
        que se estima antes de llamar. La salida se comprueba después, con el
        valor de `usage`, y también antes si se conoce.

        `reservar` aparta tokens de entrada para el mensaje de cierre. La
        reserva es solo de entrada: el cierre reenvía la misma conversación más
        un mensaje, y lo que crece es la entrada.
        """
        if entrada < 0 or salida < 0:
            raise ValueError("los tokens pedidos no pueden ser negativos")
        if reservar < 0:
            raise ValueError("la reserva no puede ser negativa")

        decision = _cabe(
            self._consumo.tokens_entrada,
            self.topes.max_tokens_entrada_por_empresa,
            RECURSO_TOKENS_ENTRADA,
            "tokens de entrada",
            entrada,
            reservar,
        )
        if not decision:
            return decision
        return _cabe(
            self._consumo.tokens_salida,
            self.topes.max_tokens_salida_por_empresa,
            RECURSO_TOKENS_SALIDA,
            "tokens de salida",
            salida,
        )

    def agotados(self) -> tuple[str, ...]:
        """Recursos que ya no admiten ni una unidad más, en orden fijo."""
        consumo, topes = self._consumo, self.topes
        agotados: list[str] = []
        if consumo.tokens_entrada >= topes.max_tokens_entrada_por_empresa:
            agotados.append(RECURSO_TOKENS_ENTRADA)
        if consumo.tokens_salida >= topes.max_tokens_salida_por_empresa:
            agotados.append(RECURSO_TOKENS_SALIDA)
        if consumo.busquedas >= topes.max_busquedas_por_empresa:
            agotados.append(RECURSO_BUSQUEDAS)
        if consumo.paginas_leidas >= topes.max_paginas_leidas_por_empresa:
            agotados.append(RECURSO_PAGINAS)
        if consumo.iteraciones >= topes.max_iteraciones_agente:
            agotados.append(RECURSO_ITERACIONES)
        return tuple(agotados)

    # --- Registro: se hace DESPUÉS de la llamada, con el consumo real -----

    def registrar_tokens(self, entrada: int = 0, salida: int = 0) -> None:
        """Anota los tokens que el proveedor dice haber cobrado en `usage`."""
        if entrada < 0 or salida < 0:
            raise ValueError("el consumo registrado no puede ser negativo")
        self._consumo = dataclasses.replace(
            self._consumo,
            tokens_entrada=self._consumo.tokens_entrada + entrada,
            tokens_salida=self._consumo.tokens_salida + salida,
        )

    def registrar_busqueda(self) -> None:
        """Anota una búsqueda hecha en una fuente."""
        self._consumo = dataclasses.replace(
            self._consumo, busquedas=self._consumo.busquedas + 1
        )

    def registrar_pagina(self) -> None:
        """Anota una página descargada con `leer_url`."""
        self._consumo = dataclasses.replace(
            self._consumo, paginas_leidas=self._consumo.paginas_leidas + 1
        )

    def registrar_iteracion(self) -> None:
        """Anota un turno del modelo, llame o no a una herramienta."""
        self._consumo = dataclasses.replace(
            self._consumo, iteraciones=self._consumo.iteraciones + 1
        )

    def resumen(self) -> str:
        """Línea legible del acumulado contra los topes, para el log y la ficha."""
        consumo, topes = self._consumo, self.topes
        return (
            f"tokens entrada {consumo.tokens_entrada}/{topes.max_tokens_entrada_por_empresa}"
            f" · tokens salida {consumo.tokens_salida}/{topes.max_tokens_salida_por_empresa}"
            f" · búsquedas {consumo.busquedas}/{topes.max_busquedas_por_empresa}"
            f" · páginas {consumo.paginas_leidas}/{topes.max_paginas_leidas_por_empresa}"
            f" · iteraciones {consumo.iteraciones}/{topes.max_iteraciones_agente}"
        )


def coste_llamada(
    precios: Precios, modelo: str, tokens_entrada: int, tokens_salida: int
) -> float:
    """Coste en euros de una llamada auxiliar, o 0 si el modelo no está tarifado."""
    try:
        return precios.coste_eur(modelo, tokens_entrada, tokens_salida)
    except ErrorConfiguracion:
        return 0.0


def registrar_ejecucion_auxiliar(
    conexion: sqlite3.Connection,
    *,
    tipo: str,
    rol: str,
    modelo: str,
    consumo: Consumo,
    coste_eur: float,
    ok: bool,
    error: str | None,
    respuesta_cruda: str | None,
    inicio: datetime,
    fin: datetime,
    prompt_hash: str,
    empresa_id: int | None,
) -> int:
    """Registra una ejecución auxiliar (`verificacion`, `confirmar_web`, etc.) y su interacción."""
    with conexion:
        cursor = conexion.execute(
            "INSERT INTO ejecuciones"
            " (inicio, fin, tipo, empresa_id, modelo, tokens_entrada, tokens_salida,"
            "  busquedas, paginas_leidas, coste_estimado_eur, resultado, error)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?)",
            (
                marca(inicio),
                marca(fin),
                tipo,
                empresa_id,
                modelo,
                consumo.tokens_entrada,
                consumo.tokens_salida,
                coste_eur,
                "ok" if ok else "error",
                error,
            ),
        )
        ejecucion_id = int(cursor.lastrowid or 0)
        if respuesta_cruda is not None:
            conexion.execute(
                "INSERT INTO interacciones_modelo"
                " (ejecucion_id, rol, modelo, prompt_hash, respuesta_cruda, herramienta,"
                "  url, http_status, creado_en)"
                " VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL, ?)",
                (
                    ejecucion_id,
                    rol,
                    modelo,
                    prompt_hash,
                    respuesta_cruda,
                    marca(fin),
                ),
            )
    return ejecucion_id
