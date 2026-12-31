@echo off
setlocal
cd /d "%~dp0\.."

echo ============================================
echo   Starting PocketMouse Windows Laptop Agent
echo ============================================

python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python is not installed or not in PATH.
    pause
    exit /b 1
)

python -c "import simple_websocket, pyautogui, qrcode" >nul 2>&1
if errorlevel 1 (
    echo Installing required Python packages...
    python -m pip install -r backend\requirements.txt
)

python -m backend.laptop_agent %*
pause
