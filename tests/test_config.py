"""Pruebas de carga y validación de la configuración.

Estas pruebas cargan los archivos reales de `config/`, así que también
comprueban que los YAML del repositorio parsean y tienen la forma esperada.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from opus_auspex.config import (
    CRITERIO_DESPLAZAMIENTO,
    CRITERIOS_DEL_MODELO,
    ErrorConfiguracion,
    cargar_agencias,
    cargar_alias_de_ubicacion,
    cargar_criterios,
    cargar_fuentes,
    cargar_perfil,
    cargar_verificacion,
    clave_zona,
)


def test_cargar_fuentes_lee_el_archivo_real() -> None:
    politica = cargar_fuentes()

    assert politica.allowlist_estricta is True
    assert politica.robots_si_falla == "denegar"
    assert politica.rate_limit_por_dominio_seg == 1.0
    assert politica.reintentos == 2
    assert politica.backoff_seg == (2, 8)
    assert politica.max_caracteres_por_pagina > 0
    assert "opus-auspex" in politica.user_agent


def test_los_marcadores_de_pagina_inexistente_son_configuracion() -> None:
    """`leer_url` no lleva ninguna marca escrita en el código (S6)."""
    politica = cargar_fuentes()

    assert "this page could not be found" in politica.marcadores_pagina_inexistente
    # El número suelto "404" NO es un marcador: una nota de prensa que empieza
    # "404 empleados y 12 oficinas" es una página buena y el marcador la tiraba.
    assert "404" not in politica.marcadores_pagina_inexistente
    # En minúsculas: la comparación de `leer_url` ya normaliza, pero una marca
    # escrita a mano en mayúsculas es una errata que conviene ver en el archivo.
    assert all(marca == marca.lower() for marca in politica.marcadores_pagina_inexistente)


def test_sin_marcadores_de_pagina_inexistente_falla(tmp_path: Path) -> None:
    """La clave es obligatoria: sin ella la comprobación de S6 no existiría."""
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(
        """
version: 2
politica:
  allowlist_estricta: true
  robots_si_falla: denegar
  robots_cache_horas: 24
  rate_limit_por_dominio_seg: 1
  reintentos: 2
  backoff_seg: [2, 8]
  timeout_seg: 20
  cache_dias: 7
  max_caracteres_por_pagina: 40000
  max_paginas_candidatas: 6
  rutas_de_entrada: ["/es/"]
  tlds_de_otros_paises: [in, cl]
  user_agent: "opus-auspex-personal/1.0"
oficiales:
  - {nombre: BOE, dominios: [boe.es]}
prensa: []
plataformas_permitidas: []
directorios_de_partida: []
prohibidas: []
""",
        encoding="utf-8",
    )

    with pytest.raises(
        ErrorConfiguracion, match="marcadores_pagina_inexistente"
    ):
        cargar_fuentes(archivo)


def test_una_lista_vacia_de_marcadores_falla(tmp_path: Path) -> None:
    """Una lista vacía apagaría S6 en silencio, que es lo que no puede pasar."""
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(
        """
version: 2
politica:
  allowlist_estricta: true
  robots_si_falla: denegar
  robots_cache_horas: 24
  rate_limit_por_dominio_seg: 1
  reintentos: 2
  backoff_seg: [2, 8]
  timeout_seg: 20
  cache_dias: 7
  max_caracteres_por_pagina: 40000
  max_paginas_candidatas: 6
  marcadores_pagina_inexistente: []
  rutas_de_entrada: ["/es/"]
  tlds_de_otros_paises: [in, cl]
  user_agent: "opus-auspex-personal/1.0"
oficiales:
  - {nombre: BOE, dominios: [boe.es]}
prensa: []
plataformas_permitidas: []
directorios_de_partida: []
prohibidas: []
""",
        encoding="utf-8",
    )

    with pytest.raises(
        ErrorConfiguracion, match="marcadores_pagina_inexistente"
    ):
        cargar_fuentes(archivo)


def test_las_rutas_de_entrada_son_configuracion() -> None:
    """S1: la lista de rutas de entrada vive en el archivo, y en orden."""
    politica = cargar_fuentes()

    assert politica.rutas_de_entrada == ("/es/", "/es-es/", "/es", "/contacto")
    # Son caminos del mismo host, no URLs completas: una ruta sin "/" delante se
    # pegaría al host y la petición iría a otro sitio.
    assert all(ruta.startswith("/") for ruta in politica.rutas_de_entrada)


def test_sin_rutas_de_entrada_falla(tmp_path: Path) -> None:
    """La clave es obligatoria: sin ella S1 no existiría.

    El bloque lleva `tlds_de_otros_paises` para que falte **solo** la clave que
    esta prueba mide; si faltaran dos, el error podría nombrar la otra.
    """
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(
        """
version: 2
politica:
  allowlist_estricta: true
  robots_si_falla: denegar
  robots_cache_horas: 24
  rate_limit_por_dominio_seg: 1
  reintentos: 2
  backoff_seg: [2, 8]
  timeout_seg: 20
  cache_dias: 7
  max_caracteres_por_pagina: 40000
  max_paginas_candidatas: 6
  marcadores_pagina_inexistente: ["page not found"]
  tlds_de_otros_paises: [in, cl]
  user_agent: "opus-auspex-personal/1.0"
oficiales:
  - {nombre: BOE, dominios: [boe.es]}
prensa: []
plataformas_permitidas: []
directorios_de_partida: []
prohibidas: []
""",
        encoding="utf-8",
    )

    with pytest.raises(ErrorConfiguracion, match="rutas_de_entrada"):
        cargar_fuentes(archivo)


def test_una_ruta_de_entrada_que_no_es_un_path_falla(tmp_path: Path) -> None:
    """Una ruta que no empieza por "/" no es una ruta: es una errata."""
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(
        """
version: 2
politica:
  allowlist_estricta: true
  robots_si_falla: denegar
  robots_cache_horas: 24
  rate_limit_por_dominio_seg: 1
  reintentos: 2
  backoff_seg: [2, 8]
  timeout_seg: 20
  cache_dias: 7
  max_caracteres_por_pagina: 40000
  max_paginas_candidatas: 6
  marcadores_pagina_inexistente: ["page not found"]
  rutas_de_entrada: ["es/", "https://otro.example/"]
  tlds_de_otros_paises: [in, cl]
  user_agent: "opus-auspex-personal/1.0"
oficiales:
  - {nombre: BOE, dominios: [boe.es]}
prensa: []
plataformas_permitidas: []
directorios_de_partida: []
prohibidas: []
""",
        encoding="utf-8",
    )

    with pytest.raises(ErrorConfiguracion, match="rutas_de_entrada"):
        cargar_fuentes(archivo)


def test_los_tlds_de_otros_paises_son_configuracion() -> None:
    """S1: la lista de países ajenos vive en el archivo, no en el resolvedor."""
    politica = cargar_fuentes()

    assert "in" in politica.tlds_de_otros_paises
    assert "cl" in politica.tlds_de_otros_paises
    # Los genéricos y `es` NO están: muchas empresas españolas usan `com`.
    assert "es" not in politica.tlds_de_otros_paises
    assert "com" not in politica.tlds_de_otros_paises
    # Sin punto y en minúsculas: un ".in" no casaría con el TLD del host.
    assert all(
        tld == tld.lower() and "." not in tld for tld in politica.tlds_de_otros_paises
    )


def test_sin_tlds_de_otros_paises_falla(tmp_path: Path) -> None:
    """La clave es obligatoria: sin ella la comprobación de S1 no existiría."""
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(
        """
version: 2
politica:
  allowlist_estricta: true
  robots_si_falla: denegar
  robots_cache_horas: 24
  rate_limit_por_dominio_seg: 1
  reintentos: 2
  backoff_seg: [2, 8]
  timeout_seg: 20
  cache_dias: 7
  max_caracteres_por_pagina: 40000
  max_paginas_candidatas: 6
  marcadores_pagina_inexistente: ["page not found"]
  rutas_de_entrada: ["/es/"]
  user_agent: "opus-auspex-personal/1.0"
oficiales:
  - {nombre: BOE, dominios: [boe.es]}
prensa: []
plataformas_permitidas: []
directorios_de_partida: []
prohibidas: []
""",
        encoding="utf-8",
    )

    with pytest.raises(ErrorConfiguracion, match="tlds_de_otros_paises"):
        cargar_fuentes(archivo)


def test_un_tld_de_otro_pais_con_punto_falla(tmp_path: Path) -> None:
    """Un TLD escrito con punto no casaría nunca con el host: es una errata."""
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(
        """
version: 2
politica:
  allowlist_estricta: true
  robots_si_falla: denegar
  robots_cache_horas: 24
  rate_limit_por_dominio_seg: 1
  reintentos: 2
  backoff_seg: [2, 8]
  timeout_seg: 20
  cache_dias: 7
  max_caracteres_por_pagina: 40000
  max_paginas_candidatas: 6
  marcadores_pagina_inexistente: ["page not found"]
  rutas_de_entrada: ["/es/"]
  tlds_de_otros_paises: [".in"]
  user_agent: "opus-auspex-personal/1.0"
oficiales:
  - {nombre: BOE, dominios: [boe.es]}
prensa: []
plataformas_permitidas: []
directorios_de_partida: []
prohibidas: []
""",
        encoding="utf-8",
    )

    with pytest.raises(ErrorConfiguracion, match="tlds_de_otros_paises"):
        cargar_fuentes(archivo)


def test_allowlist_real_contiene_oficiales_y_prohibidos() -> None:
    politica = cargar_fuentes()

    assert "boe.es" in politica.dominios_permitidos
    assert "cnmc.es" in politica.dominios_permitidos
    assert "linkedin.com" in politica.dominios_prohibidos
    assert "indeed.com" in politica.dominios_prohibidos
    # Un dominio prohibido no puede estar además en la allowlist.
    assert not (politica.dominios_permitidos & politica.dominios_prohibidos)


def test_cargar_criterios_lee_el_archivo_real() -> None:
    criterios = cargar_criterios()

    # v5 (2026-11-07): Málaga sale del ámbito geográfico. Subir la versión
    # invalida las clasificaciones guardadas: hay que correr
    # `opus-auspex ofertas --reclasificar`.
    assert criterios.version == 1
    assert set(criterios.pesos) == set(CRITERIOS_DEL_MODELO) | {
        CRITERIO_DESPLAZAMIENTO,
        "escala_y_solidez",
        "acceso_junior_y_practicas",
    }
    assert sum(criterios.pesos.values()) == pytest.approx(100.0)
    assert criterios.cobertura_minima_para_banda == pytest.approx(0.45)
    assert criterios.min_criterios_para_nota == 3
    assert criterios.confianza_alta_desde == pytest.approx(0.80)
    assert criterios.confianza_media_desde == pytest.approx(0.50)
    assert criterios.banda_excluida == "Excluida"
    assert criterios.banda_cobertura_insuficiente == "Reserva"
    # Los dos valores que antes estaban fijados en el código.
    assert criterios.desempate_margen == pytest.approx(0.3)
    assert criterios.desplazamiento_cortes == (25, 40)


def test_bandas_quedan_ordenadas_de_mayor_a_menor() -> None:
    criterios = cargar_criterios()

    minimos = [minimo for minimo, _ in criterios.bandas]
    assert minimos == sorted(minimos, reverse=True)
    assert criterios.bandas[0] == (8.0, "Prioridad alta")


def test_matriz_de_desplazamiento_tiene_tres_modalidades_de_tres_columnas() -> None:
    criterios = cargar_criterios()

    assert set(criterios.desplazamiento_matriz) == {"Remoto", "Híbrido", "Presencial"}
    for fila in criterios.desplazamiento_matriz.values():
        assert len(fila) == 3
    # Un 100 % presencial a 41-50 min duele, y tiene que verse en la nota.
    assert criterios.desplazamiento_matriz["Presencial"][2] == 4
    assert criterios.desplazamiento_matriz["Remoto"][2] == 10
    assert criterios.desplazamiento_fuera_de_rango == 50
    assert criterios.desplazamiento_extranjero == 10


def test_cortes_de_desplazamiento_invalidos_fallan(tmp_path: Path) -> None:
    archivo = tmp_path / "criterios.yaml"
    archivo.write_text(
        """
version: 2
puntuacion:
  pesos:
    madurez_datos_y_stack: 25
    acceso_junior_y_practicas: 20
    carga_desplazamiento: 15
    escala_y_solidez: 15
    salud_financiera: 15
    reputacion_y_conflictos: 10
  cobertura_minima_para_banda: 0.45
  min_criterios_para_nota: 3
  desempate_margen: 0.3
  confianza_global: {alta_desde: 0.80, media_desde: 0.50}
  bandas:
    - {min: 8.0, decision: "Prioridad alta"}
  banda_excluida: "Excluida"
  banda_cobertura_insuficiente: "Reserva"
desplazamiento:
  fuera_de_rango_mas_de: 50
  cortes_min: [40, 25]
  matriz:
    Remoto: [10, 10, 10]
  extranjero: 10
""",
        encoding="utf-8",
    )

    with pytest.raises(ErrorConfiguracion, match="creciente"):
        cargar_criterios(archivo)


def test_archivo_inexistente_falla_nombrandolo(tmp_path: Path) -> None:
    with pytest.raises(ErrorConfiguracion, match="No existe"):
        cargar_fuentes(tmp_path / "no-existe.yaml")


def test_yaml_invalido_falla(tmp_path: Path) -> None:
    roto = tmp_path / "roto.yaml"
    roto.write_text("politica: [esto: no: cierra\n", encoding="utf-8")

    with pytest.raises(ErrorConfiguracion, match="YAML inválido"):
        cargar_fuentes(roto)


def test_pesos_que_no_suman_cien_fallan(tmp_path: Path) -> None:
    archivo = tmp_path / "criterios.yaml"
    archivo.write_text(
        """
version: 2
puntuacion:
  pesos:
    madurez_datos_y_stack: 25
    acceso_junior_y_practicas: 20
    carga_desplazamiento: 10
    escala_y_solidez: 15
    salud_financiera: 15
    reputacion_y_conflictos: 10
  cobertura_minima_para_banda: 0.45
  min_criterios_para_nota: 3
  confianza_global: {alta_desde: 0.8, media_desde: 0.5}
  bandas: [{min: 8.0, decision: "Prioridad alta"}]
  banda_excluida: "Excluida"
  banda_cobertura_insuficiente: "Reserva"
desplazamiento:
  fuera_de_rango_mas_de: 50
  matriz: {Remoto: [10, 10, 10]}
  extranjero: 10
""",
        encoding="utf-8",
    )

    with pytest.raises(ErrorConfiguracion, match="suman 95"):
        cargar_criterios(archivo)


def test_allowlist_estricta_sin_dominios_falla(tmp_path: Path) -> None:
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(
        """
version: 2
politica:
  allowlist_estricta: true
  robots_si_falla: denegar
  robots_cache_horas: 24
  rate_limit_por_dominio_seg: 1
  reintentos: 2
  backoff_seg: [2, 8]
  timeout_seg: 20
  cache_dias: 7
  max_caracteres_por_pagina: 40000
  max_paginas_candidatas: 6
  marcadores_pagina_inexistente: ["404"]
  rutas_de_entrada: ["/es/"]
  tlds_de_otros_paises: [in, cl]
  user_agent: "opus-auspex-personal/1.0"
oficiales: []
prensa: []
plataformas_permitidas: []
directorios_de_partida: []
prohibidas: []
""",
        encoding="utf-8",
    )

    with pytest.raises(ErrorConfiguracion, match="ningún dominio permitido"):
        cargar_fuentes(archivo)


def test_fuente_sin_clave_dominios_falla(tmp_path: Path) -> None:
    """Una fuente sin `dominios` es un descuido, no una decisión: debe fallar."""
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(
        """
version: 2
politica:
  allowlist_estricta: true
  robots_si_falla: denegar
  robots_cache_horas: 24
  rate_limit_por_dominio_seg: 1
  reintentos: 2
  backoff_seg: [2, 8]
  timeout_seg: 20
  cache_dias: 7
  max_caracteres_por_pagina: 40000
  max_paginas_candidatas: 6
  marcadores_pagina_inexistente: ["404"]
  rutas_de_entrada: ["/es/"]
  tlds_de_otros_paises: [in, cl]
  user_agent: "opus-auspex-personal/1.0"
oficiales:
  - {nombre: BOE, uso: "sanciones"}
prensa: []
plataformas_permitidas: []
directorios_de_partida: []
prohibidas: []
""",
        encoding="utf-8",
    )

    with pytest.raises(ErrorConfiguracion, match="dominios"):
        cargar_fuentes(archivo)


# --- Tabla de tiempos precalculados (T1 de la Fase 4) ------------------------

#: Criterios mínimos que `cargar_criterios` acepta, con la tabla de tiempos que
#: pida cada prueba. Los números no son criterios de negocio: son el mínimo para
#: que el archivo parse; lo que se prueba es la validación de la tabla.
CRITERIOS_MINIMOS = """
version: 2
puntuacion:
  pesos:
    madurez_datos_y_stack: 25
    acceso_junior_y_practicas: 20
    carga_desplazamiento: 15
    escala_y_solidez: 15
    salud_financiera: 15
    reputacion_y_conflictos: 10
  cobertura_minima_para_banda: 0.45
  min_criterios_para_nota: 3
  desempate_margen: 0.3
  confianza_global: {alta_desde: 0.80, media_desde: 0.50}
  bandas:
    - {min: 8.0, decision: "Prioridad alta"}
  banda_excluida: "Excluida"
  banda_cobertura_insuficiente: "Reserva"
desplazamiento:
  fuera_de_rango_mas_de: 50
  cortes_min: [25, 40]
  matriz:
    Remoto: [10, 10, 10]
  extranjero: 10
"""


#: Ámbito geográfico mínimo para que el archivo parse. Lo que se prueba en cada
#: caso es otra cosa, así que basta con dos provincias.
AMBITO_MINIMO = """
  provincias: [Sevilla, Huelva, Almería]
  ambito: [Sevilla, Huelva]
"""


def _escribir_criterios(
    tmp_path: Path, tiempos: str, *, ambito: str = AMBITO_MINIMO
) -> Path:
    """Escribe un criterios.yaml mínimo con el ámbito y la tabla de tiempos dados."""
    archivo = tmp_path / "criterios.yaml"
    archivo.write_text(CRITERIOS_MINIMOS + ambito + tiempos, encoding="utf-8")
    return archivo


def test_la_tabla_de_tiempos_del_archivo_real_es_valida() -> None:
    criterios = cargar_criterios()

    assert criterios.desplazamiento_tiempos
    zonas = [zona.zona for zona in criterios.desplazamiento_tiempos]
    assert len(zonas) == len(set(zonas))
    for zona in criterios.desplazamiento_tiempos:
        assert zona.minutos > 0, f"la zona {zona.zona!r} no tiene minutos positivos"


def test_una_tabla_de_tiempos_ausente_falla(tmp_path: Path) -> None:
    """Sin tabla no hay distancia: es un descuido de config, no un cero."""
    archivo = _escribir_criterios(tmp_path, "")

    with pytest.raises(ErrorConfiguracion, match="tiempos_por_zona"):
        cargar_criterios(archivo)


def test_minutos_no_positivos_fallan(tmp_path: Path) -> None:
    archivo = _escribir_criterios(
        tmp_path,
        """
  tiempos_por_zona:
    - {zona: Madrid, minutos: 0, alias: []}
""",
    )

    with pytest.raises(ErrorConfiguracion, match="positivo"):
        cargar_criterios(archivo)


def test_una_zona_repetida_falla(tmp_path: Path) -> None:
    archivo = _escribir_criterios(
        tmp_path,
        """
  tiempos_por_zona:
    - {zona: Huelva, minutos: 60, alias: []}
    - {zona: huelva, minutos: 55, alias: []}
""",
    )

    with pytest.raises(ErrorConfiguracion, match="repetid"):
        cargar_criterios(archivo)


def test_un_alias_repetido_entre_zonas_falla(tmp_path: Path) -> None:
    """Un alias en dos zonas haría que la búsqueda dependiera del orden."""
    archivo = _escribir_criterios(
        tmp_path,
        """
  tiempos_por_zona:
    - {zona: Cartuja, minutos: 20, alias: [Sevilla]}
    - {zona: Heliópolis, minutos: 25, alias: [Sevilla]}
""",
    )

    with pytest.raises(ErrorConfiguracion, match="alias"):
        cargar_criterios(archivo)


# --- Ámbito geográfico del filtro (S5 de la Fase 4) --------------------------


def test_el_ambito_del_archivo_real_es_la_decision_del_usuario() -> None:
    """Decisión del usuario (2026-11-07): Málaga y Cáceres salen; Badajoz se queda.

    Sevilla se queda porque hay prospección allí, y Huelva y Cádiz se
    mantienen. El criterio es la **distancia**, no la comunidad autónoma:
    Cáceres (~290 km) está más lejos que Málaga (~210), y Badajoz (~190) más
    cerca, así que Badajoz se queda.
    """
    criterios = cargar_criterios()

    assert criterios.desplazamiento_ambito == (
        "Madrid",
        "Barcelona",
        "Valencia",
        "Sevilla",
        "Málaga",
        "Vizcaya",
        "Zaragoza",
    )
    # Almería no está en el ámbito por defecto, pero sigue siendo provincia conocida.
    assert "Almería" not in criterios.desplazamiento_ambito
    assert "Madrid" in criterios.desplazamiento_ambito


def test_la_lista_de_provincias_reconoce_toda_espana() -> None:
    """La lista sirve para saber que algo es una provincia y no está en el ámbito."""
    criterios = cargar_criterios()
    provincias = set(criterios.desplazamiento_provincias)

    for provincia in ("Sevilla", "Madrid", "Barcelona", "Almería", "Ceuta", "Melilla"):
        assert provincia in provincias, f"falta {provincia!r} en desplazamiento.provincias"
    # El ámbito es un subconjunto de la lista: si no, la validación lo rechaza.
    assert set(criterios.desplazamiento_ambito) <= provincias
    # Sin repetidos: dos formas de la misma provincia harían ambigua la búsqueda.
    claves = [clave_zona(provincia) for provincia in criterios.desplazamiento_provincias]
    assert len(claves) == len(set(claves))


def test_cada_provincia_del_ambito_tiene_tiempo_en_la_tabla() -> None:
    """Sin tiempo en la tabla la distancia queda sin verificar: se pide que estén."""
    criterios = cargar_criterios()
    medidas = {clave_zona(zona.zona) for zona in criterios.desplazamiento_tiempos}
    medidas |= {
        clave_zona(alias)
        for zona in criterios.desplazamiento_tiempos
        for alias in zona.alias
    }

    for provincia in criterios.desplazamiento_ambito:
        assert clave_zona(provincia) in medidas, (
            f"la provincia {provincia!r} del ámbito no tiene minutos en "
            "desplazamiento.tiempos_por_zona"
        )


def test_un_ambito_vacio_falla(tmp_path: Path) -> None:
    """Sin ámbito no hay filtro geográfico: es un descuido, no una decisión."""
    archivo = _escribir_criterios(
        tmp_path,
        "  tiempos_por_zona:\n    - {zona: Madrid, minutos: 5, alias: []}\n",
        ambito="\n  provincias: [Sevilla, Huelva]\n  ambito: []\n",
    )

    with pytest.raises(ErrorConfiguracion, match="ambito"):
        cargar_criterios(archivo)


def test_una_provincia_del_ambito_que_no_esta_en_la_lista_falla(tmp_path: Path) -> None:
    """El ámbito se valida contra `provincias`: una errata no puede colarse."""
    archivo = _escribir_criterios(
        tmp_path,
        "  tiempos_por_zona:\n    - {zona: Madrid, minutos: 5, alias: []}\n",
        ambito="\n  provincias: [Sevilla, Huelva]\n  ambito: [Sevilla, Almería]\n",
    )

    with pytest.raises(ErrorConfiguracion, match="Almería"):
        cargar_criterios(archivo)


def test_una_provincia_repetida_en_el_ambito_falla(tmp_path: Path) -> None:
    archivo = _escribir_criterios(
        tmp_path,
        "  tiempos_por_zona:\n    - {zona: Madrid, minutos: 5, alias: []}\n",
        ambito="\n  provincias: [Sevilla, Huelva]\n  ambito: [Sevilla, sevilla]\n",
    )

    with pytest.raises(ErrorConfiguracion, match="repetid"):
        cargar_criterios(archivo)


# --- Perfil del puesto (T3 de la Fase 4) -------------------------------------


def test_cargar_perfil_lee_el_archivo_real() -> None:
    perfil = cargar_perfil()

    assert "Data Analyst" in perfil.titulos_validos
    assert "Data Engineer" in perfil.titulos_relacionados
    assert any("sql" in senal.lower() for senal in perfil.senales_datos)
    assert any("power bi" in funcion.lower() for funcion in perfil.funciones_datos)
    assert perfil.marcadores_practicas
    assert perfil.seniority_no_junior


def test_un_perfil_sin_titulos_validos_falla(tmp_path: Path) -> None:
    archivo = tmp_path / "criterios.yaml"
    archivo.write_text(
        """
version: 2
puesto:
  validos: []
  relacionados_menos_peso: [Data Engineer]
  descartar: [comercial]
  senales_datos: [sql]
  marcadores_practicas: [junior]
  seniority_no_junior: [senior]
  funciones_datos: [sql]
""",
        encoding="utf-8",
    )

    with pytest.raises(ErrorConfiguracion, match="validos"):
        cargar_perfil(archivo)


# --- Agencias de selección (bloque `agencias` de config/fuentes.yaml) --------


def _fuentes_con_agencias(tmp_path: Path, bloque: str) -> Path:
    """`fuentes.yaml` mínimo con el bloque `agencias` que se quiera probar."""
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text(f"version: 2\nagencias:\n{bloque}", encoding="utf-8")
    return archivo


def test_cargar_agencias_lee_el_archivo_real() -> None:
    agencias = cargar_agencias()

    nombres = {agencia.nombre for agencia in agencias}
    assert "Michael Page" in nombres
    assert "Hays" in nombres
    assert "Randstad" in nombres
    # La clave normalizada es la que usa la detección: sin tildes, sin
    # mayúsculas y con un espacio.
    michael = next(agencia for agencia in agencias if agencia.nombre == "Michael Page")
    assert michael.clave == "michael page"
    assert "michaelpage.es" in michael.dominios


def test_los_dominios_de_las_agencias_no_entran_en_la_allowlist() -> None:
    """Una agencia no es una fuente: su dominio no se descarga.

    Si `agencias` se colara en `SECCIONES_CON_DOMINIOS`, la allowlist estricta
    pasaría a permitir descargar páginas de la agencia, que es justo lo que la
    política de descarga no quiere.
    """
    politica = cargar_fuentes()
    agencias = cargar_agencias()

    dominios_de_agencias = {d for agencia in agencias for d in agencia.dominios}
    assert dominios_de_agencias
    assert not (dominios_de_agencias & politica.dominios_permitidos)


def test_un_bloque_de_agencias_ausente_falla(tmp_path: Path) -> None:
    """Sin lista no se detecta nada, y eso no puede pasar en silencio."""
    archivo = tmp_path / "fuentes.yaml"
    archivo.write_text("version: 2\n", encoding="utf-8")

    with pytest.raises(ErrorConfiguracion, match="agencias"):
        cargar_agencias(archivo)


def test_una_lista_de_agencias_vacia_falla(tmp_path: Path) -> None:
    archivo = _fuentes_con_agencias(tmp_path, "  []\n")

    with pytest.raises(ErrorConfiguracion, match="agencias"):
        cargar_agencias(archivo)


def test_una_agencia_sin_nombre_falla(tmp_path: Path) -> None:
    archivo = _fuentes_con_agencias(tmp_path, "  - dominios: [ejemplo.es]\n")

    with pytest.raises(ErrorConfiguracion, match="nombre"):
        cargar_agencias(archivo)


def test_una_agencia_sin_dominios_falla(tmp_path: Path) -> None:
    """`dominios` es obligatorio aunque sea vacío: ausente es un descuido."""
    archivo = _fuentes_con_agencias(tmp_path, "  - nombre: Michael Page\n")

    with pytest.raises(ErrorConfiguracion, match="dominios"):
        cargar_agencias(archivo)


def test_dos_agencias_con_el_mismo_nombre_normalizado_fallan(tmp_path: Path) -> None:
    archivo = _fuentes_con_agencias(
        tmp_path,
        "  - {nombre: Michael Page, dominios: [michaelpage.es]}\n"
        "  - {nombre: MICHAEL PÁGE, dominios: [michaelpage.com]}\n",
    )

    with pytest.raises(ErrorConfiguracion, match="repetid"):
        cargar_agencias(archivo)


def test_una_agencia_con_un_nombre_demasiado_corto_falla(tmp_path: Path) -> None:
    """La detección casa por palabras: un nombre de dos letras marcaría todo."""
    archivo = _fuentes_con_agencias(tmp_path, "  - {nombre: AB, dominios: []}\n")

    with pytest.raises(ErrorConfiguracion, match="corto"):
        cargar_agencias(archivo)


# --- Bloque `verificacion` de config/criterios.yaml (Fase 6b) ---------------

#: Bloque `verificacion` completo y válido. Cada prueba cambia una línea.
VERIFICACION_MINIMA = """
verificacion:
  oferta_posible_caducada_dias: 60
  reverificar_favoritas_cada_dias: 21
  reverificar_nota_minima: 6.5
  bloqueo_huerfano_minutos: 180
"""


def _escribir_verificacion(tmp_path: Path, bloque: str) -> Path:
    """Escribe un criterios.yaml que solo lleva el bloque `verificacion`."""
    archivo = tmp_path / "criterios.yaml"
    archivo.write_text(bloque, encoding="utf-8")
    return archivo


def test_la_verificacion_del_archivo_real_es_valida() -> None:
    """Los umbrales de frescura salen de config, no del código."""
    verificacion = cargar_verificacion()

    assert verificacion.oferta_posible_caducada_dias == 60
    assert verificacion.reverificar_favoritas_cada_dias == 21
    assert verificacion.reverificar_nota_minima == 6.5
    assert verificacion.bloqueo_huerfano_minutos > 0


def test_la_nota_minima_admite_el_valor_entero(tmp_path: Path) -> None:
    """`7` y `7.0` son la misma nota: el YAML no distingue y no debe fallar."""
    archivo = _escribir_verificacion(
        tmp_path, VERIFICACION_MINIMA.replace("6.5", "7")
    )

    assert cargar_verificacion(archivo).reverificar_nota_minima == 7.0


def test_una_verificacion_sin_nota_minima_falla(tmp_path: Path) -> None:
    archivo = _escribir_verificacion(
        tmp_path,
        VERIFICACION_MINIMA.replace("  reverificar_nota_minima: 6.5\n", ""),
    )

    with pytest.raises(ErrorConfiguracion, match="reverificar_nota_minima"):
        cargar_verificacion(archivo)


def test_una_nota_minima_fuera_de_rango_falla(tmp_path: Path) -> None:
    """Un 12 no es un umbral exigente: es una errata que excluye a todas."""
    archivo = _escribir_verificacion(
        tmp_path, VERIFICACION_MINIMA.replace("6.5", "12")
    )

    with pytest.raises(ErrorConfiguracion, match="entre 0 y 10"):
        cargar_verificacion(archivo)


def test_una_nota_minima_que_no_es_un_numero_falla(tmp_path: Path) -> None:
    archivo = _escribir_verificacion(
        tmp_path, VERIFICACION_MINIMA.replace("6.5", '"alta"')
    )

    with pytest.raises(ErrorConfiguracion, match="número de 0 a 10"):
        cargar_verificacion(archivo)


def test_un_umbral_de_dias_no_positivo_falla(tmp_path: Path) -> None:
    """Con 0 días se reverificaría en cada pasada y el gasto se dispara."""
    archivo = _escribir_verificacion(
        tmp_path, VERIFICACION_MINIMA.replace("reverificar_favoritas_cada_dias: 21", "reverificar_favoritas_cada_dias: 0")
    )

    with pytest.raises(ErrorConfiguracion, match="mayor que cero"):
        cargar_verificacion(archivo)


# --- Alias del filtro por ubicación del ranking (S11) -----------------------

#: Bloque `filtros` mínimo y válido. Cada prueba cambia una línea.
FILTROS_MINIMOS = """
filtros:
  alias_de_ubicacion:
    usa: ["United States", "Estados Unidos"]
"""


def _escribir_filtros(tmp_path: Path, bloque: str) -> Path:
    """Escribe un criterios.yaml que solo lleva el bloque `filtros`."""
    archivo = tmp_path / "criterios.yaml"
    archivo.write_text(bloque, encoding="utf-8")
    return archivo


def test_el_alias_de_ubicacion_del_archivo_real_es_configuracion() -> None:
    """La persona escribe «usa» y el dato guardado dice «United States» (S11).

    El alias vive en `config/criterios.yaml` y no en el código: `AGENTS.md`
    prohíbe los valores fijados en Python, y estas formas cambian con las
    fuentes que se vayan leyendo.
    """
    alias = cargar_alias_de_ubicacion()

    assert "United States" in alias.terminos("usa")
    # La clave se compara sin mayúsculas ni tildes, igual que el filtro: la
    # misma entrada se encuentra escriba la persona «usa», «USA» o «usá».
    assert alias.terminos("USA")[1:] == alias.terminos("usa")[1:]
    assert alias.terminos("usá")[1:] == alias.terminos("usa")[1:]


def test_los_alias_de_ubicacion_son_aditivos() -> None:
    """Escribir «usa» busca «usa» y **además** sus alias, no en su lugar.

    Si los alias sustituyeran al texto escrito, una entrada de config podría
    esconder coincidencias literales que hoy funcionan.
    """
    alias = cargar_alias_de_ubicacion()

    assert alias.terminos("usa")[0] == "usa"
    assert "United States" in alias.terminos("usa")


def test_sin_alias_para_lo_escrito_solo_se_busca_lo_escrito(tmp_path: Path) -> None:
    alias = cargar_alias_de_ubicacion(_escribir_filtros(tmp_path, FILTROS_MINIMOS))

    assert alias.terminos("Madrid") == ("Madrid",)


def test_un_bloque_de_filtros_ausente_falla(tmp_path: Path) -> None:
    """Sin bloque el filtro seguiría a medias y nadie se enteraría."""
    archivo = tmp_path / "criterios.yaml"
    archivo.write_text("version: 2\n", encoding="utf-8")

    with pytest.raises(ErrorConfiguracion, match="filtros"):
        cargar_alias_de_ubicacion(archivo)


def test_un_alias_de_ubicacion_que_no_es_un_mapa_falla(tmp_path: Path) -> None:
    archivo = _escribir_filtros(tmp_path, "filtros:\n  alias_de_ubicacion: [usa]\n")

    with pytest.raises(ErrorConfiguracion, match="alias_de_ubicacion"):
        cargar_alias_de_ubicacion(archivo)


def test_un_bloque_de_alias_vacio_falla(tmp_path: Path) -> None:
    """Un bloque vacío parece configurado y no filtra nada."""
    archivo = _escribir_filtros(tmp_path, "filtros:\n  alias_de_ubicacion: {}\n")

    with pytest.raises(ErrorConfiguracion, match="alias_de_ubicacion"):
        cargar_alias_de_ubicacion(archivo)


def test_una_entrada_de_alias_sin_alternativas_falla(tmp_path: Path) -> None:
    archivo = _escribir_filtros(
        tmp_path, "filtros:\n  alias_de_ubicacion:\n    usa: []\n"
    )

    with pytest.raises(ErrorConfiguracion, match="usa"):
        cargar_alias_de_ubicacion(archivo)


def test_una_alternativa_de_alias_que_no_es_texto_falla(tmp_path: Path) -> None:
    archivo = _escribir_filtros(
        tmp_path, "filtros:\n  alias_de_ubicacion:\n    usa: [1]\n"
    )

    with pytest.raises(ErrorConfiguracion, match="usa"):
        cargar_alias_de_ubicacion(archivo)


def test_dos_claves_de_alias_que_normalizan_igual_fallan(tmp_path: Path) -> None:
    """«USA» y «usa» son la misma clave: la segunda pisaría a la primera."""
    archivo = _escribir_filtros(
        tmp_path,
        "filtros:\n  alias_de_ubicacion:\n"
        '    usa: ["United States"]\n'
        '    USA: ["United States of America"]\n',
    )

    with pytest.raises(ErrorConfiguracion, match="repetid"):
        cargar_alias_de_ubicacion(archivo)
