@echo off
setlocal
cd /d "%~dp0\.."

echo ============================================
echo   Starting PocketMouse Local Server
echo ============================================

python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python is not installed or not in PATH.
    pause
    exit /b 1
)

python -c "import flask, flask_sock, pyautogui, qrcode, cryptography" >nul 2>&1
if errorlevel 1 (
    echo Installing required Python packages...
    python -m pip install -r backend\requirements.txt
)

python -m backend.server %*
pause
