@echo off
rem Drag Quest side-by-side videos that already have their sound (for example the
rem *-game-audio.mkv files) onto this file: writes a VR180 copy for YouTube next to each one.
rem No headset needed. See tools\quest_video_audio.py (--vr180-only).
setlocal
cd /d "%~dp0"
if "%~1"=="" (
    echo Drag one or more side-by-side videos onto this file.
    pause
    exit /b 1
)
"runtime\python\python.exe" tools\quest_video_audio.py --vr180-only %*
echo.
pause
