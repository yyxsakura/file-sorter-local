@echo off
chcp 65001 > nul
title Smart File Archiver

echo ================================================
echo   Smart File Archiver - Installing...
echo ================================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found!
    echo Please install Python from: https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during install!
    pause
    exit /b 1
)

echo Installing dependencies (first run only, takes 1-3 mins)...
pip install flask requests pymupdf Pillow -q --no-warn-script-location

echo.
echo ================================================
echo   Done! Starting server...
echo ================================================
echo.

python app.py

pause
