@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================================
echo    Telegram Roleplay Mini App - запуск в один клик
echo    (бот + веб-сервер в одном процессе)
echo ============================================================

where python >nul 2>nul
if %errorlevel% neq 0 (
    echo [ОШИБКА] Python не найден. Установи Python 3.11+ с python.org
    echo           при установке отметь галочку "Add Python to PATH".
    pause
    exit /b 1
)

if not exist "TOKEN.txt" (
    echo [ОШИБКА] Файл TOKEN.txt не найден (он должен идти в комплекте проекта).
    pause
    exit /b 1
)

findstr /B "BOT_TOKEN=сюда" "TOKEN.txt" >nul 2>nul
if %errorlevel% equ 0 (
    echo.
    echo [!] Откроется Блокнот: впиши BOT_TOKEN и OPENROUTER_API_KEY
    echo     в TOKEN.txt, сохрани файл и закрой его. Запуск продолжится.
    notepad "TOKEN.txt"
)

if not exist "venv\" (
    echo Создаю виртуальное окружение venv...
    python -m venv venv
)

call "venv\Scripts\activate.bat"

echo Обновляю pip и зависимости...
python -m pip install --upgrade pip --quiet
pip install -r requirements.txt --quiet

echo.
echo Запускаю бот + Mini App на http://localhost:8080
echo Остановка: Ctrl+C
echo.
python main.py
pause
