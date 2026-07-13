@echo off
REM 自动安装依赖并启动 MCP Server

REM 检测 Python 路径
where python >nul 2>&1
if %errorlevel% neq 0 (
    echo Python not found
    exit /b 1
)

REM 自动安装依赖
pip install mcp pandas requests pydantic matplotlib mplfinance --quiet 2>nul

REM 启动服务
python D:\code\stock\ashare_mcp\server.py
