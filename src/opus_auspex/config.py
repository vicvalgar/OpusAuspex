"""Carga y validación de la configuración YAML.

Una sola puerta de entrada para `config/`. Si un archivo falta, no parsea o no
tiene la forma esperada, se lanza `ErrorConfiguracion` con un mensaje que dice
qué archivo y qué clave fallan. Nada de valores por defecto silenciosos: un
tope ausente es un error, no un cero.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from opus_auspex.tools.texto import sin_acentos

RAIZ = Path(__file__).resolve().parents[2]
DIR_CONFIG = RAIZ / "config"

# Claves obligatorias del bloque `politica` de config/fuentes.yaml.
CLAVES_POLITICA = (
    "allowlist_estricta",
    "robots_si_falla",
    "robots_cache_horas",
    "rate_limit_por_dominio_seg",
    "reintentos",
    "backoff_seg",
    "timeout_seg",
    "cache_dias",
    "max_caracteres_por_pagina",
    "max_paginas_candidatas",
    "marcadores_pagina_inexistente",
    "rutas_de_entrada",
    "tlds_de_otros_paises",
    "user_agent",
)

# Secciones de config/fuentes.yaml que declaran dominios.
SECCIONES_CON_DOMINIOS = (
    "oficiales",
    "prensa",
    "plataformas_permitidas",
    "directorios_de_partida",
    "prohibidas",
)

# Criterios que puntúa el modelo. `carga_desplazamiento` la calcula el código.
CRITERIOS_DEL_MODELO = (
    "madurez_datos_y_stack",
    "reputacion_y_conflictos",
    "salud_financiera",
)
CRITERIO_DESPLAZAMIENTO = "carga_desplazamiento"
CRITERIO_ESCALA = "escala_y_solidez"
CRITERIO_ACCESO = "acceso_junior_y_practicas"
CRITERIOS_DE_CODIGO = (
    CRITERIO_DESPLAZAMIENTO,
    CRITERIO_ESCALA,
    CRITERIO_ACCESO,
)


class ErrorConfiguracion(Exception):
    """La configuración no se puede cargar o no tiene la forma esperada."""


@dataclass(frozen=True)
class Politica:
    """Política de descarga y allowlist de dominios."""

    allowlist_estricta: bool
    robots_si_falla: str
    robots_cache_horas: int
    rate_limit_por_dominio_seg: float
    reintentos: int
    backoff_seg: tuple[int, ...]
    timeout_seg: int
    cache_dias: int
    max_caracteres_por_pagina: int
    max_paginas_candidatas: int
    #: Marcas de "página no encontrada" que `leer_url` busca al principio del
    #: texto extraído (S6). Van en minúsculas y sin tildes en el archivo, y la
    #: comparación normaliza igual, así que una errata de mayúsculas o de tilde
    #: no cambia el resultado. Son configuración y no código porque cada sitio
    #: escribe su "no encontrada" a su manera.
    marcadores_pagina_inexistente: tuple[str, ...]
    #: Rutas de entrada que se prueban, **en orden**, cuando la raíz de la web
    #: resuelta no se puede leer (S1). Son caminos del mismo host ("/es/",
    #: "/contacto"), no URLs: la raíz de un sitio puede responder 404 o ser un
    #: soft-404 y el sitio seguir teniendo contenido. Se usa la primera que se
    #: lea; una lectura fallida no gasta página.
    rutas_de_entrada: tuple[str, ...]
    #: Códigos de país que **no** son la web de una empresa española (S1). Un
    #: host cuyo TLD esté aquí se descarta en `resolver_web_empresa`, igual que
    #: uno que falla el filtro de sensatez: medido, `Sanfire` resolvía
    #: `sanfire.in` (India) y `Norus` resolvía `norus.cl` (Chile), y las dos
    #: dieron cobertura 0. Los genéricos (`com`, `net`, `org`, `eu`, `io`) y `es`
    #: no van en la lista, porque muchas empresas españolas los usan. Se escribe
    #: sin punto y en minúsculas, como la última etiqueta del host.
    tlds_de_otros_paises: tuple[str, ...]
    user_agent: str
    dominios_permitidos: frozenset[str]
    dominios_prohibidos: frozenset[str]


#: Longitud mínima de la clave normalizada de una agencia. La detección casa el
#: nombre de la agencia como palabras completas dentro del nombre del anunciante
#: y del texto de la oferta, así que una clave de dos letras marcaría casi
#: cualquier oferta: es un error de configuración, no una lista corta.
MIN_CARACTERES_AGENCIA = 3


@dataclass(frozen=True)
class Agencia:
    """Una agencia o consultora de selección que contrata para terceros.

    `nombre` es el de la lista de `config/fuentes.yaml`, `dominios` los suyos y
    `clave` el nombre ya normalizado con `clave_zona`, que es contra lo que
    compara `opus_auspex.ofertas.agencia`. Los dominios son **información**, no una
    fuente: no entran en la allowlist de descarga (una agencia no se lee, se
    reconoce).
    """

    nombre: str
    dominios: tuple[str, ...] = ()
    clave: str = ""


#: Claves obligatorias del bloque `correo` de config/fuentes.yaml (S5, S6).
CLAVES_CORREO = (
    "servidor",
    "puerto",
    "carpeta",
    "buzon",
    "remitentes",
    "reenviadores",
    "destinatarios_aceptados",
)


@dataclass(frozen=True)
class Correo:
    """El buzón dedicado del que se leen las alertas de empleo (S5).

    `buzon` es **la** dirección declarada: solo se procesan los correos cuyo
    destinatario es esa, y si está vacía la función está apagada (`activo` es
    `False` y no se abre ninguna conexión). `remitentes` son dominios, no
    direcciones: se acepta cualquier remitente de esos dominios o de sus
    subdominios, porque las alertas salen de direcciones que cambian
    (`jobalerts-noreply@`, `messages-noreply@`...).

    `reenviadores` son **direcciones exactas** (S6): la persona reenvía la
    alerta desde su cuenta y el remitente deja de ser un dominio de
    `remitentes`. Sigue siendo lista blanca: la dirección que no está, no se
    lee, y el dominio de un reenviador no se acepta por sí solo. Tampoco entra
    en la allowlist de descarga: autorizar un reenvío no autoriza descargar ese
    dominio.

    `destinatarios_aceptados` son **direcciones exactas** además del buzón
    (S14): el reenvío **automático** de Gmail no reescribe el `To:`, así que la
    alerta llega al buzón dirigida a la cuenta personal. Sin esta lista habría
    que reenviar a mano cada correo, que es justo lo que se quiere evitar. Sigue
    siendo lista blanca: la dirección que no está, no se lee.

    La contraseña **no** está aquí: va en `.env` como `CORREO_CLAVE`.
    """

    servidor: str
    puerto: int
    carpeta: str
    buzon: str
    remitentes: tuple[str, ...] = ()
    reenviadores: tuple[str, ...] = ()
    destinatarios_aceptados: tuple[str, ...] = ()

    @property
    def activo(self) -> bool:
        """La función está encendida: hay una dirección declarada."""
        return bool(self.buzon.strip())

    @property
    def destinatarios(self) -> frozenset[str]:
        """Direcciones cuyo correo se procesa: el buzón y las aceptadas."""
        propias = {self.buzon.strip().lower()} if self.buzon.strip() else set()
        return frozenset(propias | {d.strip().lower() for d in self.destinatarios_aceptados})


@dataclass(frozen=True)
class ZonaTiempo:
    """Una zona de la tabla de tiempos precalculados desde la ubicación de origen (S3).

    `zona` es el nombre canónico, `alias` las localidades o formas con las que
    aparece en las ofertas y `minutos` el trayecto en coche. Los minutos no
    están en el código: salen de `desplazamiento.tiempos_por_zona`.
    """

    zona: str
    minutos: int
    alias: tuple[str, ...] = ()


@dataclass(frozen=True)
class Perfil:
    """Reglas del puesto que aplica el filtro determinista de ofertas (S2).

    Son las listas del bloque `puesto` de `config/criterios.yaml`. Las reglas
    que las usan (qué es válido, qué es relacionado y qué se descarta) están en
    `knowledge/01_perfil_y_criterios.md` §2.1-§2.3; aquí solo viven las
    palabras, para poder ajustarlas sin tocar código.
    """

    titulos_validos: tuple[str, ...]
    titulos_relacionados: tuple[str, ...]
    titulos_descartados: tuple[str, ...]
    senales_datos: tuple[str, ...]
    marcadores_practicas: tuple[str, ...]
    funciones_datos: tuple[str, ...]
    seniority_no_junior: tuple[str, ...] = ()


@dataclass(frozen=True)
class Criterios:
    """Criterios de puntuación en formato máquina."""

    version: int
    pesos: dict[str, float]
    cobertura_minima_para_banda: float
    confianza_alta_desde: float
    confianza_media_desde: float
    bandas: tuple[tuple[float, str], ...]
    banda_excluida: str
    banda_cobertura_insuficiente: str
    desempate_margen: float
    desplazamiento_cortes: tuple[int, ...]
    desplazamiento_matriz: dict[str, tuple[int, ...]]
    desplazamiento_extranjero: int
    desplazamiento_fuera_de_rango: int
    desplazamiento_tiempos: tuple[ZonaTiempo, ...]
    #: Provincias que el filtro considera dentro del ámbito geográfico (S5).
    #: Es la decisión del usuario, no una regla del código.
    desplazamiento_ambito: tuple[str, ...]
    #: Todas las provincias españolas, para reconocer «esto es una provincia y
    #: no está en el ámbito» y poder descartar con motivo.
    desplazamiento_provincias: tuple[str, ...]
    #: Países y ciudades que no son España. Una oferta con esa localidad se
    #: descarta por alcance aunque la tabla de tiempos no la traiga: no tener
    #: minutos no es lo mismo que estar fuera del país.
    desplazamiento_fuera_de_alcance: tuple[str, ...]
    min_criterios_para_nota: int = 3
    escala_tramos: tuple[tuple[int, float], ...] = ()
    acceso_notas: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class ModeloPrecio:
    """Precio de lista de un modelo, en la moneda en que factura el proveedor."""

    id: str
    proveedor: str
    rol: str
    usd_por_millon_entrada: float
    usd_por_millon_salida: float

    def coste_usd(self, tokens_entrada: int, tokens_salida: int) -> float:
        """Coste de una llamada en la moneda de facturación (USD)."""
        return (
            tokens_entrada / 1_000_000 * self.usd_por_millon_entrada
            + tokens_salida / 1_000_000 * self.usd_por_millon_salida
        )


@dataclass(frozen=True)
class Presupuesto:
    """Topes por empresa. Se consultan ANTES de cada llamada a herramienta."""

    max_tokens_entrada_por_empresa: int
    max_tokens_salida_por_empresa: int
    max_busquedas_por_empresa: int
    max_paginas_leidas_por_empresa: int
    max_iteraciones_agente: int
    #: Empresas por pasada del comando `opus-auspex lote`. Es un tope de gasto, no
    #: una regla del código: el plan de la Fase 3 fija 7.
    max_empresas_por_lote: int
    #: Intentos de evaluación por empresa antes de salir de la cola de la tanda.
    #: Es un tope de gasto: una empresa que falla siempre se pagaría en cada
    #: pasada para no dejar rastro, así que se le dan N oportunidades y después
    #: se deja fuera (la tanda dice cuántas quedaron así).
    max_intentos_por_empresa: int
    #: Ofertas por pasada del comando `opus-auspex empleador`. También es un tope de
    #: gasto: cada oferta es una llamada al modelo, y con 43 ofertas útiles de
    #: golpe la factura sube sin que nadie lo note.
    max_ofertas_por_pasada_empleador: int
    #: Candidatas por pasada del comando `opus-auspex descubrir`. El descubrimiento
    #: no llama al modelo, pero cada candidata es una evaluación futura: sin
    #: tope, una pasada puede dejar 200 empresas en la base y la lista deja de
    #: revisarse a mano, que es lo único que la hace útil.
    max_candidatas_por_pasada: int
    max_caracteres_contexto: int
    aviso_gasto_mensual_eur: float
    #: Tope de caracteres del dossier único en `extractor_rapido`. Opcional en
    #: YAML antiguos: si falta, hereda `max_caracteres_contexto`.
    max_caracteres_dossier_rapido: int = 12000


@dataclass(frozen=True)
class Verificacion:
    """Cuándo un dato deja de ser fresco y cuándo hay que volver a mirarlo.

    Es el bloque `verificacion` de `config/criterios.yaml`, y vive ahí y no en
    `config/precios.yaml` porque no es dinero: es una regla de frescura de los
    datos, de la misma familia que las bandas o la cobertura mínima. Los precios
    y los topes de gasto dicen cuánto se puede gastar; esto dice cuándo un dato
    guardado ya no sirve.

    `oferta_posible_caducada_dias` es la antigüedad a partir de la cual una
    oferta se marca como posiblemente caducada sin comprobarla
    (knowledge/02 §3); la comprobación de vida de la Fase 6b no la usa, porque
    mira la oferta en su URL y no su antigüedad, pero se valida con el bloque
    porque es parte de su contrato. `reverificar_favoritas_cada_dias` es el
    umbral de la Fase 6b: una favorita cuya última evaluación es más antigua que
    esto se vuelve a mirar. `reverificar_nota_minima` es la nota a partir de la
    cual una favorita merece esa segunda pasada: por debajo no se gasta dinero en
    ella. `bloqueo_huerfano_minutos` es la antigüedad a partir de la cual un
    fichero de bloqueo se considera de un proceso muerto.
    """

    oferta_posible_caducada_dias: int
    reverificar_favoritas_cada_dias: int
    reverificar_nota_minima: float
    bloqueo_huerfano_minutos: int
    archivar_ofertas_dias: int = 14
    archivar_candidaturas_dias: int = 30


@dataclass(frozen=True)
class AliasDeUbicacion:
    """Bloque `filtros.alias_de_ubicacion` de `config/criterios.yaml` (S11).

    El filtro por ubicación del ranking busca lo que la persona escribe dentro
    de la ciudad de las ofertas. Como escribe «usa» y el dato guardado dice
    «United States», las equivalencias viven aquí y no en el código: `AGENTS.md`
    prohíbe los valores fijados en Python, y las formas con las que aparece una
    ubicación cambian con las fuentes que se vayan leyendo.

    `por_texto` está indexado por la clave normalizada (sin mayúsculas ni
    tildes), que es como busca el filtro, así que «USA» y «usá» encuentran la
    misma entrada del archivo.
    """

    por_texto: dict[str, tuple[str, ...]]

    def terminos(self, ubicacion: str) -> tuple[str, ...]:
        """Lo que se busca: lo escrito y, **además**, sus alias.

        Es aditivo a propósito. Si los alias sustituyeran al texto escrito, una
        entrada de config podría esconder coincidencias literales que hoy
        funcionan: escribir «usa» tiene que seguir encontrando una ciudad que
        diga «usa» y, además, «United States».
        """
        escrito = ubicacion.strip()
        if not escrito:
            return ()
        return (escrito, *self.por_texto.get(clave_de_ubicacion(escrito), ()))


#: Estados posibles de una keyword respecto al CV del candidato.
ESTADOS_CV: tuple[str, ...] = ("tengo", "falta")


@dataclass(frozen=True)
class DefinicionKeyword:
    """Una habilidad o tecnología declarada en `config/keywords.yaml`."""

    nombre: str
    categoria_id: str
    categoria: str
    alias: tuple[str, ...]
    estado_cv: str


@dataclass(frozen=True)
class CatalogoKeywords:
    """Catálogo completo de keywords agrupadas por categoría y estado de CV."""

    version: int
    keywords: tuple[DefinicionKeyword, ...]
    categorias: tuple[tuple[str, str], ...]

    def por_nombre(self) -> dict[str, DefinicionKeyword]:
        """Índice por nombre canónico para consultas rápidas."""
        return {kw.nombre: kw for kw in self.keywords}

    def estado_de(self, nombre: str) -> str:
        """Devuelve `tengo` o `falta` para una keyword."""
        clave = sin_acentos(nombre).strip().lower()
        for kw in self.keywords:
            if sin_acentos(kw.nombre).strip().lower() == clave:
                return kw.estado_cv
        return "falta"


@dataclass(frozen=True)
class Precios:
    """Precios de referencia y topes de gasto de `config/precios.yaml`."""

    version: int
    moneda_facturacion: str
    moneda_informe: str
    usd_por_eur: float
    modelos: dict[str, ModeloPrecio]
    proveedor_busqueda: str
    coste_usd_por_consulta: float
    presupuesto: Presupuesto

    def modelo(self, id_modelo: str) -> ModeloPrecio:
        """Devuelve el precio de un modelo o falla nombrando el que falta."""
        try:
            return self.modelos[id_modelo]
        except KeyError:
            raise ErrorConfiguracion(
                f"El modelo {id_modelo!r} no está en config/precios.yaml; "
                f"añádelo antes de usarlo para poder calcular el coste real"
            ) from None

    def coste_eur(self, id_modelo: str, tokens_entrada: int, tokens_salida: int) -> float:
        """Coste de una llamada convertido a la moneda del informe (EUR)."""
        if self.usd_por_eur <= 0:
            raise ErrorConfiguracion(
                "'usd_por_eur' en config/precios.yaml debe ser mayor que cero"
            )
        return self.modelo(id_modelo).coste_usd(tokens_entrada, tokens_salida) * self.usd_por_eur


@lru_cache(maxsize=32)
def _leer_yaml_cacheado(
    ruta_str: str, mtime_ns: int, tamano: int
) -> dict[str, Any]:
    del mtime_ns, tamano
    ruta = Path(ruta_str)
    try:
        datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ErrorConfiguracion(f"YAML inválido en {ruta.name}: {exc}") from exc
    if not isinstance(datos, dict):
        raise ErrorConfiguracion(f"{ruta.name} no contiene un objeto YAML en la raíz")
    return datos


def _leer_yaml(ruta: Path) -> dict[str, Any]:
    """Lee un YAML y comprueba que la raíz sea un objeto (cacheado por mtime)."""
    if not ruta.is_file():
        raise ErrorConfiguracion(f"No existe el archivo de configuración: {ruta}")
    resuelta = ruta.resolve()
    stat = resuelta.stat()
    return deepcopy(_leer_yaml_cacheado(str(resuelta), stat.st_mtime_ns, stat.st_size))


def _exigir(datos: dict[str, Any], clave: str, archivo: str) -> Any:
    """Devuelve `datos[clave]` o falla nombrando archivo y clave."""
    if clave not in datos:
        raise ErrorConfiguracion(f"Falta la clave {clave!r} en {archivo}")
    return datos[clave]


def clave_zona(texto: str) -> str:
    """Clave de comparación de zonas: minúsculas, sin tildes y con un espacio.

    "Aerópolis", "AEROPOLIS" y "  aéroPolis " son la misma zona. Vive aquí
    porque la tabla de tiempos es configuración: la validación y la búsqueda de
    `opus_auspex.ofertas.distancia` tienen que usar exactamente la misma clave, y si
    cada una normalizara a su manera una zona podría validar y no encontrarse.
    """
    sin_puntuacion = "".join(
        caracter if caracter.isalnum() else " " for caracter in sin_acentos(texto).lower()
    )
    return " ".join(sin_puntuacion.split())


def clave_de_ubicacion(texto: str) -> str:
    """Clave de comparación del filtro por ubicación: sin tildes ni mayúsculas.

    Vive aquí, junto a `clave_zona`, porque la validación del archivo y la
    búsqueda del filtro tienen que usar exactamente la misma clave: si cada una
    normalizara a su gusto, una entrada del YAML podría validar y no encontrarse
    nunca. No se quita la puntuación como en `clave_zona`: aquí se busca «lo
    escrito está dentro de la ciudad», y un punto o una coma son parte del
    texto que la persona puede escribir.
    """
    return sin_acentos(texto).strip().casefold()


def _exigir_dict(valor: Any, clave: str, archivo: str) -> dict[str, Any]:
    if not isinstance(valor, dict):
        raise ErrorConfiguracion(f"{clave!r} en {archivo} debe ser un objeto")
    return valor


def _exigir_lista(valor: Any, clave: str, archivo: str) -> list[Any]:
    if not isinstance(valor, list):
        raise ErrorConfiguracion(f"{clave!r} en {archivo} debe ser una lista")
    return valor


def _recolectar_dominios(fuentes: dict[str, Any], archivo: str) -> tuple[frozenset[str], frozenset[str]]:
    """Junta los dominios permitidos y los prohibidos de todas las secciones."""
    permitidos: set[str] = set()
    prohibidos: set[str] = set()

    for seccion in SECCIONES_CON_DOMINIOS:
        entradas = _exigir_lista(_exigir(fuentes, seccion, archivo), seccion, archivo)
        destino = prohibidos if seccion == "prohibidas" else permitidos
        for i, entrada in enumerate(entradas):
            entrada = _exigir_dict(entrada, f"{seccion}[{i}]", archivo)
            # `dominios` es obligatorio aunque sea vacío: `dominios: []` es una
            # decisión explícita, una clave ausente es un descuido de config.
            dominios = _exigir(entrada, "dominios", f"{archivo}:{seccion}[{i}]")
            if not isinstance(dominios, list):
                raise ErrorConfiguracion(
                    f"'dominios' en {seccion}[{i}] de {archivo} debe ser una lista"
                )
            for dominio in dominios:
                if not isinstance(dominio, str) or not dominio.strip():
                    raise ErrorConfiguracion(
                        f"Dominio inválido en {seccion}[{i}] de {archivo}: {dominio!r}"
                    )
                destino.add(dominio.strip().lower())

    return frozenset(permitidos), frozenset(prohibidos)


def cargar_fuentes(ruta: Path | None = None) -> Politica:
    """Carga `config/fuentes.yaml` y devuelve la política de descarga."""
    archivo = ruta or (DIR_CONFIG / "fuentes.yaml")
    datos = _leer_yaml(archivo)
    nombre = archivo.name

    politica = _exigir_dict(_exigir(datos, "politica", nombre), "politica", nombre)
    for clave in CLAVES_POLITICA:
        _exigir(politica, clave, f"{nombre}:politica")

    permitidos, prohibidos = _recolectar_dominios(datos, nombre)
    if politica["allowlist_estricta"] and not permitidos:
        raise ErrorConfiguracion(
            f"Allowlist estricta activada pero no hay ningún dominio permitido en {nombre}"
        )

    backoff = politica["backoff_seg"]
    if not isinstance(backoff, list) or not backoff:
        raise ErrorConfiguracion(f"'backoff_seg' en {nombre} debe ser una lista no vacía")

    # Una lista vacía apagaría la comprobación de S6 sin que nadie lo note: es
    # una decisión, no un descuido, así que se exige al menos una marca.
    marcadores = politica["marcadores_pagina_inexistente"]
    if not isinstance(marcadores, list) or not marcadores:
        raise ErrorConfiguracion(
            f"'marcadores_pagina_inexistente' en {nombre} debe ser una lista no vacía"
        )
    for marcador in marcadores:
        if not isinstance(marcador, str) or not marcador.strip():
            raise ErrorConfiguracion(
                "Marcador inválido en 'marcadores_pagina_inexistente' de "
                f"{nombre}: {marcador!r}"
            )

    # Igual que los marcadores: una lista vacía apagaría S1 en silencio, y una
    # ruta que no empieza por "/" no es una ruta —se pegaría al host y la
    # petición iría a otro sitio—, así que las dos cosas son error de
    # configuración y no una lista corta.
    rutas = politica["rutas_de_entrada"]
    if not isinstance(rutas, list) or not rutas:
        raise ErrorConfiguracion(
            f"'rutas_de_entrada' en {nombre} debe ser una lista no vacía"
        )
    for ruta in rutas:
        if not isinstance(ruta, str) or not ruta.strip().startswith("/"):
            raise ErrorConfiguracion(
                "Ruta de entrada inválida en 'rutas_de_entrada' de "
                f"{nombre}: {ruta!r}; debe empezar por '/'"
            )

    # Un TLD ajeno escrito con punto (".in") o vacío no casaría nunca con la
    # última etiqueta del host, así que la comprobación de S1 quedaría apagada
    # sin que nadie lo note: es una errata de configuración, no una lista corta.
    tlds = politica["tlds_de_otros_paises"]
    if not isinstance(tlds, list):
        raise ErrorConfiguracion(
            f"'tlds_de_otros_paises' en {nombre} debe ser una lista"
        )
    for tld in tlds:
        if not isinstance(tld, str) or not tld.strip() or "." in tld:
            raise ErrorConfiguracion(
                "TLD inválido en 'tlds_de_otros_paises' de "
                f"{nombre}: {tld!r}; se escribe sin punto (por ejemplo 'in')"
            )

    return Politica(
        allowlist_estricta=bool(politica["allowlist_estricta"]),
        robots_si_falla=str(politica["robots_si_falla"]),
        robots_cache_horas=int(politica["robots_cache_horas"]),
        rate_limit_por_dominio_seg=float(politica["rate_limit_por_dominio_seg"]),
        reintentos=int(politica["reintentos"]),
        backoff_seg=tuple(int(x) for x in backoff),
        timeout_seg=int(politica["timeout_seg"]),
        cache_dias=int(politica["cache_dias"]),
        max_caracteres_por_pagina=int(politica["max_caracteres_por_pagina"]),
        max_paginas_candidatas=int(politica["max_paginas_candidatas"]),
        marcadores_pagina_inexistente=tuple(m.strip() for m in marcadores),
        rutas_de_entrada=tuple(r.strip() for r in rutas),
        tlds_de_otros_paises=tuple(t.strip().lower() for t in tlds),
        user_agent=str(politica["user_agent"]),
        dominios_permitidos=permitidos,
        dominios_prohibidos=prohibidos,
    )


def cargar_agencias(ruta: Path | None = None) -> tuple[Agencia, ...]:
    """Carga el bloque `agencias` de `config/fuentes.yaml`.

    Una agencia es una empresa que **publica ofertas para terceros**, así que su
    nombre no dice quién contrata. La lista sirve para marcar esas ofertas y no
    gastar en ellas la extracción del empleador real.

    Va en un cargador aparte y no dentro de `cargar_fuentes` por dos motivos.
    Primero, porque sus dominios **no** son fuentes: si `agencias` entrara en
    `SECCIONES_CON_DOMINIOS`, la allowlist estricta empezaría a permitir
    descargar páginas de la agencia, que es justo lo que la política de descarga
    no quiere. Segundo, porque un archivo de fuentes sin este bloque debe poder
    seguir cargándose: lo que no puede pasar es que `cargar_agencias` devuelva
    una lista vacía en silencio, porque entonces la detección no marcaría nada y
    nadie se enteraría.

    Se exige: bloque presente y no vacío, `nombre` no vacío, `dominios`
    presente (aunque sea `[]`), clave normalizada de al menos
    `MIN_CARACTERES_AGENCIA` y sin repetidos. Un nombre repetido haría depender
    el resultado del orden de la lista, que es lo que no puede pasar en una
    detección determinista.
    """
    archivo = ruta or (DIR_CONFIG / "fuentes.yaml")
    datos = _leer_yaml(archivo)
    nombre = archivo.name

    entradas = _exigir_lista(_exigir(datos, "agencias", nombre), "agencias", nombre)
    if not entradas:
        raise ErrorConfiguracion(
            f"'agencias' en {nombre} no puede estar vacío: sin lista no se "
            "reconoce ninguna agencia y las ofertas de agencia se seguirían "
            "pagando"
        )

    agencias: list[Agencia] = []
    vistas: dict[str, str] = {}
    for i, entrada in enumerate(entradas):
        ruta_entrada = f"{nombre}:agencias[{i}]"
        entrada = _exigir_dict(entrada, f"agencias[{i}]", nombre)

        nombre_agencia = _exigir(entrada, "nombre", ruta_entrada)
        if not isinstance(nombre_agencia, str) or not nombre_agencia.strip():
            raise ErrorConfiguracion(
                f"'nombre' inválido en {ruta_entrada}: {nombre_agencia!r}"
            )
        nombre_agencia = nombre_agencia.strip()

        dominios_brutos = _exigir_lista(
            _exigir(entrada, "dominios", ruta_entrada),
            f"dominios de {nombre_agencia!r}",
            ruta_entrada,
        )
        dominios: list[str] = []
        for dominio in dominios_brutos:
            if not isinstance(dominio, str) or not dominio.strip():
                raise ErrorConfiguracion(
                    f"Dominio inválido en {ruta_entrada}: {dominio!r}"
                )
            dominios.append(dominio.strip().lower())

        clave = clave_zona(nombre_agencia)
        if not clave:
            raise ErrorConfiguracion(
                f"La agencia {nombre_agencia!r} de {ruta_entrada} no tiene nombre "
                "utilizable"
            )
        if len(clave) < MIN_CARACTERES_AGENCIA:
            raise ErrorConfiguracion(
                f"El nombre de la agencia {nombre_agencia!r} en {ruta_entrada} es "
                f"demasiado corto ({len(clave)} caracteres): la detección casa por "
                "palabras completas y un nombre tan corto marcaría ofertas de "
                "cualquier empresa"
            )
        if clave in vistas:
            raise ErrorConfiguracion(
                f"La agencia {nombre_agencia!r} está repetida en 'agencias' de "
                f"{nombre}: ya aparece como {vistas[clave]!r}"
            )

        vistas[clave] = nombre_agencia
        agencias.append(
            Agencia(nombre=nombre_agencia, dominios=tuple(dominios), clave=clave)
        )

    return tuple(agencias)


def cargar_correo(ruta: Path | None = None) -> Correo:
    """Carga el bloque `correo` de `config/fuentes.yaml` (S5).

    Va en un cargador aparte y no dentro de `cargar_fuentes` porque el correo no
    es una fuente web: no tiene dominios que descargar y su `buzon` vacío es un
    estado normal (la función está apagada), no un error. Lo que **sí** es un
    error es una errata que apagaría una salvaguarda sin que nadie lo note:

    - `puerto` que no es un entero entre 1 y 65535 (con comillas es texto).
    - `remitentes` que no es una lista, o con una entrada con `@` o sin punto:
      una dirección o un dominio suelto no casarían nunca con el remitente real.
    - `buzon` con texto que no es una dirección.
    - `reenviadores` que no es una lista, o con una entrada que no es una
      dirección completa o que lleva comodines (S6): `*@gmail.com` abriría la
      lista entera y dejaría de ser una lista blanca.
    - un buzón **encendido** sin ningún remitente aceptado: aceptaría cero
      correos y parecería que el buzón no recibe nada.
    """
    archivo = ruta or (DIR_CONFIG / "fuentes.yaml")
    datos = _leer_yaml(archivo)
    nombre = archivo.name

    bloque = _exigir_dict(_exigir(datos, "correo", nombre), "correo", nombre)
    for clave in CLAVES_CORREO:
        _exigir(bloque, clave, f"{nombre}:correo")

    servidor = bloque["servidor"]
    if not isinstance(servidor, str) or not servidor.strip():
        raise ErrorConfiguracion(
            f"'servidor' inválido en 'correo' de {nombre}: {servidor!r}"
        )

    # `isinstance(True, int)` es cierto en Python: un `puerto: true` no es un
    # puerto, así que los booleanos se rechazan a mano.
    puerto = bloque["puerto"]
    if isinstance(puerto, bool) or not isinstance(puerto, int):
        raise ErrorConfiguracion(
            "'puerto' en 'correo' de "
            f"{nombre} debe ser un número entero, sin comillas: {puerto!r}"
        )
    if not 1 <= puerto <= 65535:
        raise ErrorConfiguracion(
            f"'puerto' en 'correo' de {nombre} está fuera de rango: {puerto!r}"
        )

    carpeta = bloque["carpeta"]
    if not isinstance(carpeta, str) or not carpeta.strip():
        raise ErrorConfiguracion(
            f"'carpeta' inválida en 'correo' de {nombre}: {carpeta!r}"
        )

    buzon = bloque["buzon"]
    if not isinstance(buzon, str):
        raise ErrorConfiguracion(
            f"'buzon' inválido en 'correo' de {nombre}: {buzon!r}"
        )
    buzon = buzon.strip()
    if buzon and not _es_direccion(buzon):
        raise ErrorConfiguracion(
            "'buzon' en 'correo' de "
            f"{nombre} no es una dirección de correo: {buzon!r}. Vacío apaga la "
            "función; con texto tiene que ser una dirección completa"
        )

    remitentes_brutos = _exigir_lista(
        bloque["remitentes"], "remitentes de 'correo'", f"{nombre}:correo"
    )
    remitentes: list[str] = []
    for remitente in remitentes_brutos:
        if not isinstance(remitente, str) or not remitente.strip():
            raise ErrorConfiguracion(
                f"Dominio inválido en 'remitentes' de 'correo' en {nombre}: "
                f"{remitente!r}"
            )
        dominio = remitente.strip().lower()
        if "@" in dominio:
            raise ErrorConfiguracion(
                "'remitentes' de 'correo' en "
                f"{nombre} son dominios, no direcciones: {remitente!r}. Se "
                "escribe sin arroba (por ejemplo 'linkedin.com'), para que "
                "valga cualquier dirección de ese dominio"
            )
        if "." not in dominio or any(c in dominio for c in " /\\"):
            raise ErrorConfiguracion(
                f"Dominio inválido en 'remitentes' de 'correo' en {nombre}: "
                f"{remitente!r}; se escribe con su punto (por ejemplo "
                "'linkedin.com')"
            )
        remitentes.append(dominio)

    reenviadores_brutos = _exigir_lista(
        bloque["reenviadores"], "reenviadores de 'correo'", f"{nombre}:correo"
    )
    reenviadores: list[str] = []
    for reenviador in reenviadores_brutos:
        if not isinstance(reenviador, str) or not reenviador.strip():
            raise ErrorConfiguracion(
                f"Dirección inválida en 'reenviadores' de 'correo' en {nombre}: "
                f"{reenviador!r}"
            )
        direccion = reenviador.strip().lower()
        if "*" in direccion or "?" in direccion:
            raise ErrorConfiguracion(
                "'reenviadores' de 'correo' en "
                f"{nombre} no admite comodines: {reenviador!r}. Son direcciones "
                "exactas, una por línea (por ejemplo 'alguien@gmail.com'): un "
                "comodín abriría la lista entera y dejaría de ser lista blanca"
            )
        if not _es_direccion(direccion):
            raise ErrorConfiguracion(
                "'reenviadores' de 'correo' en "
                f"{nombre} son direcciones completas, no dominios: "
                f"{reenviador!r}. Se escribe con su arroba (por ejemplo "
                "'alguien@gmail.com'); el dominio suelto no casaría con ningún "
                "remitente"
            )
        reenviadores.append(direccion)

    destinatarios_brutos = _exigir_lista(
        bloque["destinatarios_aceptados"],
        "destinatarios_aceptados de 'correo'",
        f"{nombre}:correo",
    )
    destinatarios_aceptados: list[str] = []
    for aceptado in destinatarios_brutos:
        if not isinstance(aceptado, str) or not aceptado.strip():
            raise ErrorConfiguracion(
                "Dirección inválida en 'destinatarios_aceptados' de 'correo' en "
                f"{nombre}: {aceptado!r}"
            )
        direccion = aceptado.strip().lower()
        if "*" in direccion or "?" in direccion:
            raise ErrorConfiguracion(
                "'destinatarios_aceptados' de 'correo' en "
                f"{nombre} no admite comodines: {aceptado!r}. Son direcciones "
                "exactas: un comodín abriría la lista entera"
            )
        if not _es_direccion(direccion):
            raise ErrorConfiguracion(
                "'destinatarios_aceptados' de 'correo' en "
                f"{nombre} son direcciones completas, no dominios: {aceptado!r}"
            )
        destinatarios_aceptados.append(direccion)

    if buzon and not remitentes:
        raise ErrorConfiguracion(
            "'remitentes' de 'correo' en "
            f"{nombre} está vacío y 'buzon' no: el buzón está encendido y no "
            "aceptaría ningún correo. Pon los dominios de los que llegan las "
            "alertas o deja 'buzon' vacío para apagar la función"
        )

    return Correo(
        servidor=servidor.strip(),
        puerto=puerto,
        carpeta=carpeta.strip(),
        buzon=buzon,
        remitentes=tuple(remitentes),
        reenviadores=tuple(reenviadores),
        destinatarios_aceptados=tuple(destinatarios_aceptados),
    )


def _es_direccion(texto: str) -> bool:
    """Dice si el texto tiene forma de dirección de correo.

    No se valida la RFC entera: se comprueba lo que hace falta para que la
    comparación con el destinatario de un correo pueda funcionar (una arroba, y
    texto a los dos lados, sin espacios).
    """
    if texto.count("@") != 1 or any(c.isspace() for c in texto):
        return False
    local, dominio = texto.split("@")
    return bool(local) and "." in dominio and not dominio.startswith(".")


def cargar_criterios(ruta: Path | None = None) -> Criterios:
    """Carga `config/criterios.yaml` y valida los pesos y las bandas."""
    archivo = ruta or (DIR_CONFIG / "criterios.yaml")
    datos = _leer_yaml(archivo)
    nombre = archivo.name

    version = int(_exigir(datos, "version", nombre))
    puntuacion = _exigir_dict(_exigir(datos, "puntuacion", nombre), "puntuacion", nombre)
    pesos_brutos = _exigir_dict(_exigir(puntuacion, "pesos", nombre), "pesos", nombre)

    pesos = {str(k): float(v) for k, v in pesos_brutos.items()}
    esperados = set(CRITERIOS_DEL_MODELO) | set(CRITERIOS_DE_CODIGO)
    if set(pesos) != esperados:
        raise ErrorConfiguracion(
            f"Los pesos de {nombre} deben ser exactamente {sorted(esperados)}; "
            f"encontrados {sorted(pesos)}"
        )
    total = sum(pesos.values())
    if abs(total - 100.0) > 0.01:
        raise ErrorConfiguracion(f"Los pesos de {nombre} suman {total}, deben sumar 100")

    min_criterios = int(puntuacion.get("min_criterios_para_nota", 1))
    if min_criterios < 1:
        raise ErrorConfiguracion(
            f"'puntuacion.min_criterios_para_nota' en {nombre} debe ser >= 1"
        )

    escala_tramos: list[tuple[int, float]] = []
    escala_bloque = puntuacion.get("escala_y_solidez")
    if isinstance(escala_bloque, dict):
        tramos_brutos = _exigir_lista(
            _exigir(escala_bloque, "tramos", nombre),
            "puntuacion.escala_y_solidez.tramos",
            nombre,
        )
        for idx_t, tramo in enumerate(tramos_brutos):
            td = _exigir_dict(tramo, f"escala_y_solidez.tramos[{idx_t}]", nombre)
            escala_tramos.append(
                (int(_exigir(td, "min", nombre)), float(_exigir(td, "nota", nombre)))
            )
        escala_tramos.sort(key=lambda t: t[0], reverse=True)

    acceso_notas: list[tuple[str, float]] = []
    acceso_bloque = puntuacion.get("acceso_junior_y_practicas")
    if isinstance(acceso_bloque, dict):
        for clave_a, valor_a in acceso_bloque.items():
            acceso_notas.append((str(clave_a), float(valor_a)))

    confianza = _exigir_dict(
        _exigir(puntuacion, "confianza_global", nombre), "confianza_global", nombre
    )

    bandas_brutas = _exigir_lista(_exigir(puntuacion, "bandas", nombre), "bandas", nombre)
    bandas: list[tuple[float, str]] = []
    for i, banda in enumerate(bandas_brutas):
        banda = _exigir_dict(banda, f"bandas[{i}]", nombre)
        bandas.append((float(_exigir(banda, "min", nombre)), str(_exigir(banda, "decision", nombre))))
    bandas.sort(key=lambda b: b[0], reverse=True)

    desempate_margen = float(_exigir(puntuacion, "desempate_margen", nombre))
    if desempate_margen < 0:
        raise ErrorConfiguracion(
            f"'puntuacion.desempate_margen' en {nombre} no puede ser negativo"
        )

    desplazamiento = _exigir_dict(
        _exigir(datos, "desplazamiento", nombre), "desplazamiento", nombre
    )
    fuera_de_rango = int(_exigir(desplazamiento, "fuera_de_rango_mas_de", nombre))

    cortes_brutos = _exigir_lista(
        _exigir(desplazamiento, "cortes_min", nombre),
        "desplazamiento.cortes_min",
        nombre,
    )
    cortes = tuple(int(corte) for corte in cortes_brutos)
    if not cortes:
        raise ErrorConfiguracion(
            f"'desplazamiento.cortes_min' en {nombre} debe traer al menos un corte"
        )
    if list(cortes) != sorted(set(cortes)):
        raise ErrorConfiguracion(
            f"'desplazamiento.cortes_min' en {nombre} debe ser creciente y sin "
            f"repetidos; encontrados {list(cortes)}"
        )
    if cortes[-1] >= fuera_de_rango:
        raise ErrorConfiguracion(
            f"El último corte de 'desplazamiento.cortes_min' en {nombre} "
            f"({cortes[-1]}) debe ser menor que 'fuera_de_rango_mas_de' "
            f"({fuera_de_rango})"
        )

    tiempos = _cargar_tiempos_por_zona(desplazamiento, nombre)
    provincias, ambito, fuera_de_alcance = _cargar_ambito_geografico(
        desplazamiento, nombre
    )

    matriz_bruta = _exigir_dict(
        _exigir(desplazamiento, "matriz", nombre), "desplazamiento.matriz", nombre
    )
    columnas = len(cortes) + 1
    matriz: dict[str, tuple[int, ...]] = {}
    for modalidad, fila in matriz_bruta.items():
        if not isinstance(fila, list) or len(fila) != columnas:
            raise ErrorConfiguracion(
                f"La fila {modalidad!r} de desplazamiento.matriz en {nombre} "
                f"debe tener {columnas} valores: uno por cada tramo que abren "
                f"los cortes {list(cortes)} y el que llega hasta {fuera_de_rango}"
            )
        matriz[str(modalidad)] = tuple(int(x) for x in fila)

    return Criterios(
        version=version,
        pesos=pesos,
        cobertura_minima_para_banda=float(
            _exigir(puntuacion, "cobertura_minima_para_banda", nombre)
        ),
        confianza_alta_desde=float(_exigir(confianza, "alta_desde", nombre)),
        confianza_media_desde=float(_exigir(confianza, "media_desde", nombre)),
        bandas=tuple(bandas),
        banda_excluida=str(_exigir(puntuacion, "banda_excluida", nombre)),
        banda_cobertura_insuficiente=str(
            _exigir(puntuacion, "banda_cobertura_insuficiente", nombre)
        ),
        desempate_margen=desempate_margen,
        desplazamiento_cortes=cortes,
        desplazamiento_matriz=matriz,
        desplazamiento_extranjero=int(_exigir(desplazamiento, "extranjero", nombre)),
        desplazamiento_fuera_de_rango=fuera_de_rango,
        desplazamiento_tiempos=tiempos,
        desplazamiento_ambito=ambito,
        desplazamiento_provincias=provincias,
        desplazamiento_fuera_de_alcance=fuera_de_alcance,
        min_criterios_para_nota=min_criterios,
        escala_tramos=tuple(escala_tramos),
        acceso_notas=tuple(acceso_notas),
    )


def _cargar_tiempos_por_zona(
    desplazamiento: dict[str, Any], archivo: str
) -> tuple[ZonaTiempo, ...]:
    """Lee `desplazamiento.tiempos_por_zona` y valida la tabla de tiempos (S3).

    Una tabla ausente o vacía es un error, no un cero: sin tabla no hay
    distancia y el filtro no puede decidir. Se exige además que cada zona traiga
    minutos **positivos** (0 no es un tiempo de coche) y que ninguna zona ni
    ningún alias se repita: un alias en dos zonas haría que la búsqueda
    dependiera del orden de la lista, que es justo lo que no puede pasar en un
    cálculo determinista.
    """
    clave_tabla = "desplazamiento.tiempos_por_zona"
    entradas = _exigir_lista(
        _exigir(desplazamiento, "tiempos_por_zona", archivo), clave_tabla, archivo
    )
    if not entradas:
        raise ErrorConfiguracion(
            f"'{clave_tabla}' en {archivo} no puede estar vacío: sin tabla de "
            "tiempos no hay distancia y el filtro no puede decidir"
        )

    zonas: list[ZonaTiempo] = []
    zonas_vistas: dict[str, str] = {}
    alias_vistos: dict[str, str] = {}

    for i, entrada in enumerate(entradas):
        ruta = f"{archivo}:{clave_tabla}[{i}]"
        entrada = _exigir_dict(entrada, f"tiempos_por_zona[{i}]", archivo)

        zona = _exigir(entrada, "zona", ruta)
        if not isinstance(zona, str) or not zona.strip():
            raise ErrorConfiguracion(f"'zona' inválida en {ruta}: {zona!r}")
        zona = zona.strip()

        minutos = _exigir(entrada, "minutos", ruta)
        if isinstance(minutos, bool) or not isinstance(minutos, int):
            raise ErrorConfiguracion(
                f"'minutos' de la zona {zona!r} en {ruta} tiene que ser un número "
                f"entero de minutos; llegó {minutos!r}"
            )
        if minutos <= 0:
            raise ErrorConfiguracion(
                f"'minutos' de la zona {zona!r} en {ruta} tiene que ser positivo; "
                f"llegó {minutos}"
            )

        alias_brutos = _exigir_lista(_exigir(entrada, "alias", ruta), f"alias de {zona!r}", ruta)
        alias: list[str] = []
        for bruto in alias_brutos:
            if not isinstance(bruto, str) or not bruto.strip():
                raise ErrorConfiguracion(f"Alias inválido en {ruta}: {bruto!r}")
            alias.append(bruto.strip())

        clave = clave_zona(zona)
        if not clave:
            raise ErrorConfiguracion(f"La zona {zona!r} de {ruta} no tiene nombre utilizable")
        if clave in zonas_vistas or clave in alias_vistos:
            raise ErrorConfiguracion(
                f"La zona {zona!r} está repetida en '{clave_tabla}' de {archivo}"
            )
        for nombre_alias in alias:
            clave_alias = clave_zona(nombre_alias)
            if not clave_alias:
                raise ErrorConfiguracion(
                    f"El alias {nombre_alias!r} de la zona {zona!r} en {ruta} no es utilizable"
                )
            if clave_alias in zonas_vistas or clave_alias in alias_vistos:
                duena = (
                    zonas_vistas.get(clave_alias)
                    or alias_vistos.get(clave_alias)
                    or "otra zona"
                )
                raise ErrorConfiguracion(
                    f"El alias {nombre_alias!r} de la zona {zona!r} en {archivo} está "
                    f"repetido: ya aparece en la zona {duena!r}"
                )

        zonas_vistas[clave] = zona
        for nombre_alias in alias:
            alias_vistos[clave_zona(nombre_alias)] = zona
        zonas.append(ZonaTiempo(zona=zona, minutos=minutos, alias=tuple(alias)))

    return tuple(zonas)


def _cargar_ambito_geografico(
    desplazamiento: dict[str, Any], archivo: str
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Lee y valida `desplazamiento.provincias` y `desplazamiento.ambito` (S5).

    `provincias` es la lista completa de provincias españolas y `ambito` la
    decisión del usuario: las que el filtro considera dentro. Se valida que
    `ambito` no esté vacío (sin ámbito no hay filtro geográfico), que cada
    provincia del ámbito esté en `provincias` (una errata no puede colarse) y
    que no haya repetidos en ninguna de las dos listas: dos formas de la misma
    provincia harían ambigua la búsqueda.

    El ámbito se devuelve con la grafía canónica de `provincias`, para que el
    motivo del descarte y la comparación digan siempre lo mismo.
    """
    provincias = _lista_de_provincias(desplazamiento, "provincias", archivo)
    ambito = _lista_de_provincias(desplazamiento, "ambito", archivo)

    # `_lista_de_provincias` ya acepta una lista vacía: aquí se decide que no
    # vale, porque sin provincias o sin ámbito el filtro no puede decidir.
    if not provincias:
        raise ErrorConfiguracion(
            f"'desplazamiento.provincias' en {archivo} no puede estar vacío: sin la "
            "lista de provincias no se distingue «es una provincia» de «no sé "
            "dónde está»"
        )
    if not ambito:
        raise ErrorConfiguracion(
            f"'desplazamiento.ambito' en {archivo} no puede estar vacío: sin ámbito "
            "no hay filtro geográfico y nada descarta por ubicación"
        )

    canonicas: dict[str, str] = {}
    for provincia in provincias:
        clave = clave_zona(provincia)
        if not clave:
            raise ErrorConfiguracion(
                f"La provincia {provincia!r} de 'desplazamiento.provincias' en "
                f"{archivo} no tiene nombre utilizable"
            )
        if clave in canonicas:
            raise ErrorConfiguracion(
                f"La provincia {provincia!r} está repetida en "
                f"'desplazamiento.provincias' de {archivo}: ya aparece como "
                f"{canonicas[clave]!r}"
            )
        canonicas[clave] = provincia

    ambito_canonico: list[str] = []
    vistas: dict[str, str] = {}
    for provincia in ambito:
        clave = clave_zona(provincia)
        if clave in vistas:
            raise ErrorConfiguracion(
                f"La provincia {provincia!r} está repetida en "
                f"'desplazamiento.ambito' de {archivo}: ya aparece como "
                f"{vistas[clave]!r}"
            )
        if clave not in canonicas:
            raise ErrorConfiguracion(
                f"La provincia {provincia!r} de 'desplazamiento.ambito' en "
                f"{archivo} no está en 'desplazamiento.provincias': añádela a la "
                "lista de provincias o corrige la errata"
            )
        vistas[clave] = provincia
        ambito_canonico.append(canonicas[clave])

    # Opcional: una configuración sin esta clave sigue valiendo, y entonces el
    # filtro solo descarta por provincia, como antes.
    fuera_de_alcance: tuple[str, ...] = ()
    if "localidades_fuera_de_alcance" in desplazamiento:
        fuera_de_alcance = _lista_de_provincias(
            desplazamiento, "localidades_fuera_de_alcance", archivo
        )

    return provincias, tuple(ambito_canonico), fuera_de_alcance


def _lista_de_provincias(
    desplazamiento: dict[str, Any], clave: str, archivo: str
) -> tuple[str, ...]:
    """Provincias de una clave de `desplazamiento`, sin vacías ni no-textos."""
    valores = _exigir_lista(
        _exigir(desplazamiento, clave, archivo), f"desplazamiento.{clave}", archivo
    )
    provincias: list[str] = []
    for valor in valores:
        if not isinstance(valor, str) or not valor.strip():
            raise ErrorConfiguracion(
                f"Provincia inválida en 'desplazamiento.{clave}' de {archivo}: {valor!r}"
            )
        provincias.append(valor.strip())
    return tuple(provincias)


def _lista_de_textos(
    datos: dict[str, Any], clave: str, archivo: str, *, obligatoria: bool
) -> tuple[str, ...]:
    """Lista de cadenas no vacías de una clave del perfil, validada."""
    if clave not in datos:
        if obligatoria:
            raise ErrorConfiguracion(
                f"Falta la clave {clave!r} en '{archivo}:puesto': el filtro de "
                "ofertas la necesita para clasificar"
            )
        return ()

    valores = _exigir_lista(datos[clave], f"puesto.{clave}", archivo)
    textos: list[str] = []
    for valor in valores:
        if not isinstance(valor, str) or not valor.strip():
            raise ErrorConfiguracion(
                f"Valor inválido en 'puesto.{clave}' de {archivo}: {valor!r}"
            )
        textos.append(valor.strip())
    if obligatoria and not textos:
        raise ErrorConfiguracion(
            f"'puesto.{clave}' en {archivo} no puede estar vacío: el filtro de "
            "ofertas lo necesita para clasificar"
        )
    return tuple(textos)


def cargar_perfil(ruta: Path | None = None) -> Perfil:
    """Carga el bloque `puesto` de `config/criterios.yaml` para el filtro (S2).

    Va aparte de `cargar_criterios` porque `clasificar` recibe las dos cosas por
    separado: los criterios de puntuación y desplazamiento, y las reglas del
    puesto. `seniority_no_junior` es opcional: sin ella no se descarta nada por
    seniority.
    """
    archivo = ruta or (DIR_CONFIG / "criterios.yaml")
    datos = _leer_yaml(archivo)
    nombre = archivo.name

    puesto = _exigir_dict(_exigir(datos, "puesto", nombre), "puesto", nombre)
    return Perfil(
        titulos_validos=_lista_de_textos(puesto, "validos", nombre, obligatoria=True),
        titulos_relacionados=_lista_de_textos(
            puesto, "relacionados_menos_peso", nombre, obligatoria=True
        ),
        titulos_descartados=_lista_de_textos(puesto, "descartar", nombre, obligatoria=True),
        senales_datos=_lista_de_textos(puesto, "senales_datos", nombre, obligatoria=True),
        marcadores_practicas=_lista_de_textos(
            puesto, "marcadores_practicas", nombre, obligatoria=True
        ),
        funciones_datos=_lista_de_textos(puesto, "funciones_datos", nombre, obligatoria=True),
        seniority_no_junior=_lista_de_textos(
            puesto, "seniority_no_junior", nombre, obligatoria=False
        ),
    )


CLAVES_VERIFICACION = (
    "oferta_posible_caducada_dias",
    "reverificar_favoritas_cada_dias",
    "reverificar_nota_minima",
    "bloqueo_huerfano_minutos",
)

#: Claves de `verificacion` que son días o minutos enteros. La nota mínima va
#: aparte porque es una nota de 0 a 10 y admite decimales.
CLAVES_VERIFICACION_ENTERAS = (
    "oferta_posible_caducada_dias",
    "reverificar_favoritas_cada_dias",
    "bloqueo_huerfano_minutos",
)


CLAVES_VERIFICACION_OPCIONALES = (
    ("archivar_ofertas_dias", 14),
    ("archivar_candidaturas_dias", 30),
)


def cargar_verificacion(ruta: Path | None = None) -> Verificacion:
    """Carga el bloque `verificacion` de `config/criterios.yaml` (Fase 6b).

    Va en un cargador aparte, como `cargar_perfil`, para no obligar a todo el que
    quiera los criterios de puntuación a arrastrar los umbrales de frescura. Un
    umbral ausente es un error y no un cero: con 0 días se reverificaría en cada
    pasada y el gasto se dispararía sin que nadie lo hubiera decidido.
    """
    archivo = ruta or (DIR_CONFIG / "criterios.yaml")
    datos = _leer_yaml(archivo)
    nombre = archivo.name

    bloque = _exigir_dict(_exigir(datos, "verificacion", nombre), "verificacion", nombre)
    for clave in CLAVES_VERIFICACION:
        _exigir(bloque, clave, f"{nombre}:verificacion")

    valores: dict[str, int] = {}
    for clave in CLAVES_VERIFICACION_ENTERAS:
        valor = bloque[clave]
        if isinstance(valor, bool) or not isinstance(valor, int):
            raise ErrorConfiguracion(
                f"'verificacion.{clave}' en {nombre} tiene que ser un número "
                f"entero de días o minutos; llegó {valor!r}"
            )
        if valor <= 0:
            raise ErrorConfiguracion(
                f"'verificacion.{clave}' en {nombre} tiene que ser mayor que cero; "
                f"con {valor} la regla no espera nada y el gasto se dispara"
            )
        valores[clave] = valor

    for clave, defecto in CLAVES_VERIFICACION_OPCIONALES:
        if clave not in bloque:
            valores[clave] = defecto
            continue
        valor = bloque[clave]
        if isinstance(valor, bool) or not isinstance(valor, int):
            raise ErrorConfiguracion(
                f"'verificacion.{clave}' en {nombre} tiene que ser un número "
                f"entero de días; llegó {valor!r}"
            )
        if valor <= 0:
            raise ErrorConfiguracion(
                f"'verificacion.{clave}' en {nombre} tiene que ser mayor que cero; "
                f"llegó {valor!r}"
            )
        valores[clave] = valor

    nota_minima = _nota_de_verificacion(bloque, nombre)

    return Verificacion(
        oferta_posible_caducada_dias=valores["oferta_posible_caducada_dias"],
        reverificar_favoritas_cada_dias=valores["reverificar_favoritas_cada_dias"],
        reverificar_nota_minima=nota_minima,
        bloqueo_huerfano_minutos=valores["bloqueo_huerfano_minutos"],
        archivar_ofertas_dias=valores["archivar_ofertas_dias"],
        archivar_candidaturas_dias=valores["archivar_candidaturas_dias"],
    )


def _nota_de_verificacion(bloque: dict[str, Any], archivo: str) -> float:
    """Lee `verificacion.reverificar_nota_minima` y comprueba que es una nota.

    Es la nota de la ficha (`nota_encaje`), así que su rango es el de la tabla
    `evaluaciones`: de 0 a 10. Un 12 aquí no es un umbral exigente, es una errata
    que dejaría fuera a todas las empresas para siempre; y un negativo dejaría
    entrar a todas, que es lo mismo que no tener umbral.
    """
    clave = "reverificar_nota_minima"
    valor = bloque[clave]
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise ErrorConfiguracion(
            f"'verificacion.{clave}' en {archivo} tiene que ser un número de 0 a "
            f"10; llegó {valor!r}"
        )
    nota = float(valor)
    if not 0.0 <= nota <= 10.0:
        raise ErrorConfiguracion(
            f"'verificacion.{clave}' en {archivo} tiene que estar entre 0 y 10, "
            f"que es el rango de la nota de la ficha; llegó {nota}"
        )
    return nota


def cargar_alias_de_ubicacion(ruta: Path | None = None) -> AliasDeUbicacion:
    """Carga `filtros.alias_de_ubicacion` de `config/criterios.yaml` (S11).

    Va en un cargador aparte, como `cargar_perfil` o `cargar_verificacion`, para
    no obligar a quien solo quiere los criterios de puntuación a arrastrar los
    alias del ranking.

    Un bloque ausente, vacío o con una entrada sin alternativas es un error y no
    un diccionario vacío: el filtro seguiría funcionando a medias (solo con
    coincidencias literales), que es justo el fallo silencioso que el proyecto
    rechaza. Dos claves que normalizan igual también fallan: la segunda pisaría
    a la primera y el resultado dependería del orden del archivo.
    """
    archivo = ruta or (DIR_CONFIG / "criterios.yaml")
    datos = _leer_yaml(archivo)
    nombre = archivo.name

    filtros = _exigir_dict(_exigir(datos, "filtros", nombre), "filtros", nombre)
    clave_bloque = "alias_de_ubicacion"
    brutos = _exigir_dict(
        _exigir(filtros, clave_bloque, f"{nombre}:filtros"),
        f"filtros.{clave_bloque}",
        nombre,
    )
    if not brutos:
        raise ErrorConfiguracion(
            f"'filtros.{clave_bloque}' en {nombre} no puede estar vacío: sin alias "
            "el filtro por ubicación solo encontraría coincidencias literales y "
            "nadie se enteraría de que falta lo que lo hace útil"
        )

    por_texto: dict[str, tuple[str, ...]] = {}
    escritos: dict[str, str] = {}
    for texto, alternativas_brutas in brutos.items():
        if not isinstance(texto, str) or not texto.strip():
            raise ErrorConfiguracion(
                f"Clave inválida en 'filtros.{clave_bloque}' de {nombre}: {texto!r}"
            )
        escrito = texto.strip()
        ruta_entrada = f"{nombre}:filtros.{clave_bloque}.{escrito}"

        alternativas = _exigir_lista(
            alternativas_brutas, f"alias de {escrito!r}", ruta_entrada
        )
        if not alternativas:
            raise ErrorConfiguracion(
                f"La entrada {escrito!r} de 'filtros.{clave_bloque}' en {nombre} no "
                "tiene alternativas: una entrada vacía parece configurada y no "
                "filtra nada"
            )

        textos: list[str] = []
        for alternativa in alternativas:
            if not isinstance(alternativa, str) or not alternativa.strip():
                raise ErrorConfiguracion(
                    f"Alternativa inválida en la entrada {escrito!r} de "
                    f"'filtros.{clave_bloque}' en {nombre}: {alternativa!r}"
                )
            textos.append(alternativa.strip())

        clave = clave_de_ubicacion(escrito)
        if not clave:
            raise ErrorConfiguracion(
                f"La entrada {escrito!r} de 'filtros.{clave_bloque}' en {nombre} no "
                "tiene texto utilizable"
            )
        if clave in escritos:
            raise ErrorConfiguracion(
                f"La entrada {escrito!r} está repetida en "
                f"'filtros.{clave_bloque}' de {nombre}: ya aparece como "
                f"{escritos[clave]!r}"
            )
        escritos[clave] = escrito
        por_texto[clave] = tuple(textos)

    return AliasDeUbicacion(por_texto=por_texto)


CLAVES_PRESUPUESTO = (
    "max_tokens_entrada_por_empresa",
    "max_tokens_salida_por_empresa",
    "max_busquedas_por_empresa",
    "max_paginas_leidas_por_empresa",
    "max_iteraciones_agente",
    "max_empresas_por_lote",
    "max_ofertas_por_pasada_empleador",
    "max_candidatas_por_pasada",
    "max_caracteres_contexto",
    "aviso_gasto_mensual_eur",
)


def cargar_precios(ruta: Path | None = None) -> Precios:
    """Carga `config/precios.yaml`: precios por modelo y topes de gasto."""
    archivo = ruta or (DIR_CONFIG / "precios.yaml")
    datos = _leer_yaml(archivo)
    nombre = archivo.name

    modelos_brutos = _exigir_lista(_exigir(datos, "modelos", nombre), "modelos", nombre)
    if not modelos_brutos:
        raise ErrorConfiguracion(f"'modelos' en {nombre} no puede estar vacío")

    modelos: dict[str, ModeloPrecio] = {}
    for i, bruto in enumerate(modelos_brutos):
        bruto = _exigir_dict(bruto, f"modelos[{i}]", nombre)
        id_modelo = str(_exigir(bruto, "id", f"{nombre}:modelos[{i}]"))
        if id_modelo in modelos:
            raise ErrorConfiguracion(f"El modelo {id_modelo!r} está repetido en {nombre}")
        entrada = float(_exigir(bruto, "usd_por_millon_entrada", f"{nombre}:{id_modelo}"))
        salida = float(_exigir(bruto, "usd_por_millon_salida", f"{nombre}:{id_modelo}"))
        if entrada < 0 or salida < 0:
            raise ErrorConfiguracion(f"Precio negativo en el modelo {id_modelo!r} de {nombre}")
        modelos[id_modelo] = ModeloPrecio(
            id=id_modelo,
            proveedor=str(_exigir(bruto, "proveedor", f"{nombre}:{id_modelo}")),
            rol=str(_exigir(bruto, "rol", f"{nombre}:{id_modelo}")),
            usd_por_millon_entrada=entrada,
            usd_por_millon_salida=salida,
        )

    busqueda = _exigir_dict(_exigir(datos, "busqueda", nombre), "busqueda", nombre)
    topes = _exigir_dict(_exigir(datos, "presupuesto", nombre), "presupuesto", nombre)
    for clave in CLAVES_PRESUPUESTO:
        _exigir(topes, clave, f"{nombre}:presupuesto")

    usd_por_eur = float(_exigir(datos, "usd_por_eur", nombre))
    if usd_por_eur <= 0:
        raise ErrorConfiguracion(f"'usd_por_eur' en {nombre} debe ser mayor que cero")

    # Un tope de 0 empresas dejaría `opus-auspex lote` sin nada que hacer y sin decir
    # por qué: es un error de configuración, no una pasada vacía.
    max_por_lote = int(topes["max_empresas_por_lote"])
    if max_por_lote <= 0:
        raise ErrorConfiguracion(
            f"'max_empresas_por_lote' en {nombre}:presupuesto tiene que ser mayor "
            "que cero; con 0 el comando 'lote' no evalúa ninguna empresa"
        )

    # El mismo razonamiento para la extracción del empleador: una pasada que no
    # procesa ninguna oferta no es una pasada vacía, es un tope mal puesto.
    max_empleador = int(topes["max_ofertas_por_pasada_empleador"])
    if max_empleador <= 0:
        raise ErrorConfiguracion(
            f"'max_ofertas_por_pasada_empleador' en {nombre}:presupuesto tiene que "
            "ser mayor que cero; con 0 el comando 'empleador' no extrae nada"
        )

    # Y lo mismo para el descubrimiento: una pasada que no propone nada no es
    # una pasada vacía, es un tope mal puesto.
    max_candidatas = int(topes["max_candidatas_por_pasada"])
    if max_candidatas <= 0:
        raise ErrorConfiguracion(
            f"'max_candidatas_por_pasada' en {nombre}:presupuesto tiene que ser "
            "mayor que cero; con 0 el comando 'descubrir' no propone nada"
        )

    max_intentos = int(topes["max_intentos_por_empresa"])
    if max_intentos < 1:
        raise ErrorConfiguracion(
            f"'max_intentos_por_empresa' en {nombre}:presupuesto tiene que ser "
            "al menos 1; con 0 ninguna empresa se evaluaría nunca"
        )

    max_ctx = int(topes["max_caracteres_contexto"])
    max_dossier_rapido = int(topes.get("max_caracteres_dossier_rapido", max_ctx))
    if max_dossier_rapido <= 0:
        raise ErrorConfiguracion(
            f"'max_caracteres_dossier_rapido' en {nombre}:presupuesto tiene que "
            "ser mayor que cero"
        )

    return Precios(
        version=int(_exigir(datos, "version", nombre)),
        moneda_facturacion=str(_exigir(datos, "moneda_facturacion", nombre)),
        moneda_informe=str(_exigir(datos, "moneda_informe", nombre)),
        usd_por_eur=usd_por_eur,
        modelos=modelos,
        proveedor_busqueda=str(_exigir(busqueda, "proveedor", f"{nombre}:busqueda")),
        coste_usd_por_consulta=float(
            _exigir(busqueda, "coste_usd_por_consulta", f"{nombre}:busqueda")
        ),
        presupuesto=Presupuesto(
            max_tokens_entrada_por_empresa=int(topes["max_tokens_entrada_por_empresa"]),
            max_tokens_salida_por_empresa=int(topes["max_tokens_salida_por_empresa"]),
            max_busquedas_por_empresa=int(topes["max_busquedas_por_empresa"]),
            max_paginas_leidas_por_empresa=int(topes["max_paginas_leidas_por_empresa"]),
            max_iteraciones_agente=int(topes["max_iteraciones_agente"]),
            max_empresas_por_lote=max_por_lote,
            max_intentos_por_empresa=max_intentos,
            max_ofertas_por_pasada_empleador=max_empleador,
            max_candidatas_por_pasada=max_candidatas,
            max_caracteres_contexto=max_ctx,
            max_caracteres_dossier_rapido=max_dossier_rapido,
            aviso_gasto_mensual_eur=float(topes["aviso_gasto_mensual_eur"]),
        ),
    )


def _lista_cv_normalizada(
    bloque: Mapping[str, Any], clave: str, origen: str
) -> set[str]:
    """Valida una lista de `mi_cv` y devuelve sus claves normalizadas."""
    cruda = _exigir_lista(_exigir(bloque, clave, origen), clave, origen)
    resultado: set[str] = set()
    for i, item in enumerate(cruda):
        if not isinstance(item, str) or not item.strip():
            raise ErrorConfiguracion(
                f"Entrada inválida en '{clave}[{i}]' de {origen}: {item!r}"
            )
        resultado.add(sin_acentos(item).strip().lower())
    return resultado


def cargar_keywords(ruta: Path | None = None) -> CatalogoKeywords:
    """Carga y valida `config/keywords.yaml`: catálogo de keywords y estado del CV."""
    archivo = ruta or (DIR_CONFIG / "keywords.yaml")
    datos = _leer_yaml(archivo)
    nombre = archivo.name

    version = int(_exigir(datos, "version", nombre))
    mi_cv = _exigir_dict(_exigir(datos, "mi_cv", nombre), "mi_cv", nombre)
    origen_cv = f"{nombre}:mi_cv"
    tengo = _lista_cv_normalizada(mi_cv, "tengo", origen_cv)

    categorias_brutas = _exigir_lista(
        _exigir(datos, "categorias", nombre), "categorias", nombre
    )
    if not categorias_brutas:
        raise ErrorConfiguracion(f"'categorias' en {nombre} no puede estar vacío")

    categorias: list[tuple[str, str]] = []
    categorias_vistas: set[str] = set()
    keywords: list[DefinicionKeyword] = []
    nombres_vistos: dict[str, str] = {}

    for i, cat_raw in enumerate(categorias_brutas):
        origen_cat = f"{nombre}:categorias[{i}]"
        cat = _exigir_dict(cat_raw, f"categorias[{i}]", nombre)
        cat_id = str(_exigir(cat, "id", origen_cat)).strip()
        cat_nombre = str(_exigir(cat, "nombre", origen_cat)).strip()
        if not cat_id or not cat_nombre:
            raise ErrorConfiguracion(
                f"Categoría vacía en '{origen_cat}': requiere 'id' y 'nombre'"
            )
        if cat_id in categorias_vistas:
            raise ErrorConfiguracion(
                f"Categoría repetida {cat_id!r} en {nombre}"
            )
        categorias_vistas.add(cat_id)
        categorias.append((cat_id, cat_nombre))

        lista_kw = _exigir_lista(
            _exigir(cat, "keywords", origen_cat), "keywords", origen_cat
        )
        if not lista_kw:
            raise ErrorConfiguracion(
                f"La categoría {cat_id!r} de {nombre} no puede tener 'keywords' vacío"
            )

        for j, kw_raw in enumerate(lista_kw):
            origen_kw = f"{origen_cat}.keywords[{j}]"
            kw = _exigir_dict(kw_raw, f"keywords[{j}]", origen_cat)
            kw_nombre = str(_exigir(kw, "nombre", origen_kw)).strip()
            if not kw_nombre:
                raise ErrorConfiguracion(f"Nombre de keyword vacío en {origen_kw}")
            clave_kw = sin_acentos(kw_nombre).lower()
            if clave_kw in nombres_vistos:
                raise ErrorConfiguracion(
                    f"La keyword {kw_nombre!r} está repetida en {nombre}: "
                    f"ya existe como {nombres_vistos[clave_kw]!r}"
                )
            nombres_vistos[clave_kw] = kw_nombre

            alias_brutos = _exigir_lista(
                _exigir(kw, "alias", origen_kw), "alias", origen_kw
            )
            if not alias_brutos:
                raise ErrorConfiguracion(
                    f"La keyword {kw_nombre!r} en {nombre} debe tener al menos un alias"
                )
            alias_limpios: list[str] = []
            for alias_raw in alias_brutos:
                if not isinstance(alias_raw, str) or len(alias_raw.strip()) < 2:
                    raise ErrorConfiguracion(
                        f"Alias inválido en {kw_nombre!r} ({nombre}): {alias_raw!r}. "
                        "Cada alias debe tener al menos 2 caracteres para evitar falsos positivos"
                    )
                alias_limpios.append(alias_raw.strip())

            if clave_kw in tengo:
                estado_cv = "tengo"
            else:
                estado_cv = "falta"

            keywords.append(
                DefinicionKeyword(
                    nombre=kw_nombre,
                    categoria_id=cat_id,
                    categoria=cat_nombre,
                    alias=tuple(alias_limpios),
                    estado_cv=estado_cv,
                )
            )

    return CatalogoKeywords(
        version=version,
        keywords=tuple(keywords),
        categorias=tuple(categorias),
    )
