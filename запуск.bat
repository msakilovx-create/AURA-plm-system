@echo off
chcp 65001 >nul
cd /d "%~dp0"

REM Pillow и Excel нужны по ходу работы. gmsh — только для STEP и на Python 3.14
REM часто зависает на загрузке. Его не ждём, иначе экран входа не откроется.
python -c "import PIL" >nul 2>&1
if errorlevel 1 (
  echo Установка Pillow...
  python -m pip install --disable-pip-version-check "Pillow>=10.0.0"
)
python -c "import openpyxl" >nul 2>&1
if errorlevel 1 (
  echo Установка openpyxl...
  python -m pip install --disable-pip-version-check "openpyxl>=3.1.0"
)
python -c "import ijson" >nul 2>&1
if errorlevel 1 (
  echo Установка ijson...
  python -m pip install --disable-pip-version-check "ijson>=3.3.0"
)

where pythonw >nul 2>&1
if %errorlevel%==0 (
  start "" pythonw aura_plm.py
  exit /b 0
)
python aura_plm.py
if errorlevel 1 pause
