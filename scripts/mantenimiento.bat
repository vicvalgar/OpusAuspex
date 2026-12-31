@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

title OpusAuspex - Mantenimiento

set "PYTHON=.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo [ERROR] No se encontro %PYTHON%. Crea el entorno virtual primero.
    pause
    exit /b 1
)

:menu
cls
echo ========================================================================
echo  OpusAuspex · Menu de mantenimiento (todo en uno)
echo ========================================================================
echo.
echo   [1] Limpiar ofertas antiguas, purgar caches y compactar SQLite
echo   [2] Geolocalizar empresas pendientes (Nominatim + OSRM, 0 EUR LLM)
echo   [3] Vista previa de duplicados y familias de marca (solo lectura)
echo   [4] Verificar Golden Benchmark y tests clave
echo   [5] Ejecutar pasada diaria ahora (scripts\diario.bat)
echo   [6] Instalar o actualizar tareas automaticas de Windows
echo.
echo   [0] Salir
echo.
set "OPCION="
set /p "OPCION=Elige una opcion [0-6]: "

if "%OPCION%"=="1" goto op_limpiar
if "%OPCION%"=="2" goto op_geo
if "%OPCION%"=="3" goto op_agrupar
if "%OPCION%"=="4" goto op_tests
if "%OPCION%"=="5" goto op_diario
if "%OPCION%"=="6" goto op_tareas
if "%OPCION%"=="0" goto salir

echo.
echo Opcion no valida: %OPCION%
timeout /t 2 >nul
goto menu

:op_limpiar
cls
echo ========================================================================
echo  [1] Limpiar ofertas antiguas, purgar caches y compactar SQLite
echo ========================================================================
echo  - Archiva ofertas caducadas o de mas de 14 dias (0 EUR LLM).
echo  - Purga cache_paginas y cache_robots caducadas segun fuentes.yaml.
echo  - Ejecuta VACUUM para devolver el espacio libre al disco.
echo  - NO borra historial de evaluaciones, empresas ni candidaturas.
echo.
if exist "data\agente.sqlite" (
    for %%A in ("data\agente.sqlite") do echo  Tamano ANTES: %%~zA bytes
    echo.
)
"%PYTHON%" -m opus_auspex limpiar --purgar-cache --compactar
set "CODIGO=%ERRORLEVEL%"
if exist "data\agente.sqlite" (
    echo.
    for %%A in ("data\agente.sqlite") do echo  Tamano DESPUES: %%~zA bytes
)
echo.
if "%CODIGO%"=="0" (
    echo [OK] Limpieza y compactacion completadas.
) else (
    echo [ERROR] La limpieza termino con codigo %CODIGO%.
)
echo.
pause
goto menu

:op_geo
cls
echo ========================================================================
echo  [2] Geolocalizar empresas pendientes (0 EUR LLM)
echo ========================================================================
echo  - Busca empresas evaluadas sin coordenadas (prioriza banda Reserva).
echo  - Consulta Nominatim + OSRM respetando 1 peticion por segundo.
echo  - Coste LLM: 0 EUR. Omite ofertas remotas, extranjeras y genericas.
echo  - Puedes cerrar y volver a lanzarlo: lo guardado se cachea.
echo.
set "LIMITE="
set /p "LIMITE=Cuantas empresas procesar en esta tanda (Enter = 25): "
if "%LIMITE%"=="" set "LIMITE=25"
echo.
echo Ejecutando: opus_auspex geo --limite %LIMITE%
echo.
"%PYTHON%" -m opus_auspex geo --limite %LIMITE%
set "CODIGO=%ERRORLEVEL%"
echo.
if "%CODIGO%"=="0" (
    echo [OK] Geolocalizacion completada.
) else (
    echo [ERROR] El proceso termino con codigo %CODIGO%.
)
echo.
pause
goto menu

:op_agrupar
cls
echo ========================================================================
echo  [3] Vista previa de duplicados y familias de marca (solo lectura)
echo ========================================================================
echo  - Detecta variantes geograficas, legales y duplicados por dominio web.
echo  - Modo SOLO LECTURA: NO modifica la base de datos.
echo  - Para aplicar los cambios desde consola:
echo      .venv\Scripts\python.exe -m opus_auspex agrupar --aplicar
echo.
"%PYTHON%" -m opus_auspex agrupar
set "CODIGO=%ERRORLEVEL%"
echo.
if "%CODIGO%"=="0" (
    echo [OK] Vista previa generada. No se ha modificado nada.
) else (
    echo [ERROR] El comando termino con codigo %CODIGO%.
)
echo.
pause
goto menu

:op_tests
cls
echo ========================================================================
echo  [4] Verificar Golden Benchmark y tests clave
echo ========================================================================
echo.
echo [1/2] Golden Benchmark...
"%PYTHON%" evals\golden_benchmark.py
if not "%ERRORLEVEL%"=="0" (
    echo.
    echo [ERROR] Golden Benchmark fallo.
    pause
    goto menu
)
echo.
echo [2/2] Tests clave...
"%PYTHON%" -m pytest -q tests\test_seguridad_y_cache.py tests\test_geo_batch.py tests\test_comparar.py tests\test_web.py tests\test_candidaturas_crm.py tests\test_fuentes_tecnoempleo.py tests\test_limpieza.py
set "CODIGO=%ERRORLEVEL%"
echo.
if "%CODIGO%"=="0" (
    echo [OK] Todas las comprobaciones han pasado.
) else (
    echo [ERROR] Algun test ha fallado (codigo %CODIGO%).
)
echo.
pause
goto menu

:op_diario
cls
echo ========================================================================
echo  [5] Ejecutar pasada diaria ahora (scripts\diario.bat)
echo ========================================================================
echo  Los detalles se guardan en data\registro\diario.log
echo.
if not exist "scripts\diario.bat" (
    echo [ERROR] No se encontro scripts\diario.bat.
    pause
    goto menu
)
call "scripts\diario.bat"
set "CODIGO=%ERRORLEVEL%"
echo.
if "%CODIGO%"=="0" (
    echo [OK] Pasada diaria completada. Revisa data\registro\diario.log si quieres el detalle.
) else (
    echo [AVISO] La pasada diaria termino con codigo %CODIGO%. Revisa data\registro\diario.log.
)
echo.
pause
goto menu

:op_tareas
cls
echo ========================================================================
echo  [6] Instalar o actualizar tareas automaticas de Windows
echo ========================================================================
echo.
if not exist "scripts\instalar-tarea.bat" (
    echo [ERROR] No se encontro scripts\instalar-tarea.bat.
    pause
    goto menu
)
call "scripts\instalar-tarea.bat"
goto menu

:salir
endlocal
exit /b 0
