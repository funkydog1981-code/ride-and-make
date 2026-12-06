@echo off
setlocal
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" -B "%~dp0scripts\prepare_article_images.py" --stage
) else (
    python -B "%~dp0scripts\prepare_article_images.py" --stage
)
if errorlevel 1 (
    pause
    exit /b 1
)
pause
