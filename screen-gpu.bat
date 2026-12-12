@echo off
rem Chooses which graphics card draws the iPad's virtual screen.
rem   screen-gpu.bat          the Intel GPU (use this when the laptop screen and
rem                           monitors fill the NVIDIA card)
rem   screen-gpu.bat nvidia   the NVIDIA GPU
rem   screen-gpu.bat auto     the driver's own choice
rem   screen-gpu.bat show     just show the cards and the current choice
rem Then restart iPad Display (or start.bat) so it captures and encodes there too.
title iPad Display - which GPU draws the iPad's screen
cd /d "%~dp0"
set "CHOICE=%~1"
if "%CHOICE%"=="" set "CHOICE=intel"

net session >nul 2>nul
if not errorlevel 1 goto admin
if /i "%CHOICE%"=="show" goto admin
echo Asking Windows for admin rights...
powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%CHOICE%' -Verb RunAs"
exit /b

:admin
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0vdd-gpu.ps1" -Gpu %CHOICE%
if errorlevel 1 ( echo. & echo That didn't work ^(see above^). Send me that message. & pause & exit /b 1 )
echo.
if /i not "%CHOICE%"=="show" echo Now restart iPad Display so it captures and encodes on that card too.
pause
