#!/bin/bash
# Construit MetaHAN.app (macOS). Il faut Python 3.10 ou plus recent.
set -e
cd "$(dirname "$0")"
python3 -m venv .venv && source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt pyobjc
python -m PyInstaller --noconfirm --clean metahan.spec
cd dist && ditto -c -k --keepParent MetaHAN.app MetaHAN-mac.zip
echo "Termine : dist/MetaHAN.app (et dist/MetaHAN-mac.zip)"
