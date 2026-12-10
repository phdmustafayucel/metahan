@echo off
REM Construit MetaHAN.exe (Windows). Il faut Python 3.10 ou plus recent.
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python make_licenses.py
python -m PyInstaller --noconfirm --clean metahan.spec
python -m PyInstaller --noconfirm metahan_setup.spec
echo.
echo Termine : dist\MetaHAN_Setup.exe (installateur, a distribuer) et dist\MetaHAN.exe (sans installation)
pause
