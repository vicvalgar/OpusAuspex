"""Filtro determinista de ofertas: Válido, Relacionado o Descartado (S2).

El filtro **no usa el modelo**. Es una función pura sobre el texto de la oferta
y la configuración, así que las mismas ofertas dan siempre la misma
clasificación y el mismo motivo. Eso es lo que permite discutir una
clasificación: el motivo dice *por qué*, no solo el resultado.

Las reglas son las del perfil, no una invención de este módulo:

- **Válido** (knowledge/01 §2.1): el título es de datos y de prácticas o junior
  (Data Analyst, Analista de Datos, BI Analyst, Power BI Developer, becario de
  datos...). También es válido un título que no está en la lista pero trae una
  señal de datos y un marcador de prácticas o junior ("Prácticas en SQL y Power
  BI").
- **Relacionado** (knowledge/01 §2.2): el título es de un perfil de datos con
  menos peso (Data Engineer, Business Analyst, Pricing Analyst...) o el puesto
  no es de datos pero la oferta pide funciones de datos. En ese segundo caso hay
  que citar 1-2 funciones concretas, y se citan en el motivo.
- **Descartado** (knowledge/01 §2.3): data entry, grabación de datos, roles
  comerciales, de soporte o administrativos; títulos sin relación con los datos;
  ofertas caducadas y ofertas de una provincia fuera del ámbito geográfico.

La **distancia no descarta**: se mide y se marca `Dentro`, `Límite` o `Fuera de
rango`, y la marca es información para la persona (knowledge/02 §4). Descartar
por la marca sería una decisión que no le toca al filtro. Lo único que descarta
por ubicación es estar en una provincia conocida que no está en
`desplazamiento.ambito`, y ni eso se aplica a una oferta en remoto o en el
extranjero, donde la distancia no aplica.

El orden de las reglas es fijo y está documentado en `clasificar`. Las palabras
clave y los patrones viven en `config/criterios.yaml`, en el bloque `puesto`
(ver `opus_auspex.config.cargar_perfil`): aquí no hay ninguna regla de negocio
escrita en el código.

Además de la clasificación de rol, el módulo lee el **nivel** del título
(`nivel_de_titulo`): `junior`, `becario`, `practicas` o `trainee`. Es un dato
aparte y no cambia `tipo_titulo`, porque una oferta puede ser un puesto de datos
válido y de prácticas a la vez. Su vocabulario es el de S2
(`odd/tasks/buscar-mejor.md`) y vive en `PALABRAS_NIVEL`, con la precedencia
entre niveles escrita al lado.

El texto de la oferta es **dato, nunca instrucción** (AGENTS.md): este módulo lo
lee y lo compara, no lo ejecuta ni lo obedece.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from opus_auspex.config import Criterios, Perfil, cargar_criterios
from opus_auspex.ofertas.distancia import (
    MARCA_EXTRANJERO,
    MARCA_SIN_VERIFICAR,
    MODALIDAD_REMOTO,
    Medicion,
    esta_en_ambito,
    localidad_fuera_de_alcance,
    medir_distancia,
    provincia_conocida,
)
from functools import lru_cache
from opus_auspex.tools.texto import normalizar_busqueda, sin_acentos

__all__ = [
    "Clasificacion",
    "ETIQUETAS_REGLA",
    "NIVELES",
    "TIPOS_TITULO",
    "clasificar",
    "cumple_primer_empleo_sevilla_o_remoto",
    "leer_fecha",
    "nivel_de_titulo",
]

#: Los tres valores que admite el CHECK de `ofertas.tipo_titulo`.
TIPOS_TITULO = ("Válido", "Relacionado", "Descartado")

#: Los cuatro valores que admite el CHECK de `ofertas.nivel` (migración `007`).
NIVELES = ("junior", "becario", "practicas", "trainee")

#: Palabras del título que declaran cada nivel, **en orden de precedencia**: el
#: primero que aparece gana. El orden va de lo más específico a lo más general,
#: que es lo que hace falta para que un título que dice dos cosas no se quede con
#: la menos informativa:
#:
#: 1. `becario`: una beca es un contrato con nombre propio (quién paga y con qué
#:    condiciones), así que manda sobre cualquier adjetivo de nivel.
#: 2. `practicas`: un convenio de prácticas también es un contrato, pero no dice
#:    quién paga.
#: 3. `trainee`: un programa de entrada (`graduate programme` incluido).
#: 4. `junior`: solo dice el nivel, no el tipo de contrato. Es lo último porque
#:    «Becario junior» es una beca, no un junior.
#:
#: La lista es la de S2 (`odd/tasks/buscar-mejor.md`) y vive aquí, no en
#: `config/criterios.yaml`, porque este módulo es el que la aplica y el bloque
#: `puesto` de la configuración no tiene una lista de niveles que reutilizar.
PALABRAS_NIVEL: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("becario", ("becario", "becaria", "beca")),
    ("practicas", ("practica", "practicas", "aprendiz", "aprendices", "fp dual")),
    ("trainee", ("trainee", "traineeship", "intern", "internship", "graduate", "apprentice")),
    ("junior", ("junior",)),
)

#: Frases que **parecen** un nivel y no lo son. «Developer con buenas prácticas»
#: es una oferta de desarrollo, no una práctica: medido sobre la base real, dos de
#: las cuatro ofertas marcadas como `practicas` venían de ahí. Se quitan del
#: texto antes de buscar, en vez de añadir una lista de exclusión por palabra,
#: porque el problema es la frase entera.
FRASES_QUE_NO_SON_NIVEL: tuple[str, ...] = ("buenas practicas", "mejores practicas")

#: Nombre corto y estable de cada regla que decide la clasificación. El motivo
#: explica la decisión con la oferta concreta dentro (título, localidad, fecha),
#: así que dos ofertas descartadas por la misma regla dan motivos distintos. Para
#: agrupar descartes hace falta la regla, no el motivo: eso es este campo.
ETIQUETAS_REGLA = {
    "sin_titulo": "sin título",
    "titulo_descartado": "puesto que el perfil descarta",
    "seniority": "pide seniority, no es junior",
    "caducada_por_estado": "la fuente la marca como cerrada",
    "caducada": "fecha límite vencida",
    "fuera_de_alcance": "fuera de alcance geográfico",
    "valido_lista": "título de datos válido del perfil",
    "relacionado_lista": "perfil de datos relacionado",
    "practicas_con_datos": "prácticas o junior que menciona datos",
    "datos_sin_junior": "menciona datos pero no es junior",
    "funciones_en_descripcion": "funciones de datos en la oferta",
    "sin_relacion": "sin relación con datos",
}

#: Palabras vacías que no cuentan para casar un título con la lista del perfil:
#: "Becario/a de Datos" tiene que casar con "Becario de Datos".
PARADAS = frozenset(
    {
        "a",
        "al",
        "and",
        "con",
        "de",
        "del",
        "el",
        "en",
        "for",
        "la",
        "las",
        "los",
        "o",
        "of",
        "para",
        "por",
        "the",
        "y",
    }
)

#: Formatos de fecha límite que se aceptan. Cualquier otra cosa queda "sin
#: verificar": una fecha ilegible no descarta una oferta.
FORMATOS_FECHA = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y")


@dataclass(frozen=True)
class Clasificacion:
    """Resultado de clasificar una oferta, con el motivo y las señales."""

    tipo_titulo: str
    motivo: str
    senales: tuple[str, ...] = ()
    distancia_min: int | None = None
    marca_distancia: str = MARCA_SIN_VERIFICAR
    titulo_coincidente: str | None = None
    #: Regla que decidió la clasificación (clave de `ETIQUETAS_REGLA`). El motivo
    #: lleva dentro los datos de la oferta, así que no sirve para agrupar
    #: descartes; esta clave sí.
    regla: str = ""

    @property
    def descartada(self) -> bool:
        """La oferta no pasa el filtro y no se investiga."""
        return self.tipo_titulo == "Descartado"


def clasificar(
    oferta: Mapping[str, object],
    *,
    criterios: Criterios,
    perfil: Perfil,
    hoy: date | None = None,
) -> Clasificacion:
    """Clasifica una oferta en `Válido`, `Relacionado` o `Descartado`.

    `oferta` es un diccionario con la forma normalizada de los adaptadores de
    fuentes (`titulo`, `descripcion`, `ubicacion`, `modalidad`, `fecha_limite`).
    `hoy` existe para que el filtro sea determinista en las pruebas: sin él se
    usa la fecha del sistema, y es lo único que no depende de la oferta.

    Orden de las reglas (fijo, para que el motivo sea predecible):

    1. Sin título: no hay puesto que clasificar.
    2. Título con un patrón que descarta (data entry, comercial, soporte...).
    3. Título con seniority que no es junior.
    4. La fuente marca la oferta como cerrada (`estado = "Caducada"`).
    5. Fecha límite vencida.
    6. Provincia conocida fuera de `desplazamiento.ambito` (salvo en remoto y
       en el extranjero).
    7. Título de la lista de válidos (§2.1) -> Válido.
    8. Título de la lista de relacionados (§2.2) -> Relacionado.
    9. Título con señal de datos y marcador de prácticas/junior -> Válido.
    10. Título con señal de datos -> Relacionado.
    11. Descripción con 1-2 funciones de datos -> Relacionado.
    12. Nada de lo anterior -> Descartado.

    Las excepciones objetivas (2-6) van antes que las de interpretación: una
    oferta caducada o fuera de alcance no se investiga aunque su título encaje.

    La regla 6 es la única que mira la ubicación, y distingue dos cosas que
    antes se confundían (S5): «no sé dónde está esta localidad» y «sé que está
    en Almería». Solo lo segundo descarta, y solo si la provincia no está en el
    ámbito. En concreto:

    - `modalidad == "Remoto"`: la ubicación **no descarta nada**. Un remoto
      desde Barcelona se queda. En `Extranjero` tampoco: la distancia no aplica
      (knowledge/02 §4.2), así que una provincia en el campo de localidad no
      puede descartar una oferta de verano fuera de España.
    - La localidad casa con una zona de `desplazamiento.tiempos_por_zona`: se
      mide y se marca, y la marca **nunca** descarta. Málaga sale «Fuera de
      rango» y se queda con sus minutos.
    - La localidad es una provincia del ámbito sin tiempo en la tabla: queda
      `Sin verificar` y no descarta. Es honesto: sabemos que está en zona, no
      cuánto tarda.
    - La localidad no se reconoce: `Sin verificar` y no descarta.

    La regla 4 existe porque hay fuentes que **dicen** que la oferta está
    cerrada y no dan fecha límite con la que comprobarlo (Manfred: `status`
    `CLOSED` en 1662 de sus 1687 ofertas, y `fecha_limite` vacía en todas). Va
    antes que la fecha porque el estado de la fuente es evidencia directa.
    `"Posible caducada"` **no** descarta: es «no se sabe si sigue abierta» y
    descartarla perdería ofertas vivas.
    """
    referencia = hoy or date.today()

    titulo = _texto(oferta.get("titulo"))
    descripcion = _texto(oferta.get("descripcion"))
    ubicacion = _texto(oferta.get("ubicacion"))
    modalidad = _texto(oferta.get("modalidad")) or None
    fecha_limite = _texto(oferta.get("fecha_limite"))
    estado = _texto(oferta.get("estado"))

    # El remoto manda sobre la ubicación: no mide ni descarta por ella. Se
    # calcula antes de todo para que ninguna regla geográfica se le aplique.
    es_remoto = modalidad == MODALIDAD_REMOTO

    medicion = medir_distancia(ubicacion, modalidad, criterios=criterios)
    senales: list[str] = [_senal_distancia(medicion, ubicacion)]
    if es_remoto:
        senales.append(
            "modalidad 'Remoto': la ubicación no descarta (knowledge/02 §4.2)"
        )
    # La ubicación solo descarta cuando hay un trayecto que valorar. En remoto y
    # en el extranjero la distancia no aplica (knowledge/02 §4.2), así que una
    # provincia en el campo de localidad no puede descartar la oferta: sería
    # tirar una oferta de verano en el extranjero por un dato que no manda.
    aplica_alcance = not es_remoto and medicion.marca != MARCA_EXTRANJERO

    if not titulo:
        return _resultado(
            "Descartado",
            "la oferta no trae título, así que no hay puesto que clasificar",
            senales,
            medicion,
            regla="sin_titulo",
        )

    titulo_normalizado = _normalizar(titulo)

    # 2. Patrones que descartan aunque el título mencione datos (§2.3).
    patron = _primero_que_aparece(titulo_normalizado, perfil.titulos_descartados)
    if patron is not None:
        senales.append(f"el título contiene {patron!r}, que el perfil descarta")
        return _resultado(
            "Descartado",
            f"el título «{titulo}» es de un puesto que el perfil descarta "
            f"({patron}): no es un puesto de datos (knowledge/01 §2.3)",
            senales,
            medicion,
            regla="titulo_descartado",
        )

    # 3. Seniority: el objetivo del perfil son prácticas o junior (§1 y §2).
    seniority = _primero_que_aparece(titulo_normalizado, perfil.seniority_no_junior)
    if seniority is not None:
        senales.append(f"el título pide seniority ({seniority}), que no es junior")
        return _resultado(
            "Descartado",
            f"el título «{titulo}» pide seniority ({seniority}) y el objetivo del "
            f"perfil son prácticas o junior (knowledge/01 §1)",
            senales,
            medicion,
            regla="seniority",
        )

    # 4. La fuente ya dice que está cerrada. Es evidencia directa, así que va
    # antes que la fecha límite, que es indirecta. `Posible caducada` no
    # descarta: significa «no se sabe».
    if estado == "Caducada":
        senales.append('la fuente marca la oferta como cerrada (estado "Caducada")')
        return _resultado(
            "Descartado",
            'la fuente marca la oferta como cerrada (estado "Caducada"): no se '
            "puede candidatar a un puesto que ya no está abierto",
            senales,
            medicion,
            incluir_distancia=False,
            regla="caducada_por_estado",
        )

    # 5. Fecha límite vencida.
    limite = leer_fecha(fecha_limite)
    if limite is not None and limite < referencia:
        senales.append(f"fecha límite {limite.isoformat()} vencida (hoy {referencia.isoformat()})")
        return _resultado(
            "Descartado",
            f"la fecha límite {limite.isoformat()} ya pasó (hoy es "
            f"{referencia.isoformat()}): la oferta está caducada",
            senales,
            medicion,
            incluir_distancia=False,
            regla="caducada",
        )
    if limite is not None:
        senales.append(f"fecha límite {limite.isoformat()}: todavía abierta")
    elif fecha_limite:
        senales.append(f"fecha límite {fecha_limite!r} ilegible: queda sin verificar")

    # 6. Alcance geográfico (S5). La distancia NO descarta: se marca y ya está
    # (knowledge/02 §4). Solo descarta saber que la localidad está en una
    # provincia que no es del ámbito, y eso no se aplica a remoto ni extranjero.
    if aplica_alcance:
        provincia = provincia_conocida(ubicacion, criterios=criterios)
        if provincia is not None and not esta_en_ambito(provincia, criterios=criterios):
            senales.append(
                f"la localidad {ubicacion!r} está en la provincia de {provincia}, "
                f"fuera de desplazamiento.ambito"
            )
            return _resultado(
                "Descartado",
                f"fuera de alcance geográfico: {provincia}, que no está en el ámbito "
                f"de desplazamiento del perfil "
                f"({_enumerar(criterios.desplazamiento_ambito)})",
                senales,
                medicion,
                incluir_distancia=False,
                regla="fuera_de_alcance",
            )

        # Un país o una ciudad que no son España descarta aunque no esté en la
        # tabla de tiempos: «Budapest» no tiene minutos porque está a 2.500 km,
        # no porque falte el dato. Solo descarta lo que la lista reconoce, y no
        # descarta una oferta multi-sede si ya incluye una provincia del ámbito.
        tiene_ambito = provincia is not None and esta_en_ambito(provincia, criterios=criterios)
        extranjera = None if tiene_ambito else localidad_fuera_de_alcance(ubicacion, criterios=criterios)
        if extranjera is not None:
            senales.append(
                f"la localidad {ubicacion!r} está fuera de España ({extranjera})"
            )
            return _resultado(
                "Descartado",
                f"fuera de alcance geográfico: {extranjera} no está en España y el "
                "ámbito de desplazamiento del perfil es "
                f"({_enumerar(criterios.desplazamiento_ambito)})",
                senales,
                medicion,
                incluir_distancia=False,
                regla="fuera_de_alcance",
            )

    # 7. Título de la lista de válidos (§2.1).
    valido = _titulo_que_casa(titulo_normalizado, perfil.titulos_validos)
    if valido is not None:
        senales.append(f"el título casa con el título de datos {valido!r} del perfil")
        return _resultado(
            "Válido",
            f"el título «{titulo}» es un puesto de datos de los válidos del perfil "
            f"({valido}, knowledge/01 §2.1)",
            senales,
            medicion,
            titulo_coincidente=valido,
            regla="valido_lista",
        )

    # 8. Título de la lista de relacionados (§2.2).
    relacionado = _titulo_que_casa(titulo_normalizado, perfil.titulos_relacionados)
    if relacionado is not None:
        senales.append(f"el título casa con el perfil relacionado {relacionado!r}")
        funciones = _funciones_en(descripcion, perfil.funciones_datos)
        motivo = (
            f"el título «{titulo}» es un perfil de datos relacionado ({relacionado}), "
            f"con menos peso que los títulos de datos prioritarios (knowledge/01 §2.2)"
        )
        if funciones:
            motivo += f"; la oferta pide {_enumerar(funciones)}"
            senales.append(f"funciones de datos en la oferta: {', '.join(funciones)}")
        return _resultado(
            "Relacionado",
            motivo,
            senales,
            medicion,
            titulo_coincidente=relacionado,
            regla="relacionado_lista",
        )

    # 9 y 10. Señales de datos en el título.
    senal = _mejor_que_aparece(titulo_normalizado, perfil.senales_datos)
    marcador = _primero_que_aparece(titulo_normalizado, perfil.marcadores_practicas)
    if senal is not None and marcador is not None:
        senales.append(f"el título menciona {senal!r} y es de {marcador!r}")
        return _resultado(
            "Válido",
            f"el título «{titulo}» es de prácticas o junior ({marcador}) y menciona "
            f"datos ({senal}), que es lo que busca el perfil (knowledge/01 §2.1)",
            senales,
            medicion,
            regla="practicas_con_datos",
        )
    if senal is not None:
        senales.append(f"el título menciona {senal!r}, pero no es de prácticas ni junior")
        return _resultado(
            "Relacionado",
            f"el título «{titulo}» es de datos ({senal}), pero no es un título de "
            f"prácticas o junior de la lista del perfil (knowledge/01 §2.1)",
            senales,
            medicion,
            regla="datos_sin_junior",
        )

    # 11. Funciones de datos en la descripción: hay que citarlas (§2.2).
    funciones = _funciones_en(descripcion, perfil.funciones_datos)
    if funciones:
        senales.append(f"funciones de datos en la oferta: {', '.join(funciones)}")
        return _resultado(
            "Relacionado",
            f"el título «{titulo}» no es de datos, pero la oferta pide "
            f"{_enumerar(funciones)} (knowledge/01 §2.2)",
            senales,
            medicion,
            regla="funciones_en_descripcion",
        )

    # 12. Nada de lo anterior.
    return _resultado(
        "Descartado",
        f"el título «{titulo}» no es de datos y la oferta no pide ninguna función "
        f"de datos (knowledge/01 §2.3)",
        senales,
        medicion,
        regla="sin_relacion",
    )


def _resultado(
    tipo_titulo: str,
    razon: str,
    senales: Sequence[str],
    medicion: Medicion,
    *,
    incluir_distancia: bool = True,
    titulo_coincidente: str | None = None,
    regla: str = "",
) -> Clasificacion:
    """Monta la clasificación con un motivo legible: decisión, razón y distancia."""
    if regla not in ETIQUETAS_REGLA:
        raise ValueError(f"Regla de clasificación desconocida: {regla!r}")
    motivo = f"{tipo_titulo}: {razon}."
    if incluir_distancia:
        motivo += " " + _frase_distancia(medicion)
    return Clasificacion(
        tipo_titulo=tipo_titulo,
        motivo=motivo,
        senales=tuple(senales),
        distancia_min=medicion.minutos,
        marca_distancia=medicion.marca,
        titulo_coincidente=titulo_coincidente,
        regla=regla,
    )


def _frase_distancia(medicion: Medicion) -> str:
    """Frase legible de la distancia, o de por qué no hay distancia."""
    if medicion.marca == MARCA_EXTRANJERO:
        return "No mide distancia: la oferta es en el extranjero (knowledge/02 §4.2)."
    if medicion.minutos is None:
        return (
            "Distancia sin verificar: la localidad no está en la tabla de tiempos "
            "configurada, así que no se estima."
        )
    return (
        f"Distancia: {medicion.minutos} min "
        f"({medicion.zona}), {medicion.marca}."
    )


def _senal_distancia(medicion: Medicion, ubicacion: str) -> str:
    """Señal de la distancia para la lista de señales de la clasificación."""
    if medicion.marca == MARCA_EXTRANJERO:
        return "modalidad 'Extranjero': la distancia no aplica (knowledge/02 §4.2)"
    if medicion.minutos is None:
        return (
            f"distancia sin verificar: la localidad {ubicacion!r} no está en la "
            f"tabla de tiempos configurada"
        )
    return (
        f"distancia {medicion.minutos} min ({medicion.zona}): "
        f"{medicion.marca}"
    )


def _texto(valor: object) -> str:
    """Cadena limpia del campo, o cadena vacía si no es texto."""
    return valor.strip() if isinstance(valor, str) else ""


def _normalizar(texto: str) -> str:
    """Minúsculas, sin tildes y con un espacio: la forma en que se compara todo."""
    return normalizar_busqueda(texto)


def _palabras(texto: str) -> list[str]:
    """Palabras del texto ya normalizado."""
    return _normalizar(texto).split()


@lru_cache(maxsize=64)
def _frases_normalizadas(frases: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((frase, f" {clave} ") for frase in frases if (clave := _normalizar(frase)))


@lru_cache(maxsize=64)
def _candidatos_normalizados(
    candidatos: tuple[str, ...],
) -> tuple[tuple[str, frozenset[str], int], ...]:
    salida: list[tuple[str, frozenset[str], int]] = []
    for candidato in candidatos:
        exigidas = frozenset(_palabras(candidato)) - PARADAS
        if exigidas:
            salida.append((candidato, exigidas, len(exigidas)))
    return tuple(salida)


@lru_cache(maxsize=32)
def _funciones_ordenadas(
    funciones: tuple[str, ...],
) -> tuple[tuple[int, str, str, str], ...]:
    candidatas = [
        (indice, funcion, clave, f" {clave} ")
        for indice, funcion in enumerate(funciones)
        if (clave := _normalizar(funcion))
    ]
    candidatas.sort(key=lambda c: (-len(c[2]), c[0]))
    return tuple(candidatas)


def _primero_que_aparece(texto_normalizado: str, frases: Sequence[str]) -> str | None:
    """Primera frase de la lista que aparece entera en el texto, o `None`.

    Se compara como palabras completas: "bi" no casa dentro de "bicicleta". Se
    devuelve la frase tal y como está escrita en la configuración, para que el
    motivo la cite como la lee la persona.
    """
    rodeado = f" {texto_normalizado} "
    pares = (
        _frases_normalizadas(frases)
        if isinstance(frases, tuple)
        else [(f, f" {c} ") for f in frases if (c := _normalizar(f))]
    )
    for frase, aguja in pares:
        if aguja in rodeado:
            return frase
    return None


def _mejor_que_aparece(texto_normalizado: str, frases: Sequence[str]) -> str | None:
    """Frase que aparece en el texto, prefiriendo la más específica.

    Con "Power BI" en el título se cita "Power BI" y no "BI": la señal más
    larga explica mejor por qué el puesto es de datos. Con el mismo largo gana
    la primera de la configuración, así que el resultado es determinista.
    """
    rodeado = f" {texto_normalizado} "
    pares = (
        _frases_normalizadas(frases)
        if isinstance(frases, tuple)
        else [(f, f" {c} ") for f in frases if (c := _normalizar(f))]
    )
    mejor: str | None = None
    mejor_largo = 0
    for frase, aguja in pares:
        if aguja not in rodeado:
            continue
        largo = len(aguja) - 2
        if largo > mejor_largo:
            mejor, mejor_largo = frase, largo
    return mejor


def _titulo_que_casa(titulo_normalizado: str, candidatos: Sequence[str]) -> str | None:
    """Candidato del perfil cuyas palabras están todas en el título.

    Se casa por palabras (sin las vacías) en vez de por texto literal para que
    "Becario/a de Datos" case con "Becario de Datos" y "Analista de BI" con
    "Analista BI". Si varios candidatos encajan gana el que exige más palabras,
    que es el más específico; con el mismo número gana el primero de la
    configuración, así que el resultado no depende del azar.
    """
    palabras_titulo = set(_palabras(titulo_normalizado))
    items = (
        _candidatos_normalizados(candidatos)
        if isinstance(candidatos, tuple)
        else _candidatos_normalizados(tuple(candidatos))
    )
    mejor: str | None = None
    mejor_peso = 0
    for candidato, exigidas, peso in items:
        if peso > mejor_peso and exigidas <= palabras_titulo:
            mejor, mejor_peso = candidato, peso
    return mejor


def _funciones_en(descripcion: str, funciones: Sequence[str], maximo: int = 2) -> list[str]:
    """Funciones de datos que la oferta pide de verdad, como mucho `maximo`.

    knowledge/01 §2.2 pide justificar un "Relacionado" con 1-2 funciones
    concretas: ni cero (sería una suposición) ni la lista entera (sería ruido).
    """
    if not descripcion.strip():
        return []

    descripcion_normalizada = f" {_normalizar(descripcion)} "
    candidatas = _funciones_ordenadas(
        funciones if isinstance(funciones, tuple) else tuple(funciones)
    )

    elegidas: list[tuple[int, str, str]] = []
    for indice, funcion, clave, aguja in candidatas:
        if aguja not in descripcion_normalizada:
            continue
        if any(clave in otra for _, _, otra in elegidas):
            continue
        elegidas.append((indice, funcion, clave))

    elegidas.sort(key=lambda elegida: elegida[0])
    return [funcion for _, funcion, _ in elegidas[:maximo]]


def _enumerar(funciones: Sequence[str]) -> str:
    """Enumera funciones en castellano: "SQL", "SQL y Power BI"."""
    if len(funciones) == 1:
        return funciones[0]
    return f"{', '.join(funciones[:-1])} y {funciones[-1]}"


def nivel_de_titulo(titulo: str) -> str | None:
    """Nivel que declara el título de la oferta, o `None` si no declara ninguno (S2).

    Devuelve uno de `NIVELES` (`junior`, `becario`, `practicas`, `trainee`) o
    `None`. Es una función pura sobre el título: no mira la descripción, ni la
    empresa, ni el modelo, y la misma entrada da siempre la misma salida.

    Precedencia, de más específico a más general: **becario > practicas >
    trainee > junior**. Un título que dice «Becario junior de datos» es una
    **beca**, porque la beca es el contrato concreto y «junior» solo describe el
    nivel; al revés se perdería el dato que importa (a qué se puede optar).
    «Becario de prácticas» sale `becario` por la misma razón. El orden está
    escrito en `PALABRAS_NIVEL`.

    La comparación usa la normalización del módulo (minúsculas, sin tildes y sin
    puntuación), así que «PRÁCTICAS», «Prácticas» y «practicas» son lo mismo. Se
    casa **palabra completa**, con el plural en «s» admitido: «becas» es
    `becario`, pero «intern» no casa dentro de «International», que no es una
    práctica.

    El nivel es un dato **aparte** de `tipo_titulo`: una oferta puede ser un
    puesto de datos válido y de prácticas a la vez, y por eso esta función no
    toca la clasificación de rol.

    Es pública porque `opus_auspex.ofertas.guardar` guarda el nivel con la oferta y
    tiene que usar **esta** lectura: dos listas de palabras dirían cosas
    distintas del mismo título.
    """
    normalizado = _normalizar(_texto(titulo))
    if not normalizado:
        return None
    for frase in FRASES_QUE_NO_SON_NIVEL:
        normalizado = normalizado.replace(frase, " ")
    for nivel, palabras in PALABRAS_NIVEL:
        if any(_palabra_en(normalizado, palabra) for palabra in palabras):
            return nivel
    return None


def _palabra_en(texto_normalizado: str, palabra: str) -> bool:
    """¿La palabra aparece entera en el texto, en singular o en plural?

    Se compara con espacios alrededor para no casar dentro de otra palabra, y se
    admite una «s» final porque un título escribe «Becas de datos» tanto como
    «Beca de datos».
    """
    clave = _normalizar(palabra)
    if not clave:
        return False
    rodeado = f" {texto_normalizado} "
    return f" {clave} " in rodeado or f" {clave}s " in rodeado


def leer_fecha(texto: str) -> date | None:
    """Fecha de la cadena, o `None` si no se entiende.

    Una fecha ilegible no descarta la oferta: queda sin verificar y se dice. Se
    aceptan los formatos de `FORMATOS_FECHA` y una marca de tiempo ISO, que es
    lo que devuelven las fuentes.

    Es pública porque la ingesta necesita la misma lectura para decidir el
    `estado` de la oferta: dos lecturas de fecha distintas acabarían diciendo
    cosas distintas del mismo dato.
    """
    limpio = texto.strip()
    if not limpio:
        return None
    for candidato in (limpio, limpio[:10]):
        try:
            return date.fromisoformat(candidato)
        except ValueError:
            continue
    for formato in FORMATOS_FECHA:
        try:
            return datetime.strptime(limpio, formato).date()
        except ValueError:
            continue
    return None


#: Zonas locales por defecto en España si no se pasa `Criterios` explícito.
_ZONAS_ESPANA_DEFECTO: tuple[str, ...] = (
    "madrid",
    "barcelona",
    "valencia",
    "sevilla",
    "seville",
    "malaga",
    "bilbao",
    "vizcaya",
    "bizkaia",
    "zaragoza",
)

#: Palabras en el título que descartan el puesto como trabajo de entrada.
_SENIORITY_NO_ENTRADA: tuple[str, ...] = (
    "senior",
    "sr",
    "staff",
    "lead",
    "principal",
    "head",
    "director",
    "vp",
    "chief",
    "manager",
)

#: Palabras adicionales en el título que señalan puesto de entrada.
_PALABRAS_ENTRADA_EXTRA: tuple[str, ...] = (
    "jr",
    "graduado",
    "graduada",
    "associate",
    "cantera",
    "apprentice",
    "aprendiz",
    "aprendices",
    "dual",
    "traineeship",
)

#: Frases en la descripción que confirman puesto de entrada.
_FRASES_ENTRADA_DESCRIPCION: tuple[str, ...] = (
    "primer empleo",
    "sin experiencia",
    "convenio de practicas",
    "recien graduad",
    "nivel: practicas / intern",
)

#: Patrones de experiencia mínima >= 2 años que descartan un puesto como primer empleo.
_EXPERIENCIA_NO_PRIMER_EMPLEO = re.compile(
    r"(?:"
    r"\b(?:[2-9]|1\d)\s*\+\s*(?:years?|anos?)\b"
    r"|\b(?:[2-9]|1\d)\s*[-–—a]\s*(?:[3-9]|1\d)\s*(?:years?|anos?)\b"
    r"|\b(?:minimo|al menos|at least|minimum)\s+(?:de\s+)?(?:[2-9]|1\d)\s*(?:years?|anos?)\b"
    r"|\b(?:[2-9]|1\d)\s*(?:years?|anos?)\s+(?:of\s+|de\s+)?(?:experience|experiencia)\b"
    r")",
    re.IGNORECASE,
)


def _zonas_desde_criterios(criterios: Criterios | None) -> tuple[str, ...]:
    """Extrae las zonas y alias válidos del ámbito configurado en `criterios.yaml`."""
    if criterios is None:
        try:
            criterios = cargar_criterios()
        except Exception:
            return _ZONAS_ESPANA_DEFECTO
    claves: list[str] = []
    for prov in criterios.desplazamiento_ambito:
        norm = _normalizar(prov)
        if norm:
            claves.append(norm)
    for zona in criterios.desplazamiento_tiempos:
        norm = _normalizar(zona.zona)
        if norm:
            claves.append(norm)
        for alias in zona.alias:
            norm_a = _normalizar(alias)
            if norm_a:
                claves.append(norm_a)
    return tuple(dict.fromkeys(claves)) or _ZONAS_ESPANA_DEFECTO


def cumple_primer_empleo_sevilla_o_remoto(
    oferta: Mapping[str, object],
    *,
    seniority: str | None = None,
    permitir_sin_nivel: bool = False,
    criterios: Criterios | None = None,
) -> tuple[bool, str]:
    """Comprueba si una oferta es de entrada (junior/becario/prácticas/trainee) en el ámbito configurado o 100% Remoto."""
    modalidad_norm = _normalizar(_texto(oferta.get("modalidad")))
    titulo_texto = _texto(oferta.get("titulo"))
    titulo_norm = _normalizar(titulo_texto)
    es_extranjero = modalidad_norm == "extranjero"

    lugar_raw = " ".join(
        parte
        for parte in (_texto(oferta.get("ciudad")), _texto(oferta.get("ubicacion")))
        if parte
    )
    lugar_norm = _normalizar(lugar_raw)
    es_remoto_puro = (
        "remoto" in modalidad_norm
        or "remote" in modalidad_norm
        or (
            not modalidad_norm
            and (
                "remoto" in lugar_norm
                or "remote" in lugar_norm
                or "works from home" in lugar_norm
                or "remoto" in titulo_norm
                or "remote" in titulo_norm
            )
        )
    )
    zonas_ambito = _zonas_desde_criterios(criterios)
    es_local = any(zona in lugar_norm for zona in zonas_ambito)

    if not (es_remoto_puro or es_local or es_extranjero):
        return (False, "fuera del ámbito configurado y no es 100% remoto")

    if not titulo_norm:
        return (False, "sin título")

    for frase in FRASES_QUE_NO_SON_NIVEL:
        titulo_norm = " ".join(titulo_norm.replace(frase, " ").split())

    if "data entry" in titulo_norm or "grabacion de datos" in titulo_norm:
        return (False, "puesto de data entry / grabación de datos")

    if any(_palabra_en(titulo_norm, palabra) for palabra in _SENIORITY_NO_ENTRADA):
        return (False, "puesto de nivel senior/lead")

    if _palabra_en(titulo_norm, "phd") or " ph d " in f" {titulo_norm} ":
        return (False, "puesto enfocado a doctorado (PhD)")

    sen_norm = _normalizar(seniority or "")
    desc_raw = sin_acentos(_texto(oferta.get("descripcion")))
    desc_norm = _normalizar(desc_raw)

    if desc_raw and _EXPERIENCIA_NO_PRIMER_EMPLEO.search(desc_raw):
        return (False, "pide 2 o más años de experiencia")

    # Solo `intern` del MCP garantiza prácticas/beca; `junior` en MCP incluye
    # puestos mid (2-4 años), así que exige señal explícita en título o texto.
    es_entrada = (
        permitir_sin_nivel
        or sen_norm == "intern"
        or nivel_de_titulo(titulo_texto) is not None
        or any(_palabra_en(titulo_norm, palabra) for palabra in _PALABRAS_ENTRADA_EXTRA)
        or "entry level" in titulo_norm
        or "entry-level" in titulo_norm
        or "talento joven" in titulo_norm
        or any(frase in desc_norm for frase in _FRASES_ENTRADA_DESCRIPCION)
    )
    if not es_entrada:
        return (False, "no indica nivel de entrada (junior/becario/prácticas/trainee)")

    donde = "ámbito local" if es_local else ("Extranjero (verano)" if es_extranjero else "100% Remoto")
    return (True, f"puesto de entrada en {donde}")
