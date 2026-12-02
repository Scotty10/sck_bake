@echo off
rem SCK bake (see README.md). Double-click for the menu, or run a command, e.g.
rem   sck_bake.bat bake weapon_rifle
rem   sck_bake.bat help
setlocal EnableExtensions
set "HERE=%~dp0"
set "BLENDER="

rem 1. "blender =" in sck_bake.local.ini or sck_bake.ini
for %%f in ("%HERE%sck_bake.local.ini" "%HERE%sck_bake.ini") do (
	if not defined BLENDER if exist %%f (
		for /f "usebackq tokens=1,* delims==" %%a in (`findstr /r /i /c:"^ *blender *=" %%f`) do set "BLENDER=%%b"
	)
)
if defined BLENDER for /f "tokens=* delims= " %%x in ("%BLENDER%") do set "BLENDER=%%x"
if defined BLENDER if not exist "%BLENDER%" (
	echo The blender path in the settings doesn't exist: "%BLENDER%". Looking for Blender instead.
	set "BLENDER="
)

rem 2. The program .blend files open with
if not defined BLENDER for /f "tokens=2 delims==" %%a in ('ftype blendfile 2^>nul') do call :from_open_command %%a

rem 3. The usual install folders (newest version first)
if not defined BLENDER call :search "%ProgramFiles%\Blender Foundation"
if not defined BLENDER call :search "%LOCALAPPDATA%\Programs\Blender Foundation"
if not defined BLENDER call :search "%ProgramFiles%\Steam\steamapps\common\Blender"

if not defined BLENDER (
	echo Blender wasn't found. Install Blender, or put its path in sck_bake.local.ini:
	echo   [paths]
	echo   blender = C:\path\to\blender.exe
	pause
	exit /b 1
)

rem The tool runs on the Python that comes with Blender; Blender itself only does the baking.
set "PYTHON="
for %%b in ("%BLENDER%") do set "BLENDER_DIR=%%~dpb"
for /f "delims=" %%d in ('dir /b /ad /o-n "%BLENDER_DIR%" 2^>nul') do (
	if not defined PYTHON if exist "%BLENDER_DIR%%%d\python\bin\python.exe" set "PYTHON=%BLENDER_DIR%%%d\python\bin\python.exe"
)
if not defined PYTHON (
	echo Blender's Python wasn't found next to "%BLENDER%".
	pause
	exit /b 1
)
set "SCK_BAKE_BLENDER=%BLENDER%"
if "%~1"=="" (
	"%PYTHON%" -I "%HERE%sck_bake.py" menu
	pause
	exit /b
)
"%PYTHON%" -I "%HERE%sck_bake.py" %*
exit /b %errorlevel%

:from_open_command
if exist "%~dp1blender.exe" set "BLENDER=%~dp1blender.exe"
exit /b

:search
if not exist "%~1" exit /b
for /f "delims=" %%b in ('dir /b /s /o-n "%~1\blender.exe" 2^>nul') do if not defined BLENDER set "BLENDER=%%b"
exit /b
