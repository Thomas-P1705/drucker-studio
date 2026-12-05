#!/bin/bash
# Erstellt „Drucker Studio.app“ im Programme-Ordner (einmalig ausführen,
# und nach jedem Update erneut). Danach startet das Programm wie jede andere Mac-App.
cd "$(dirname "$0")"

APP_NAME="Drucker Studio"
VERSION=$(grep -m1 '^APP_VERSION = ' drucker_studio.py | cut -d'"' -f2)
SUPPORT="$HOME/Library/Application Support/Drucker Studio"
ENV="$SUPPORT/venv"
CHECK="import fichero, qrcode, bleak, PIL, customtkinter, openpyxl"

pause_exit() { echo; read -n1 -p "Taste drücken zum Schließen …"; exit "${1:-1}"; }

echo "=== $APP_NAME $VERSION – App erstellen ==="
echo

# 1) Python prüfen
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3 fehlt. Bitte von https://www.python.org/downloads/ installieren."
  pause_exit
fi
if ! python3 -c "import tkinter" 2>/dev/null; then
  echo "Deinem Python fehlt Tkinter (für das Fenster)."
  echo "Lösung: Python von python.org installieren, oder mit Homebrew:  brew install python-tk"
  pause_exit
fi

# 2) Programmumgebung (bleibt auch bei Updates erhalten)
mkdir -p "$SUPPORT"
if [ ! -x "$ENV/bin/python" ]; then
  echo "Richte Programmumgebung ein …"
  python3 -m venv "$ENV" || { echo "venv fehlgeschlagen."; pause_exit; }
fi
if ! "$ENV/bin/python" -c "$CHECK" 2>/dev/null; then
  echo "Installiere Pakete (ca. 1 Minute) …"
  "$ENV/bin/python" -m pip install --upgrade pip -q
  if ! "$ENV/bin/python" -m pip install -r requirements.txt; then
    echo "Zweiter Versuch über git …"
    "$ENV/bin/python" -m pip install "pillow>=10.1" "customtkinter>=5.2" "qrcode>=7.4" "openpyxl>=3.1" "bleak>=0.22" numpy \
      "git+https://github.com/0xMH/fichero-printer@f945a87c43240c0c8689d1cce53772f8a20073a3"
  fi
  if ! "$ENV/bin/python" -c "$CHECK"; then
    echo "Installation fehlgeschlagen. Bitte die Meldungen oben an Claude schicken."
    pause_exit
  fi
fi
# USB-Unterstützung für den Phomemo M110 (optional – Fehler stoppen nichts)
if ! "$ENV/bin/python" -c "import usb, libusb_package" 2>/dev/null; then
  echo "Installiere USB-Unterstützung (Phomemo M110) …"
  "$ENV/bin/python" -m pip install -q pyusb libusb-package \
    || echo "Hinweis: USB-Unterstützung konnte nicht installiert werden – M110 per USB nicht verfügbar."
fi
echo "Programmumgebung ist bereit."

# 3) App-Paket bauen
DEST="/Applications"
[ -w "$DEST" ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; }
APP="$DEST/$APP_NAME.app"
echo "Erstelle $APP …"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app"
cp drucker_studio.py olympia_p22.py niimbot_b1.py phomemo_m110_usb.py logo.png "$APP/Contents/Resources/app/"
cp Beispiel_Kabel.xlsx LIESMICH.txt "$APP/Contents/Resources/app/" 2>/dev/null
cp DruckerStudio.icns "$APP/Contents/Resources/"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>$APP_NAME</string>
  <key>CFBundleIdentifier</key><string>de.thomaspaustian.druckerstudio</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleExecutable</key><string>DruckerStudio</string>
  <key>CFBundleIconFile</key><string>DruckerStudio</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>LSMinimumSystemVersion</key><string>10.15</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSHumanReadableCopyright</key><string>© Thomas Paustian</string>
  <key>NSBluetoothAlwaysUsageDescription</key><string>Drucker Studio verbindet sich per Bluetooth mit deinen Etikettendruckern.</string>
  <key>NSBluetoothPeripheralUsageDescription</key><string>Drucker Studio verbindet sich per Bluetooth mit deinen Etikettendruckern.</string>
</dict>
</plist>
PLIST

cat > "$APP/Contents/MacOS/DruckerStudio" <<'LAUNCHER'
#!/bin/bash
# Startet Drucker Studio mit der eigenen Programmumgebung.
ENV="$HOME/Library/Application Support/Drucker Studio/venv"
DIR="$(cd "$(dirname "$0")/../Resources/app" && pwd)"
LOG="$HOME/Library/Logs/Drucker Studio.log"
if [ ! -x "$ENV/bin/python" ] || ! "$ENV/bin/python" -c "import fichero, qrcode, bleak, PIL, customtkinter, openpyxl" 2>/dev/null; then
  osascript -e 'display alert "Drucker Studio" message "Die Programmumgebung fehlt oder ist unvollständig. Bitte „App erstellen.command“ im Programmordner noch einmal ausführen."'
  exit 1
fi
mkdir -p "$(dirname "$LOG")"
cd "$DIR"
echo "--- Start $(date) ---" >> "$LOG"
exec "$ENV/bin/python" drucker_studio.py >> "$LOG" 2>&1
LAUNCHER
chmod +x "$APP/Contents/MacOS/DruckerStudio"

# Finder/Launchpad über das neue Symbol informieren
touch "$APP"
LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
[ -x "$LSREG" ] && "$LSREG" -f "$APP" >/dev/null 2>&1

echo
echo "Fertig! „$APP_NAME“ liegt jetzt in: $DEST"
echo "Tipp: Aus dem Programme-Ordner ins Dock ziehen."
open -R "$APP" 2>/dev/null
read -n1 -p "App jetzt starten? (j/n) " ans; echo
[ "$ans" = "j" ] || [ "$ans" = "J" ] && open "$APP"
exit 0
