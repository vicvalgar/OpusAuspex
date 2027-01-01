"""Aplicación FastAPI del panel local: ranking, detalle, edición, CSV y Excel.

Fases 5a, 5b, 5c y 6a de `docs/04_PLAN_POR_FASES.md`:

- `GET /` y `GET /exportar.csv`, el ranking y su exportación (5a).
- `GET /empresa/{id}` y `GET /exportar.xlsx`, el detalle con fuentes y citas y el
  libro de tres hojas (5b). `GET /empresa/{id}/panel` sirve ese mismo detalle
  como fragmento, para el panel que el ranking abre al lado de la tabla sin
  salir de ella (dirección 04 de `design/ranking`).
- `POST /empresa/{id}/favorita`, `POST /empresa/{id}/descartar`,
  `GET /candidaturas`, `GET /candidaturas/nueva`, `POST /candidaturas`,
  `GET /candidaturas/{id}` y `POST /candidaturas/{id}`: las decisiones de la
  persona y el seguimiento de candidaturas (5c).
- `GET /informe` y `GET /informe.md`: el informe semanal de seguimiento, en
  página y en Markdown, y el aviso de próximos pasos vencidos en la cabecera
  del ranking y en la vista de candidaturas (6a). El cálculo vive en
  `informe.py`.
- `GET /ofertas/pegar` y `POST /ofertas/pegar`: pegar el texto de una oferta y
  darla de alta en una sola pantalla (S4). Es la bandeja manual con menos
  fricción, y **no descarga nada**: el texto lo trae la persona, que es lo que
  permite procesar ofertas de LinkedIn sin consultarlo.

Decisiones que vienen de la guía:

- **Solo 127.0.0.1.** No hay opción para cambiar el host: el panel no se publica
  en la red y no tiene autenticación. `HOST_POR_DEFECTO` es la única dirección
  que se pasa a uvicorn.
- **Sin ORM.** Cada petición abre una conexión SQLite con `datos/db.py`, lee
  `v_resumen` y la cierra.
- **CSS propio servido como estático**, con los tokens de `docs/06_DISENO_UI.md`.
- **JavaScript solo donde aporta.** Todo son formularios GET y POST con
  redirección; la única pieza que usa `fetch` es el panel de detalle del
  ranking, que pide `GET /empresa/{id}/panel` y lo inyecta al lado de la tabla.
  Si el navegador bloquea scripts no se pierde nada: la empresa de cada fila
  sigue siendo un enlace a su ficha completa. `docs/03_WEB_LOCAL.md` admitía un
  `fetch` para cambiar el estado de una candidatura; ahí no hace falta, y un
  formulario funciona siempre.
- **La web no envía nada.** `AGENTS.md` lo prohíbe: aquí solo se anota que la
  persona ya envió su candidatura. Ninguna ruta hace una petición de red. El
  informe semanal es para leerlo en pantalla o guardarlo: no se manda a nadie.
- **El día se puede inyectar.** `crear_app(..., hoy=...)` fija la fecha de los
  avisos y del informe para las pruebas; sin argumento se usa la del sistema.
- **Los `POST` validan antes de escribir.** Si falta un dato, se vuelve a pintar
  el formulario con el error y la base queda como estaba.
"""

from __future__ import annotations

import json
import socket
import sqlite3
import threading
import time
import webbrowser
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import uvicorn
from fastapi import Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import config
from ..datos import db
from ..ofertas import agencia as agencia_mod
from ..ofertas import cv as cv_mod
from ..ofertas import filtro as filtro_mod
from ..ofertas import guardar as guardar_mod
from ..ofertas import ingesta as ingesta_mod
from ..ofertas import keywords as keywords_ofertas
from ..ofertas import limpieza as limpieza_mod
from . import candidaturas as candidaturas_mod
from . import comparar as comparar_mod
from . import detalle as detalle_mod
from . import edicion, exportacion, informe, ranking, triaje
from . import ejecuciones as ejecuciones_mod
from . import formularios
from . import keywords as keywords_web
from . import mensajes as mensajes_mod
from . import operaciones as operaciones_mod
from . import preferencias as preferencias_web
from . import recordatorios as recordatorios_mod
from . import seguridad as seguridad_mod

#: Dirección de escucha. Es la única que se usa: el panel es local.
HOST_POR_DEFECTO = "127.0.0.1"

#: Puerto por defecto, el mismo que documenta `docs/03_WEB_LOCAL.md`.
PUERTO_POR_DEFECTO = 8000

DIR_APP = Path(__file__).resolve().parent
DIR_PLANTILLAS = DIR_APP / "plantillas"
DIR_ESTATICO = DIR_APP / "estatico"

#: Texto del estado vacío, copiado de `docs/06_DISENO_UI.md`: invita a actuar.
VACIO_SIN_DATOS = (
    "Aún no hay empresas evaluadas. Añade URLs en data/entrada_urls.txt y "
    "ejecuta la investigación."
)

#: Estado vacío cuando sí hay datos pero los filtros no dejan pasar nada.
VACIO_FILTRADO = "Ninguna empresa cumple los filtros. Quita alguno para ver más."

#: Estado vacío cuando la base solo tiene empresas pendientes de evaluar.
#: No dice «quita algún filtro»: no hay ningún filtro puesto, lo que falta es
#: la evaluación, y el enlace de la cabecera es la puerta.
VACIO_SOLO_PENDIENTES = (
    "Todavía no hay ninguna empresa evaluada: las pendientes están en el "
    "enlace de la cabecera."
)


@dataclass(frozen=True)
class OfertaPegada:
    """Lo que se confirma después de pegar una oferta: qué se guardó y cómo quedó.

    Los textos son los del resto del panel: `tipo_titulo` con las palabras del
    filtro (`Válido`, `Relacionado`, `Descartado`) y el nivel con la etiqueta de
    `ranking.ETIQUETAS_NIVEL`, la misma que pinta el ranking.
    """

    titulo: str
    empresa: str
    tipo_titulo: str
    nivel: str | None
    estado: str
    #: La URL ya estaba en la base y se actualizó en vez de duplicarse.
    actualizada: bool = False

    @property
    def nivel_texto(self) -> str:
        """Etiqueta del nivel, o «No declarado» si el título no dice ninguno."""
        return ranking.ETIQUETAS_NIVEL.get(self.nivel or "", "No declarado")


@dataclass(frozen=True)
class Vista:
    """Lo que comparten el ranking y el CSV: filas filtradas y criterios."""

    todas: list[ranking.FilaRanking]
    filas: list[ranking.FilaRanking]
    filtros: ranking.Filtros
    criterios: config.Criterios
    #: Empresas sin evaluar que quedan fuera del ranking con estos filtros.
    pendientes: int = 0

    @property
    def enlace_csv(self) -> str:
        """Enlace de "exportar vista actual": los mismos filtros, en la URL."""
        if not self.filtros.activos():
            return "/exportar.csv"
        return "/exportar.csv?" + urlencode(self.filtros.como_parametros())

    @property
    def enlace_excel(self) -> str:
        """Enlace de la exportación Excel: los mismos filtros que el CSV."""
        if not self.filtros.activos():
            return "/exportar.xlsx"
        return "/exportar.xlsx?" + urlencode(self.filtros.como_parametros())

    @property
    def enlace_sin_evaluar(self) -> str:
        """Enlace de la cabecera: muestra u oculta las empresas sin evaluar.

        Conserva el resto de filtros y solo cambia `sin_evaluar`, para que ir y
        volver de las pendientes no pierda el sector o el track que se estaba
        mirando.
        """
        pares = [
            (clave, valor)
            for clave, valor in self.filtros.como_parametros()
            if clave != "sin_evaluar"
        ]
        if not self.filtros.sin_evaluar:
            pares.append(("sin_evaluar", "1"))
        return "/?" + urlencode(pares) if pares else "/"

    @property
    def texto_vacio(self) -> str:
        """Qué decir cuando no hay filas que pintar, según por qué no las hay."""
        if not self.todas:
            return VACIO_SIN_DATOS
        if not self.filas and self.pendientes and not self.filtros.activos():
            return VACIO_SOLO_PENDIENTES
        return VACIO_FILTRADO


def crear_app(
    ruta_db: Path | str | None = None,
    *,
    hoy: date | None = None,
    ruta_keywords: Path | str | None = None,
    ruta_criterios: Path | str | None = None,
) -> FastAPI:
    """Construye la app.

    `ruta_db` permite apuntar a una base temporal en pruebas, `hoy` fija el día
    con el que se calculan los avisos y el informe, `ruta_keywords` permite
    usar un catálogo `keywords.yaml` aislado y `ruta_criterios` un
    `criterios.yaml` aislado. Sin ellos se usan las rutas por defecto y la fecha
    del sistema.
    """
    destino = Path(ruta_db) if ruta_db is not None else db.RUTA_POR_DEFECTO
    archivo_keywords = (
        Path(ruta_keywords)
        if ruta_keywords is not None
        else (config.DIR_CONFIG / "keywords.yaml")
    )
    archivo_criterios = (
        Path(ruta_criterios)
        if ruta_criterios is not None
        else (config.DIR_CONFIG / "criterios.yaml")
    )
    dia_fijo = hoy

    app = FastAPI(title="OpusAuspex", docs_url=None, redoc_url=None, openapi_url=None)
    seguridad_mod.registrar_middleware_seguridad(app)
    app.mount("/estatico", StaticFiles(directory=DIR_ESTATICO), name="estatico")
    plantillas = Jinja2Templates(directory=str(DIR_PLANTILLAS))
    gestor_ops = operaciones_mod.GestorOperaciones(destino)

    def conexion() -> Iterator[sqlite3.Connection]:
        """Conexión por petición, con las migraciones al día."""
        abierta = db.preparar(destino)
        try:
            yield abierta
        finally:
            abierta.close()

    def fecha_de_hoy() -> date:
        """El día del aviso y del informe: el inyectado o el del sistema."""
        return date.today() if dia_fijo is None else dia_fijo

    @contextmanager
    def conexion_escritura() -> Iterator[sqlite3.Connection]:
        """Conexión para los `POST`, abierta y cerrada en el hilo del bucle.

        La dependencia `conexion` la crea FastAPI en un hilo del *threadpool* y
        SQLite no deja usar una conexión desde otro hilo. Un `POST` en `async
        def` corre en el hilo del bucle de eventos (tiene que poder leer el
        cuerpo del formulario con `await`), así que abre su propia conexión allí
        y la cierra al terminar: mismo hilo, sin relajar `check_same_thread`.
        """
        abierta = db.preparar(destino)
        try:
            yield abierta
        finally:
            abierta.close()
            db.marcar_escritura()

    def vista(
        request: Request,
        base: sqlite3.Connection,
        *,
        incluir_ficha: bool = True,
    ) -> Vista:
        """Lee el ranking una vez y aplica los filtros de la URL.

        Los criterios se cargan por petición porque el margen de desempate y el
        umbral de cobertura baja viven en `config/criterios.yaml`, no en el
        código: aquí no se fija ningún número de negocio.
        """
        criterios = config.cargar_criterios(archivo_criterios)
        dias_recientes = config.cargar_verificacion(archivo_criterios).archivar_ofertas_dias
        hoy_actual = fecha_de_hoy()
        # Los alias del filtro por ubicación («usa» -> «United States») también
        # son criterios: viven en `config/criterios.yaml` y no en el código.
        alias_de_ubicacion = config.cargar_alias_de_ubicacion(archivo_criterios)
        filtros = ranking.Filtros.desde_parametros(request.query_params)
        todas = ranking.leer_ranking(
            base,
            margen=criterios.desempate_margen,
            incluir_ficha=incluir_ficha,
        )
        return Vista(
            todas=todas,
            filas=ranking.filtrar(
                todas,
                filtros,
                alias_de_ubicacion=alias_de_ubicacion,
                hoy=hoy_actual,
                dias_recientes=dias_recientes,
            ),
            filtros=filtros,
            criterios=criterios,
            pendientes=ranking.pendientes(
                todas, filtros, alias_de_ubicacion=alias_de_ubicacion
            ),
        )

    @app.get("/", response_class=HTMLResponse)
    def portada(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> HTMLResponse:
        """Ranking de empresas: frase con los datos clave y tabla de casi toda la pantalla."""
        datos = vista(request, base, incluir_ficha=False)
        hoy_actual = fecha_de_hoy()
        pendientes_rec = recordatorios_mod.leer_pendientes(base, hoy=hoy_actual)
        limite_gasto = config.cargar_precios().presupuesto.aviso_gasto_mensual_eur
        return plantillas.TemplateResponse(
            request=request,
            name="ranking.html",
            context={
                "filas": datos.filas,
                # Una sección por banda, en el orden de `BANDAS` y sin las
                # vacías. El orden lo decide `ranking.grupos`, no la plantilla.
                "grupos": ranking.grupos(datos.filas),
                "filtros": datos.filtros,
                "bandas": ranking.BANDAS,
                "modalidades": ranking.MODALIDADES,
                "tracks": ranking.TRACKS,
                "sectores": ranking.sectores(datos.todas),
                "resumen": ranking.resumen(
                    datos.filas,
                    cobertura_minima=datos.criterios.cobertura_minima_para_banda,
                    pendientes=datos.pendientes,
                ),
                "aviso_versiones": ranking.aviso_versiones(datos.filas),
                "texto_vacio": datos.texto_vacio,
                "pendientes": datos.pendientes,
                "enlace_sin_evaluar": datos.enlace_sin_evaluar,
                "enlace_csv": datos.enlace_csv,
                "enlace_excel": datos.enlace_excel,
                # Fase 6a: un aviso que solo se ve al entrar en el seguimiento
                # llega tarde. La cabecera del ranking lo dice y enlaza.
                "aviso_vencidos": informe.aviso_vencidos(
                    informe.vencidos(base, hoy=hoy_actual)
                ),
                "aviso_gasto": ejecuciones_mod.aviso_gasto_mensual(
                    base, hoy=hoy_actual, limite_eur=limite_gasto
                ),
                "recordatorios_pendientes": pendientes_rec,
                "aviso_recordatorios": recordatorios_mod.aviso_pendientes(
                    pendientes_rec
                ),
            },
        )

    @app.get("/exportar.csv")
    def exportar(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> Response:
        """CSV de la vista actual: respeta los mismos filtros que el ranking."""
        datos = vista(request, base)
        return Response(
            content=exportacion.generar_csv(datos.filas),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{exportacion.nombre_archivo()}"'
                )
            },
        )

    def contexto_detalle(
        request: Request,
        base: sqlite3.Connection,
        empresa_id: int,
        *,
        solo_no_verificado: bool = False,
        error_descarte: str | None = None,
        motivo_previo: str = "",
        volver: str | None = None,
    ) -> dict[str, object] | None:
        """Contexto de la ficha de una empresa, o `None` si ese id no existe.

        Lo comparten la página completa (`detalle.html`) y el fragmento que pide
        el panel del ranking (`detalle_panel.html`): los dos leen la ficha con
        `detalle_mod.leer_detalle` y montan los mismos objetos, así que no hay
        dos formas de contar la misma empresa ni dos sitios donde se pueda
        relajar la regla de la evidencia.
        """
        criterios = config.cargar_criterios()
        detalle = detalle_mod.leer_detalle(base, empresa_id)
        if detalle is None:
            return None

        datos = (
            tuple(dato for dato in detalle.datos if not dato.verificado)
            if solo_no_verificado
            else detalle.datos
        )

        return {
            "detalle": detalle,
            "datos": datos,
            "solo_no_verificado": solo_no_verificado,
            "enlace_datos": _enlace_datos(detalle.empresa_id, solo_no_verificado),
            "enlace_excel": _enlace_excel(request.query_params),
            "aviso_cobertura": _aviso_cobertura(detalle, criterios),
            "hay_datos_no_verificados": any(
                not dato.verificado for dato in detalle.datos
            ),
            "candidaturas": candidaturas_mod.leer_de_empresa(base, empresa_id),
            "error_descarte": error_descarte,
            "motivo_previo": motivo_previo,
            # El formulario de descartar lleva esta ruta en `volver`: al
            # volver a pintarlo tras un error hay que devolver la que se
            # envió (validada), no la del `POST`, que no acepta `GET`.
            "volver": formularios.destino(
                volver, _ruta_detalle(empresa_id, solo_no_verificado)
            ),
        }

    def respuesta_detalle(
        request: Request,
        base: sqlite3.Connection,
        empresa_id: int,
        *,
        solo_no_verificado: bool = False,
        error_descarte: str | None = None,
        motivo_previo: str = "",
        volver: str | None = None,
    ) -> Response:
        """Pinta el detalle de una empresa.

        Lo usan el `GET` y el `POST` de descartar cuando falta el motivo: en ese
        caso se vuelve a mostrar el mismo formulario con el error, con lo que la
        persona había escrito y sin haber tocado la base.

        Tres desenlaces distintos, y ninguno es un error de servidor:

        - el id no existe: **404**, con una página que lo dice y vuelve al ranking;
        - existe pero no está evaluada: **200** con un aviso, porque es la cola de
          trabajo normal, no una avería;
        - existe y está evaluada: la ficha completa con sus fuentes.
        """
        contexto = contexto_detalle(
            request,
            base,
            empresa_id,
            solo_no_verificado=solo_no_verificado,
            error_descarte=error_descarte,
            motivo_previo=motivo_previo,
            volver=volver,
        )
        if contexto is None:
            return plantillas.TemplateResponse(
                request=request,
                name="no_encontrada.html",
                context={"empresa_id": empresa_id},
                status_code=404,
            )
        return plantillas.TemplateResponse(
            request=request,
            name="detalle.html",
            context=contexto,
        )

    @app.get("/empresa/{empresa_id}/correo", response_class=HTMLResponse)
    def borrador_correo_empresa(
        request: Request,
        empresa_id: int,
        base: sqlite3.Connection = Depends(conexion),
    ) -> Response:
        """Borradores de correo en frío y formulario de prácticas (ES / EN, sin envío)."""
        borradores = mensajes_mod.leer_borradores_empresa(base, empresa_id)
        if borradores is None:
            return plantillas.TemplateResponse(
                request=request,
                name="no_encontrada.html",
                context={"empresa_id": empresa_id},
                status_code=404,
            )
        return plantillas.TemplateResponse(
            request=request,
            name="empresa_mensaje.html",
            context={"borrador": borradores["es"], "borrador_en": borradores["en"]},
        )

    @app.get("/empresa/{empresa_id}", response_class=HTMLResponse)
    def detalle_empresa(
        request: Request,
        empresa_id: int,
        base: sqlite3.Connection = Depends(conexion),
    ) -> Response:
        """Detalle de una empresa: ficha con fuentes y citas, desglose y ofertas."""
        # `docs/03_WEB_LOCAL.md` pide que lo no verificado se pueda filtrar.
        # Sin JavaScript: es un parámetro de la URL, como los filtros del ranking.
        solo_no_verificado = (
            request.query_params.get("solo_no_verificado") or ""
        ).casefold() in ranking.VERDADEROS
        return respuesta_detalle(
            request, base, empresa_id, solo_no_verificado=solo_no_verificado
        )

    @app.get("/empresa/{empresa_id}/panel", response_class=HTMLResponse)
    def panel_empresa(
        request: Request,
        empresa_id: int,
        base: sqlite3.Connection = Depends(conexion),
    ) -> Response:
        """Cuerpo de la ficha como fragmento, para el panel del ranking.

        Devuelve solo el trozo de HTML que el ranking inyecta al lado de la
        tabla: ni `<html>`, ni cabecera de página. El contexto es el mismo que
        el de `/empresa/{id}` (`contexto_detalle`), así que el panel no puede
        enseñar un dato que la ficha completa no enseñe.

        Sin JavaScript no se llega aquí: la empresa del ranking es un enlace a
        su ficha completa y el panel no se abre.
        """
        contexto = contexto_detalle(request, base, empresa_id)
        if contexto is None:
            return HTMLResponse(
                '<p class="aviso">Empresa no encontrada: ese id no está en la base.</p>',
                status_code=404,
            )
        return plantillas.TemplateResponse(
            request=request, name="detalle_panel.html", context=contexto
        )

    @app.post("/empresa/{empresa_id}/favorita")
    async def marcar_favorita(empresa_id: int, request: Request) -> Response:
        """Marca o desmarca la empresa como favorita y vuelve al detalle.

        Es un interruptor: el botón dice lo que va a pasar, así que el mismo
        `POST` sirve para las dos direcciones y no hay dos rutas que mantener.
        """
        datos = await formularios.leer_formulario(request)
        with conexion_escritura() as base:
            if edicion.alternar_favorita(base, empresa_id) is None:
                return plantillas.TemplateResponse(
                    request=request,
                    name="no_encontrada.html",
                    context={"empresa_id": empresa_id},
                    status_code=404,
                )
        return RedirectResponse(
            formularios.destino(datos.get("volver"), f"/empresa/{empresa_id}"),
            status_code=303,
        )

    @app.post("/empresa/{empresa_id}/descartar")
    async def descartar_empresa(empresa_id: int, request: Request) -> Response:
        """Descarta la empresa con su motivo, o explica por qué no se puede.

        Sin motivo no se descarta: se vuelve al detalle con el error y la base
        queda como estaba (`docs/03_WEB_LOCAL.md`, Fase 5c).
        """
        datos = await formularios.leer_formulario(request)
        motivo = datos.get("motivo") or ""
        with conexion_escritura() as base:
            resultado = edicion.descartar(base, empresa_id, motivo)
            if resultado.empresa_inexistente:
                return plantillas.TemplateResponse(
                    request=request,
                    name="no_encontrada.html",
                    context={"empresa_id": empresa_id},
                    status_code=404,
                )
            if not resultado.escrito:
                return respuesta_detalle(
                    request,
                    base,
                    empresa_id,
                    error_descarte=resultado.error,
                    motivo_previo=motivo,
                    volver=datos.get("volver"),
                )
        return RedirectResponse(
            formularios.destino(datos.get("volver"), f"/empresa/{empresa_id}"),
            status_code=303,
        )

    def formulario_nueva(
        request: Request,
        base: sqlite3.Connection,
        *,
        valores: Mapping[str, str] | None = None,
        errores: Sequence[str] = (),
    ) -> Response:
        """Formulario de alta de una candidatura.

        Sin empresa elegida se pide primero la empresa: las ofertas que se pueden
        asociar son las suyas, y sin JavaScript el desplegable de ofertas no
        puede cambiar al cambiar el de empresas. Dos pasos con un `GET` en medio
        resuelven lo mismo y se puede enlazar.
        """
        valores = dict(valores or {})
        empresa_id = candidaturas_mod.entero(valores.get("empresa_id"))
        empresa = (
            candidaturas_mod.leer_empresa(base, empresa_id)
            if empresa_id is not None
            else None
        )
        if empresa is None:
            return plantillas.TemplateResponse(
                request=request,
                name="candidatura_elegir_empresa.html",
                context={
                    "empresas": candidaturas_mod.empresas(base),
                    "errores": errores,
                },
            )
        return plantillas.TemplateResponse(
            request=request,
            name="candidatura_formulario.html",
            context={
                "titulo": "Nueva candidatura",
                "accion": "/candidaturas",
                "boton": "Crear candidatura",
                "empresa": empresa,
                "ofertas": candidaturas_mod.ofertas_de_empresa(base, empresa.id),
                "estados": candidaturas_mod.ESTADOS,
                "canales": candidaturas_mod.CANALES,
                "tipos_evento": candidaturas_mod.ETIQUETAS_EVENTO,
                "valores": valores,
                "errores": errores,
                "volver": "/candidaturas",
                "candidatura_id": None,
                "eventos": (),
            },
        )

    def formulario_editar(
        request: Request,
        base: sqlite3.Connection,
        candidatura: candidaturas_mod.CandidaturaDetalle,
        *,
        valores: Mapping[str, str] | None = None,
        errores: Sequence[str] = (),
    ) -> Response:
        """Formulario de edición de una candidatura, con lo que ya hay guardado."""
        return plantillas.TemplateResponse(
            request=request,
            name="candidatura_formulario.html",
            context={
                "titulo": "Editar candidatura",
                "accion": f"/candidaturas/{candidatura.id}",
                "boton": "Guardar cambios",
                "empresa": candidaturas_mod.leer_empresa(base, candidatura.empresa_id),
                "ofertas": candidaturas_mod.ofertas_de_empresa(
                    base, candidatura.empresa_id
                ),
                "estados": candidaturas_mod.ESTADOS,
                "canales": candidaturas_mod.CANALES,
                "tipos_evento": candidaturas_mod.ETIQUETAS_EVENTO,
                "valores": valores if valores is not None else candidatura.como_valores(),
                "errores": errores,
                "volver": f"/candidaturas/{candidatura.id}",
                "candidatura_id": candidatura.id,
                "eventos": candidaturas_mod.leer_eventos(base, candidatura.id),
            },
        )

    @app.get("/candidaturas", response_class=HTMLResponse)
    def lista_candidaturas(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> HTMLResponse:
        """Seguimiento: tabla o Kanban con embudo, alertas y próximos pasos."""
        incluir_archivadas = (
            request.query_params.get("archivadas") or ""
        ).casefold() in ranking.VERDADEROS
        vista = (request.query_params.get("vista") or "tabla").strip().lower()
        if vista not in ("tabla", "kanban"):
            vista = "tabla"
        filas = candidaturas_mod.leer_candidaturas(
            base, incluir_archivadas=incluir_archivadas
        )
        dia_hoy = fecha_de_hoy()
        return plantillas.TemplateResponse(
            request=request,
            name="candidaturas.html",
            context={
                "candidaturas": filas,
                "estados": candidaturas_mod.ESTADOS,
                "resumen": candidaturas_mod.resumen(filas),
                "texto_vacio": candidaturas_mod.VACIO,
                "vencidos": informe.vencidos(base, hoy=dia_hoy),
                "incluir_archivadas": incluir_archivadas,
                "archivadas_count": candidaturas_mod.contar_archivadas(base),
                "vista": vista,
                "columnas_kanban": candidaturas_mod.agrupar_por_estado(filas),
                "embudo": candidaturas_mod.calcular_embudo(filas),
                "sin_respuesta": candidaturas_mod.candidaturas_sin_respuesta(
                    filas, hoy=dia_hoy
                ),
            },
        )

    @app.get("/candidaturas/calendario.ics")
    def calendario_candidaturas(
        base: sqlite3.Connection = Depends(conexion),
    ) -> Response:
        """Exporta próximos pasos y fechas límite activas en formato iCalendar (.ics)."""
        contenido = candidaturas_mod.generar_ics(base, hoy=fecha_de_hoy())
        return Response(
            content=contenido.encode("utf-8"),
            media_type="text/calendar; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="opus-auspex-seguimiento.ics"'
            },
        )

    @app.post("/candidaturas/{candidatura_id}/archivar")
    async def archivar_candidatura(candidatura_id: int, request: Request) -> Response:
        """Archiva o restaura una candidatura para mantener la lista despejada."""
        datos = await formularios.leer_formulario(request)
        restaurar = (datos.get("accion") or "").strip().lower() == "restaurar"
        with conexion_escritura() as base:
            limpieza_mod.marcar_candidatura_archivada(
                base, candidatura_id, archivada=not restaurar
            )
        return RedirectResponse(
            formularios.destino(datos.get("volver"), "/candidaturas"),
            status_code=303,
        )

    @app.post("/ofertas/{oferta_id}/archivar")
    async def archivar_oferta(oferta_id: int, request: Request) -> Response:
        """Archiva (o restaura) una oferta desde la ficha de empresa."""
        datos = await formularios.leer_formulario(request)
        restaurar = (datos.get("accion") or "").strip().lower() == "restaurar"
        caducada = (datos.get("caducada") or "").strip() == "1"
        with conexion_escritura() as base:
            limpieza_mod.marcar_oferta_archivada(
                base, oferta_id, archivada=not restaurar, caducada=caducada
            )
        return RedirectResponse(
            formularios.destino(datos.get("volver"), "/"),
            status_code=303,
        )

    @app.get("/informe", response_class=HTMLResponse)
    def informe_semanal(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> HTMLResponse:
        """Informe semanal de seguimiento, en página.

        Se genera al abrirlo, sin intervención: no hay nada que ejecutar antes
        ni ningún botón que pulsar. Es para leerlo la persona; no se envía.
        """
        datos = informe.construir(base, hoy=fecha_de_hoy())
        return plantillas.TemplateResponse(
            request=request,
            name="informe.html",
            context={
                "informe": datos,
                "titulos": {
                    "vencidos": informe.TITULO_VENCIDOS,
                    "proximos": informe.TITULO_PROXIMOS,
                    "ofertas": informe.TITULO_OFERTAS,
                    "pendientes": informe.TITULO_PENDIENTES,
                    "sin_respuesta": informe.TITULO_SIN_RESPUESTA,
                    "sin_paso": informe.TITULO_SIN_PASO,
                },
                "vacios": {
                    "vencidos": informe.VACIO_VENCIDOS,
                    "proximos": informe.VACIO_PROXIMOS,
                    "ofertas": informe.VACIO_OFERTAS,
                    "pendientes": informe.VACIO_PENDIENTES,
                    "sin_respuesta": informe.VACIO_SIN_RESPUESTA,
                    "sin_paso": informe.VACIO_SIN_PASO,
                },
            },
        )

    @app.get("/informe.md")
    def informe_markdown(
        base: sqlite3.Connection = Depends(conexion),
    ) -> Response:
        """El mismo informe en Markdown, como descarga.

        Es el archivo que también escribe `opus-auspex informe` en `data/informes/`:
        la web lo sirve para guardarlo sin pasar por la consola.
        """
        datos = informe.construir(base, hoy=fecha_de_hoy())
        return Response(
            content=datos.como_markdown(),
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{informe.nombre_archivo(datos.hoy)}"'
                )
            },
        )

    @app.get("/ejecuciones", response_class=HTMLResponse)
    def vista_ejecuciones(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> HTMLResponse:
        """Consumo de tokens, coste mensual, errores y últimas ejecuciones (Fase 7)."""
        limite_eur = config.cargar_precios().presupuesto.aviso_gasto_mensual_eur
        datos = ejecuciones_mod.leer_ejecuciones(
            base,
            hoy=fecha_de_hoy(),
            limite_eur=limite_eur,
            tipo=request.query_params.get("tipo"),
            resultado=request.query_params.get("resultado"),
        )
        return plantillas.TemplateResponse(
            request=request,
            name="ejecuciones.html",
            context={
                "vista": datos,
                "tipos": ejecuciones_mod.TIPOS_EJECUCION,
                "resultados": ejecuciones_mod.RESULTADOS_EJECUCION,
                "etiquetas_tipo": ejecuciones_mod.ETIQUETAS_TIPO,
                "etiquetas_resultado": ejecuciones_mod.ETIQUETAS_RESULTADO,
            },
        )

    @app.get("/preferencias", response_class=HTMLResponse)
    def vista_preferencias(request: Request) -> HTMLResponse:
        """Formulario para configurar rol, seniority, provincias y salario en YAML."""
        vista_pref = preferencias_web.leer_preferencias(archivo_criterios)
        return plantillas.TemplateResponse(
            request=request,
            name="preferencias.html",
            context={
                "vista": vista_pref,
                "niveles": preferencias_web.NIVELES_BUSCADOS,
                "plantillas_perfil": preferencias_web.PLANTILLAS_PERFIL,
                "plantillas_json": json.dumps(
                    preferencias_web.PLANTILLAS_PERFIL, ensure_ascii=False
                ),
                "guardado": request.query_params.get("guardado") == "1",
                "error": request.query_params.get("error"),
            },
        )

    @app.post("/preferencias")
    async def guardar_preferencias_web(request: Request) -> RedirectResponse:
        """Valida y guarda las preferencias del usuario en `config/criterios.yaml`."""
        form = await request.form()
        ambitos = [str(v) for v in form.getlist("ambitos")]
        try:
            salario = int(str(form.get("salario_minimo") or "0").strip() or "0")
            corte = int(str(form.get("corte_dentro_min") or "40").strip() or "40")
            max_desp = int(str(form.get("max_desplazamiento_min") or "50").strip() or "50")
            preferencias_web.guardar_preferencias(
                archivo_criterios,
                origen=str(form.get("origen") or ""),
                ambitos=ambitos,
                validos=str(form.get("validos") or ""),
                relacionados=str(form.get("relacionados") or ""),
                senales=str(form.get("senales") or ""),
                funciones=str(form.get("funciones") or ""),
                descartar=str(form.get("descartar") or ""),
                nivel_buscado=str(form.get("nivel_buscado") or "practicas_y_junior"),
                salario_minimo=salario,
                corte_dentro_min=corte,
                max_desplazamiento_min=max_desp,
                extranjero_permitido=form.get("extranjero_permitido") == "1",
            )
        except (ValueError, config.ErrorConfiguracion) as exc:
            destino_err = "/preferencias?" + urlencode({"error": str(exc)})
            return RedirectResponse(url=destino_err, status_code=303)

        return RedirectResponse(url="/preferencias?guardado=1", status_code=303)

    @app.get("/keywords", response_class=HTMLResponse)
    def vista_keywords(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> HTMLResponse:
        """Análisis determinista de keywords de ofertas respecto al CV."""
        catalogo = config.cargar_keywords(archivo_keywords)
        vista_kw = keywords_web.leer_vista_keywords(
            base, catalogo, request.query_params
        )
        cv_ok = request.query_params.get("cv_ok")
        cv_detectadas = request.query_params.get("cv_detectadas")
        cv_error = request.query_params.get("cv_error")
        return plantillas.TemplateResponse(
            request=request,
            name="keywords.html",
            context={
                "vista": vista_kw,
                "opciones_tipo": keywords_web.OPCIONES_TIPO_TITULO,
                "etiquetas_tipo": keywords_ofertas.ETIQUETAS_TIPO_TITULO,
                "opciones_nivel": keywords_web.OPCIONES_NIVEL,
                "etiquetas_nivel": keywords_web.ETIQUETAS_NIVEL,
                "estados_cv": config.ESTADOS_CV,
                "etiquetas_estado": keywords_ofertas.ETIQUETAS_ESTADO_CV,
                "clases_estado": keywords_web.CLASES_ESTADO_CV,
                "cv_ok": cv_ok,
                "cv_detectadas": cv_detectadas,
                "cv_error": cv_error,
            },
        )

    @app.post("/keywords/recalcular")
    def recalcular_keywords_web() -> RedirectResponse:
        """Recalcula las keywords de todas las ofertas guardadas y vuelve a `/keywords`."""
        catalogo = config.cargar_keywords(archivo_keywords)
        with conexion_escritura() as base:
            keywords_ofertas.recalcular_keywords(base, catalogo)
        return RedirectResponse(url="/keywords", status_code=303)

    max_bytes_cv = 5 * 1024 * 1024  # 5 MB

    @app.post("/keywords/cv")
    async def subir_cv_keywords(
        archivo: UploadFile | None = File(None),
        texto_cv: str = Form(""),
    ) -> RedirectResponse:
        """Analiza un CV subido (PDF/DOCX/TXT/MD) o pegado y actualiza `mi_cv`."""
        try:
            texto = ""
            if archivo is not None and (archivo.filename or "").strip():
                contenido = await archivo.read(max_bytes_cv + 1)
                if len(contenido) > max_bytes_cv:
                    raise ValueError(
                        "El archivo del CV supera el límite máximo permitido (5 MB)."
                    )
                texto = cv_mod.extraer_texto_cv(contenido, archivo.filename or "")
            else:
                texto = texto_cv.strip()
                if len(texto) > 200_000:
                    raise ValueError(
                        "El texto del CV supera el límite máximo permitido (200.000 caracteres)."
                    )

            if not texto:
                raise ValueError(
                    "Sube un archivo (.pdf, .docx, .txt, .md) o pega el texto de tu CV."
                )

            catalogo = config.cargar_keywords(archivo_keywords)
            detectadas = cv_mod.analizar_cv_keywords(texto, catalogo)
            guardadas = cv_mod.actualizar_cv_en_yaml(archivo_keywords, detectadas)
            catalogo_actualizado = config.cargar_keywords(archivo_keywords)
            with conexion_escritura() as base:
                keywords_ofertas.recalcular_keywords(base, catalogo_actualizado)
        except (ValueError, config.ErrorConfiguracion) as error:
            destino_err = "/keywords?" + urlencode({"cv_error": str(error)})
            return RedirectResponse(url=destino_err, status_code=303)

        destino_ok = "/keywords?" + urlencode(
            {"cv_ok": "1", "cv_detectadas": str(len(guardadas))}
        )
        return RedirectResponse(url=destino_ok, status_code=303)

    @app.get("/keywords.csv")
    def exportar_keywords_csv(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> Response:
        """Exporta el ranking actual de keywords a CSV con los filtros activos."""
        catalogo = config.cargar_keywords(archivo_keywords)
        filtros = keywords_web.filtros_desde_parametros(request.query_params)
        resumen = keywords_ofertas.consultar_keywords(base, catalogo, filtros)
        return Response(
            content=keywords_ofertas.exportar_csv(resumen),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="keywords.csv"'
            },
        )

    @app.get("/comparar", response_class=HTMLResponse)
    def comparar_empresas(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> HTMLResponse:
        """Comparador lado a lado de 2 a 4 empresas evaluadas (Fase 7)."""
        criterios = config.cargar_criterios()
        ids = comparar_mod.parsear_ids(request.query_params)
        datos = comparar_mod.leer_comparacion(
            base, ids, margen=criterios.desempate_margen
        )
        return plantillas.TemplateResponse(
            request=request,
            name="comparar.html",
            context={"vista": datos},
        )

    def formulario_pegada(
        request: Request,
        *,
        valores: Mapping[str, str] | None = None,
        errores: Sequence[str] = (),
        resultado: OfertaPegada | None = None,
    ) -> Response:
        """Formulario de pegar una oferta, con su error o su confirmación.

        Es la misma página para los tres desenlaces: el formulario vacío, el
        formulario con lo que la persona escribió y el error, y la confirmación
        de lo que se guardó. Sin JavaScript y sin redirección: la confirmación
        tiene que decir qué oferta era y cómo quedó, y una redirección la
        perdería.
        """
        return plantillas.TemplateResponse(
            request=request,
            name="pegar_oferta.html",
            context={
                "valores": dict(valores or {}),
                "errores": errores,
                "resultado": resultado,
            },
        )

    @app.get("/ofertas/pegar", response_class=HTMLResponse)
    def pegar_oferta(request: Request) -> Response:
        """Formulario para pegar el texto de una oferta (S4).

        No lee la base ni consulta nada: es una página con un formulario. Sirve
        para lo que el proyecto no puede descargar (LinkedIn está en
        `dominios_prohibidos` de `config/fuentes.yaml`), así que la persona
        aporta el texto y el agente lo procesa sin tocar el sitio.
        Acepta `?url=...&texto=...` para pre-rellenar desde el bookmarklet local.
        """
        url_prefill = str(request.query_params.get("url") or "").strip()[:2000]
        texto_prefill = str(request.query_params.get("texto") or "").strip()[:30000]
        valores = {}
        if url_prefill:
            valores["url"] = url_prefill
        if texto_prefill:
            valores["texto"] = texto_prefill
        return formulario_pegada(request, valores=valores or None)

    @app.post("/ofertas/pegar")
    async def guardar_pegada(request: Request) -> Response:
        """Da de alta la oferta pegada por la misma puerta que la bandeja (S4).

        No hay parse ni clasificación nuevos: la oferta pasa por
        `opus_auspex.ofertas.ingesta.ingerir` (con la entrada en memoria, sin leer
        ningún archivo y sin consultar ninguna fuente), después por
        `opus_auspex.ofertas.filtro.clasificar` y por la detección de agencia, y se
        escribe con `opus_auspex.ofertas.guardar.guardar_ofertas`, que actualiza la
        fila si la URL ya existía. Nada de esto hace una petición de red: el
        texto lo trae la persona.

        Se valida antes de escribir: si falta la URL o el texto, o la ingesta
        descarta el texto, se vuelve a pintar el formulario con el motivo y la
        base queda como estaba.
        """
        datos = await formularios.leer_formulario(request)
        url = (datos.get("url") or "").strip()
        texto = (datos.get("texto") or "").strip()
        escritos = {"url": url, "texto": texto}

        errores: list[str] = []
        if not url:
            errores.append(
                "Falta la URL de la oferta: sin ella no se puede volver a "
                "encontrarla ni saber si ya estaba guardada."
            )
        if not texto:
            errores.append(
                "Falta el texto de la oferta: pégalo tal cual lo leíste. No se "
                "descarga nada de la página."
            )
        if errores:
            return formulario_pegada(request, valores=escritos, errores=errores)

        try:
            politica = config.cargar_fuentes()
            criterios = config.cargar_criterios()
            perfil = config.cargar_perfil()
            agencias = config.cargar_agencias()
        except config.ErrorConfiguracion as exc:
            return formulario_pegada(
                request,
                valores=escritos,
                errores=[f"La configuración no se puede leer: {exc}"],
            )

        with conexion_escritura() as base:
            informe = ingesta_mod.ingerir(
                politica=politica,
                conexion=base,
                # Una sola entrada, con el texto pegado: la ingesta no descarga
                # nada cuando el texto viene dado, y `solo_bandeja` deja fuera
                # las fuentes. Es la bandeja manual, sin el archivo.
                entradas=(
                    ingesta_mod.Entrada(linea=1, url=url, texto=texto),
                ),
                solo_bandeja=True,
                hoy=fecha_de_hoy(),
            )
            if not informe.ofertas:
                motivos = [descarte.motivo for descarte in informe.descartes]
                return formulario_pegada(
                    request,
                    valores=escritos,
                    errores=motivos or ["El texto no se pudo convertir en oferta."],
                )

            oferta = informe.ofertas[0]
            clasificacion = filtro_mod.clasificar(
                oferta,
                criterios=criterios,
                perfil=perfil,
                hoy=fecha_de_hoy(),
            )
            # La agencia solo marca: la oferta se guarda igual (S5).
            deteccion = agencia_mod.detectar_agencia(
                oferta.get("empresa"),
                oferta.get("descripcion"),
                agencias=agencias,
            )
            preparada = dict(oferta)
            preparada["tipo_titulo"] = clasificacion.tipo_titulo
            preparada["distancia_min"] = clasificacion.distancia_min
            preparada["publicada_por_agencia"] = (
                1 if deteccion.publicada_por_agencia else 0
            )
            try:
                guardado = guardar_mod.guardar_ofertas([preparada], conexion=base)
            except guardar_mod.OfertaInvalida as exc:
                return formulario_pegada(
                    request, valores=escritos, errores=[str(exc)]
                )

        return formulario_pegada(
            request,
            resultado=OfertaPegada(
                titulo=oferta.get("titulo", ""),
                empresa=oferta.get("empresa") or guardar_mod.EMPRESA_DESCONOCIDA,
                tipo_titulo=clasificacion.tipo_titulo,
                # El nivel se lee del título con la misma función que lo guarda
                # `guardar_ofertas`, así que la confirmación no puede decir uno
                # distinto del que quedó en la fila.
                nivel=filtro_mod.nivel_de_titulo(oferta.get("titulo", "")),
                estado=oferta.get("estado", ""),
                actualizada=bool(guardado.actualizadas),
            ),
        )

    # Esta ruta va antes que `/candidaturas/{candidatura_id}`: si no, "nueva"
    # se leería como un identificador y la página no existiría.
    @app.get("/candidaturas/nueva", response_class=HTMLResponse)
    def nueva_candidatura(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> Response:
        """Alta de candidatura: primero la empresa, después el formulario."""
        return formulario_nueva(request, base, valores=dict(request.query_params))

    @app.post("/candidaturas")
    async def crear_candidatura(request: Request) -> Response:
        """Alta de candidatura. Valida antes de escribir y avisa si algo falta."""
        datos = await formularios.leer_formulario(request)
        with conexion_escritura() as base:
            resultado = candidaturas_mod.crear(base, datos)
            if not resultado.ok:
                return formulario_nueva(
                    request, base, valores=resultado.valores, errores=resultado.errores
                )
        return RedirectResponse("/candidaturas", status_code=303)

    @app.get("/candidaturas/{candidatura_id}/preparar", response_class=HTMLResponse)
    def preparar_candidatura(
        request: Request,
        candidatura_id: int,
        base: sqlite3.Connection = Depends(conexion),
    ) -> Response:
        """Hoja de preparación con citas verificadas, match CV y timeline."""
        prep = candidaturas_mod.construir_preparacion(base, candidatura_id)
        if prep is None:
            return plantillas.TemplateResponse(
                request=request,
                name="candidatura_no_encontrada.html",
                context={"candidatura_id": candidatura_id},
                status_code=404,
            )
        borradores = mensajes_mod.leer_borradores_empresa(
            base,
            prep.candidatura.empresa_id,
            oferta_titulo=prep.candidatura.oferta_titulo,
        )
        return plantillas.TemplateResponse(
            request=request,
            name="candidatura_preparar.html",
            context={
                "prep": prep,
                "borrador": borradores["es"] if borradores else None,
                "borrador_en": borradores["en"] if borradores else None,
            },
        )

    @app.post("/candidaturas/{candidatura_id}/evento")
    async def crear_evento_candidatura(
        candidatura_id: int, request: Request
    ) -> Response:
        """Añade un hito manual al historial de la candidatura."""
        datos = await formularios.leer_formulario(request)
        with conexion_escritura() as base:
            try:
                creado = candidaturas_mod.registrar_evento(
                    base,
                    candidatura_id,
                    tipo=datos.get("tipo") or "nota",
                    nota=datos.get("nota"),
                    fecha=datos.get("fecha"),
                )
            except ValueError:
                creado = None
            if creado is None:
                return plantillas.TemplateResponse(
                    request=request,
                    name="candidatura_no_encontrada.html",
                    context={"candidatura_id": candidatura_id},
                    status_code=404,
                )
        return RedirectResponse(f"/candidaturas/{candidatura_id}", status_code=303)

    @app.get("/candidaturas/{candidatura_id}", response_class=HTMLResponse)
    def editar_candidatura(
        request: Request,
        candidatura_id: int,
        base: sqlite3.Connection = Depends(conexion),
    ) -> Response:
        """Formulario de edición de una candidatura."""
        candidatura = candidaturas_mod.leer_candidatura(base, candidatura_id)
        if candidatura is None:
            return plantillas.TemplateResponse(
                request=request,
                name="candidatura_no_encontrada.html",
                context={"candidatura_id": candidatura_id},
                status_code=404,
            )
        return formulario_editar(request, base, candidatura)

    @app.post("/candidaturas/{candidatura_id}")
    async def guardar_candidatura(candidatura_id: int, request: Request) -> Response:
        """Cambia el estado o el próximo paso: solo escribe lo que se envió."""
        datos = await formularios.leer_formulario(request)
        with conexion_escritura() as base:
            resultado = candidaturas_mod.actualizar(base, candidatura_id, datos)
            if resultado.no_encontrada:
                return plantillas.TemplateResponse(
                    request=request,
                    name="candidatura_no_encontrada.html",
                    context={"candidatura_id": candidatura_id},
                    status_code=404,
                )
            if not resultado.ok and resultado.candidatura is not None:
                return formulario_editar(
                    request,
                    base,
                    resultado.candidatura,
                    valores=resultado.valores,
                    errores=resultado.errores,
                )
        return RedirectResponse(
            formularios.destino(datos.get("volver"), "/candidaturas"),
            status_code=303,
        )

    @app.get("/exportar.xlsx")
    def exportar_excel(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> Response:
        """Excel de tres hojas: resumen, desglose y fuentes.

        Respeta los mismos filtros que el ranking, igual que el CSV: exportar la
        vista que se está mirando es lo que se espera de un botón que está al
        lado de los filtros.
        """
        datos = vista(request, base)
        detalles = detalle_mod.leer_detalles(
            base, [fila.empresa_id for fila in datos.filas]
        )
        return Response(
            content=exportacion.generar_excel(datos.filas, detalles),
            media_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{exportacion.nombre_archivo_excel()}"'
                )
            },
        )

    # --- Recordatorios de revisión semanal ---------------------------------

    def _contexto_recordatorios(
        base: sqlite3.Connection, *, error: str | None = None
    ) -> dict[str, object]:
        """Prepara las listas y estados de revisión respecto a `fecha_de_hoy`."""
        hoy_actual = fecha_de_hoy()
        todos_items = recordatorios_mod.leer_todos(base)
        pendientes_items = [
            {
                "id": item.id,
                "nombre": item.nombre,
                "url": item.url,
                "cada_dias": item.cada_dias,
                "estado": item.texto_estado(hoy_actual),
            }
            for item in todos_items
            if item.esta_pendiente(hoy_actual)
        ]
        todos_vista = [
            {
                "id": item.id,
                "nombre": item.nombre,
                "url": item.url,
                "cada_dias": item.cada_dias,
                "ultima_revision": item.ultima_revision,
                "estado": item.texto_estado(hoy_actual),
            }
            for item in todos_items
        ]
        pendientes_raw = [
            item for item in todos_items if item.esta_pendiente(hoy_actual)
        ]
        return {
            "todos": todos_vista,
            "pendientes": pendientes_items,
            "aviso_pendientes": recordatorios_mod.aviso_pendientes(pendientes_raw),
            "error": error,
        }

    @app.get("/recordatorios", response_class=HTMLResponse)
    def lista_recordatorios(
        request: Request, base: sqlite3.Connection = Depends(conexion)
    ) -> HTMLResponse:
        """Lista de páginas externas con aviso semanal y botón para marcarlas."""
        return plantillas.TemplateResponse(
            request=request,
            name="recordatorios.html",
            context=_contexto_recordatorios(base),
        )

    @app.post("/recordatorios")
    async def crear_recordatorio(request: Request) -> Response:
        """Da de alta una nueva página para recordar revisarla cada N días."""
        datos = await formularios.leer_formulario(request)
        nombre = str(datos.get("nombre") or "")
        url = str(datos.get("url") or "")
        cada_dias_raw = str(datos.get("cada_dias") or "7").strip()
        try:
            cada_dias = int(cada_dias_raw)
        except ValueError:
            cada_dias = 0
        with conexion_escritura() as base:
            try:
                recordatorios_mod.crear(
                    base,
                    nombre=nombre,
                    url=url,
                    cada_dias=cada_dias,
                    hoy=fecha_de_hoy(),
                )
            except ValueError as exc:
                return plantillas.TemplateResponse(
                    request=request,
                    name="recordatorios.html",
                    context=_contexto_recordatorios(base, error=str(exc)),
                    status_code=422,
                )
        return RedirectResponse("/recordatorios", status_code=303)

    @app.post("/recordatorios/{recordatorio_id}/revisar")
    async def revisar_recordatorio(
        recordatorio_id: int, request: Request
    ) -> Response:
        """Marca la página como revisada hoy y reinicia la cuenta semanal."""
        datos = await formularios.leer_formulario(request)
        with conexion_escritura() as base:
            recordatorios_mod.marcar_revisado(
                base, recordatorio_id, hoy=fecha_de_hoy()
            )
        return RedirectResponse(
            formularios.destino(datos.get("volver"), "/recordatorios"),
            status_code=303,
        )

    @app.post("/recordatorios/{recordatorio_id}/url")
    async def actualizar_url_recordatorio(
        recordatorio_id: int, request: Request
    ) -> Response:
        """Guarda o actualiza la URL de una página ya registrada."""
        datos = await formularios.leer_formulario(request)
        url = str(datos.get("url") or "")
        with conexion_escritura() as base:
            try:
                recordatorios_mod.actualizar_url(base, recordatorio_id, url=url)
            except ValueError as exc:
                return plantillas.TemplateResponse(
                    request=request,
                    name="recordatorios.html",
                    context=_contexto_recordatorios(base, error=str(exc)),
                    status_code=422,
                )
        return RedirectResponse("/recordatorios", status_code=303)

    @app.post("/recordatorios/{recordatorio_id}/eliminar")
    async def eliminar_recordatorio(recordatorio_id: int) -> Response:
        """Elimina un recordatorio de la lista."""
        with conexion_escritura() as base:
            recordatorios_mod.eliminar(base, recordatorio_id)
        return RedirectResponse("/recordatorios", status_code=303)

    # --- Modo Triaje ("Tinder") --------------------------------------------

    _CLAVES_FILTRO_TRIAJE = (
        "sevilla",
        "remoto",
        "europa",
        "datos",
        "practicas",
        "primer_empleo",
        "sin_senior",
        "con_oferta",
        "nov_may",
        "idioma_ok",
        "recientes",
    )

    @app.get("/triaje", response_class=HTMLResponse)
    def vista_triaje(
        request: Request,
        base: sqlite3.Connection = Depends(conexion),
    ) -> HTMLResponse:
        """Modo Triaje: clasificación rápida de empresas pendientes con criterio propio."""
        saltadas_raw = request.query_params.get("saltadas", "")
        saltadas = [int(x) for x in saltadas_raw.split(",") if x.isdigit()]
        filtro_sevilla = request.query_params.get("sevilla") == "1"
        filtro_remoto = request.query_params.get("remoto") == "1"
        filtro_europa = request.query_params.get("europa") == "1"
        filtro_datos = request.query_params.get("datos") == "1"
        filtro_practicas = request.query_params.get("practicas") == "1"
        filtro_primer_empleo = request.query_params.get("primer_empleo") == "1"
        filtro_sin_senior = request.query_params.get("sin_senior") == "1"
        filtro_con_oferta = request.query_params.get("con_oferta") == "1"
        filtro_nov_may = request.query_params.get("nov_may") == "1"
        filtro_idioma = request.query_params.get("idioma_ok") == "1"
        filtro_recientes = request.query_params.get("recientes") == "1"
        fijar_raw = request.query_params.get("fijar_empresa", "")
        empresa_fijada = int(fijar_raw) if fijar_raw.isdigit() else None
        oferta_saltada = request.query_params.get("oferta_saltada") == "1"
        oferta_archivada = request.query_params.get("oferta_archivada") == "1"

        dias_recientes = config.cargar_verificacion(archivo_criterios).archivar_ofertas_dias
        hoy_iso = fecha_de_hoy().isoformat()

        tarjeta = triaje.obtener_siguiente_tarjeta(
            base,
            saltadas=saltadas,
            filtro_sevilla=filtro_sevilla,
            filtro_remoto=filtro_remoto,
            filtro_europa=filtro_europa,
            filtro_datos=filtro_datos,
            filtro_practicas=filtro_practicas,
            filtro_primer_empleo=filtro_primer_empleo,
            filtro_sin_senior=filtro_sin_senior,
            filtro_con_oferta=filtro_con_oferta,
            filtro_nov_may=filtro_nov_may,
            filtro_idioma=filtro_idioma,
            filtro_recientes=filtro_recientes,
            dias_recientes=dias_recientes,
            hoy_iso=hoy_iso,
            empresa_fijada=empresa_fijada,
        )
        conteos_presets = triaje.contar_presets(
            base, dias_recientes=dias_recientes, hoy_iso=hoy_iso
        )
        if tarjeta is not None:
            total_pendientes = tarjeta.total_pendientes
            total_recientes = tarjeta.total_recientes
            votadas_hoy = tarjeta.votadas_hoy
        else:
            total_pendientes = 0
            total_recientes = triaje.contar_pendientes_recientes(
                base,
                filtro_sevilla=filtro_sevilla,
                filtro_remoto=filtro_remoto,
                filtro_europa=filtro_europa,
                filtro_datos=filtro_datos,
                filtro_practicas=filtro_practicas,
                filtro_primer_empleo=filtro_primer_empleo,
                filtro_sin_senior=filtro_sin_senior,
                filtro_con_oferta=filtro_con_oferta,
                filtro_nov_may=filtro_nov_may,
                filtro_idioma=filtro_idioma,
                dias_recientes=dias_recientes,
                hoy_iso=hoy_iso,
            )
            votadas_hoy = triaje.contar_votadas_hoy(base, hoy_iso=hoy_iso)

        def _url_filtro(**cambios: Any) -> str:
            params = dict(request.query_params)
            # Quitar estado transitorio al cambiar filtros para empezar limpios
            params.pop("fijar_empresa", None)
            params.pop("oferta_saltada", None)
            params.pop("oferta_archivada", None)
            if any(k in cambios for k in _CLAVES_FILTRO_TRIAJE):
                params.pop("saltadas", None)
            for k, v in cambios.items():
                if v is None or v is False or v == "":
                    params.pop(k, None)
                elif v is True:
                    params[k] = "1"
                else:
                    params[k] = str(v)
            query = "&".join(f"{k}={v}" for k, v in params.items())
            return f"/triaje?{query}" if query else "/triaje"

        return plantillas.TemplateResponse(
            request=request,
            name="triaje.html",
            context={
                "tarjeta": tarjeta,
                "saltadas": saltadas_raw,
                "filtro_sevilla": filtro_sevilla,
                "filtro_remoto": filtro_remoto,
                "filtro_europa": filtro_europa,
                "filtro_datos": filtro_datos,
                "filtro_practicas": filtro_practicas,
                "filtro_primer_empleo": filtro_primer_empleo,
                "filtro_sin_senior": filtro_sin_senior,
                "filtro_con_oferta": filtro_con_oferta,
                "filtro_nov_may": filtro_nov_may,
                "filtro_idioma": filtro_idioma,
                "filtro_recientes": filtro_recientes,
                "dias_recientes": dias_recientes,
                "total_pendientes": total_pendientes,
                "total_recientes": total_recientes,
                "votadas_hoy": votadas_hoy,
                "conteos_presets": conteos_presets,
                "oferta_saltada": oferta_saltada,
                "oferta_archivada": oferta_archivada,
                "url_filtro": _url_filtro,
            },
        )

    @app.post("/triaje/votar")
    async def votar_triaje(request: Request) -> Response:
        """Registra el voto manual (like, superlike, dislike) o salta a la siguiente."""
        datos = await formularios.leer_formulario(request)
        empresa_id_str = datos.get("empresa_id", "")
        voto = (datos.get("voto") or "").strip().lower()
        saltadas_str = datos.get("saltadas") or ""
        claves_filtro = _CLAVES_FILTRO_TRIAJE

        def _construir_url_destino(saltadas_val: str) -> str:
            partes = []
            if saltadas_val:
                partes.append(f"saltadas={saltadas_val}")
            for clave in claves_filtro:
                if datos.get(clave) == "1":
                    partes.append(f"{clave}=1")
            return f"/triaje?{'&'.join(partes)}" if partes else "/triaje"

        if not empresa_id_str.isdigit():
            return RedirectResponse(_construir_url_destino(saltadas_str), status_code=303)

        empresa_id = int(empresa_id_str)

        if voto == "saltar":
            saltadas = [int(x) for x in saltadas_str.split(",") if x.isdigit()]
            if empresa_id not in saltadas:
                saltadas.append(empresa_id)
            nueva_saltadas = ",".join(str(x) for x in saltadas)
            return RedirectResponse(_construir_url_destino(nueva_saltadas), status_code=303)

        with conexion_escritura() as base:
            ahora_iso = datetime.now(timezone.utc).isoformat()
            if voto == "solo_empresa":
                oferta_id_str = datos.get("oferta_id") or ""
                oferta_id = int(oferta_id_str) if oferta_id_str.isdigit() else None
                triaje.descartar_oferta_y_gustar_empresa(
                    base, empresa_id, oferta_id, ahora_iso=ahora_iso
                )
            else:
                triaje.registrar_voto(base, empresa_id, voto, ahora_iso=ahora_iso)

        return RedirectResponse(_construir_url_destino(saltadas_str), status_code=303)

    @app.post("/triaje/saltar-oferta")
    async def saltar_oferta_triaje(request: Request) -> Response:
        """Salta solo la oferta actual sin descartar la empresa.

        Mantiene la misma empresa en pantalla (`fijar_empresa`) para ver su
        siguiente oferta activa o poder marcar Me gusta / Favorita en la empresa.
        """
        datos = await formularios.leer_formulario(request)
        oferta_id_str = datos.get("oferta_id", "")
        empresa_id_str = datos.get("empresa_id", "")
        saltadas_str = datos.get("saltadas") or ""

        partes = []
        if saltadas_str:
            partes.append(f"saltadas={saltadas_str}")
        for clave in _CLAVES_FILTRO_TRIAJE:
            if datos.get(clave) == "1":
                partes.append(f"{clave}=1")

        if oferta_id_str.isdigit():
            with conexion_escritura() as base:
                ahora_iso = datetime.now(timezone.utc).isoformat()
                triaje.saltar_oferta(base, int(oferta_id_str), ahora_iso=ahora_iso)

        if empresa_id_str.isdigit():
            partes.append(f"fijar_empresa={empresa_id_str}")
            partes.append("oferta_saltada=1")

        destino = f"/triaje?{'&'.join(partes)}" if partes else "/triaje"
        return RedirectResponse(destino, status_code=303)

    @app.post("/triaje/archivar-oferta")
    async def archivar_oferta_triaje(request: Request) -> Response:
        """Marca la oferta actual como cerrada/caducada y la archiva sin descartar la empresa."""
        datos = await formularios.leer_formulario(request)
        oferta_id_str = datos.get("oferta_id", "")
        empresa_id_str = datos.get("empresa_id", "")
        saltadas_str = datos.get("saltadas") or ""

        partes = []
        if saltadas_str:
            partes.append(f"saltadas={saltadas_str}")
        for clave in _CLAVES_FILTRO_TRIAJE:
            if datos.get(clave) == "1":
                partes.append(f"{clave}=1")

        if oferta_id_str.isdigit():
            with conexion_escritura() as base:
                ahora_iso = datetime.now(timezone.utc).isoformat()
                triaje.archivar_oferta_triaje(
                    base, int(oferta_id_str), caducada=True, ahora_iso=ahora_iso
                )

        if empresa_id_str.isdigit():
            partes.append(f"fijar_empresa={empresa_id_str}")
            partes.append("oferta_archivada=1")

        destino = f"/triaje?{'&'.join(partes)}" if partes else "/triaje"
        return RedirectResponse(destino, status_code=303)

    @app.post("/triaje/deshacer")
    async def deshacer_triaje(request: Request) -> Response:
        """Deshace el último voto de triaje registrado manteniendo filtros."""
        datos = await formularios.leer_formulario(request)

        with conexion_escritura() as base:
            triaje.deshacer_ultimo_voto(base)

        partes = [
            f"{clave}=1"
            for clave in _CLAVES_FILTRO_TRIAJE
            if datos.get(clave) == "1"
        ]
        url = f"/triaje?{'&'.join(partes)}" if partes else "/triaje"
        return RedirectResponse(url, status_code=303)

    @app.post("/triaje/resumir/{empresa_id}")
    def resumir_con_nemotron(empresa_id: int) -> JSONResponse:
        """Genera un resumen local con Nemotron en Ollama y lo guarda en SQLite.

        Si el modelo no responde se devuelve el motivo en `error` (503) en lugar
        de un resumen de relleno: el botón del triaje puede decir qué pasó.
        """
        from ..agente import resumen_nemotron

        try:
            with conexion_escritura() as base:
                datos = resumen_nemotron.generar_resumen(base, empresa_id)
        except resumen_nemotron.ErrorNemotron as error:
            return JSONResponse({"ok": False, "error": str(error)}, status_code=503)

        if datos:
            return JSONResponse({
                "ok": True,
                "resumen": datos.resumen,
                "linkedin": datos.linkedin,
                "glassdoor": datos.glassdoor,
                "empleados": datos.empleados,
                "sedes": datos.sedes or [],
            })
        return JSONResponse({"ok": False, "error": "No se pudo generar el resumen local"}, status_code=500)

    @app.get("/api/operaciones/estado")
    def api_operaciones_estado() -> JSONResponse:
        """Devuelve el estado del motor local y el progreso de la última tarea."""
        motor = operaciones_mod.estado_motor_local()
        return JSONResponse(
            {
                "motor": {
                    "activo": motor.activo,
                    "base_url": motor.base_url,
                    "modelo": motor.modelo,
                    "detalle": motor.detalle,
                },
                "tarea": gestor_ops.estado(),
            }
        )

    @app.post("/operaciones/evaluar-aprobadas")
    async def operaciones_evaluar_aprobadas(request: Request) -> Response:
        """Lanza evaluación local para empresas aprobadas en triaje sin nota."""
        datos = await formularios.leer_formulario(request)
        volver = str(datos.get("volver") or "/").strip()
        if not volver.startswith("/") or volver.startswith("//"):
            volver = "/"
        try:
            limite = max(1, min(50, int(str(datos.get("limite") or "20"))))
        except ValueError:
            limite = 20
        max_intentos = config.cargar_precios().presupuesto.max_intentos_por_empresa
        with conexion_escritura() as base:
            nombres = operaciones_mod.leer_aprobadas_sin_evaluar(
                base, limite=limite, max_intentos=max_intentos
            )
            agotadas = operaciones_mod.contar_aprobadas_agotadas(
                base, max_intentos=max_intentos
            )
        if not nombres and agotadas > 0:
            ok = False
            msg = (
                f"No quedan aprobadas con intentos disponibles ({agotadas} "
                f"agotaron el tope de {max_intentos} intentos)."
            )
        else:
            ok, msg = gestor_ops.iniciar_evaluacion_lista(
                nombres, tipo="evaluar_aprobadas"
            )
            if ok and agotadas > 0:
                msg = f"{msg} ({agotadas} omitida(s) por agotar {max_intentos} intentos)."
        sep = "&" if "?" in volver else "?"
        clave = "op_msg" if ok else "op_err"
        return RedirectResponse(f"{volver}{sep}" + urlencode({clave: msg}), status_code=303)

    return app


def _ruta_detalle(empresa_id: int, solo_no_verificado: bool) -> str:
    """Ruta del detalle, con el filtro de no verificados si estaba puesto."""
    if solo_no_verificado:
        return f"/empresa/{empresa_id}?solo_no_verificado=1"
    return f"/empresa/{empresa_id}"


def _enlace_datos(empresa_id: int, solo_no_verificado: bool) -> str:
    """Enlace que muestra u oculta los datos no verificados de la ficha."""
    if solo_no_verificado:
        return f"/empresa/{empresa_id}"
    return f"/empresa/{empresa_id}?solo_no_verificado=1"


def _enlace_excel(parametros: Mapping[str, str]) -> str:
    """Exportar a Excel conservando los filtros activos del ranking.

    `solo_no_verificado` es un filtro de la vista de detalle y no de la tabla:
    arrastrarlo al Excel no cambiaría ninguna fila, así que se quita.
    """
    pares = [
        (clave, valor)
        for clave, valor in parametros.items()
        if clave != "solo_no_verificado"
    ]
    if not pares:
        return "/exportar.xlsx"
    return "/exportar.xlsx?" + urlencode(pares)


def _aviso_cobertura(
    detalle: detalle_mod.DetalleEmpresa, criterios: config.Criterios
) -> str | None:
    """Frase que explica qué significa la cobertura junto a la nota.

    Sin ella, `8,50` se lee como una nota buena y punto. Con cobertura baja la
    banda se fuerza a la de cobertura insuficiente, y eso hay que decirlo: el
    umbral sale de `config/criterios.yaml`, no de una constante de aquí.
    """
    if not detalle.evaluada or detalle.cobertura is None:
        return None
    if detalle.cobertura >= criterios.cobertura_minima_para_banda:
        return None
    return (
        f"Cobertura baja ({detalle.cobertura_texto}): por debajo del "
        f"{criterios.cobertura_minima_para_banda * 100:.0f} % la banda se queda "
        f"en {criterios.banda_cobertura_insuficiente}. Faltan datos que hay que "
        "investigar antes de fiarse de la nota."
    )


#: Instancia para `uvicorn opus_auspex.web.app:app`. No toca la base al importarse.
app = crear_app()


def puerto_escuchando(puerto: int, host: str = HOST_POR_DEFECTO) -> bool:
    """Comprueba si ya hay un servidor aceptando conexiones en `host:puerto`."""
    try:
        with socket.create_connection((host, puerto), timeout=0.2):
            return True
    except OSError:
        return False


def _normalizar_ruta_inicial(ruta: str) -> str:
    """Garantiza que la ruta inicial empiece por `/` para construir la URL."""
    limpia = ruta.strip()
    if not limpia:
        return "/"
    return limpia if limpia.startswith("/") else f"/{limpia}"


def abrir_navegador_cuando_este_listo(
    url: str,
    puerto: int,
    *,
    host: str = HOST_POR_DEFECTO,
    espera_max_s: float = 15.0,
    intervalo_s: float = 0.15,
) -> threading.Thread:
    """Espera en segundo plano a que el puerto responda y abre `url` en el navegador.

    Es un hilo demonio para que nunca bloquee el cierre del servidor con Ctrl+C.
    Si el servidor no llega a arrancar dentro de `espera_max_s`, no abre una
    pestaña con error de conexión rechazada.
    """

    def _esperar_y_abrir() -> None:
        limite = time.monotonic() + espera_max_s
        while time.monotonic() < limite:
            if puerto_escuchando(puerto, host=host):
                webbrowser.open(url)
                return
            time.sleep(intervalo_s)

    hilo = threading.Thread(
        target=_esperar_y_abrir,
        name="opus-auspex-abrir-navegador",
        daemon=True,
    )
    hilo.start()
    return hilo


def arrancar(
    puerto: int | None = None,
    ruta_db: Path | str | None = None,
    *,
    abrir_navegador: bool = False,
    ruta_inicial: str = "/",
) -> None:
    """Arranca uvicorn escuchando **solo** en 127.0.0.1.

    No hay parámetro de host a propósito: publicar el panel en la red sería
    exponer la base de datos sin autenticación.

    Si `abrir_navegador=True`:
    - Cuando el servidor ya está escuchando en ese puerto, abre directamente la
      URL en el navegador del sistema y vuelve sin volver a arrancar uvicorn.
    - Si no está escuchando, lanza un hilo en segundo plano que espera a que el
      puerto responda y abre el navegador automáticamente.
    """
    puerto_efectivo = PUERTO_POR_DEFECTO if puerto is None else puerto
    url = f"http://{HOST_POR_DEFECTO}:{puerto_efectivo}{_normalizar_ruta_inicial(ruta_inicial)}"

    if abrir_navegador:
        if puerto_escuchando(puerto_efectivo):
            webbrowser.open(url)
            return
        abrir_navegador_cuando_este_listo(url, puerto_efectivo)

    uvicorn.run(
        crear_app(ruta_db),
        host=HOST_POR_DEFECTO,
        port=puerto_efectivo,
        log_level="info",
    )
