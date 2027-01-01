"""Exportación del ranking a CSV (Fase 5a) y a Excel (Fase 5b).

Funciones puras que reciben filas ya leídas: no importan FastAPI ni abren la
base, así que se prueban sin servidor. `docs/03_WEB_LOCAL.md` quería esta capa
en `src/exportacion/`; vive aquí porque el alcance de las fases 5a y 5b es
`src/opus_auspex/web/`, y sigue sin depender de la interfaz.

**CSV**, tal y como lo pide la guía:

- Separador `;` y UTF-8 con BOM: es lo que hace que Excel en español abra bien
  los acentos y no meta todas las columnas en una.
- Una fila por empresa, con las 12 columnas de `docs/02_ESQUEMA_DATOS.md`.
- `csv` de la biblioteca estándar.

**Excel**, con las tres hojas de `docs/03_WEB_LOCAL.md`:

- `Resumen`: las mismas 12 columnas que el CSV, cabecera fija, filtros
automáticos, anchos ajustados, color por banda en la celda de la banda y el
nombre de la empresa como enlace a su detalle.
- `Desglose`: una fila por criterio y empresa, con nota, peso, contribución,
evidencia y el resultado global.
- `Fuentes`: una fila por fuente, con su URL clicable, fecha, la cita literal y
si la cita se encontró en la página.

Los números van como números, no como texto: una nota es un `float`, una
cobertura es un `int` y una distancia es un `int`. Lo que no hay se escribe
"No verificado", que es lo que manda `docs/02`.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from datetime import date
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from openpyxl.cell.cell import Cell
    from openpyxl.worksheet.worksheet import Worksheet

from .detalle import DetalleEmpresa
from .ranking import NO_APLICA, NO_VERIFICADO, FilaRanking

#: Las 12 columnas, en el orden exacto de `docs/02_ESQUEMA_DATOS.md`. Los
#: nombres son los de la guía, con sus paréntesis: son la cabecera del archivo.
COLUMNAS = (
    "Empresa",
    "Sector",
    "Nº empleados (aprox.)",
    "Sede en zona objetivo",
    "Modalidad (Presencial/Híbrido/Remoto/Extranjero)",
    "Distancia estimada (min en coche)",
    "Madurez de datos",
    "Prácticas: oferta o programa (Sí/No/Desconocido)",
    "Título exacto del puesto (Válido/Relacionado/No aplica/No verificado)",
    "Puntuación de encaje",
    "Cobertura de la nota (%)",
    "Banda",
)

#: Marca de orden de bytes. Excel necesita verla para leer el archivo como UTF-8.
BOM = "\ufeff"

#: Nombre de las tres hojas, el de `docs/03_WEB_LOCAL.md`.
HOJA_RESUMEN = "Resumen"
HOJA_DESGLOSE = "Desglose"
HOJA_FUENTES = "Fuentes"

#: Columnas de la hoja `Desglose`: subnotas por criterio, peso, contribución,
#: nota, cobertura y confianza global.
COLUMNAS_DESGLOSE = (
    "Empresa",
    "Criterio",
    "Nota",
    "Peso (%)",
    "Contribución",
    "¿Cuenta en la nota?",
    "Evidencia",
    "Puntuación de encaje",
    "Cobertura de la nota (%)",
    "Confianza global",
)

#: Columnas de la hoja `Fuentes`: cada dato con su URL, fecha, cita y el
#: resultado de comprobar la cita en la página descargada.
COLUMNAS_FUENTES = (
    "Empresa",
    "Campo",
    "Valor",
    "URL",
    "Fecha",
    "Cita",
    "Cita encontrada",
    "Verificada",
)

#: Color de cada banda en la hoja `Resumen`, con los hex de `docs/06_DISENO_UI.md`.
#: El color va en la celda de la banda, que siempre lleva su texto al lado: el
#: color nunca es la única señal.
COLOR_BANDA = {
    "Prioridad alta": "FF1E7A5A",
    "Candidatar": "FF2B5C8A",
    "Reserva": "FFB8862B",
    "Descartar": "FF8A94A3",
    "Excluida": "FFB23A3A",
}

#: Base de los enlaces del Excel al detalle de cada empresa. Es la dirección en
#: la que `docs/03_WEB_LOCAL.md` manda arrancar el panel (`opus-auspex web`), y por
#: eso el enlace se puede pulsar desde el propio Excel.
URL_LOCAL = "http://127.0.0.1:8000"

#: Color del enlace, el `Acento` de `docs/06_DISENO_UI.md`.
COLOR_ENLACE = "FF2B5C8A"


def _valor(fila: FilaRanking, campo: str) -> str:
    """Campo de la ficha o "No verificado". Nunca se rellena con suposiciones."""
    return fila.valor_ficha(campo) or NO_VERIFICADO


def _titulo_puesto(fila: FilaRanking) -> str:
    """`titulo_puesto` de la ficha, con "No aplica" en track de prospección.

    `docs/02` distingue los cuatro valores: en prospección no hay oferta que
    evaluar, así que "No aplica" es el valor correcto y "No verificado" sería
    decir que se buscó y no se encontró.
    """
    valor = fila.valor_ficha("titulo_puesto")
    if valor is not None:
        return valor
    return NO_APLICA if fila.tipo_objetivo == "prospeccion" else NO_VERIFICADO


#: Caracteres iniciales que disparan evaluación de fórmulas en Excel/Calc.
_PREFIJOS_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _sanear_formula(valor: object) -> object:
    """Neutraliza CSV/Excel Formula Injection sin alterar valores numéricos."""
    if not isinstance(valor, str):
        return valor
    if valor.startswith(_PREFIJOS_FORMULA):
        return "'" + valor
    return valor


def _fila_csv(fila: FilaRanking) -> list[str]:
    """Los 12 valores de una empresa, en el orden de `COLUMNAS`."""
    distancia = fila.distancia_min
    celdas = [
        fila.empresa,
        fila.sector_texto,
        _valor(fila, "n_empleados"),
        _valor(fila, "sede_local"),
        fila.modalidad or NO_VERIFICADO,
        str(distancia) if distancia is not None else NO_VERIFICADO,
        _valor(fila, "madurez_datos"),
        _valor(fila, "practicas_programa"),
        _titulo_puesto(fila),
        fila.nota_texto,
        str(fila.cobertura_porcentaje) if fila.cobertura_porcentaje is not None else NO_VERIFICADO,
        fila.banda or NO_VERIFICADO,
    ]
    return [str(_sanear_formula(c)) for c in celdas]


def generar_csv(filas: Sequence[FilaRanking]) -> str:
    """Devuelve el CSV completo como texto, con BOM y fin de línea de Windows.

    Se usa `csv.writer` en vez de unir con `;` a mano porque un nombre de empresa
    puede llevar `;`, comillas o saltos de línea, y el módulo estándar ya sabe
    entrecomillar y doblar comillas como toca.
    """
    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=";", lineterminator="\r\n")
    escritor.writerow(COLUMNAS)
    for fila in filas:
        escritor.writerow(_fila_csv(fila))
    return BOM + salida.getvalue()


def nombre_archivo(hoy: date | None = None) -> str:
    """`empresas_AAAA-MM-DD.csv`, el nombre que fija `docs/03_WEB_LOCAL.md`."""
    return f"empresas_{(hoy or date.today()).isoformat()}.csv"


# --- Excel ------------------------------------------------------------------


def nombre_archivo_excel(hoy: date | None = None) -> str:
    """`opus-auspex_AAAA-MM-DD.xlsx`, el nombre que fija `docs/03_WEB_LOCAL.md`."""
    return f"opus-auspex_{(hoy or date.today()).isoformat()}.xlsx"


def _numero_o_texto(valor: str) -> int | str:
    """Un valor de la ficha como número entero si lo es, y como texto si no.

    Solo se convierte lo que es un entero escrito con dígitos: "120" es un
    número, "120-150" y "unos 120" son texto y se quedan como están. Convertir
    a ciegas estropearía un rango de plantilla, que es un dato, no un número.
    """
    limpio = valor.strip()
    return int(limpio) if limpio.isdigit() else valor


def _fila_resumen(fila: FilaRanking) -> list[object]:
    """Los 12 valores de una empresa con los números como números.

    Es la misma información que la fila del CSV; lo único que cambia es el tipo
    de la celda, para que Excel pueda ordenar y sumar en vez de comparar texto.
    """
    distancia = fila.distancia_min
    cobertura = fila.cobertura_porcentaje
    return [
        _sanear_formula(fila.empresa),
        _sanear_formula(fila.sector_texto),
        _sanear_formula(_numero_o_texto(_valor(fila, "n_empleados"))),
        _sanear_formula(_valor(fila, "sede_local")),
        _sanear_formula(fila.modalidad or NO_VERIFICADO),
        distancia if distancia is not None else NO_VERIFICADO,
        _sanear_formula(_valor(fila, "madurez_datos")),
        _sanear_formula(_valor(fila, "practicas_programa")),
        _sanear_formula(_titulo_puesto(fila)),
        fila.nota_encaje if fila.nota_encaje is not None else NO_VERIFICADO,
        cobertura if cobertura is not None else NO_VERIFICADO,
        _sanear_formula(fila.banda or NO_VERIFICADO),
    ]


def _ajustar_anchos(hoja: Worksheet, minimo: int = 10, maximo: int = 60) -> None:
    """Ancho de cada columna según su contenido, con tope para las citas largas."""
    from openpyxl.utils import get_column_letter

    for columna in hoja.iter_cols():
        letra = get_column_letter(columna[0].column)
        largo = max(
            (len(str(celda.value)) for celda in columna if celda.value is not None),
            default=minimo,
        )
        hoja.column_dimensions[letra].width = max(minimo, min(maximo, largo + 2))


def _marcar_enlace(celda: Cell, url: str) -> None:
    """Convierte una celda en un enlace clicable solo para esquemas http/https."""
    limpia = (url or "").strip()
    if not limpia.lower().startswith(("http://", "https://")):
        return
    from openpyxl.styles import Font

    celda.hyperlink = limpia
    celda.font = Font(color=COLOR_ENLACE, underline="single")


def _hoja_resumen(hoja: Worksheet, filas: Sequence[FilaRanking]) -> None:
    """Las 12 columnas del CSV, con cabecera fija, filtros y color por banda."""
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter

    hoja.append(list(COLUMNAS))
    for fila in filas:
        hoja.append(_fila_resumen(fila))

    ultima = max(hoja.max_row, 2)
    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNAS))}{ultima}"

    # El nombre de la empresa lleva a su detalle: desde el Excel se llega a la
    # fuente de cualquier dato en un clic.
    for numero, fila in enumerate(filas, start=2):
        _marcar_enlace(hoja.cell(row=numero, column=1), f"{URL_LOCAL}/empresa/{fila.empresa_id}")

    # Números con formato de número, no texto.
    for numero in range(2, ultima + 1):
        hoja.cell(row=numero, column=10).number_format = "0.00"
        hoja.cell(row=numero, column=11).number_format = "0"

    # Color por banda en su propia celda. Es formato condicional de verdad: si
    # alguien cambia la banda a mano, el color la sigue.
    letra_banda = get_column_letter(len(COLUMNAS))
    for banda, color in COLOR_BANDA.items():
        hoja.conditional_formatting.add(
            f"{letra_banda}2:{letra_banda}{ultima}",
            FormulaRule(
                formula=[f'${letra_banda}2="{banda}"'],
                fill=PatternFill(start_color=color, end_color=color, fill_type="solid"),
            ),
        )

    _ajustar_anchos(hoja)


def _hoja_desglose(
    hoja: Worksheet,
    filas: Sequence[FilaRanking],
    detalles: Mapping[int, DetalleEmpresa],
) -> None:
    """Una fila por criterio y empresa, con su peso y lo que aporta a la nota."""
    from openpyxl.utils import get_column_letter

    hoja.append(list(COLUMNAS_DESGLOSE))
    for fila in filas:
        detalle = detalles.get(fila.empresa_id)
        subnotas = detalle.subnotas if detalle is not None else ()
        if not subnotas:
            # Sin desglose se dice, no se deja la empresa fuera de la hoja.
            hoja.append(
                [
                    fila.empresa,
                    "Sin desglose registrado",
                    NO_VERIFICADO,
                    NO_VERIFICADO,
                    NO_VERIFICADO,
                    "No",
                    "",
                    fila.nota_encaje if fila.nota_encaje is not None else NO_VERIFICADO,
                    fila.cobertura_porcentaje
                    if fila.cobertura_porcentaje is not None
                    else NO_VERIFICADO,
                    fila.confianza_global or NO_VERIFICADO,
                ]
            )
            continue
        for subnota in subnotas:
            hoja.append(
                [
                    _sanear_formula(fila.empresa),
                    _sanear_formula(subnota.etiqueta),
                    subnota.nota if subnota.nota is not None else NO_VERIFICADO,
                    subnota.peso,
                    subnota.contribucion
                    if subnota.contribucion is not None
                    else NO_VERIFICADO,
                    "Sí" if subnota.cuenta else "No",
                    _sanear_formula(subnota.evidencia or ""),
                    fila.nota_encaje if fila.nota_encaje is not None else NO_VERIFICADO,
                    fila.cobertura_porcentaje
                    if fila.cobertura_porcentaje is not None
                    else NO_VERIFICADO,
                    fila.confianza_global or NO_VERIFICADO,
                ]
            )

    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = (
        f"A1:{get_column_letter(len(COLUMNAS_DESGLOSE))}{max(hoja.max_row, 2)}"
    )
    for numero in range(2, hoja.max_row + 1):
        hoja.cell(row=numero, column=3).number_format = "0.00"
        hoja.cell(row=numero, column=5).number_format = "0.00"
        hoja.cell(row=numero, column=8).number_format = "0.00"
    _ajustar_anchos(hoja)


def _hoja_fuentes(
    hoja: Worksheet,
    filas: Sequence[FilaRanking],
    detalles: Mapping[int, DetalleEmpresa],
) -> None:
    """Una fila por fuente, con la URL clicable y la cita literal."""
    from openpyxl.utils import get_column_letter

    hoja.append(list(COLUMNAS_FUENTES))
    for fila in filas:
        detalle = detalles.get(fila.empresa_id)
        if detalle is None:
            continue
        for dato in detalle.datos:
            for fuente in dato.fuentes:
                hoja.append(
                    [
                        _sanear_formula(fila.empresa),
                        _sanear_formula(dato.etiqueta),
                        _sanear_formula(dato.valor),
                        _sanear_formula(fuente.url),
                        _sanear_formula(fuente.fecha),
                        _sanear_formula(fuente.cita),
                        "Sí" if fuente.cita_encontrada else "No",
                        "Sí" if fuente.verificada else "No",
                    ]
                )
                _marcar_enlace(hoja.cell(row=hoja.max_row, column=4), fuente.url)

    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = (
        f"A1:{get_column_letter(len(COLUMNAS_FUENTES))}{max(hoja.max_row, 2)}"
    )
    _ajustar_anchos(hoja)


def generar_excel(
    filas: Sequence[FilaRanking],
    detalles: Mapping[int, DetalleEmpresa] | None = None,
) -> bytes:
    """Devuelve el libro `.xlsx` completo, con sus tres hojas, como bytes.

    `detalles` son los desgloses y las fuentes de cada empresa, leídos de
    `subnotas` y `fuentes` por `web.detalle.leer_detalles`. Si falta el de una
    empresa, su fila del `Resumen` sigue saliendo y las otras dos hojas dicen
    que no hay desglose o no tienen fuentes que mostrar: nunca se inventa una.
    """
    from openpyxl import Workbook

    libro = Workbook()
    resumen = libro.active
    resumen.title = HOJA_RESUMEN
    _hoja_resumen(resumen, filas)
    _hoja_desglose(libro.create_sheet(HOJA_DESGLOSE), filas, detalles or {})
    _hoja_fuentes(libro.create_sheet(HOJA_FUENTES), filas, detalles or {})

    buffer = io.BytesIO()
    libro.save(buffer)
    return buffer.getvalue()
