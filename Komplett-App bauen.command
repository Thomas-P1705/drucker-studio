#!/bin/bash
# Baut eine EIGENSTÄNDIGE „Drucker Studio.app“: Python und alle Pakete sind enthalten.
# Die fertige App braucht kein Python, kein Terminal und keinen Programmordner mehr
# und kann auf andere Macs (gleicher Prozessor-Typ) kopiert werden.
cd "$(dirname "$0")"
SRC="$(pwd)"

APP_NAME="Drucker Studio"
VERSION=$(grep -m1 '^APP_VERSION = ' drucker_studio.py | cut -d'"' -f2)
BUILD="$HOME/Library/Application Support/Drucker Studio/build"
ENV="$BUILD/venv"
LOG="$BUILD/build.log"
CHECK="import fichero, qrcode, bleak, PIL, customtkinter, openpyxl, PyInstaller"

pause_exit() { echo; read -n1 -p "Taste drücken zum Schließen …"; exit "${1:-1}"; }

echo "=== $APP_NAME $VERSION – eigenständige App bauen ==="
echo "(dauert beim ersten Mal 3–5 Minuten)"
echo

# 1) Python prüfen (wird nur zum BAUEN gebraucht, nicht zum Benutzen)
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 fehlt. Bitte von https://www.python.org/downloads/ installieren."
  pause_exit
fi
if ! python3 -c "import tkinter" 2>/dev/null; then
  echo "Deinem Python fehlt Tkinter. Bitte Python von python.org installieren."
  pause_exit
fi

# 2) Bau-Umgebung
mkdir -p "$BUILD"
if [ ! -x "$ENV/bin/python" ]; then
  echo "Richte Bau-Umgebung ein …"
  python3 -m venv "$ENV" || { echo "venv fehlgeschlagen."; pause_exit; }
fi
if ! "$ENV/bin/python" -c "$CHECK" 2>/dev/null; then
  echo "Installiere Pakete und PyInstaller …"
  "$ENV/bin/python" -m pip install --upgrade pip -q
  if ! "$ENV/bin/python" -m pip install -r requirements.txt pyinstaller; then
    echo "Zweiter Versuch über git …"
    "$ENV/bin/python" -m pip install "pillow>=10.1" "customtkinter>=5.2" "qrcode>=7.4" "openpyxl>=3.1" "bleak>=0.22" numpy pyinstaller \
      "git+https://github.com/0xMH/fichero-printer@f945a87c43240c0c8689d1cce53772f8a20073a3"
  fi
  if ! "$ENV/bin/python" -c "$CHECK"; then
    echo "Installation fehlgeschlagen. Bitte die Meldungen oben an Claude schicken."
    pause_exit
  fi
fi
"$ENV/bin/python" -c "import usb, libusb_package" 2>/dev/null \
  || "$ENV/bin/python" -m pip install -q pyusb libusb-package \
  || echo "Hinweis: USB-Unterstützung (M110 direkt per USB) wird nicht eingebaut."
USB_OPTS=()
"$ENV/bin/python" -c "import usb, libusb_package" 2>/dev/null \
  && USB_OPTS=(--collect-all libusb_package --collect-submodules usb)

# 3) Bauen
WORK="$BUILD/work"
rm -rf "$WORK"; mkdir -p "$WORK"
cp drucker_studio.py olympia_p22.py niimbot_b1.py phomemo_m110_usb.py logo.png DruckerStudio.icns "$WORK/"
cp Beispiel_Kabel.xlsx LIESMICH.txt "$WORK/" 2>/dev/null
cd "$WORK"
echo "Baue die App … (Protokoll: $LOG)"
if ! "$ENV/bin/pyinstaller" --noconfirm --clean --windowed \
      --name "$APP_NAME" \
      --icon DruckerStudio.icns \
      --osx-bundle-identifier de.thomaspaustian.druckerstudio \
      --add-data "logo.png:." \
      --add-data "Beispiel_Kabel.xlsx:." \
      --add-data "LIESMICH.txt:." \
      --hidden-import olympia_p22 --hidden-import niimbot_b1 --hidden-import phomemo_m110_usb \
      --hidden-import PIL._tkinter_finder --hidden-import PIL.ImageTk \
      --hidden-import objc --hidden-import Foundation --hidden-import CoreBluetooth --hidden-import libdispatch \
      --collect-all customtkinter \
      --collect-submodules bleak \
      --collect-submodules fichero \
      "${USB_OPTS[@]}" \
      drucker_studio.py > "$LOG" 2>&1; then
  echo
  echo "Bauen fehlgeschlagen. Letzte Zeilen des Protokolls:"
  tail -25 "$LOG"
  echo
  echo "Bitte diese Zeilen an Claude schicken."
  pause_exit
fi

APP="$WORK/dist/$APP_NAME.app"
PLIST="$APP/Contents/Info.plist"
BT="Drucker Studio verbindet sich per Bluetooth mit deinen Etikettendruckern."
plutil -replace CFBundleShortVersionString -string "$VERSION" "$PLIST"
plutil -replace CFBundleVersion -string "$VERSION" "$PLIST"
plutil -replace CFBundleDisplayName -string "$APP_NAME" "$PLIST"
plutil -replace NSHumanReadableCopyright -string "© Thomas Paustian" "$PLIST"
plutil -replace NSBluetoothAlwaysUsageDescription -string "$BT" "$PLIST"
plutil -replace NSBluetoothPeripheralUsageDescription -string "$BT" "$PLIST"
plutil -replace NSHighResolutionCapable -bool true "$PLIST"
# nach der Info.plist-Änderung neu (ad hoc) signieren, sonst startet die App auf Apple-Chips nicht
codesign --force --deep --sign - "$APP" >> "$LOG" 2>&1 || echo "Hinweis: Signieren fehlgeschlagen (siehe Protokoll)."

# 4) In den Programme-Ordner legen (ersetzt auch die alte „App erstellen“-Version)
DEST="/Applications"
[ -w "$DEST" ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; }
rm -rf "$DEST/$APP_NAME.app"
ditto "$APP" "$DEST/$APP_NAME.app"

# 5) Weitergabe-Datei für andere Macs
ARCH=$(uname -m)
SHARE="$SRC/$APP_NAME $VERSION (Mac $ARCH).zip"
rm -f "$SHARE"
ditto -c -k --keepParent "$APP" "$SHARE"
SIZE=$(du -sh "$DEST/$APP_NAME.app" | cut -f1)

echo
echo "Fertig! Eigenständige App ($SIZE): $DEST/$APP_NAME.app"
echo "Zum Weitergeben: $SHARE"
echo "(läuft auf Macs mit gleichem Prozessor: $ARCH)"
open -R "$DEST/$APP_NAME.app" 2>/dev/null
read -n1 -p "App jetzt starten? (j/n) " ans; echo
[ "$ans" = "j" ] || [ "$ans" = "J" ] && open "$DEST/$APP_NAME.app"
exit 0
