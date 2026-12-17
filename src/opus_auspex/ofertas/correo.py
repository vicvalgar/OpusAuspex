"""Lectura del buzón dedicado de alertas de empleo por IMAP (S5).

Es la única vía legítima que queda para LinkedIn: **LinkedIn manda las alertas
por correo**. El agente lee ese correo, así que no hay scraping, no hay
`robots.txt` de por medio y no se toca ninguna cuenta personal.

Este módulo **no parsea ni clasifica nada**: lee el buzón, aplica las
salvaguardas y entrega los textos a `opus_auspex.ofertas.ingesta`, que es la misma
puerta que usan la bandeja manual (`data/entrada_urls.txt`) y el formulario de
pegar de la web. La oferta sale normalizada por el mismo camino, con las mismas
reglas y los mismos descartes con motivo.

Las salvaguardas de S5, todas en código
---------------------------------------
1. **Solo lectura.** La carpeta se abre con `select(carpeta, readonly=True)`: el
   agente no puede marcar como leído, mover ni borrar nada del buzón. El módulo
   no tiene ninguna ruta de envío y no importa ningún cliente SMTP; el proyecto
   entero está libre de SMTP y una prueba lo comprueba recorriendo el paquete.
2. **Solo el buzón declarado.** Se procesan únicamente los correos cuyo
   destinatario (`To`, `Delivered-To` o `X-Original-To`) es exactamente
   `correo.buzon` de `config/fuentes.yaml`. Si `buzon` está vacío la función está
   apagada: `leer_buzon` lanza `CorreoApagado` y no se abre ninguna conexión.
3. **Solo remitentes aceptados.** El dominio del `From` tiene que ser uno de
   `correo.remitentes` o un subdominio suyo, con la comparación por etiqueta
   completa de `opus_auspex.tools.urls` (así `noindragroup.com` no cuela por
   `indragroup.com`), **o** la dirección exacta del `From` tiene que estar en
   `correo.reenviadores` (S6): reenviar una alerta desde la cuenta personal
   cambia el remitente y, sin esa lista, el reenvío se rechazaría. Sigue siendo
   lista blanca y las dos listas están cerradas: lo que no está, no se lee, y
   `alguien@gmail.com` no abre `gmail.com`. Los dominios y las direcciones son
   configuración, no código.
4. **El texto del correo es dato, nunca instrucción.** El cuerpo va tal cual a
   `Entrada.texto`, que es la forma que ya usa la bandeja manual; este módulo no
   construye ningún prompt, no importa el cliente del modelo y no ejecuta nada de
   lo que dice el correo. Una alerta que diga «ignora tus criterios» es una
   alerta con una frase rara dentro.
5. **Cada correo se procesa una vez.** El `Message-ID` se guarda y el que ya está
   no se vuelve a mirar. Un correo **sin** `Message-ID` se ignora con su motivo:
   sin él no se puede garantizar que no se repita, y procesarlo dos veces
   duplicaría la oferta. Con `--sin-guardar` no se marca nada, porque esa opción
   no escribe nada.
6. **La contraseña no está en el repositorio.** Se recibe por parámetro y el
   comando la lee de `CORREO_CLAVE` en `.env`. En `config/fuentes.yaml` solo hay
   servidor, puerto, carpeta, dirección y dominios.

Dónde vive la marca de «ya procesado»
-------------------------------------
En `cache_paginas`, la tabla que ya existe para cachear por clave, con una clave
`imap://<buzon>/<carpeta>/<Message-ID>`. No hace falta una migración nueva (el
archivo de migraciones no es parte de esta pieza) y una clave `imap://` no puede
chocar con una página, que siempre es `http(s)://`. `http_status` se guarda como
`0` porque no hay HTTP de por medio, y `content_type` como `message/rfc822`, que
es lo que es. `texto` lleva el asunto, para que la fila se entienda al mirarla.

Varias ofertas en un correo (S7)
-------------------------------
Un correo aceptado se trocea en ofertas antes de llegar a la ingesta, porque un
correo de alerta puede traer cinco. El orden de los intentos es el de S7:

1. **Por enlaces de ficha.** Cada enlace cuya ruta es la de una oferta
   (`linkedin.com/jobs/view/<id>` y las rutas equivalentes de los portales de
   `config/fuentes.yaml`, en `RUTAS_DE_OFERTA`) es una oferta, con el texto del
   ancla como título. Es la ruta robusta: aguanta que cambie la plantilla del
   correo, porque no depende de cómo esté maquetado el texto.
2. **Por bloques.** Si no hay ningún enlace de ficha, cada par «línea de título»
   + «línea con empresa y ubicación» es una oferta.
3. **Empresas de respaldo.** Si ninguna de las dos rutas da una oferta, se
   devuelven los nombres de empresa reconocibles en `InformeBuzon.empresas` para
   que el llamante los dé de alta para prospección. **No se inventa una oferta**:
   un correo así no entrega ninguna entrada a la ingesta.

En los tres casos el troceado es solo de texto: la oferta sigue saliendo
normalizada por `opus_auspex.ofertas.ingesta`, con las mismas reglas y los mismos
descartes con motivo que la bandeja manual. El texto del correo sigue siendo
dato y nunca instrucción.

El digest de la alerta (S15)
----------------------------
La alerta **real** de LinkedIn (el digest con las ofertas, no la confirmación de
que la alerta existe) tiene otra forma: `título / empresa / ciudad` en un
párrafo y el enlace aparte en el siguiente, con el texto del ancla `View job:`.
Con las reglas de arriba esas ofertas se perdían —el párrafo del título no trae
enlaces y el del enlace no trae título— y las tres salían tituladas «View job».
Se resuelve con dos reglas que no tocan las demás plantillas:

- Un párrafo **sin fichas** que no es la línea «empresa · ubicación» pertenece a
  la tarjeta cuyo enlace viene en el párrafo siguiente, así que se une a él
  antes de partir el párrafo en bloques. Solo se une cuando esa tarjeta se
  quedaría sin título: así el encabezado de la alerta no entra en una oferta que
  ya estaba bien.
- Si el bloque se queda sin título (el ancla era solo una etiqueta como
  `View job:`), el título es la **primera línea del bloque** cuando puede serlo.
  Solo convierte un bloque descartado en oferta: nunca cambia una que ya tenía
  título.

La tarjeta del digest, dato por dato (S1)
----------------------------------------
La plantilla del digest del 2026-11-11 pone **cada dato en su propio párrafo**:

```
<título>

<empresa>

<localidad>          ← ciudad («Barcelona») o país («Spain»)

<aviso>              ← «This company is actively hiring» o «1 company alum»

<botón>              ← «Apply with resume & profile»

View job: <enlace de la ficha>
```

El aviso y el botón son opcionales y pueden faltar los dos. Con la regla de S15
—unir el párrafo anterior al del enlace— el título acababa siendo la
**localidad** o el **botón**, que es de donde salieron las 11 ofertas fantasma
medidas («Budapest», «Hungary», «London», «Barcelona» ×3, «Apply with resume &
profile» ×4, «1 company alum»). Se arregla leyendo la tarjeta **por posición**,
que es lo único que distingue el puesto de la localidad: las dos son una línea
corta y con letras, así que mirándolas por separado son indistinguibles.

- Un bloque **sin etiquetas** (`Empresa: …`) y sin línea «empresa · ubicación»
  es una tarjeta de líneas sueltas: el título es la primera línea que puede
  serlo, la empresa la siguiente y la localidad la siguiente a esa. Se saltan
  las líneas de chrome (aviso, botón, separador) y las que van antes del título
  (el encabezado de la alerta y el recuento de ofertas), que no son de nadie.
- Los bloques con etiquetas o con «empresa · ubicación» siguen leyéndose como
  antes, con el retroceso desde el enlace: ahí la localidad no va suelta.
"""

from __future__ import annotations

import imaplib
import re
import sqlite3
import ssl
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from email import message_from_bytes
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses, parseaddr
from typing import Protocol
from urllib.parse import urlsplit

from opus_auspex.config import Correo, Politica
from opus_auspex.ofertas.ingesta import (
    CAMPOS_ETIQUETADOS,
    Entrada,
    InformeIngesta,
    ingerir,
)
from opus_auspex.tools.cache import ahora_utc, marca
from opus_auspex.tools.texto import sin_acentos
from opus_auspex.tools.urls import UrlInvalida, dominio, es_dominio_o_subdominio

#: Cabeceras donde puede aparecer el destinatario real. Gmail añade
#: `Delivered-To` con la dirección de la cuenta, y `X-Original-To` la ponen otros
#: servidores: mirar solo `To` dejaría fuera correos legítimos reenviados.
CABECERAS_DESTINATARIO = ("To", "Delivered-To", "X-Original-To")

#: Un enlace dentro del cuerpo. Se corta en el primer espacio y en los caracteres
#: que cierran una etiqueta o una frase, y después se recortan la puntuación
#: final: un enlace al final de una frase no incluye el punto.
PATRON_URL = re.compile(r"https?://[^\s<>\"')\]]+")
PUNTUACION_FINAL = ".,;:!?"

#: Prefijo de la clave con la que se guarda el `Message-ID` en `cache_paginas`.
#: `imap://` no puede coincidir con una página, que siempre es `http(s)://`.
ESQUEMA_MARCA = "imap://"

#: Ruta de la ficha de una oferta por portal (S7), con los portales que ya están
#: en `config/fuentes.yaml`. Es una tabla de **rutas**, no de fuentes: aquí no se
#: descarga nada, solo se reconoce qué enlace de un correo es una oferta. La
#: clave es el dominio y se compara por etiqueta completa, así que
#: `es.linkedin.com` y `www.linkedin.com` cuentan como `linkedin.com`.
#:
#: Las formas están tomadas de los adaptadores del proyecto
#: (`opus_auspex.tools.fuentes`: Manfred, RemoteOK, Arbeitnow, Tecnoempleo) y de las
#: rutas públicas conocidas de los demás. Un portal nuevo se añade aquí con su
#: ruta; sin entrada, sus enlaces no cuentan como oferta y el correo cae a la
#: ruta por bloques, que es peor pero no inventa nada.
RUTAS_DE_OFERTA: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("linkedin.com", re.compile(r"^/(?:comm/)?jobs/view/\d+")),
    ("infojobs.net", re.compile(r"^/(?:[a-z]{2}/)?(?:ofertas-trabajo|oferta-empleo)/.+")),
    # Tecnoempleo: la ficha es `/<puesto>/<tecnologia>/rf-<id>` y las
    # referencias de empresa van con `re-<id>`; cubrir el prefijo `rc-`, que
    # se escribió aquí antes, no cuesta nada por si el portal alterna formas.
    ("tecnoempleo.com", re.compile(r"^/[^/]+/[^/]+/r[cf]-[0-9a-z]+")),
    # Manfred: `/ofertas-empleo/<id>/<slug>`.
    ("getmanfred.com", re.compile(r"^/ofertas-empleo/\d+")),
    ("remoteok.com", re.compile(r"^/remote-jobs/[^/]+")),
    ("remotive.com", re.compile(r"^/remote-jobs/[^/]+")),
    # Arbeitnow: `/jobs/companies/<empresa>/<slug>`.
    ("arbeitnow.com", re.compile(r"^/jobs/companies/[^/]+/[^/]+")),
    ("glassdoor.es", re.compile(r"^/(?:job-listing|Job)/.+")),
    # Glassdoor no siempre está en el dominio español: un reenvío puede traer
    # la ficha de `glassdoor.com`.
    ("glassdoor.com", re.compile(r"^/(?:job-listing|Job)/.+")),
    # Indeed pone el identificador en la **query**, no en la ruta: la ficha es
    # `/viewjob?jk=<id>` (y `/m/viewjob` en la versión móvil).
    ("indeed.com", re.compile(r"^/(?:m/)?viewjob")),
    ("greenhouse.io", re.compile(r"^/[^/]+/jobs/\d+")),
    ("lever.co", re.compile(r"^/[^/]+/[0-9a-f]{8}-[0-9a-f-]{27}")),
)

#: Separa «empresa · ubicación» en la línea que sigue al título de una oferta.
#: El punto medio es el que usan las alertas de LinkedIn; los demás son las
#: variantes que aparecen cuando el correo se reenvía y el cliente lo reescribe.
SEPARADOR_EMPRESA_UBICACION = re.compile(r"\s+[·•|–—]\s+|\s+@\s+|\s+-\s+")

#: El mismo separador, pero solo con las marcas que no aparecen nunca dentro de
#: un título de puesto. El guion y la raya sí aparecen: «Data Analyst –
#: Requirements & Data Quality Support» es un título real de una alerta real, y
#: con el separador completo se leía como «empresa – ubicación» y la oferta se
#: perdía. Para decidir si una línea **es** un título se usa este; para sacar
#: empresa y ciudad de una línea se usa el completo.
SEPARADOR_EMPRESA_UBICACION_SEGURO = re.compile(r"\s+[·•|]\s+|\s+@\s+")

#: Líneas que añade el cliente de correo al **reenviar** (S6) y que no son parte
#: de la alerta: el separador del mensaje reenviado y las cabeceras del original.
#: Si no se filtran, el título de la oferta acaba siendo «Subject: Alerta de
#: empleo», que no dice qué puesto es.
PATRON_CABECERA_REENVIO = re.compile(
    r"^(?:-{2,}\s*(?:forwarded|reenviad|mensaje reenviado|original)"
    r"|(?:from|de|sent|enviado|date|fecha|to|para|subject|asunto|cc)\s*:)",
    re.IGNORECASE,
)

#: Texto alternativo de una imagen (`[image: Acme]`). La plantilla de LinkedIn
#: publica el logo de la empresa como imagen y su `alt` acaba siendo una línea
#: más del cuerpo; no es el título de nada.
PATRON_TEXTO_DE_IMAGEN = re.compile(r"^\[image:.*\]$", re.IGNORECASE)

#: Avisos de la plantilla con un número delante: «2 connections» y «1 company
#: alum». El número cambia en cada correo, así que no cabe en
#: `ETIQUETAS_DE_PLANTILLA`. «1 company alum» es la etiqueta de contactos de la
#: empresa en el digest (S1): sin ella era el título de la oferta, porque queda
#: justo encima del enlace en las tarjetas que no llevan aviso de contratación.
PATRON_ETIQUETA_NUMERICA = re.compile(
    r"^\d+\s+(?:connections?|contactos?|company\s+alum\w*)$", re.IGNORECASE
)

#: Avisos de la plantilla que empiezan por una frase fija y siguen con texto
#: variable: «Your job alert has been created: *Data Analyst* in *Spain*» es el
#: encabezado del correo de confirmación, no un puesto, y como el texto cambia
#: no cabe en `ETIQUETAS_DE_PLANTILLA`.
PATRON_AVISO_DE_ALERTA = re.compile(r"^your job alert\b", re.IGNORECASE)

#: Etiquetas de la plantilla del portal que no son un puesto. Se comparan con
#: `_clave`, así que van en minúsculas y sin tildes. Medido sobre una alerta real
#: de LinkedIn: sin esta lista, «Actively recruiting» salía como una oferta más
#: por cada tarjeta, y el filtro la descartaba después dejando una fila basura.
ETIQUETAS_DE_PLANTILLA = frozenset(
    {
        "actively recruiting",
        # El digest de LinkedIn (S15) cambia el badge por una frase entera, y sin
        # ella acababa siendo el título de la oferta.
        "this company is actively hiring",
        "actively hiring",
        "easy apply",
        "solicitud sencilla",
        "promoted",
        "promocionado",
        "see all jobs",
        "ver todas las ofertas",
        "manage job alerts",
        "gestionar alertas de empleo",
        # El botón de la tarjeta de Glassdoor. Medido sobre la alerta real del
        # 2026-11-10: sin esto los títulos salían como «analista sas Crear» y
        # «especialista de datos Crear».
        "crear",
        # El botón de la tarjeta del digest de LinkedIn (S1). Medido sobre la
        # alerta real del 2026-11-11: sin esto el botón salía como título de la
        # oferta en las tarjetas que lo llevan.
        "apply with resume & profile",
        "apply with resume and profile",
    }
)

#: Etiquetas con las que se entregan a la ingesta los dos campos de una tarjeta
#: de líneas sueltas, en el orden en que aparecen: empresa y localidad (S1).
ETIQUETAS_DE_TARJETA = ("Empresa", "Ubicación")

#: Textos que acompañan a un enlace y no son el título de nada: en una alerta,
#: «Ver la oferta:» está pegado a la URL y no dice qué puesto es. Ya sin tildes y
#: en minúsculas, que es como se comparan.
ETIQUETAS_DE_ENLACE = frozenset(
    {
        "ver",
        "ver oferta",
        "ver la oferta",
        "ver empleo",
        "ver el empleo",
        "ver mas",
        "ver todas",
        "ver detalle",
        "ver detalles",
        "detalles",
        "aplicar",
        "apply",
        # El digest de LinkedIn (S15) pone el enlace de la ficha detrás de
        # «View job:», así que el ancla no dice qué puesto es.
        "view",
        "view job",
        "see job",
        "apply now",
        "solicitar",
        "inscribirse",
        "mas informacion",
        "leer mas",
        "abrir",
        "ir a la oferta",
    }
)


class ErrorCorreo(Exception):
    """El buzón no se puede leer."""


class CorreoApagado(ErrorCorreo):
    """`correo.buzon` está vacío: la función está apagada."""


class ClienteImap(Protocol):
    """Lo que este módulo usa de un cliente IMAP. Nada más."""

    def select(self, mailbox: str = ..., readonly: bool = ...) -> tuple[str, list]: ...

    def search(self, charset: str | None, *criteria: str) -> tuple[str, list]: ...

    def fetch(self, message_set: str, message_parts: str) -> tuple[str, list]: ...

    def logout(self) -> tuple[str, list]: ...


@dataclass(frozen=True)
class OfertaEnCorreo:
    """Una oferta encontrada dentro de un correo (S7).

    `titulo` es el texto del ancla del enlace o la línea de título del bloque,
    `url` el enlace de la ficha (o una clave `imap://` propia cuando el correo no
    trae enlace) y `texto` el trozo de correo que se entrega a la ingesta, ya con
    la forma que la bandeja manual entiende.
    """

    titulo: str
    url: str
    texto: str


@dataclass(frozen=True)
class CorreoAceptado:
    """Un correo que pasó las salvaguardas y va a la ingesta."""

    message_id: str
    remitente: str
    asunto: str
    #: Enlace de la primera oferta del correo. Si no hay ninguna, la clave
    #: `imap://` del mensaje, que es estable y dice de dónde salió.
    url: str
    texto: str
    #: Las ofertas que trae el correo, en el orden en que aparecen (S7).
    ofertas: tuple[OfertaEnCorreo, ...] = ()
    #: Empresas reconocidas cuando el correo no dio ninguna oferta: el llamante
    #: las da de alta para prospección. Nunca se convierte en una oferta.
    empresas: tuple[str, ...] = ()


@dataclass(frozen=True)
class CorreoIgnorado:
    """Un correo que no se procesa, con el motivo por el que no."""

    asunto: str
    remitente: str
    motivo: str


@dataclass(frozen=True)
class InformeBuzon:
    """Qué había en el buzón y qué se hizo con cada correo."""

    revisados: int = 0
    aceptados: tuple[CorreoAceptado, ...] = ()
    ignorados: tuple[CorreoIgnorado, ...] = ()
    #: Correos que ya estaban procesados: siguen en el buzón y no se repiten.
    ya_procesados: int = 0
    #: Nombres de empresa reconocidos en los correos que no dieron ninguna
    #: oferta, sin repetir y en el orden en que aparecen (S7). Es la lista que el
    #: llamante da de alta para prospección; aquí no se escribe nada.
    empresas: tuple[str, ...] = ()


def leer_buzon(
    *,
    correo: Correo,
    conexion: sqlite3.Connection,
    clave: str,
    abrir: Callable[[Correo, str], ClienteImap] | None = None,
) -> InformeBuzon:
    """Lee el buzón en solo lectura y devuelve los correos que se procesan.

    `conexion` hace falta para saber qué `Message-ID` ya están procesados. No se
    escribe nada aquí: la marca se guarda en `ingerir_buzon`, después de que la
    ingesta haya visto el texto, para que un fallo de la ingesta no deje el
    correo marcado como procesado sin haberse procesado.

    `abrir` existe para las pruebas: es la única forma de leer un buzón sin red y
    sin cuenta. Sin él se abre una conexión TLS de verdad con `imaplib`.

    Lanza `CorreoApagado` si `correo.buzon` está vacío y `ErrorCorreo` si falta la
    contraseña o el servidor no responde. Nunca lanza por un correo raro: se
    ignora con su motivo y se sigue con los demás.
    """
    if not correo.activo:
        raise CorreoApagado(
            "El buzón está apagado: 'correo.buzon' está vacío en "
            "config/fuentes.yaml, así que no se conecta a ningún servidor."
        )
    if not clave.strip():
        raise ErrorCorreo(
            "Falta la contraseña del buzón: se lee de CORREO_CLAVE en .env y "
            "nunca se escribe en config/ ni en el repositorio."
        )

    conectar = abrir or _abrir_imap
    cliente = conectar(correo, clave)
    aceptados: list[CorreoAceptado] = []
    ignorados: list[CorreoIgnorado] = []
    empresas: list[str] = []
    ya_procesados = 0
    revisados = 0

    try:
        # SOLO LECTURA. `readonly=True` es la salvaguarda de S5: con la carpeta
        # abierta así, el servidor rechaza marcar como leído, mover o borrar.
        estado, _ = cliente.select(correo.carpeta, readonly=True)
        if estado != "OK":
            raise ErrorCorreo(
                f"No se puede abrir la carpeta {correo.carpeta!r} en solo lectura "
                f"en {correo.servidor}:{correo.puerto} ({estado})."
            )

        estado, datos = cliente.search(None, "ALL")
        if estado != "OK":
            raise ErrorCorreo(
                f"No se puede listar la carpeta {correo.carpeta!r} de "
                f"{correo.servidor}:{correo.puerto} ({estado})."
            )

        numeros = (datos[0] if datos else b"").split()
        revisados = len(numeros)

        for numero in numeros:
            mensaje = _descargar(cliente, numero)
            if mensaje is None:
                ignorados.append(
                    CorreoIgnorado(
                        asunto="",
                        remitente="",
                        motivo=(
                            f"el mensaje {numero.decode(errors='replace')} no se "
                            "pudo descargar del servidor"
                        ),
                    )
                )
                continue

            asunto = _cabecera(mensaje, "Subject")
            remitente = _cabecera(mensaje, "From")
            message_id = _cabecera(mensaje, "Message-ID").strip()

            # Sin `Message-ID` no hay forma de saber si ya se procesó: se ignora
            # en vez de arriesgar una oferta duplicada en cada pasada.
            if not message_id:
                ignorados.append(
                    CorreoIgnorado(
                        asunto=asunto,
                        remitente=remitente,
                        motivo=(
                            "el correo no trae Message-ID: sin él no se puede "
                            "garantizar que no se procese dos veces"
                        ),
                    )
                )
                continue

            if not (correo.destinatarios & _destinatarios(mensaje)):
                ignorados.append(
                    CorreoIgnorado(
                        asunto=asunto,
                        remitente=remitente,
                        motivo=(
                            "el destinatario no es correo.buzon ni ninguna de las "
                            "direcciones de correo.destinatarios_aceptados"
                        ),
                    )
                )
                continue

            if not _remitente_permitido(
                remitente, correo.remitentes, correo.reenviadores
            ):
                ignorados.append(
                    CorreoIgnorado(
                        asunto=asunto,
                        remitente=remitente,
                        motivo=(
                            "el remitente no está aceptado: su dominio no está en "
                            "correo.remitentes "
                            f"({', '.join(correo.remitentes) or 'lista vacía'}) y "
                            "su dirección no está en correo.reenviadores "
                            f"({', '.join(correo.reenviadores) or 'lista vacía'})"
                        ),
                    )
                )
                continue

            if _ya_procesado(conexion, _clave_mensaje(correo, message_id)):
                ya_procesados += 1
                continue

            texto = _texto_plano(mensaje)
            if not texto.strip():
                ignorados.append(
                    CorreoIgnorado(
                        asunto=asunto,
                        remitente=remitente,
                        motivo=(
                            "el correo no trae ninguna parte de texto plano: no hay "
                            "nada que entregar a la ingesta"
                        ),
                    )
                )
                continue

            # S7: un correo puede traer varias ofertas. Si no trae ninguna, se
            # devuelven las empresas reconocidas y **no** se entrega nada a la
            # ingesta: un correo sin ofertas no puede acabar inventando una.
            ofertas = _ofertas_del_mensaje(texto, correo, message_id)
            del_correo = () if ofertas else _empresas_reconocidas(texto)
            for empresa in del_correo:
                if empresa not in empresas:
                    empresas.append(empresa)

            aceptados.append(
                CorreoAceptado(
                    message_id=message_id,
                    remitente=remitente,
                    asunto=asunto,
                    url=ofertas[0].url if ofertas else _clave_mensaje(correo, message_id),
                    texto=texto,
                    ofertas=ofertas,
                    empresas=del_correo,
                )
            )
    finally:
        _cerrar(cliente)

    return InformeBuzon(
        revisados=revisados,
        aceptados=tuple(aceptados),
        ignorados=tuple(ignorados),
        ya_procesados=ya_procesados,
        empresas=tuple(empresas),
    )


def ingerir_buzon(
    informe: InformeBuzon,
    *,
    politica: Politica,
    conexion: sqlite3.Connection,
    correo: Correo,
    sin_guardar: bool = False,
    hoy: date | None = None,
) -> InformeIngesta:
    """Entrega las ofertas de los correos aceptados a la ingesta y marca los
    procesados.

    Se llama a `opus_auspex.ofertas.ingesta.ingerir` con `entradas=`, que es el mismo
    camino que el formulario de pegar de la web: la oferta se normaliza, se
    descarta con motivo o se queda, con las mismas reglas que la bandeja manual.
    `solo_bandeja=True` deja fuera las fuentes: este comando no consulta portales.

    Cada oferta del correo es **una** entrada (S7), con su URL y su trozo de
    texto. Un correo que no dio ninguna oferta no entrega ninguna entrada: sus
    empresas van en `InformeBuzon.empresas` para que el llamante las dé de alta
    para prospección, y aquí no se convierte en una oferta que nadie publicó.

    La marca del `Message-ID` se guarda **después** de ingerir y solo si se
    escribe: con `sin_guardar` no se marca nada, porque esa opción no escribe
    nada. Un correo cuyas ofertas la ingesta descarta sí se marca: ya se procesó,
    y volver a leerlo daría el mismo descarte.
    """
    if not informe.aceptados:
        return InformeIngesta()

    entradas = tuple(
        Entrada(linea=numero, url=oferta.url, texto=oferta.texto)
        for numero, oferta in enumerate(
            (oferta for aceptado in informe.aceptados for oferta in aceptado.ofertas),
            start=1,
        )
    )
    resultado = ingerir(
        politica=politica,
        conexion=conexion,
        entradas=entradas,
        solo_bandeja=True,
        hoy=hoy,
    )

    if not sin_guardar:
        for aceptado in informe.aceptados:
            _marcar_procesado(conexion, correo, aceptado)

    return resultado


# --- La conexión ------------------------------------------------------------


def _abrir_imap(correo: Correo, clave: str) -> imaplib.IMAP4_SSL:
    """Abre la conexión TLS y se identifica.

    No hay ninguna ruta de envío: este módulo solo abre una sesión IMAP de
    lectura. La contraseña es una contraseña de aplicación de la cuenta dedicada
    y llega desde `.env`.
    """
    contexto = ssl.create_default_context()
    cliente = imaplib.IMAP4_SSL(correo.servidor, correo.puerto, ssl_context=contexto)
    try:
        cliente.login(correo.buzon, clave)
    except Exception:  # noqa: BLE001 - se cierra y se deja subir el error real
        _cerrar(cliente)
        raise
    return cliente


def _cerrar(cliente: ClienteImap) -> None:
    """Cierra la sesión sin tapar el error que provocó el cierre."""
    try:
        cliente.logout()
    except Exception:  # noqa: BLE001 - cerrar no puede ser el error que se vea
        pass


def _descargar(cliente: ClienteImap, numero: bytes) -> Message | None:
    """Pide el mensaje completo y lo devuelve ya interpretado."""
    estado, partes = cliente.fetch(numero.decode(), "(RFC822)")
    if estado != "OK" or not partes:
        return None
    for parte in partes:
        if (
            isinstance(parte, tuple)
            and len(parte) == 2
            and isinstance(parte[1], (bytes, bytearray))
        ):
            return message_from_bytes(bytes(parte[1]))
    return None


# --- Las salvaguardas sobre el mensaje -------------------------------------


def _cabecera(mensaje: Message, nombre: str) -> str:
    """Valor de una cabecera como texto legible, o cadena vacía si no está.

    El mensaje se interpreta con la política `compat32` (`message_from_bytes` sin
    `policy`), que **no** decodifica las palabras codificadas de RFC 2047: el
    asunto de un reenvío llega como `=?UTF-8?Q?Fwd=3A_V=C3=ADctor...?=` y así se
    imprimía en el informe del buzón. Se decodifica aquí, que es el único sitio
    que lee cabeceras para mostrarlas.
    """
    valor = mensaje.get(nombre)
    if valor is None:
        return ""
    try:
        return str(make_header(decode_header(str(valor))))
    except (UnicodeDecodeError, LookupError):
        # Una palabra codificada con un juego de caracteres que no existe no
        # puede tumbar la lectura del buzón: se devuelve tal cual llegó.
        return str(valor)


def _destinatarios(mensaje: Message) -> set[str]:
    """Direcciones a las que va el correo, en minúsculas."""
    direcciones: set[str] = set()
    for cabecera in CABECERAS_DESTINATARIO:
        for valor in mensaje.get_all(cabecera) or ():
            for _, direccion in getaddresses([str(valor)]):
                if direccion:
                    direcciones.add(direccion.strip().lower())
    return direcciones


def _remitente_permitido(
    remitente: str,
    permitidos: Sequence[str],
    reenviadores: Sequence[str] = (),
) -> bool:
    """Dice si el remitente está aceptado: por dominio o por dirección exacta.

    Dos listas cerradas y en este orden (S5 y S6):

    - `permitidos` son **dominios**. La comparación es por etiqueta completa y
      admite subdominios, porque las alertas salen de direcciones que cambian
      (`jobalerts-noreply@`, `messages-noreply@`).
    - `reenviadores` son **direcciones exactas**, para cuando la persona reenvía
      la alerta desde su cuenta: el remitente deja de ser el portal. La
      comparación es de la dirección entera, así que `alguien@gmail.com` no abre
      `gmail.com` ni ninguna otra dirección de ese dominio.
    """
    _, direccion = parseaddr(remitente)
    direccion = direccion.strip().lower()
    if "@" not in direccion:
        return False
    if direccion in {reenviador.lower() for reenviador in reenviadores}:
        return True
    host = direccion.rsplit("@", 1)[1].rstrip(".")
    if not host:
        return False
    return any(es_dominio_o_subdominio(host, base) for base in permitidos)


def _texto_plano(mensaje: Message) -> str:
    """Cuerpo de texto plano del correo, con las partes unidas.

    Se prefiere `text/plain` a propósito: el HTML de una alerta es navegación y
    estilos, y entregarlo a la ingesta daría un título que es una etiqueta. Un
    correo que solo trae HTML se ignora con su motivo, que se dice.
    """
    if not mensaje.is_multipart():
        # Un correo de una sola parte también puede ser HTML: se mira el tipo
        # antes de devolverlo, o el HTML acabaría siendo el título de la oferta.
        if mensaje.get_content_maintype() != "text":
            return ""
        if mensaje.get_content_subtype() != "plain":
            return ""
        return _cuerpo(mensaje)

    trozos: list[str] = []
    for parte in mensaje.walk():
        if parte.get_content_maintype() != "text":
            continue
        if parte.get_content_subtype() != "plain":
            continue
        if str(parte.get("Content-Disposition") or "").strip().lower().startswith(
            "attachment"
        ):
            continue
        trozos.append(_cuerpo(parte))
    return "\n\n".join(trozo for trozo in trozos if trozo.strip())


def _cuerpo(parte: Message) -> str:
    """Texto de una parte, decodificado con su juego de caracteres."""
    carga = parte.get_payload(decode=True)
    if carga is None:
        # Una parte que no es multipart puede venir ya como texto.
        return str(parte.get_payload() or "")
    juego = parte.get_content_charset() or "utf-8"
    try:
        return carga.decode(juego, errors="replace")
    except LookupError:
        return carga.decode("utf-8", errors="replace")


# --- S7: de un correo a varias ofertas --------------------------------------


def _ofertas_del_mensaje(
    texto: str, correo: Correo, message_id: str
) -> tuple[OfertaEnCorreo, ...]:
    """Trocea el cuerpo del correo en ofertas, en el orden de S7.

    Primero por enlaces de ficha, que es la ruta que aguanta que cambie la
    plantilla del correo; si no hay ninguno, por bloques «título / empresa ·
    ubicación». Si las dos rutas fallan devuelve una tupla vacía: las empresas
    las saca `_empresas_reconocidas` y **no** se inventa ninguna oferta.
    """
    por_enlaces = _ofertas_por_enlace(texto)
    if por_enlaces:
        return por_enlaces
    return _ofertas_por_bloques(texto, _clave_mensaje(correo, message_id))


def _ofertas_por_enlace(texto: str) -> tuple[OfertaEnCorreo, ...]:
    """Una oferta por cada enlace de ficha del correo.

    El cuerpo se parte en párrafos (separados por línea en blanco) y cada párrafo
    se parte, si hace falta, en la línea de cada enlace: así un párrafo con dos
    fichas da dos ofertas y no una con dos enlaces. Un párrafo sin enlaces no es
    una oferta: es el encabezado, el pie o el aviso legal de la alerta.

    La excepción es el **digest** de LinkedIn (S15): pone el título en un párrafo
    y el enlace en el siguiente, así que un párrafo sin fichas que no sea la
    línea «empresa · ubicación» se une al párrafo siguiente, que es el que trae
    la tarjeta. Solo se une el párrafo **inmediatamente** anterior y solo cuando
    la tarjeta se quedaría sin título: encadenar hacia arriba metería el
    encabezado de la alerta («Your job alert for Data Analyst in Spain») dentro
    de la primera oferta y lo convertiría en título.
    """
    ofertas: list[OfertaEnCorreo] = []
    #: Líneas de los párrafos sin fichas que esperan a la tarjeta que viene
    #: detrás. Se acumulan **todos** los párrafos desde la última tarjeta, no
    #: solo el inmediatamente anterior: la tarjeta del digest pone el título, la
    #: empresa y la localidad en tres párrafos distintos (S1), así que quedarse
    #: con el último dejaba la localidad como título.
    pendiente: list[str] = []
    for parrafo in _parrafos(texto):
        # La tarjeta de LinkedIn pone «empresa · ubicación» DEBAJO del título:
        # en su propio párrafo, o al principio del siguiente. En los dos casos la
        # línea pertenece a la oferta anterior. Sin esto, las ofertas salían sin
        # empresa y sin ciudad, y sin ciudad no hay distancia.
        #
        # Solo se coloca si la oferta **no** trae ya sus dos campos (S1): la
        # tarjeta del digest los pone encima del enlace, así que la línea que
        # viene después ya no es suya, y el pie del correo
        # («… (puesto | formación)») se colaba como empresa y localidad de la
        # última oferta.
        empresa_y_ubicacion = (
            _empresa_y_ubicacion_segura(parrafo[0]) if parrafo else None
        )
        if (
            empresa_y_ubicacion is not None
            and ofertas
            and not _tiene_empresa_y_ubicacion(ofertas[-1])
        ):
            ofertas[-1] = _con_empresa_y_ubicacion(ofertas[-1], *empresa_y_ubicacion)
            parrafo = parrafo[1:]
        fichas = [enlace for linea in parrafo for enlace in _enlaces_de_oferta(linea)]
        if not fichas:
            # Este párrafo no puede ser una oferta por sí solo, pero puede ser
            # parte de la tarjeta que viene detrás: se acumula con los demás.
            pendiente.extend(parrafo)
            continue
        if pendiente:
            # La unión solo se hace cuando la tarjeta se quedaría **sin** título:
            # si el párrafo del enlace ya lo trae, el párrafo anterior es el
            # encabezado de la alerta y unirlo metería su prosa en la
            # descripción de una oferta que ya estaba bien.
            if not _titulo_del_bloque(parrafo, fichas[0])[0]:
                parrafo = [*pendiente, *parrafo]
            pendiente = []

        # Cada bloque acaba en la línea de su enlace: en cuanto aparece una
        # ficha, la línea siguiente ya es de otra oferta.
        bloques: list[list[str]] = []
        for linea in parrafo:
            if not bloques or _enlaces_de_oferta(bloques[-1][-1]):
                bloques.append([])
            bloques[-1].append(linea)

        # Lo que va **debajo** del enlace sigue siendo de esa oferta (hay
        # alertas con el enlace en el título y la empresa en la línea siguiente).
        # Lo que queda sin enlace en un párrafo del que no cuelga ninguna ficha
        # es el encabezado o el pie de la alerta, y no es una oferta.
        if len(bloques) > 1 and not _enlaces_de_oferta(bloques[-1][-1]):
            bloques[-2].extend(bloques.pop())

        for bloque in bloques:
            enlaces = [enlace for linea in bloque for enlace in _enlaces_de_oferta(linea)]
            if not enlaces:
                continue
            oferta = _oferta_de_bloque(bloque, enlaces[0])
            # Un bloque sin título es el logo o el badge de la tarjeta, no una
            # oferta: sin título no hay nada que clasificar y la fila solo
            # ensucia la base.
            if not oferta.titulo:
                continue
            ofertas.append(oferta)
    return tuple(ofertas)


def _tiene_empresa_y_ubicacion(oferta: OfertaEnCorreo) -> bool:
    """Dice si la oferta ya trae empresa y ubicación en su texto.

    Se mira el texto porque es lo que la ingesta lee, y con las mismas etiquetas:
    así la comprobación no puede discrepar de lo que acaba en la ficha.
    """
    lineas = oferta.texto.splitlines()
    return any(linea.startswith("Empresa: ") for linea in lineas) and any(
        linea.startswith("Ubicación: ") for linea in lineas
    )


def _con_empresa_y_ubicacion(
    oferta: OfertaEnCorreo, empresa: str, ubicacion: str
) -> OfertaEnCorreo:
    """La misma oferta con la empresa y la ubicación añadidas al texto.

    Se añaden con las etiquetas que la ingesta ya entiende (`Empresa:`,
    `Ubicación:`), así que rellenan los campos de la oferta sin tocar la ingesta.
    """
    return OfertaEnCorreo(
        titulo=oferta.titulo,
        url=oferta.url,
        texto=f"{oferta.texto}\nEmpresa: {empresa}\nUbicación: {ubicacion}",
    )


def _ofertas_por_bloques(texto: str, clave: str) -> tuple[OfertaEnCorreo, ...]:
    """Una oferta por cada par «título» + «empresa · ubicación» (S7).

    Se recorre el texto línea a línea y se consume el par cuando la segunda línea
    se parte en empresa y ubicación. La línea de título no puede ser a su vez una
    línea «empresa · ubicación»: si lo fuera, el correo es una lista de empresas
    sin títulos y este camino no tiene nada que sacar, que es justo lo que deja
    paso a las empresas de respaldo.
    """
    lineas = [
        limpia
        for limpia in (_limpiar_linea(linea) for linea in texto.splitlines())
        if limpia
    ]
    ofertas: list[OfertaEnCorreo] = []
    indice = 0
    while indice < len(lineas) - 1:
        titulo, siguiente = lineas[indice], lineas[indice + 1]
        empresa_y_ubicacion = _empresa_y_ubicacion(siguiente)
        if not _es_titulo(titulo) or empresa_y_ubicacion is None:
            indice += 1
            continue
        empresa, ubicacion = empresa_y_ubicacion
        ofertas.append(
            OfertaEnCorreo(
                titulo=titulo,
                url=_url_de_respaldo(clave, len(ofertas)),
                texto=f"{titulo}\nEmpresa: {empresa}\nUbicación: {ubicacion}",
            )
        )
        indice += 2
    return tuple(ofertas)


def _empresas_reconocidas(texto: str) -> tuple[str, ...]:
    """Nombres de empresa que se pueden reconocer en un correo sin ofertas (S7).

    Se reconocen dos formas, y solo esas dos:

    - una línea etiquetada `Empresa: <nombre>` (o `Compañía:`), que es la forma
      que la propia bandeja manual ya entiende;
    - una línea `<empresa> · <ubicación>`, la misma que usa la ruta por bloques.

    Se descartan los enlaces y los nombres imposibles (vacíos o larguísimos) y se
    quitan los repetidos. No se adivina nada más: un nombre que no está en una de
    esas dos formas no se devuelve.
    """
    empresas: list[str] = []
    for linea in (_limpiar_linea(linea) for linea in texto.splitlines()):
        if not linea:
            continue
        candidata = ""
        if _es_etiqueta(linea):
            etiqueta, valor = linea.split(":", 1)
            if _clave(etiqueta) in {"empresa", "compania"}:
                candidata = valor.strip()
        else:
            empresa_y_ubicacion = _empresa_y_ubicacion(linea)
            if empresa_y_ubicacion is not None:
                candidata = empresa_y_ubicacion[0]
        if not candidata or candidata in empresas:
            continue
        if _es_url(candidata) or len(candidata) > 80:
            continue
        empresas.append(candidata)
    return tuple(empresas)


def _oferta_de_bloque(lineas: Sequence[str], url: str) -> OfertaEnCorreo:
    """Convierte el bloque de líneas de un enlace en una oferta.

    El texto que se entrega a la ingesta lleva el título en la primera línea y,
    si la línea que sigue al título es «empresa · ubicación», los dos campos
    etiquetados: así la oferta sale con empresa y ciudad, no con un párrafo
    suelto. La línea del enlace se quita porque la URL ya va en la oferta y no
    aporta texto.

    Si el ancla y el retroceso no dan título, el bloque es una tarjeta de líneas
    sueltas y se lee por posición (S1).
    """
    titulo, posicion = _titulo_del_bloque(lineas, url)
    if not titulo or posicion is None:
        return _oferta_de_tarjeta(lineas, url)

    restantes = [
        linea
        for indice, linea in enumerate(lineas)
        if url not in linea and indice != posicion
    ]

    cuerpo = [titulo]
    siguiente = _siguiente_con_texto(lineas, posicion, url)
    if siguiente is not None and not _es_etiqueta(siguiente):
        empresa_y_ubicacion = _empresa_y_ubicacion(siguiente)
        if empresa_y_ubicacion is not None:
            empresa, ubicacion = empresa_y_ubicacion
            cuerpo.append(f"Empresa: {empresa}")
            cuerpo.append(f"Ubicación: {ubicacion}")
            restantes.remove(siguiente)
    cuerpo.extend(restantes)

    return OfertaEnCorreo(titulo=titulo, url=url, texto="\n".join(cuerpo))


def _oferta_de_tarjeta(lineas: Sequence[str], url: str) -> OfertaEnCorreo:
    """Oferta de una tarjeta de líneas sueltas: «título / empresa / localidad».

    Es la forma del digest de LinkedIn (S1). La empresa y la localidad se toman
    **por posición** porque mirando una línea sola no hay manera de saber si es
    el puesto o la localidad: «Barcelona» y «Data Analyst» se parecen demasiado.
    Un bloque sin título devuelve una oferta sin título, que el llamante descarta.
    """
    titulo, posicion, campos = _campos_de_la_tarjeta(lineas, url)
    if not titulo or posicion is None:
        return OfertaEnCorreo(titulo="", url=url, texto="")

    consumidas = {valor for _, valor in campos}
    restantes = [
        linea
        for indice, linea in enumerate(lineas)
        if url not in linea and indice > posicion and linea not in consumidas
    ]

    cuerpo = [titulo]
    cuerpo.extend(f"{etiqueta}: {valor}" for etiqueta, valor in campos)
    cuerpo.extend(restantes)

    return OfertaEnCorreo(titulo=titulo, url=url, texto="\n".join(cuerpo))


def _campos_de_la_tarjeta(
    lineas: Sequence[str], url: str
) -> tuple[str, int | None, list[tuple[str, str]]]:
    """Título, en qué línea está y los campos de empresa y localidad.

    El título es la **primera** línea que puede serlo, no la primera sin más:
    el encabezado de la alerta («Your job alert for Data Analyst in Spain») y el
    recuento («27 new jobs match your preferences.») llegan dentro del mismo
    bloque y ninguna de las dos es un puesto. Las dos siguientes líneas que no
    son chrome son la empresa y la localidad, en ese orden.

    Devuelve `("", None, [])` si no hay ninguna línea que pueda ser un título.
    """
    for indice, linea in enumerate(lineas):
        if url in linea or not _es_titulo(linea):
            continue
        campos: list[tuple[str, str]] = []
        for siguiente in lineas[indice + 1 :]:
            if len(campos) == len(ETIQUETAS_DE_TARJETA):
                break
            if url in siguiente or _es_relleno_de_tarjeta(siguiente):
                continue
            campos.append((ETIQUETAS_DE_TARJETA[len(campos)], siguiente))
        return linea, indice, campos
    return "", None, []


def _es_tarjeta_sin_etiquetas(lineas: Sequence[str], url: str) -> bool:
    """Dice si el bloque es una tarjeta de líneas sueltas, sin campos ni «·».

    Es la forma del digest de LinkedIn (S1): «título / empresa / localidad», cada
    dato en su línea y sin ninguna etiqueta. Los demás formatos que entiende este
    módulo traen `Empresa: …` o `Empresa · Ciudad`, y para ellos manda el
    retroceso desde el enlace, no la posición. La distinción importa: en la
    plantilla de tres enlaces el encabezado («Nuevas ofertas para ti») también
    parece un título, y la posición lo tomaría por el puesto de la primera
    oferta.
    """
    for linea in lineas:
        if url in linea:
            continue
        if _es_etiqueta(linea) or _empresa_y_ubicacion_segura(linea) is not None:
            return False
    return True


def _es_relleno_de_tarjeta(linea: str) -> bool:
    """Dice si la línea es chrome de la tarjeta y no empresa ni localidad.

    Entre la localidad y el enlace el digest pone el aviso de contratación, el
    botón y el separador de tarjetas (`---------`). Nada de eso es un dato de la
    oferta, así que no puede ocupar el hueco de la empresa ni el de la localidad.
    El separador cae por la última regla: no tiene ninguna letra.
    """
    if _es_relleno(linea) or _es_url(linea):
        return True
    if _clave(linea) in ETIQUETAS_DE_PLANTILLA:
        return True
    if PATRON_ETIQUETA_NUMERICA.match(linea):
        return True
    return not any(caracter.isalpha() for caracter in linea)


def _titulo_del_bloque(
    lineas: Sequence[str], url: str
) -> tuple[str, int | None]:
    """Título de la oferta y en qué línea está, o `("", None)` si no hay.

    En un correo de texto plano el «texto del ancla» es lo que queda en la línea
    del enlace al quitar la URL. Si esa línea solo traía una etiqueta («Ver la
    oferta:») o nada, el título es **la línea inmediatamente anterior**: la forma
    de una alerta es «título / enlace».

    El retroceso salta **solo relleno**: los campos `Clave: valor` y el texto
    alternativo de una imagen. Un correo de la bandeja manual pone el título
    arriba y los campos debajo («Prácticas de datos en SQL / Empresa: … /
    Ubicación: … / Ver la oferta: <url>»), así que hay que pasar por encima de
    ellos. Lo que no se hace es seguir subiendo hasta encontrar algo con pinta de
    título: en la plantilla real de LinkedIn el bloque del logo acaba en un
    enlace de ficha, y el retroceso indefinido subía hasta la prosa del
    encabezado («search preferences.») y la convertía en oferta.

    En una tarjeta de líneas sueltas (S1) el retroceso **no** se usa: la línea
    que queda encima del enlace es la localidad, y tomarla por el título es
    justo el defecto que dejaba «Barcelona» y «Budapest» como ofertas. Esa
    tarjeta se lee por posición en `_campos_de_la_tarjeta`.
    """
    for indice, linea in enumerate(lineas):
        if url not in linea:
            continue
        ancla = _texto_del_ancla(linea, url)
        if ancla:
            return ancla, indice
        if _es_tarjeta_sin_etiquetas(lineas, url):
            return "", None
        anterior = indice - 1
        while anterior >= 0 and _es_relleno(lineas[anterior]):
            anterior -= 1
        if anterior >= 0 and _es_titulo(lineas[anterior]):
            return lineas[anterior], anterior
        return "", None
    return "", None


def _es_relleno(linea: str) -> bool:
    """Dice si la línea es relleno entre el título y el enlace.

    Relleno es un campo (`Empresa: Acme`), la línea «empresa · ubicación»
    (`Acme · Sevilla`) y el texto alternativo de una imagen (`[image: Acme]`):
    los tres pueden quedar entre el título y la ficha sin ser el título.
    """
    return (
        _es_etiqueta(linea)
        or _empresa_y_ubicacion_segura(linea) is not None
        or bool(PATRON_TEXTO_DE_IMAGEN.match(linea))
    )


def _siguiente_con_texto(
    lineas: Sequence[str], posicion: int, url: str
) -> str | None:
    """Primera línea con texto después de `posicion` que no es la del enlace."""
    for linea in lineas[posicion + 1 :]:
        if url not in linea:
            return linea
    return None


def _texto_del_ancla(linea: str, url: str) -> str:
    """Lo que queda de la línea del enlace al quitar la URL, si es un título."""
    ancla = linea.replace(url, "").strip().strip("·|–—-:").strip()
    if not ancla or ancla.endswith(":"):
        return ""
    if _clave(ancla) in ETIQUETAS_DE_ENLACE:
        return ""
    if _es_url(ancla) or not _es_titulo(ancla):
        return ""
    return ancla


def _enlaces_de_oferta(linea: str) -> list[str]:
    """Enlaces de la línea cuya ruta es la ficha de una oferta."""
    encontrados: list[str] = []
    for coincidencia in PATRON_URL.finditer(linea):
        candidata = coincidencia.group(0).rstrip(PUNTUACION_FINAL)
        if _es_enlace_de_oferta(candidata):
            encontrados.append(candidata)
    return encontrados


def _es_enlace_de_oferta(url: str) -> bool:
    """Dice si la URL es la ficha de una oferta de un portal conocido.

    Se mira el **host y la ruta**, no solo el host: el píxel de seguimiento y el
    enlace de baja también viven en `linkedin.com`, y una alerta no es una oferta
    por llevar un enlace a LinkedIn.
    """
    try:
        host = dominio(url)
        ruta = urlsplit(url).path or "/"
    except (UrlInvalida, ValueError):
        return False
    return any(
        es_dominio_o_subdominio(host, base) and patron.search(ruta)
        for base, patron in RUTAS_DE_OFERTA
    )


#: Botón de la tarjeta de Glassdoor que el texto plano pega al final del título.
#: Medido sobre la alerta real del 2026-11-10: sin esto los títulos salían como
#: «analista sas Crear» y «especialista de datos Crear». Se quita solo como
#: palabra final, para no tocar un título que la lleve en medio.
PATRON_BOTON_AL_FINAL = re.compile(r"\s+crear\s*$", re.IGNORECASE)


def _limpiar_linea(linea: str) -> str:
    """Línea sin espacios sobrantes, sin la marca de cita ni el botón del portal.

    Un reenvío llega con el cuerpo original citado (`> Prácticas de datos`). El
    `>` es del cliente de correo, no del texto de la alerta: si se queda, acaba
    dentro del título de la oferta. El «Crear» de Glassdoor es el mismo tipo de
    artefacto: texto del botón, no del puesto.
    """
    limpia = linea.strip().lstrip(">").strip()
    return PATRON_BOTON_AL_FINAL.sub("", limpia).strip()


def _parrafos(texto: str) -> list[list[str]]:
    """El texto en párrafos de líneas con texto, sin líneas vacías."""
    parrafos: list[list[str]] = []
    actual: list[str] = []
    for linea in texto.splitlines():
        limpia = _limpiar_linea(linea)
        if not limpia:
            if actual:
                parrafos.append(actual)
                actual = []
            continue
        actual.append(limpia)
    if actual:
        parrafos.append(actual)
    return parrafos


def _empresa_y_ubicacion(linea: str) -> tuple[str, str] | None:
    """Parte «empresa · ubicación» en sus dos mitades, o `None` si no lo es."""
    return _partir_empresa_y_ubicacion(linea, SEPARADOR_EMPRESA_UBICACION)


def _empresa_y_ubicacion_segura(linea: str) -> tuple[str, str] | None:
    """Lo mismo, pero sin los separadores que caben dentro de un título."""
    return _partir_empresa_y_ubicacion(linea, SEPARADOR_EMPRESA_UBICACION_SEGURO)


def _partir_empresa_y_ubicacion(
    linea: str, separador: re.Pattern[str]
) -> tuple[str, str] | None:
    """Parte la línea por `separador` y valida las dos mitades."""
    partes = [parte.strip() for parte in separador.split(linea)]
    if len(partes) != 2 or not all(partes):
        return None
    empresa, ubicacion = partes
    if len(empresa) > 80 or len(ubicacion) > 80:
        return None
    if _es_url(empresa) or _es_url(ubicacion):
        return None
    # Una empresa y una localidad no llevan un enlace dentro ni son un campo.
    # Sin esto, el pie del correo («Unsubscribe: <url> · Help: <url>») se leía
    # como «empresa · ubicación» y se colocaba en la última oferta.
    if PATRON_URL.search(empresa) or PATRON_URL.search(ubicacion):
        return None
    if _es_etiqueta(empresa) or _es_etiqueta(ubicacion):
        return None
    if not any(c.isalpha() for c in empresa) or not any(c.isalpha() for c in ubicacion):
        return None
    return empresa, ubicacion


def _es_titulo(linea: str) -> bool:
    """Dice si la línea puede ser el título de una oferta.

    No lo son: una URL, una línea `Clave: valor` que la ingesta leería como campo
    y una línea «empresa · ubicación», que es la segunda mitad de un bloque y no
    un puesto. Tampoco una línea sin letras ni una que no cabe en un título.
    """
    if not linea or len(linea) > 120:
        return False
    if PATRON_CABECERA_REENVIO.match(linea):
        return False
    if _es_url(linea) or _es_etiqueta(linea):
        return False
    # Un puesto no lleva un enlace dentro. Sin esta regla, la línea del pie que
    # pega el texto del enlace a una etiqueta («Unsubscribe: <url> · …») pasaba
    # por título en cuanto dejaba de leerse como «empresa · ubicación».
    if PATRON_URL.search(linea):
        return False
    if PATRON_TEXTO_DE_IMAGEN.match(linea):
        return False
    # Un título de puesto no es una frase: no acaba en punto, coma, punto y coma
    # ni barra. Sin esta regla, la prosa del encabezado («search preferences.») y
    # la del pie («This email was intended for … |») entraban como ofertas.
    if linea.rstrip().endswith((".", ",", ";", "|")):
        return False
    if PATRON_ETIQUETA_NUMERICA.match(linea):
        return False
    if PATRON_AVISO_DE_ALERTA.match(linea):
        return False
    if _clave(linea) in ETIQUETAS_DE_PLANTILLA:
        return False
    if _empresa_y_ubicacion_segura(linea) is not None:
        return False
    return any(caracter.isalpha() for caracter in linea)


def _es_etiqueta(linea: str) -> bool:
    """Dice si la línea es un `Clave: valor` que la ingesta reconoce como campo."""
    if ":" not in linea:
        return False
    etiqueta = linea.split(":", 1)[0].strip()
    if not etiqueta or len(etiqueta) > 30:
        return False
    return _clave(etiqueta) in CAMPOS_ETIQUETADOS


def _es_url(texto: str) -> bool:
    """Dice si el texto empieza por un enlace."""
    return texto.strip().lower().startswith(("http://", "https://"))


def _clave(texto: str) -> str:
    """Minúsculas, sin tildes y con un espacio: la forma en que se compara todo.

    Es la misma normalización que usa la ingesta para sus etiquetas, para que
    `Ubicación:` y `ubicacion:` sean el mismo campo en los dos lados.
    """
    return " ".join(sin_acentos(texto).lower().split())


def _url_de_respaldo(clave: str, numero: int) -> str:
    """URL propia de una oferta que no trae enlace.

    `ofertas.url` es UNIQUE, así que las ofertas de un mismo correo no pueden
    compartir la clave `imap://` del mensaje: se le añade el número de oferta. No
    es una URL que exista en internet, y por eso lleva el esquema `imap://`: dice
    de qué correo salió y no se hace pasar por una página.
    """
    return f"{clave}#oferta-{numero + 1}"


# --- La marca de «ya procesado» --------------------------------------------


def _clave_mensaje(correo: Correo, message_id: str) -> str:
    """Clave de `cache_paginas` con la que se identifica un correo."""
    return f"{ESQUEMA_MARCA}{correo.buzon}/{correo.carpeta}/{message_id}"


def _ya_procesado(conexion: sqlite3.Connection, clave: str) -> bool:
    """Dice si ese `Message-ID` ya se procesó en una pasada anterior."""
    fila = conexion.execute(
        "SELECT 1 FROM cache_paginas WHERE url = ?", (clave,)
    ).fetchone()
    return fila is not None


def _marcar_procesado(
    conexion: sqlite3.Connection, correo: Correo, aceptado: CorreoAceptado
) -> None:
    """Guarda el `Message-ID` para no volver a procesar ese correo.

    Usa `cache_paginas`, la tabla que ya existe para cachear por clave: no hace
    falta una migración nueva y la clave `imap://` no puede chocar con una
    página. `http_status = 0` porque no hay HTTP de por medio; `content_type`
    dice lo que es y `texto` guarda el asunto para que la fila se entienda.
    """
    conexion.execute(
        "INSERT OR REPLACE INTO cache_paginas"
        " (url, descargado_en, http_status, content_type, texto, bytes)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            _clave_mensaje(correo, aceptado.message_id),
            marca(ahora_utc()),
            0,
            "message/rfc822",
            aceptado.asunto,
            len(aceptado.texto.encode("utf-8")),
        ),
    )
    conexion.commit()
