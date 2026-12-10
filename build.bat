@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist .venv (
    python -m venv .venv || goto :err
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements-build.txt || goto :err

pyinstaller --noconfirm --clean --onefile --windowed --name QuickDraws --icon icon.ico --add-data "icon.ico;." --add-data "icon.png;." main.py || goto :err

echo.
echo Готово: dist\QuickDraws.exe
pause
exit /b 0

:err
echo Ошибка сборки.
pause
exit /b 1
