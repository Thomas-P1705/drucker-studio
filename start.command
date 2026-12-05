#!/bin/bash
cd "$(dirname "$0")"
# Prüft Python, installiert bei Bedarf die Umgebung und startet das Programm.
ENV="$HOME/Library/Application Support/Drucker Studio/venv"
if [ ! -x "$ENV/bin/python" ]; then
  echo "Richte Programmumgebung ein …"
  python3 -m venv "$ENV" || { echo "venv fehlgeschlagen."; read -n1; exit 1; }
  "$ENV/bin/python" -m pip install --upgrade pip -q
  "$ENV/bin/python" -m pip install -r requirements.txt || {
    echo "Installation fehlgeschlagen."; read -n1; exit 1; }
fi
exec "$ENV/bin/python" drucker_studio.py
