"""Pruebas de la política de contexto (S6 de `odd/tasks/fase-1b-bucle-investigador.md`).

Tres extractos completos y un resumen de dos líneas por página anterior. Sin
esta política, ocho páginas llenan la ventana del modelo y la calidad cae sin que
nada lo detecte.
"""

from __future__ import annotations

from opus_auspex.agente.contexto import (
    EXTRACTOS_COMPLETOS,
    Pagina,
    construir_contexto,
    resumir_dos_lineas,
)
from opus_auspex.config import cargar_precios


def contexto_de(paginas):
    """Construye el contexto con el tope real de `config/precios.yaml`.

    El tope no se escribe en la prueba ni en el código: se lee del bloque
    `presupuesto`, que es donde vive la decisión.
    """
    return construir_contexto(
        paginas, max_caracteres=cargar_precios().presupuesto.max_caracteres_contexto
    )


def pagina(numero: int) -> Pagina:
    """Página con cinco frases de longitudes distintas, para poder resumirla."""
    frases = [
        f"Página {numero}: primera frase corta.",
        f"Página {numero}: segunda frase algo más larga que la anterior.",
        (
            f"Página {numero}: tercera frase con bastante más contenido que las dos "
            "primeras juntas, para que el resumen la elija."
        ),
        f"Página {numero}: cuarta frase de longitud intermedia aquí.",
        f"Página {numero}: quinta y última frase.",
    ]
    return Pagina(url=f"https://ejemplo.invalid/pagina-{numero}", texto=" ".join(frases))


def test_retiene_los_tres_extractos_mas_recientes_y_resume_los_anteriores() -> None:
    paginas = [pagina(n) for n in range(1, 6)]

    contexto = contexto_de(paginas)

    assert EXTRACTOS_COMPLETOS == 3
    assert contexto.completas == 3
    assert contexto.resumidas == 2
    for reciente in paginas[-3:]:
        assert reciente.texto in contexto.texto
    for anterior in paginas[:-3]:
        assert anterior.texto not in contexto.texto
        assert anterior.url in contexto.texto


def test_dice_cuantos_caracteres_ocupa() -> None:
    contexto = contexto_de([pagina(n) for n in range(1, 5)])

    assert contexto.caracteres == len(contexto.texto)
    assert contexto.caracteres > 0


def test_respeta_el_tope_de_caracteres() -> None:
    paginas = [
        Pagina(url=f"https://ejemplo.invalid/larga-{n}", texto="Frase larga de relleno. " * 400)
        for n in range(1, 7)
    ]

    contexto = construir_contexto(paginas, max_caracteres=1200)

    assert contexto.caracteres <= 1200
    assert contexto.caracteres == len(contexto.texto)
    # La página más reciente es la que más importa: sigue estando.
    assert paginas[-1].url in contexto.texto


def test_con_dos_paginas_no_hay_nada_que_resumir() -> None:
    contexto = contexto_de([pagina(1), pagina(2)])

    assert contexto.completas == 2
    assert contexto.resumidas == 0
    assert pagina(1).texto in contexto.texto
    assert pagina(2).texto in contexto.texto


def test_sin_paginas_el_contexto_esta_vacio() -> None:
    contexto = contexto_de([])

    assert contexto.texto == ""
    assert contexto.caracteres == 0
    assert contexto.completas == 0
    assert contexto.resumidas == 0


def test_cada_bloque_lleva_su_url_para_poder_citarla() -> None:
    contexto = contexto_de([pagina(1), pagina(2)])

    assert "URL: https://ejemplo.invalid/pagina-1" in contexto.texto
    assert "URL: https://ejemplo.invalid/pagina-2" in contexto.texto


def test_el_resumen_elige_las_dos_frases_mas_largas_en_su_orden() -> None:
    texto = (
        "Corta. Esta segunda frase es la más larga de todas las del texto. "
        "Media frase intermedia. Otra corta."
    )

    resumen = resumir_dos_lineas(texto)
    lineas = resumen.split("\n")

    assert len(lineas) == 2
    assert lineas[0].startswith("Esta segunda frase")
    assert lineas[1].startswith("Media frase intermedia")


def test_el_resumen_de_una_sola_frase_ocupa_una_linea() -> None:
    assert resumir_dos_lineas("Una única frase sin más contenido.") == (
        "Una única frase sin más contenido."
    )


def test_el_resumen_de_un_texto_vacio_es_vacio() -> None:
    assert resumir_dos_lineas("   \n  ") == ""


def test_el_resumen_no_desborda_su_propio_tope() -> None:
    texto = "Frase larguísima sin puntuación intermedia " * 50

    resumen = resumir_dos_lineas(texto, max_caracteres=80)

    assert len(resumen) <= 80
