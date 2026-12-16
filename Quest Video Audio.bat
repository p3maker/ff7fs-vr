@echo off
rem Drag Quest video recordings onto this file: puts the game audio saved on the headset
rem (settings.ini [VR] record_game_audio = true) back into them. See tools\quest_video_audio.py.
setlocal
cd /d "%~dp0"
if "%~1"=="" (
    echo Drag one or more Quest video recordings onto this file.
    echo The headset must be connected over USB.
    pause
    exit /b 1
)
"runtime\python\python.exe" tools\quest_video_audio.py %*
echo.
pause
