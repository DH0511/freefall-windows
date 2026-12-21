@echo off
rem Freefall (the Start menu entry), local self-build: start the bundled brain
rem in its own window unless one already answers, then ask how Freefall may
rem act and run tasks with the Windows client. Desktop and one-app modes click
rem and type for real after the terminal consent prompt is accepted.
rem No program of its own: cmd.exe runs this, and the brain runs through
rem freefall-brain.cmd (python.exe -I -B).
setlocal EnableExtensions DisableDelayedExpansion
title Freefall
set "HERE=%~dp0"
set "CLIENT=%HERE%bin\freefall-windows.exe"

echo Freefall - local self-build with real Windows actions.
echo Desktop and one-app modes click and type after you accept the recipients.
echo Guide and dry-run modes never click or type.
echo.

rem Is a brain answering? --fake: fake backends, so the check installs no
rem input hooks and captures nothing from the screen; without --text it only
rem connects, and exits 0 when the brain answers and 1 when none does. Any
rem other code (2, 4 and up, or negative when Windows cannot load or stops the
rem client) means the client itself failed: stop and say so, never "ready".
rem An ERRORLEVEL variable in the environment would hide the real code.
set "ERRORLEVEL="
rem The owner token of the brain this launcher starts (below). One left in
rem the environment from elsewhere would make the client refuse every brain.
set "FREEFALL_OWNER_TOKEN="
set "FREEFALL_OWNER_BRAIN="
if not exist "%CLIENT%" goto no_client
"%CLIENT%" --fake >nul 2>&1
set "CODE=%errorlevel%"
if "%CODE%"=="0" goto ready
rem 3: another Freefall's brain answers and serves only the Freefall that
rem started it. A second brain could not get the port: say so instead.
if "%CODE%"=="3" goto other_freefall
if not "%CODE%"=="1" goto client_failed
rem No brain answers.  Modes 4/6/7/8/9 run in-process Python and never use
rem this Rust brain, so ask the mode first and start the brain only if the
rem chosen mode really needs the client (see :ensure_brain below).
goto choose_mode

:ensure_brain
rem A brain that already answers needs none of these files or a new token.
set "MISSING=%HERE%freefall-brain.cmd"
if not exist "%MISSING%" goto missing
set "MISSING=%HERE%brain\python\python.exe"
if not exist "%MISSING%" goto missing
rem A fresh 32-byte owner token for the brain started here. The brain reads
rem it once (FREEFALL_OWNER_TOKEN) and every client run below proves it holds
rem the same token and checks the brain's answer before anything is sent, so
rem a program that only holds the port gets nothing (same handshake as the
rem Mac app). The check below waits for that proof, not for any reply.
for /f "delims=" %%t in ('call "%MISSING%" -I -B -c "import secrets; print(secrets.token_hex(32))"') do set "FREEFALL_OWNER_TOKEN=%%t"
if not defined FREEFALL_OWNER_TOKEN goto no_token
set "FREEFALL_OWNER_BRAIN=ws://127.0.0.1:8765/v1/session"
echo Starting the Freefall brain in its own window...
rem --only-named-hosted: a key in the environment alone never picks a hosted
rem safety checker or speech-to-text (as the client's own brain start).
start "Freefall brain" /min "%HERE%freefall-brain.cmd" --only-named-hosted
for /l %%i in (1,1,60) do (
  timeout /t 1 /nobreak >nul
  "%CLIENT%" --fake >nul 2>&1 && goto brain_started
)
echo The brain did not answer within a minute. Open the "Freefall brain"
echo window on the taskbar to see why.
pause
exit /b 1

:brain_started
set "BRAIN_STARTED=1"
goto ready

:other_freefall
echo Freefall is already running: its brain serves only the Freefall that
echo started it. Close the "Freefall brain" window on the taskbar (and the
echo other Freefall window), then start Freefall again.
goto stop

:no_token
echo Freefall cannot start its brain: the bundled Python made no owner token:
echo   "%MISSING%"
echo Reinstall Freefall to put it back.
goto stop

:no_client
echo Freefall cannot start: the Windows client is missing:
echo   "%CLIENT%"
echo Reinstall Freefall to put it back.
goto stop

:client_failed
echo Freefall cannot start: the Windows client exited with code %CODE%:
echo   "%CLIENT%"
echo Run that file in a terminal to see the error, or reinstall Freefall.
goto stop

:missing
echo Freefall cannot start its brain: this file is missing:
echo   "%MISSING%"
echo Reinstall Freefall to put it back.
goto stop

:stop
pause
exit /b 1

:ready
echo Freefall is ready. Esc twice stops a task.
echo The brain keeps running in its own window; close that window to stop it.
echo.
if defined BRAIN_STARTED goto after_ready_chosen

:choose_mode
set "MODE="
set "CHOICE="
set "APP="
echo Choose how Freefall may act for this window:
echo   1 - Desktop: click and type anywhere on this computer - drive mode
echo   2 - One app, in front: click and type only in this app - drive mode
echo   3 - One app, in background: act inside this app without moving the pointer - background mode
echo   4 - Guide with annotations: show where it would act, never click or type
echo   5 - Dry run: plan only, never click or type
echo   6 - Voice session: speak a request, then interrupt or redirect it by voice - drive mode
echo   7 - Desktop with accessibility: read controls in the foreground app, then click and type - drive mode
echo   8 - Research: search the web with Chrome and print a cited summary - no desktop actions
echo   9 - Live voice conversation: continuous voice and screen, redirect it by speaking - Qwen realtime
set /p "CHOICE=Mode 1-9 [Enter = 7 accessible Desktop]: "
if not defined CHOICE set "CHOICE=7"
if "%CHOICE%"=="1" set "MODE=drive"
if "%CHOICE%"=="2" (
  set "MODE=drive"
  set "APP=1"
)
if "%CHOICE%"=="3" (
  set "MODE=background"
  set "APP=1"
)
if "%CHOICE%"=="4" goto guide_mode
if "%CHOICE%"=="5" set "MODE=dry-run"
if "%CHOICE%"=="6" goto voice_mode
if "%CHOICE%"=="7" goto access_mode
if "%CHOICE%"=="8" goto research_mode
if "%CHOICE%"=="9" goto live_mode
if not defined MODE goto mode_unknown
if "%CODE%"=="1" goto ensure_brain
:after_ready_chosen
if not defined APP goto task_setup

:choose_app
set "APP="
set /p "APP=App executable name, for example notepad: "
if not defined APP goto choose_app
rem App names contain no quotes; dropping them keeps the value one argument.
set "APP=%APP:"=%"
if not defined APP goto choose_app

:task_setup
set "SECONDS="
set /p "SECONDS=Time limit in seconds [Enter = 180]: "
if not defined SECONDS set "SECONDS=180"
echo.

:ask
set "TASK="
set /p "TASK=What should Freefall do? "
if not defined TASK goto ask
rem These labels are not parenthesised blocks, so percent expansion happens
rem after set /p and delayed expansion stays off.  That preserves literal !
rem in the task, while quotes are dropped so it stays one argument.
set "TASK=%TASK:"=%"
call :front_app
if defined APP goto run_private
"%CLIENT%" --mode %MODE% --seconds %SECONDS% --text "%TASK%"
goto after_run
:run_private
"%CLIENT%" --mode %MODE% --private "%APP%" --seconds %SECONDS% --text "%TASK%"
:after_run
set "LAST=%errorlevel%"
echo.
if not "%LAST%"=="0" echo That run ended with exit code %LAST%.
echo Close this window and start Freefall again to change mode.
echo.
goto ask

:mode_unknown
echo Please type 1, 2, 3, 4, 5, 6, 7, 8 or 9.
echo.
goto choose_mode

:access_mode
echo.
echo Accessible desktop: reads buttons and fields in the foreground window with Windows UI Automation.
echo Type "live" at the next prompt to allow real mouse and keyboard actions.
echo Press Esc twice to stop a running task. It asks for the next task afterwards.
echo Close this window to leave this mode.
echo.
set "ACCESS_PY=%HERE%brain\python\python.exe"
if not exist "%ACCESS_PY%" goto access_missing
:access_ask
set "TASK="
set /p "TASK=What should Freefall do? "
if not defined TASK goto access_ask
set "TASK=%TASK:"=%"
"%ACCESS_PY%" -I -B -m freefall.cli run --live --tray --max-turns 12 --runs-dir "%USERPROFILE%\.freefall\runs" --text "%TASK%"
set "LAST=%errorlevel%"
echo.
if not "%LAST%"=="0" echo That run ended with exit code %LAST%.
echo.
goto access_mode

:access_missing
echo Accessible desktop mode needs the bundled Python, but it is missing:
echo   "%ACCESS_PY%"
echo Reinstall Freefall to put it back.
goto stop

:guide_mode
echo.
echo Guide with annotations: reads the foreground window and draws boxes, arrows, steps or labels
echo on screen to teach you. It never clicks or types.
echo It asks for the next question afterwards. Close this window to leave this mode.
echo.
set "GUIDE_PY=%HERE%brain\python\python.exe"
if not exist "%GUIDE_PY%" goto guide_missing
:guide_ask
set "TASK="
set /p "TASK=What should Freefall teach you? "
if not defined TASK goto guide_ask
set "TASK=%TASK:"=%"
"%GUIDE_PY%" -I -B -m freefall.cli run --guide --tray --max-turns 8 --runs-dir "%USERPROFILE%\.freefall\runs" --text "%TASK%"
set "LAST=%errorlevel%"
echo.
if not "%LAST%"=="0" echo That guide run ended with exit code %LAST%.
echo.
goto guide_mode

:guide_missing
echo Guide mode needs the bundled Python, but it is missing:
echo   "%GUIDE_PY%"
echo Reinstall Freefall to put it back.
goto stop

:voice_mode
echo.
echo Voice session: speak a request, then keep talking while it works to redirect it.
echo Say "stop" to end the task. DeepSeek speech-to-text turns your words into text.
echo Press Esc twice to stop a running task.
echo It listens again after each task. Close this window to leave the session.
echo.
set "VOICE_PY=%HERE%brain\python\python.exe"
if not exist "%VOICE_PY%" goto voice_missing
"%VOICE_PY%" -I -B -m freefall.cli run --voice --live --yes-live --tray --max-turns 12
set "LAST=%errorlevel%"
echo.
if not "%LAST%"=="0" echo That voice run ended with exit code %LAST%.
echo.
goto voice_mode

:voice_missing
echo Voice mode needs the bundled Python, but it is missing:
echo   "%VOICE_PY%"
echo Reinstall Freefall to put it back.
goto stop

:research_mode
echo.
echo Browser research: searches with Chrome, reads the top result pages, and prints a cited summary.
echo It uses the web, not your desktop: no mouse or keyboard actions.
echo Close this window to leave research mode.
echo.
set "RESEARCH_PY=%HERE%brain\python\python.exe"
if not exist "%RESEARCH_PY%" goto research_missing
:research_ask
set "TASK="
set /p "TASK=What should Freefall research? "
if not defined TASK goto research_ask
set "TASK=%TASK:"=%"
"%RESEARCH_PY%" -I -B -m freefall.cli browse "%TASK%"
set "LAST=%errorlevel%"
echo.
if not "%LAST%"=="0" echo That research run ended with exit code %LAST%.
echo.
goto research_ask

:research_missing
echo Browser research needs the bundled Python, but it is missing:
echo   "%RESEARCH_PY%"
echo Reinstall Freefall to put it back.
goto stop

:live_mode
echo.
echo Live voice: Qwen listens continuously, watches the screen, and can click and type.
echo Speak while it works to interrupt or redirect it; press Ctrl+C to end.
echo It asks before dangerous actions. Close this window to leave Live mode.
echo.
set "LIVE_PY=%HERE%brain\python\python.exe"
if not exist "%LIVE_PY%" goto live_missing
"%LIVE_PY%" -I -B -m freefall.cli live --tray
set "LAST=%errorlevel%"
echo.
if not "%LAST%"=="0" echo That Live run ended with exit code %LAST%.
echo.
goto live_mode

:live_missing
echo Live mode needs the bundled Python, but it is missing:
echo   "%LIVE_PY%"
echo Reinstall Freefall to put it back.
goto stop

:front_app
rem One-app drive only acts while the named app is in front. Bring its main
rem window forward before the client starts so the user does not have to race
rem the model with Alt+Tab after entering a task. Failures fall through to the
rem client's own window lookup and are reported there.
if not defined APP exit /b 0
powershell.exe -NoProfile -NonInteractive -Command "$p = Get-Process -Name '%APP%' -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1; if ($p) { $w = New-Object -ComObject WScript.Shell; [void]$w.AppActivate($p.Id) }" >nul 2>&1
exit /b 0
