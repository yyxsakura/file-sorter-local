@echo off
chcp 65001 >nul
title 智能文件归档系统

echo ================================================
echo   智能文件归档系统 - 安装依赖中，请稍候...
echo ================================================
echo.

:: 检查 Python 是否安装
python --version >nul 2>&1
if errorlevel 1 (
    echo [错误] 未找到 Python，请先安装 Python 3.11+
    echo 下载地址: https://www.python.org/downloads/
    pause
    exit /b 1
)

:: 安装依赖
echo 正在安装依赖（首次运行需要几分钟）...
pip install flask requests pymupdf Pillow -q

echo.
echo ================================================
echo   依赖安装完成！正在启动服务...
echo ================================================
echo.

:: 启动服务
python app.py

pause
