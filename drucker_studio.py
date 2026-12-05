#!/usr/bin/env python3
"""
Drucker Studio 3.2.1 – Etiketten gestalten und drucken (früher „Fichero Studio“).

Text, QR-Code und Bild auf einem Etikett, mit Live-Vorschau.
Kabel-Fahnenetiketten und Stapeldruck aus Excel/CSV.
Kästchen und Kreis zum Abhaken, frei positionierbar (links/rechts + Feinjustierung).
Unterstützte Drucker: Fichero D11s (Action), Olympia P22 (Nelko P21/P22), Niimbot B1, Phomemo M110 (USB).
Die Bluetooth-Kommunikation übernimmt die Bibliothek „fichero-printer“
(https://github.com/0xMH/fichero-printer).
"""

from __future__ import annotations

import asyncio
import csv
import datetime
import io
import json
import logging
import os
import queue
import sys
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

try:
    import qrcode
except ImportError:  # QR-Codes sind optional
    qrcode = None

# ---------------------------------------------------------------------------
# Logging einrichten (für Fehlersuche)
# ---------------------------------------------------------------------------
LOG_FILE = Path.home() / "Library" / "Logs" / "Drucker Studio.log"
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(sys.stdout)
    ]
)
log = logging.getLogger("DruckerStudio")

# ---------------------------------------------------------------------------
# Druckkopf / Etikett
# ---------------------------------------------------------------------------

HEAD_PX = 96          # Druckkopf: 96 Punkte = 12 mm
WIDE_HEAD_MM = 48     # breite Drucker (Niimbot B1): 384 Punkte = 48 mm
DOTS_PER_MM = 8       # 203 dpi
MARGIN = 4            # Rand in Punkten
GAP = 6               # Abstand zwischen QR / Bild / Text

APP_NAME = "Drucker Studio"
APP_VERSION = "3.2.1"
# Jede Version trägt den Namen einer Persönlichkeit, die Berlin groß gemacht hat.
APP_CODENAME = "Reuleaux"
VERSION_NAMES = {
    "2.4": ("Schinkel", "Karl Friedrich Schinkel (1781–1841), Baumeister – Altes Museum, Schauspielhaus"),
    "2.5": ("Siemens", "Werner von Siemens (1816–1892), Erfinder und Unternehmer – Elektrostadt Berlin"),
    "2.6": ("Borsig", "August Borsig (1804–1854), Lokomotivbauer – Berlins Industrie"),
    "2.7": ("Zille", "Heinrich Zille (1858–1929), Zeichner des Berliner Milljöhs"),
    "2.8": ("Fontane", "Theodor Fontane (1819–1898), Dichter – Wanderungen durch die Mark"),
    "2.9": ("Lilienthal", "Otto Lilienthal (1848–1896), Flugpionier aus Lichterfelde"),
    "3.0": ("Humboldt", "Alexander von Humboldt (1769–1859), Naturforscher"),
    "3.1": ("Hertz", "Heinrich Hertz (1857–1894), Physiker – entdeckte die elektromagnetischen Wellen (Grundlage für Bluetooth und WLAN)"),
    "3.2": ("Reuleaux", "Franz Reuleaux (1829–1905), Maschinenbauingenieur – Präzision und Kinematik an der Gewerbeakademie Berlin"),
}
APP_DATE = "05.12.2026"
APP_AUTHOR = "Thomas Paustian"

def resource(name: str) -> Path:
    """Datei neben dem Programm – auch in der eigenständigen App (PyInstaller)."""
    places = [Path(getattr(sys, "_MEIPASS", "")), Path(__file__).parent,
              Path(sys.executable).parent.parent / "Resources"]
    for base in places:
        if str(base) and (base / name).exists():
            return base / name
    return Path(__file__).with_name(name)


LOGO_FILE = resource("logo.png")

# Druckermodelle: Anzeige-Name → (Kürzel, Standard-Etikettlänge/-breite mm, Rollenbreite/-höhe mm)
MODELS = {"Fichero D11s": ("fichero", 28, 14), "Olympia P22": ("p22", 40, 14),
          "Niimbot B1": ("b1", 50, 30), "Phomemo M110": ("m110", 40, 30)}
LEN_SUFFIX = {"fichero": "", "p22": "P22", "b1": "B1", "m110": "M110"}

# Kabel-Rolle 12,5 × 74+35 mm: 35 mm Schwanz + Fahne aus 2 × 37 mm
CABLE_TOTAL_MM, CABLE_FLAG_MM, CABLE_SIDE = 109, 74, "right"

CONFIG_FILE = Path.home() / ".drucker_studio.json"
OLD_CONFIG_FILE = Path.home() / ".fichero_studio.json"   # frühere Versionen

# ---------------------------------------------------------------------------
# Schriften
# ---------------------------------------------------------------------------

FONT_CANDIDATES = {
    # Name: (normal, fett) – erste vorhandene Datei gewinnt
    "Helvetica": (["/System/Library/Fonts/Helvetica.ttc"],
                  ["/System/Library/Fonts/Helvetica.ttc#1"]),
    "Arial": (["/System/Library/Fonts/Supplemental/Arial.ttf",
               "/Library/Fonts/Arial.ttf", "C:/Windows/Fonts/arial.ttf",
               "/usr/share/fonts/truetype/msttcorefonts/Arial.ttf"],
              ["/System/Library/Fonts/Supplemental/Arial Bold.ttf",
               "/Library/Fonts/Arial Bold.ttf", "C:/Windows/Fonts/arialbd.ttf"]),
    "Arial Black": (["/System/Library/Fonts/Supplemental/Arial Black.ttf",
                     "C:/Windows/Fonts/ariblk.ttf"], []),
    "Verdana": (["/System/Library/Fonts/Supplemental/Verdana.ttf",
                 "C:/Windows/Fonts/verdana.ttf"],
                ["/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
                 "C:/Windows/Fonts/verdanab.ttf"]),
    "Georgia": (["/System/Library/Fonts/Supplemental/Georgia.ttf",
                 "C:/Windows/Fonts/georgia.ttf"],
                ["/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
                 "C:/Windows/Fonts/georgiab.ttf"]),
    "Courier New": (["/System/Library/Fonts/Supplemental/Courier New.ttf",
                     "C:/Windows/Fonts/cour.ttf"],
                    ["/System/Library/Fonts/Supplemental/Courier New Bold.ttf",
                     "C:/Windows/Fonts/courbd.ttf"]),
    "DejaVu Sans": (["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
                    ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]),
}


FONT_CACHE = Path.home() / ".drucker_studio_fonts.json"
REGULAR_STYLES = ("Regular", "Roman", "Book", "Normal", "Plain", "Medium")
PREFERRED_FONTS = ("Helvetica", "Helvetica Neue", "Arial", "DejaVu Sans", "Liberation Sans")


def _font_dirs() -> list[str]:
    home = Path.home()
    return ["/System/Library/Fonts", "/Library/Fonts", str(home / "Library/Fonts"),
            os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts"),
            str(home / "AppData/Local/Microsoft/Windows/Fonts"),
            "/usr/share/fonts", "/usr/local/share/fonts",
            str(home / ".local/share/fonts"), str(home / ".fonts")]


def _font_files() -> list[str]:
    files = set()
    for d in _font_dirs():
        if os.path.isdir(d):
            for base, _, names in os.walk(d):
                for n in names:
                    if n.lower().endswith((".ttf", ".otf", ".ttc")):
                        files.add(os.path.join(base, n))
    return sorted(files)


def scan_system_fonts() -> dict[str, dict[str, str]]:
    """Alle installierten Schriften: {Familie: {Stil: "datei#index"}}. Mit Zwischenspeicher."""
    files = _font_files()
    sig = []
    for f in files:
        try:
            sig.append([f, int(os.path.getmtime(f))])
        except OSError:
            pass
    try:
        cache = json.loads(FONT_CACHE.read_text())
        if cache.get("v") == 1 and cache.get("sig") == sig:
            return cache["families"]
    except (OSError, ValueError, KeyError):
        pass
    families: dict[str, dict[str, str]] = {}
    for f, _ in sig:
        for idx in range(64):
            try:
                fam, style = ImageFont.truetype(f, 20, index=idx).getname()
            except Exception:  # noqa: BLE001 – Ende der Sammlung oder nicht lesbar
                break
            if fam and not fam.startswith((".", "CustomTkinter", "LastResort")):
                families.setdefault(fam, {}).setdefault(style or "Regular", f"{f}#{idx}")
            if not f.lower().endswith(".ttc"):
                break
    try:
        FONT_CACHE.write_text(json.dumps({"v": 1, "sig": sig, "families": families}))
    except OSError:
        pass
    return families


def _pick_styles(styles: dict[str, str]) -> tuple[str, str | None]:
    def plain(s, extra=()):
        low = s.lower()
        return not any(w in low for w in ("italic", "oblique", "kursiv") + extra)
    normal = next((styles[s] for s in REGULAR_STYLES if s in styles), None)
    if not normal:
        cands = [p for s, p in styles.items()
                 if plain(s, ("bold", "black", "heavy", "light", "thin", "condensed"))]
        normal = cands[0] if cands else next(iter(styles.values()))
    bold = styles.get("Bold") or next(
        (p for s, p in styles.items() if "bold" in s.lower() and plain(s, ("semi", "demi", "extra", "ultra"))),
        None) or next((p for s, p in styles.items() if "bold" in s.lower() and plain(s)), None)
    return normal, bold


def _existing(paths: list[str]) -> str | None:
    for p in paths:
        if os.path.exists(p.split("#")[0]):
            return p
    return None


def available_fonts() -> dict[str, tuple[str | None, str | None]]:
    found: dict[str, tuple[str | None, str | None]] = {}
    try:
        families = scan_system_fonts()
    except Exception:  # noqa: BLE001 – dann eben die kurze Liste
        families = {}
    for fam in sorted(families, key=str.casefold):
        found[fam] = _pick_styles(families[fam])
    if found:
        found["Standard"] = (None, None)
        return found
    for name, (normal, bold) in FONT_CANDIDATES.items():
        n = _existing(normal)
        if n:
            found[name] = (n, _existing(bold))
    found["Standard"] = (None, None)
    return found


FONTS = available_fonts()
DEFAULT_FONT = next((f for f in PREFERRED_FONTS if f in FONTS), next(iter(FONTS)))


def load_font(name: str, size: int, bold: bool) -> tuple[ImageFont.FreeTypeFont, bool]:
    """Liefert (Schrift, echte_fette_Schrift_gefunden)."""
    if name not in FONTS:
        name = DEFAULT_FONT  # vorhandene Schrift (Umlaute!)
    normal, bold_path = FONTS[name]
    path = bold_path if (bold and bold_path) else normal
    if path:
        file, _, idx = path.rpartition("#") if "#" in path else (path, "", "")
        try:
            return ImageFont.truetype(file, size, index=int(idx or 0)), bool(bold and bold_path)
        except OSError:
            pass
    return ImageFont.load_default(size=size), False


# ---------------------------------------------------------------------------
# Etikett zeichnen
# ---------------------------------------------------------------------------

@dataclass
class Label:
    length_mm: int = 28
    text: str = ""
    font: str = DEFAULT_FONT
    bold: bool = True
    font_size: int = 40
    auto_size: bool = True
    align: str = "center"          # left / center / right
    line_spacing: int = 2
    qr: str = ""
    barcode: str = ""
    barcode_type: str = "code128"   # code128 / ean13
    image_path: str = ""
    photo_mode: bool = True        # Bild rastern (Fotos) statt hart schwarz/weiß
    border: bool = False
    invert: bool = False
    rotate180: bool = False
    kind: str = "normal"           # normal / cable
    flag_mm: int = CABLE_FLAG_MM   # Kabel: Länge der bedruckten Fahne
    flag_side: str = CABLE_SIDE    # Kabel: Fahne links / rechts (wie in der Vorschau)
    double: bool = True            # Kabel: Text in beiden Fahnenhälften (gleich ausgerichtet)
    offset_x_mm: float = 0.0       # Positionskorrektur längs (+ = nach rechts)
    offset_y_mm: float = 0.0       # Positionskorrektur quer (+ = nach unten)
    checkbox: bool = False         # Kästchen (☐) vor dem Text
    circle: bool = False           # Kreis (○) vor dem Text
    symbol_side: str = "left"      # "left" oder "right" – Position der Grafik
    symbol_offset_x_mm: float = 0.0  # Feinjustierung der Grafik horizontal
    symbol_offset_y_mm: float = 0.0  # Feinjustierung der Grafik vertikal
    flag_region: tuple = (0, 0)    # wird beim Zeichnen gesetzt (Punkte)
    height_px: int = HEAD_PX       # Etiketthöhe quer zum Band (96 = 12-mm-Druckkopf, B1 z. B. 240)
    notes: list[str] = field(default_factory=list)  # Hinweise für die Statuszeile


def _qr_image(data: str, max_px: int) -> Image.Image | None:
    if not data or qrcode is None:
        return None
    q = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
    q.add_data(data)
    q.make(fit=True)
    matrix = q.get_matrix()
    n = len(matrix)
    scale = max_px // n
    if scale < 2:  # unter 2 Punkten pro Modul nicht mehr lesbar
        return None
    img = Image.new("L", (n * scale, n * scale), 255)
    px = img.load()
    for y, row in enumerate(matrix):
        for x, on in enumerate(row):
            if on:
                for dy in range(scale):
                    for dx in range(scale):
                        px[x * scale + dx, y * scale + dy] = 0
    return img


# --- Barcode (Code 128 und EAN-13, ohne Zusatzpaket) -------------------------

_C128 = [
    "212222", "222122", "222221", "121223", "121322", "131222", "122213", "122312", "132212", "221213",
    "221312", "231212", "112232", "122132", "122231", "113222", "123122", "123221", "223211", "221132",
    "221231", "213212", "223112", "312131", "311222", "321122", "321221", "312212", "322112", "322211",
    "212123", "212321", "232121", "111323", "131123", "131321", "112313", "132113", "132311", "211313",
    "231113", "231311", "112133", "112331", "132131", "113123", "113321", "133121", "313121", "211331",
    "231131", "213113", "213311", "213131", "311123", "311321", "331121", "312113", "312311", "332111",
    "314111", "221411", "431111", "111224", "111422", "121124", "121421", "141122", "141221", "112214",
    "112412", "122114", "122411", "142112", "142211", "241211", "221114", "413111", "241112", "134111",
    "111242", "121142", "121241", "114212", "124112", "124211", "411212", "421112", "421211", "212141",
    "214121", "412121", "111143", "111341", "131141", "114113", "114311", "411113", "411311", "113141",
    "114131", "311141", "411131", "211412", "211214", "211232", "2331112"]


def code128_modules(data: str) -> list[int] | None:
    """Code 128 (B für Text, C für lange Ziffernfolgen) → Liste 1 = Strich, 0 = Lücke."""
    if not data or any(ord(c) < 32 or ord(c) > 126 for c in data):
        return None
    codes, i, mode = [], 0, None

    def digits_at(k):
        n = 0
        while k + n < len(data) and data[k + n].isdigit():
            n += 1
        return n

    while i < len(data):
        run = digits_at(i)
        if run >= 4 or (mode == "C" and run >= 2):
            if run % 2 and mode != "C":          # ungerade: erste Ziffer noch in B
                if mode != "B":
                    codes.append(104 if mode is None else 100)
                    mode = "B"
                codes.append(ord(data[i]) - 32)
                i += 1
                run -= 1
            if mode != "C":
                codes.append(105 if mode is None else 99)
                mode = "C"
            while run >= 2:
                codes.append(int(data[i:i + 2]))
                i += 2
                run -= 2
            continue
        if mode != "B":
            codes.append(104 if mode is None else 100)
            mode = "B"
        codes.append(ord(data[i]) - 32)
        i += 1
    check = codes[0] + sum(k * c for k, c in enumerate(codes[1:], 1))
    codes += [check % 103, 106]
    mods = []
    for c in codes:
        for k, w in enumerate(_C128[c]):
            mods += [1 if k % 2 == 0 else 0] * int(w)
    return mods


_EAN_L = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"]
_EAN_G = ["0100111", "0110011", "0011011", "0100001", "0011101", "0111001", "0000101", "0010001", "0001001", "0010111"]
_EAN_R = ["1110010", "1100110", "1101100", "1000010", "1011100", "1001110", "1010000", "1000100", "1001000", "1110100"]
_EAN_PAR = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"]


def ean13_digits(data: str) -> str | None:
    """12 Ziffern → Prüfziffer ergänzen; 13 Ziffern → Prüfziffer muss stimmen."""
    d = data.replace(" ", "")
    if not d.isdigit() or len(d) not in (12, 13):
        return None
    chk = (10 - sum(int(c) * (3 if k % 2 else 1) for k, c in enumerate(d[:12])) % 10) % 10
    if len(d) == 13 and int(d[12]) != chk:
        return None
    return d[:12] + str(chk)


def ean13_modules(d: str) -> list[int]:
    bits = "101"
    for k, c in enumerate(d[1:7]):
        bits += (_EAN_L if _EAN_PAR[int(d[0])][k] == "L" else _EAN_G)[int(c)]
    bits += "01010"
    for c in d[7:]:
        bits += _EAN_R[int(c)]
    bits += "101"
    return [int(b) for b in bits]


def barcode_image(data: str, kind: str, max_w: int, height: int, lb_notes: list,
                  soft_w: int | None = None) -> Image.Image | None:
    """Barcode mit Klarschrift darunter, so breit wie möglich (ganze Punkte pro Modul)."""
    data = data.strip()
    if not data:
        return None
    if kind == "ean13":
        d = ean13_digits(data)
        if d is None:
            lb_notes.append("EAN-13 braucht 12 oder 13 Ziffern (mit richtiger Prüfziffer).")
            return None
        mods, human = ean13_modules(d), d
    else:
        mods, human = code128_modules(data), data
        if mods is None:
            lb_notes.append("Barcode: nur normale Zeichen (keine Umlaute) möglich.")
            return None
    quiet = 10 if kind != "ean13" else 9
    n = len(mods) + 2 * quiet
    unit = (soft_w or max_w) // n          # gewünschte Breite (Platz für Text lassen)
    if unit < 2:                           # lieber etwas mehr Platz als unlesbar schmal
        unit = min(2, max_w // n)
    if unit < 1:
        lb_notes.append("Barcode zu lang für das Etikett – Etikett verlängern oder Inhalt kürzen.")
        return None
    unit = min(unit, 4)
    if unit == 1:
        lb_notes.append("Barcode sehr schmal – Scanner liest ihn evtl. nicht (Etikett verlängern).")
    w = (len(mods) + 2 * quiet) * unit
    font_h = max(8, height // 6) if height >= 56 else 0
    bar_h = height - (font_h + 2 if font_h else 0)
    img = Image.new("L", (w, height), 255)
    d = ImageDraw.Draw(img)
    x = quiet * unit
    for m in mods:
        if m:
            d.rectangle((x, 0, x + unit - 1, bar_h - 1), fill=0)
        x += unit
    if font_h:
        d.fontmode = "1"
        f, _ = load_font(DEFAULT_FONT, font_h, False)
        tw = d.textlength(human, font=f)
        if tw > w:                                  # Klarschrift verkleinern
            f, _ = load_font(DEFAULT_FONT, max(6, int(font_h * w / tw)), False)
            tw = d.textlength(human, font=f)
        d.text(((w - tw) / 2, bar_h + 1), human, font=f, fill=0)
    return img


def _picture(path: str, max_h: int, max_w: int, photo: bool) -> Image.Image | None:
    if not path:
        return None
    try:
        src = Image.open(path)
    except (OSError, ValueError):
        return None
    if src.mode in ("RGBA", "LA", "P"):
        src = src.convert("RGBA")
        bg = Image.new("RGBA", src.size, (255, 255, 255, 255))
        src = Image.alpha_composite(bg, src)
    img = ImageOps.exif_transpose(src).convert("L")
    img.thumbnail((max_w, max_h), Image.LANCZOS)
    img = ImageOps.autocontrast(img, cutoff=1)
    if photo:
        return img.convert("1").convert("L")       # Floyd-Steinberg-Rasterung
    return img.point(lambda v: 0 if v < 128 else 255)


def _text_block(draw, text, font, spacing):
    box = draw.multiline_textbbox((0, 0), text, font=font, spacing=spacing)
    return box[2] - box[0], box[3] - box[1], box


def _draw_symbols(draw: ImageDraw.ImageDraw, lb: Label, x: int, H: int, inner: int) -> int:
    """Zeichnet Kästchen und/oder Kreis an Position x und liefert die neue x-Position."""
    if not (lb.checkbox or lb.circle):
        return x
    symbol_size = max(12, int(inner * 0.7))   # ca. 70 % der Etiketthöhe
    gap = GAP
    # Feinjustierung der Grafik (nur auf die Grafik angewendet)
    dx = round(lb.symbol_offset_x_mm * DOTS_PER_MM)
    dy = round(lb.symbol_offset_y_mm * DOTS_PER_MM)
    if lb.checkbox:
        bx = x + dx
        by = (H - symbol_size) // 2 + dy
        draw.rectangle((bx, by, bx + symbol_size, by + symbol_size),
                       outline=0, width=max(2, symbol_size // 16))
        x += symbol_size + gap
    if lb.circle:
        cx = x + dx
        cy = (H - symbol_size) // 2 + dy
        draw.ellipse((cx, cy, cx + symbol_size, cy + symbol_size),
                     outline=0, width=max(2, symbol_size // 16))
        x += symbol_size + gap
    return x


def render_content(lb: Label, width: int) -> Image.Image:
    """Zeichnet QR, Bild und Text in eine Fläche (width × Etiketthöhe Punkte).

    Wichtig: Kästchen/Kreis werden IMMER zuerst gezeichnet – egal ob links oder rechts.
    Dadurch bleibt ihre Position stabil, auch wenn später ein QR-Code hinzukommt.
    """
    H = lb.height_px
    M = max(MARGIN, H // 24)
    img = Image.new("L", (width, H), 255)
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"

    inner = H - 2 * M
    x = M

    # --- SCHRITT 1: Kästchen/Kreis zeichnen (immer zuerst, egal wo) ---
    if lb.checkbox or lb.circle:
        if lb.symbol_side == "right":
            # Symbolgröße berechnen, um die x-Position zu bestimmen
            symbol_size = max(12, int(inner * 0.7))
            count = int(lb.checkbox) + int(lb.circle)
            total_w = count * symbol_size + (count - 1) * GAP
            sym_x = width - M - total_w - round(lb.symbol_offset_x_mm * DOTS_PER_MM)
            _draw_symbols(draw, lb, sym_x, H, inner)
        else:
            # links vor dem Text – x wird für den Text nach hinten verschoben
            x = _draw_symbols(draw, lb, x, H, inner)

    # --- SCHRITT 2: QR-Code (nach der Grafik, damit die Grafik nicht verrutscht) ---
    qr = _qr_image(lb.qr.strip(), min(inner, max(48, width // 2)))
    if lb.qr.strip() and qrcode is None:
        lb.notes.append("Paket „qrcode“ fehlt – QR-Code wird nicht gezeichnet.")
    elif lb.qr.strip() and qr is None:
        lb.notes.append("QR-Inhalt zu lang für das Etikett.")
    if qr:
        img.paste(qr, (x, (H - qr.height) // 2))
        x += qr.width + GAP

    # --- SCHRITT 3: Barcode ---
    if lb.barcode.strip():
        rest = width - x - M
        has_more = bool(lb.text.strip() or lb.image_path)
        bc_img = barcode_image(lb.barcode, lb.barcode_type, int(rest * 0.8) if has_more else rest,
                               inner, lb.notes, int(rest * 0.55) if has_more else None)
        if bc_img:
            img.paste(bc_img, (x if has_more else x + (rest - bc_img.width) // 2, M))
            x += bc_img.width + GAP

    # --- SCHRITT 4: Bild ---
    pic = _picture(lb.image_path, inner, max(1, width - x - M), lb.photo_mode)
    if lb.image_path and pic is None:
        lb.notes.append("Bild konnte nicht geladen werden.")
    if pic:
        img.paste(pic, (x, (H - pic.height) // 2))
        x += pic.width + GAP

    # --- SCHRITT 5: Text ---
    text = lb.text.strip("\n")
    if text.strip():
        area_w = width - x - M
        area_h = inner
        if area_w < 8:
            lb.notes.append("Kein Platz mehr für Text – Etikett verlängern.")
        else:
            def measure(sz):
                f, real_bold = load_font(lb.font, sz, lb.bold)
                st = 1 if (lb.bold and not real_bold) else 0
                w_, h_, b_ = _text_block(draw, text, f, lb.line_spacing)
                return f, st, w_ + 2 * st, h_ + 2 * st, b_

            size = lb.font_size
            if lb.auto_size:   # größte Schrift, die passt (Intervallsuche)
                lo, hi = 6, max(120, H)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    _, _, w_, h_, _ = measure(mid)
                    if w_ <= area_w and h_ <= area_h:
                        lo = mid
                    else:
                        hi = mid - 1
                size = lo
            font, stroke, tw, th, box = measure(size)
            if lb.auto_size:
                lb.font_size = size
            if tw > area_w or th > area_h:
                lb.notes.append("Text passt nicht ganz aufs Etikett.")
            if lb.align == "left":
                tx = x
            elif lb.align == "right":
                tx = width - M - tw
            else:
                tx = x + (area_w - tw) // 2
            ty = M + (area_h - th) // 2
            draw.multiline_text((tx - box[0] + stroke, ty - box[1] + stroke), text,
                                font=font, fill=0, spacing=lb.line_spacing,
                                align=lb.align, stroke_width=stroke, stroke_fill=0)

    return img


def render_label(lb: Label) -> Image.Image:
    """Zeichnet das Etikett waagerecht (Länge × Höhe Punkte), schwarz auf weiß."""
    lb.notes.clear()
    H = lb.height_px
    total = max(10, lb.length_mm) * DOTS_PER_MM
    if lb.kind != "cable":
        img = render_content(lb, total)
        x0, x1 = 0, total
    else:
        flag = max(10, min(lb.flag_mm, lb.length_mm)) * DOTS_PER_MM
        if lb.double:
            half = flag // 2
            part = render_content(lb, half)
            flag_img = Image.new("L", (flag, H), 255)
            flag_img.paste(part, (0, 0))
            flag_img.paste(part, (flag - half, 0))   # beim Falten liest man beide Seiten richtig
        else:
            flag_img = render_content(lb, flag)
        img = Image.new("L", (total, H), 255)
        x0 = 0 if lb.flag_side == "left" else total - flag
        x1 = x0 + flag
        img.paste(flag_img, (x0, 0))
    lb.flag_region = (x0, x1)

    if lb.border:
        ImageDraw.Draw(img).rounded_rectangle((x0 + 1, 1, x1 - 2, H - 2),
                                              radius=max(6, H // 16), outline=0, width=max(2, H // 48))
    if lb.invert:
        box = (x0, 0, x1, H)
        img.paste(ImageOps.invert(img.crop(box)), box)
    dx, dy = round(lb.offset_x_mm * DOTS_PER_MM), round(lb.offset_y_mm * DOTS_PER_MM)
    if dx or dy:                                   # Positionskorrektur: alles verschieben
        moved = Image.new("L", img.size, 255)
        moved.paste(img, (dx, dy))
        img = moved
    return img.point(lambda v: 0 if v < 128 else 255)


# ---------------------------------------------------------------------------
# Stapeldruck: Excel / CSV
# ---------------------------------------------------------------------------

def _col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Ja" if v else "Nein"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, datetime.datetime):
        return v.strftime("%d.%m.%Y" if v.time() == datetime.time() else "%d.%m.%Y %H:%M")
    if isinstance(v, datetime.date):
        return v.strftime("%d.%m.%Y")
    return str(v).strip()


def load_table(path: str) -> tuple[list[str], list[dict[str, str]]]:
    """Liest .xlsx oder .csv. Erste Zeile = Spaltennamen. Liefert (Spalten, Zeilen)."""
    ext = Path(path).suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        raw = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
        wb.close()
    elif ext in (".csv", ".txt"):
        data = Path(path).read_bytes()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")
        try:
            delim = csv.Sniffer().sniff(text[:4096], delimiters=";,\t").delimiter
        except csv.Error:
            delim = ";"
        raw = list(csv.reader(io.StringIO(text), delimiter=delim))
    elif ext == ".xls":
        raise ValueError("Alte .xls-Dateien bitte in Excel als .xlsx speichern.")
    else:
        raise ValueError("Bitte eine .xlsx- oder .csv-Datei wählen.")

    rows = [[_cell(v) for v in r] for r in raw]
    rows = [r for r in rows if any(r)]
    if len(rows) < 2:
        raise ValueError("Die Datei braucht eine Kopfzeile und mindestens eine Datenzeile.")
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    names: list[str] = []
    for i, h in enumerate(rows[0]):
        name = h or _col_letter(i)
        while name in names:
            name += "_"
        names.append(name)
    return names, [dict(zip(names, r)) for r in rows[1:]]


def merge_tables(parts: list[tuple[str, list[str], list[dict[str, str]]]]
                 ) -> tuple[list[str], list[dict[str, str]]]:
    """Fügt mehrere Tabellen untereinander zusammen."""
    names: list[str] = []
    for _, cols, _ in parts:
        for c in cols:
            if c not in names:
                names.append(c)
    src = "Datei" if "Datei" not in names else "Quelldatei"
    rows = []
    for fname, cols, part_rows in parts:
        for r in part_rows:
            row = {n: r.get(n, "") for n in names}
            row[src] = Path(fname).stem
            rows.append(row)
    return names + [src], rows


def merge_side(parts: list[tuple[str, list[str], list[dict[str, str]]]]
               ) -> tuple[list[str], list[dict[str, str]]]:
    """Verbindet Tabellen nebeneinander: Zeile 1 + Zeile 1, Zeile 2 + Zeile 2 …"""
    names: list[str] = []
    mapping = []
    for fname, cols, _ in parts:
        m = {}
        for c in cols:
            new = c if c not in names else f"{c} ({Path(fname).stem})"
            while new in names:
                new += "_"
            names.append(new)
            m[c] = new
        mapping.append(m)
    n = max(len(r) for _, _, r in parts)
    rows = []
    for i in range(n):
        row = {k: "" for k in names}
        for (_, _, prow), m in zip(parts, mapping):
            if i < len(prow):
                for c, v in prow[i].items():
                    row[m[c]] = v
        rows.append(row)
    return names, rows


def fill_placeholders(template: str, row: dict[str, str]) -> str:
    """Ersetzt {Spaltenname} durch den Wert der Zeile."""
    for k, v in row.items():
        template = template.replace("{" + k + "}", v)
    return template


def to_print_orientation(label_img: Image.Image, rotate180: bool, upright: bool = False) -> Image.Image:
    """Dreht das waagerechte Etikett in Druckrichtung."""
    out = label_img if upright else label_img.rotate(90, expand=True)
    if rotate180:
        out = out.rotate(180)
    return out


# ---------------------------------------------------------------------------
# Drucker (läuft in eigenem Thread mit asyncio-Schleife)
# ---------------------------------------------------------------------------

STATUS_DE = {
    "printing": "druckt", "cover open": "Deckel offen", "no paper": "kein Papier",
    "low battery": "Akku schwach", "overheated": "überhitzt", "charging": "lädt",
    "ready": "bereit",
}


def status_de(text: str) -> str:
    return ", ".join(STATUS_DE.get(p.strip(), p.strip()) for p in text.split(","))


class PrinterWorker:
    MEDIA = "gap"          # Etikett-Trennung: "gap" (Lücke) oder "black" (schwarze Markierung)

    @classmethod
    def paper(cls) -> int:
        return 1 if cls.MEDIA == "black" else 0

    @classmethod
    def set_media(cls, media: str) -> None:
        """Trennung für alle Treiber setzen (vor jedem Druck)."""
        cls.MEDIA = media
        import importlib
        for mod in ("olympia_p22", "niimbot_b1", "phomemo_m110_usb"):
            try:
                importlib.import_module(mod).MEDIA = media
            except ImportError:
                pass

    def __init__(self, on_result):
        self.on_result = on_result
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def submit(self, coro, tag):
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        fut.add_done_callback(lambda f: self.on_result(tag, f))

    @staticmethod
    async def p22_scan(address):
        import olympia_p22
        return await olympia_p22.scan_and_info(address)

    @staticmethod
    async def p22_print(address, img, density, copies, width_mm, length_mm):
        import olympia_p22
        return await olympia_p22.print_image(address, img, density, copies, width_mm, length_mm)

    @staticmethod
    async def p22_many(address, images, density, copies, width_mm, length_mm, progress, cancelled):
        import olympia_p22
        return await olympia_p22.print_many(address, images, density, copies, width_mm, length_mm,
                                            progress, cancelled)

    @staticmethod
    async def m110_scan(address):
        import phomemo_m110_usb
        return await phomemo_m110_usb.scan_and_info(address)

    @staticmethod
    async def m110_print(address, img, density, copies):
        import phomemo_m110_usb
        return await phomemo_m110_usb.print_image(address, img, density, copies)

    @staticmethod
    async def m110_many(address, images, density, copies, progress, cancelled):
        import phomemo_m110_usb
        return await phomemo_m110_usb.print_many(address, images, density, copies, progress, cancelled)

    @staticmethod
    async def b1_scan(address):
        import niimbot_b1
        return await niimbot_b1.scan_and_info(address)

    @staticmethod
    async def b1_print(address, img, density, copies):
        import niimbot_b1
        return await niimbot_b1.print_image(address, img, density, copies)

    @staticmethod
    async def b1_many(address, images, density, copies, progress, cancelled):
        import niimbot_b1
        return await niimbot_b1.print_many(address, images, density, copies, progress, cancelled)

    @staticmethod
    async def scan_and_info(address: str | None):
        from fichero.printer import connect, find_printer
        if not address:
            address = await find_printer()
        async with connect(address) as pc:
            battery = await pc.get_battery()
            status = await pc.get_status()
        return address, battery, status_de(str(status))

    @staticmethod
    async def print_image(address: str | None, img: Image.Image, density: int, copies: int):
        from fichero.cli import do_print
        from fichero.printer import connect, find_printer
        if not address:
            address = await find_printer()
        async with connect(address) as pc:
            await do_print(pc, img, density=density, copies=copies,
                           dither=False, max_rows=img.height,
                           paper=PrinterWorker.paper())
            battery = await pc.get_battery()
        return address, battery

    @staticmethod
    async def print_many(address: str | None, images: list, density: int, copies: int,
                         progress, cancelled):
        from fichero.cli import do_print
        from fichero.printer import connect, find_printer
        if not address:
            address = await find_printer()
        done = 0
        async with connect(address) as pc:
            for i, img in enumerate(images, 1):
                if cancelled():
                    break
                progress(f"Drucke Etikett {i} von {len(images)} …")
                await do_print(pc, img, density=density, copies=copies,
                               dither=False, max_rows=img.height,
                           paper=PrinterWorker.paper())
                done += 1
            battery = await pc.get_battery()
        return address, battery, done, len(images)


# ---------------------------------------------------------------------------
# Oberfläche
# ---------------------------------------------------------------------------

def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox

    import customtkinter as ctk
    from PIL import ImageTk

    try:
        import fichero  # noqa: F401
        lib_ok = True
    except ImportError:
        lib_ok = False

    cfg = {}
    for f in (CONFIG_FILE, OLD_CONFIG_FILE):
        try:
            cfg = json.loads(f.read_text())
            break
        except (OSError, ValueError):
            pass
    if cfg.get("version", "0") < "1.3.0" and cfg.get("length_mm") == 30:
        cfg["length_mm"] = 28
    if cfg.get("version", "0") < "1.2.1":
        for k in ("cable_length_mm", "flag_mm", "flag_side", "double"):
            cfg.pop(k, None)

    # --- Farben (hell, dunkel) --------------------------------------------
    BG = ("#eef1f5", "#141519")
    CARD = ("#ffffff", "#1f2126")
    BORDER = ("#e2e6ec", "#2c2f36")
    MUTED = ("#6b7280", "#9aa1ad")
    TEXT = ("#111827", "#eceef2")
    ACCENT = ("#4f46e5", "#6366f1")
    ACCENT_HOVER = ("#4338ca", "#4e46d9")
    SOFT = ("#e6e8ff", "#2a2c45")
    TRAY = ("#f3f4f7", "#18191d")
    SEG = ("#e5e7eb", "#2c2f36")
    SOFT_HOVER = ("#e0e3ff", "#34375a")
    WARN = ("#b45309", "#f59e0b")
    DOT = {"idle": "#9ca3af", "busy": "#f59e0b", "ok": "#22c55e", "error": "#ef4444"}

    APPEARANCE = {"Hell": "light", "Dunkel": "dark", "System": "system"}
    APPEARANCE_DE = {v: k for k, v in APPEARANCE.items()}
    ctk.set_appearance_mode(cfg.get("appearance", "system"))

    root = ctk.CTk(fg_color=BG)
    root.title(f"{APP_NAME} {APP_VERSION} „{APP_CODENAME}“")
    root.geometry("1300x770")
    root.minsize(1200, 660)

    F_TITLE = ctk.CTkFont(size=22, weight="bold")
    F_CAP = ctk.CTkFont(size=11, weight="bold")
    F_BODY = ctk.CTkFont(size=13)
    F_SMALL = ctk.CTkFont(size=12)
    F_BTN = ctk.CTkFont(size=14, weight="bold")

    results: queue.Queue = queue.Queue()
    worker = PrinterWorker(lambda tag, fut: results.put((tag, fut)))
    model_name = cfg.get("printer", "Fichero D11s")
    if model_name not in MODELS:
        model_name = "Fichero D11s"
    state = {"busy": False, "preview": None,
             "label_img": None, "job": None, "table": None, "row": 0,
             "batch": False, "cancel": False,
             "addrs": {"fichero": cfg.get("address"), "p22": cfg.get("p22_address"),
                       "b1": cfg.get("b1_address"), "m110": cfg.get("m110_address")},
             "len": {"Normal": cfg.get("length_mm", 28), "Kabel": cfg.get("cable_length_mm", CABLE_TOTAL_MM),
                     "NormalP22": cfg.get("p22_length_mm", 40),
                     "NormalB1": cfg.get("b1_length_mm", 50),
                     "NormalM110": cfg.get("m110_length_mm", 40)},
             "h": {"b1": cfg.get("b1_height_mm", 30), "m110": cfg.get("m110_height_mm", 30)},
             "offset": {k: list(v) for k, v in dict(
                 {"fichero": [0, 0], "p22": [0, 0], "b1": [0, 0], "m110": [0, 0]},
                 **(cfg.get("offset") or {})).items()},
             "media": dict({"fichero": "gap", "p22": "gap", "b1": "gap", "m110": "gap"},
                           **(cfg.get("media") or {}))}
    v_model = tk.StringVar(value=model_name)

    def model() -> str:
        return MODELS[v_model.get()][0]

    def key_for(kind: str, code: str) -> str:
        return kind + LEN_SUFFIX[code] if kind == "Normal" else kind

    def len_key(kind: str | None = None) -> str:
        return key_for(kind or v_kind.get(), model())

    def is_wide() -> bool:
        return model() in ("b1", "m110")

    state["address"] = state["addrs"][model()]

    # --- Variablen ---------------------------------------------------------
    ALIGN = {"Links": "left", "Mitte": "center", "Rechts": "right"}
    ALIGN_DE = {v: k for k, v in ALIGN.items()}
    DENSITY = {"Hell": 0, "Normal": 1, "Dunkel": 2}

    KIND = {"Normal": "normal", "Kabel": "cable"}
    v_kind = tk.StringVar(value=cfg.get("kind", "Normal"))
    if v_kind.get() not in KIND:
        v_kind.set("Normal")
    if is_wide():
        v_kind.set("Normal")
    v_len = tk.IntVar(value=state["len"][len_key()])
    v_h = tk.IntVar(value=state["h"].get(model(), 30))
    v_flag = tk.IntVar(value=cfg.get("flag_mm", CABLE_FLAG_MM))
    v_side = tk.StringVar(value=cfg.get("flag_side", "Rechts" if CABLE_SIDE == "right" else "Links"))
    v_double = tk.BooleanVar(value=cfg.get("double", True))
    v_row = tk.StringVar()
    font_default = cfg.get("font", DEFAULT_FONT)
    v_font = tk.StringVar(value=font_default if font_default in FONTS else DEFAULT_FONT)
    v_bold = tk.BooleanVar(value=cfg.get("bold", True))
    v_size = tk.IntVar(value=cfg.get("font_size", 40))
    v_auto = tk.BooleanVar(value=cfg.get("auto_size", True))
    v_align = tk.StringVar(value=ALIGN_DE.get(cfg.get("align", "center"), "Mitte"))
    v_qr = tk.StringVar(value="")
    v_bc = tk.StringVar(value="")
    v_offx = tk.DoubleVar(value=state["offset"][model()][0])
    v_offy = tk.DoubleVar(value=state["offset"][model()][1])
    v_bctype = tk.StringVar(value=cfg.get("barcode_type", "Code 128"))
    MEDIA_DE = {"Lücke": "gap", "Schwarze Markierung": "black"}
    v_media = tk.StringVar(value="Schwarze Markierung" if state["media"][model()] == "black" else "Lücke")
    v_img = tk.StringVar(value="")
    v_photo = tk.BooleanVar(value=True)
    v_border = tk.BooleanVar(value=cfg.get("border", False))
    v_invert = tk.BooleanVar(value=False)
    v_rot = tk.BooleanVar(value=cfg.get("rotate180", False))
    v_checkbox = tk.BooleanVar(value=cfg.get("checkbox", False))
    v_circle = tk.BooleanVar(value=cfg.get("circle", False))
    v_symbol_side = tk.StringVar(value=cfg.get("symbol_side", "Links"))
    v_sym_offx = tk.DoubleVar(value=cfg.get("symbol_offset_x_mm", 0.0))
    v_sym_offy = tk.DoubleVar(value=cfg.get("symbol_offset_y_mm", 0.0))
    v_density = tk.StringVar(value=cfg.get("density", "Dunkel"))
    v_copies = tk.IntVar(value=1)
    v_notes = tk.StringVar()
    v_info = tk.StringVar()
    v_printer = tk.StringVar(value="Noch nicht verbunden" if not state["address"]
                             else "Bekannter Drucker – noch nicht geprüft")
    v_appearance = tk.StringVar(value=APPEARANCE_DE.get(cfg.get("appearance", "system"), "System"))

    # --- Bausteine ---------------------------------------------------------
    def card(parent, title=None, **pack):
        fr = ctk.CTkFrame(parent, fg_color=CARD, corner_radius=14,
                          border_width=1, border_color=BORDER)
        fr.pack(fill="x", **({"pady": (0, 12)} | pack))
        if title:
            ctk.CTkLabel(fr, text=title.upper(), font=F_CAP, text_color=MUTED).pack(
                anchor="w", padx=16, pady=(12, 4))
        body = ctk.CTkFrame(fr, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=(0, 14))
        return fr, body

    def row(parent, pady=(8, 0)):
        r = ctk.CTkFrame(parent, fg_color="transparent")
        r.pack(fill="x", pady=pady)
        return r

    def switch(parent, text, var):
        return ctk.CTkSwitch(parent, text=text, variable=var, font=F_BODY,
                             progress_color=ACCENT, switch_width=36, switch_height=18)

    def soft_button(parent, text, cmd, width=0):
        return ctk.CTkButton(parent, text=text, command=cmd, font=F_BODY, height=32,
                             width=width or 28, corner_radius=8, fg_color=SOFT,
                             hover_color=SOFT_HOVER, text_color=ACCENT)

    def segmented(parent, values, var, cmd=None):
        return ctk.CTkSegmentedButton(parent, values=values, variable=var, font=F_SMALL,
                                      selected_color=ACCENT, selected_hover_color=ACCENT_HOVER,
                                      fg_color=SEG, unselected_color=SEG,
                                      unselected_hover_color=BORDER, text_color=TEXT,
                                      command=cmd, height=30)

    # --- Kopfzeile ---------------------------------------------------------
    header = ctk.CTkFrame(root, fg_color="transparent")
    header.pack(fill="x", padx=20, pady=(16, 10))
    logo_src = None
    try:
        logo_src = Image.open(LOGO_FILE).convert("RGBA")
    except (OSError, ValueError):
        pass
    if logo_src is not None:
        lh = 46
        lw = round(logo_src.width * lh / logo_src.height)
        holder = ctk.CTkFrame(header, fg_color="white", corner_radius=10,
                              border_width=1, border_color=BORDER)
        holder.pack(side="left")
        ctk.CTkLabel(holder, text="", image=ctk.CTkImage(logo_src, size=(lw, lh))).pack(padx=8, pady=4)
        try:
            state["icon"] = ImageTk.PhotoImage(logo_src)
            root.iconphoto(True, state["icon"])
        except tk.TclError:
            pass
    ctk.CTkLabel(header, text=APP_NAME, font=F_TITLE, text_color=TEXT).pack(side="left", padx=(12, 10))

    def about():
        messagebox.showinfo(
            f"Über {APP_NAME}",
            f"{APP_NAME}\nVersion {APP_VERSION} „{APP_CODENAME}“ ({APP_DATE})\n"
            f"{VERSION_NAMES.get(APP_VERSION[:3], ('', ''))[1]}\n\n"
            "Etiketten gestalten und drucken für Fichero D11s,\nOlympia P22, Niimbot B1 und Phomemo M110.\n"
            f"© {APP_AUTHOR}\n\n"
            "Bluetooth-Protokoll: github.com/0xMH/fichero-printer")

    ctk.CTkButton(header, text=f"v{APP_VERSION} · {APP_CODENAME}", command=about, font=F_CAP, height=24,
                  corner_radius=12, fg_color=SOFT, hover_color=SOFT_HOVER,
                  text_color=ACCENT).pack(side="left")

    def change_appearance(choice):
        ctk.set_appearance_mode(APPEARANCE[choice])
        root.after(50, schedule)

    segmented(header, list(APPEARANCE), v_appearance, change_appearance).pack(side="right")
    ctk.CTkLabel(header, text="Darstellung", font=F_SMALL, text_color=MUTED).pack(side="right", padx=8)
    header_actions = ctk.CTkFrame(header, fg_color="transparent")
    header_actions.pack(side="right", padx=(0, 18))

    body = ctk.CTkFrame(root, fg_color="transparent")
    body.pack(fill="both", expand=True, padx=20, pady=(0, 18))
    body.columnconfigure(0, minsize=320)
    body.columnconfigure(1, minsize=320)
    body.columnconfigure(2, weight=1)
    body.rowconfigure(0, weight=1)

    # --- Drei Spalten: Inhalt | Etikett | Vorschau, Drucker, Stapeldruck ---
    col_a = ctk.CTkFrame(body, fg_color="transparent")
    col_a.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
    col_b = ctk.CTkFrame(body, fg_color="transparent")
    col_b.grid(row=0, column=1, sticky="nsew", padx=(0, 14))
    right = ctk.CTkFrame(body, fg_color="transparent")
    right.grid(row=0, column=2, sticky="nsew")

    _, c = card(col_a, "Text")
    txt = ctk.CTkTextbox(c, height=78, font=ctk.CTkFont(size=15), corner_radius=8,
                         border_width=1, border_color=BORDER, wrap="none")
    txt.pack(fill="x")
    root.after(300, txt.focus_set)

    r = row(c)
    btn_font = ctk.CTkButton(r, text="", font=F_BODY, width=190, height=30, corner_radius=8,
                             fg_color=SOFT, hover_color=SOFT_HOVER, text_color=TEXT, anchor="w",
                             command=lambda: open_font_picker())
    btn_font.pack(side="left")

    def show_font_name(*_):
        name = v_font.get()
        btn_font.configure(text=(name if len(name) <= 20 else name[:19] + "…") + "  ▾")

    v_font.trace_add("write", show_font_name)
    show_font_name()

    def open_font_picker():
        if state.get("picker") is not None and state["picker"].winfo_exists():
            state["picker"].focus_set()
            return
        top = ctk.CTkToplevel(root, fg_color=CARD)
        state["picker"] = top
        top.title(f"Schrift wählen – {len(FONTS)} Schriften")
        top.geometry(f"340x460+{root.winfo_rootx() + 380}+{root.winfo_rooty() + 80}")
        top.transient(root)
        old = v_font.get()
        ent = ctk.CTkEntry(top, placeholder_text="Schrift suchen …", font=F_BODY, height=34,
                           corner_radius=8, border_color=BORDER)
        ent.pack(fill="x", padx=12, pady=(12, 8))
        frame = ctk.CTkFrame(top, fg_color="transparent")
        frame.pack(fill="both", expand=True, padx=12)
        lb = tk.Listbox(frame, activestyle="none", highlightthickness=0, bd=0, exportselection=False,
                        font=(None, 14), bg=themed(CARD), fg=themed(TEXT),
                        selectbackground=themed(ACCENT), selectforeground="white")
        sb = ctk.CTkScrollbar(frame, command=lb.yview)
        lb.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        lb.pack(side="left", fill="both", expand=True)
        ctk.CTkLabel(top, text="Klick = Vorschau  ·  Doppelklick oder Enter = übernehmen",
                     font=F_SMALL, text_color=MUTED).pack(pady=(6, 0))
        bar = ctk.CTkFrame(top, fg_color="transparent")
        bar.pack(fill="x", padx=12, pady=10)
        shown: list[str] = []

        def fill(*_):
            q = ent.get().strip().casefold()
            shown[:] = [f for f in FONTS if q in f.casefold()]
            lb.delete(0, "end")
            for f in shown:
                lb.insert("end", f)
            if v_font.get() in shown:
                i = shown.index(v_font.get())
                lb.selection_set(i)
                lb.see(i)

        def select(_=None):
            sel = lb.curselection()
            if sel:
                v_font.set(shown[sel[0]])

        def done(_=None):
            select()
            top.destroy()

        def cancel(_=None):
            v_font.set(old)
            top.destroy()

        ent.bind("<KeyRelease>", fill)
        ent.bind("<Return>", lambda e: (lb.selection_clear(0, "end"), lb.selection_set(0), done())
                 if shown else None)
        lb.bind("<<ListboxSelect>>", select)
        lb.bind("<Double-Button-1>", done)
        lb.bind("<Return>", done)
        top.bind("<Escape>", cancel)
        top.protocol("WM_DELETE_WINDOW", done)
        ctk.CTkButton(bar, text="Übernehmen", command=done, font=F_BODY, height=32, corner_radius=8,
                      fg_color=ACCENT, hover_color=ACCENT_HOVER).pack(side="right")
        soft_button(bar, "Abbrechen", cancel, 90).pack(side="right", padx=(0, 8))
        fill()
        top.after(150, ent.focus_set)
    switch(r, "Fett", v_bold).pack(side="right")

    r = row(c)
    ctk.CTkLabel(r, text="Größe", font=F_BODY, text_color=TEXT).pack(side="left")
    lbl_size = ctk.CTkLabel(r, textvariable=v_size, font=F_BODY, text_color=MUTED, width=28)
    lbl_size.pack(side="left", padx=(6, 0))
    switch(r, "Automatisch", v_auto).pack(side="right")
    sl_size = ctk.CTkSlider(c, from_=6, to=120, number_of_steps=114, variable=v_size,
                            button_color=ACCENT, button_hover_color=ACCENT_HOVER,
                            progress_color=ACCENT)
    sl_size.pack(fill="x", pady=(6, 0))
    r = row(c, (10, 0))
    segmented(r, list(ALIGN), v_align).pack(fill="x")

    _, c = card(col_a, "QR-Code, Barcode & Bild")
    ent_qr = ctk.CTkEntry(c, placeholder_text="Link oder Text für den QR-Code", font=F_BODY,
                          height=34, corner_radius=8, border_color=BORDER)
    ent_qr.pack(fill="x")
    ent_qr.bind("<KeyRelease>", lambda e: v_qr.set(ent_qr.get()))
    r = row(c, (8, 0))
    ent_bc = ctk.CTkEntry(r, placeholder_text="Zahlen oder Text für den Barcode", font=F_BODY,
                          height=34, corner_radius=8, border_color=BORDER)
    ent_bc.pack(side="left", fill="x", expand=True)
    ent_bc.bind("<KeyRelease>", lambda e: v_bc.set(ent_bc.get()))
    segmented(r, ["Code 128", "EAN-13"], v_bctype).pack(side="left", padx=(8, 0))

    r = row(c, (10, 0))
    lbl_img = ctk.CTkLabel(r, text="Kein Bild", font=F_SMALL, text_color=MUTED, anchor="w")

    def choose_image():
        p = filedialog.askopenfilename(
            title="Bild wählen",
            filetypes=[("Bilder", "*.png *.jpg *.jpeg *.gif *.bmp *.webp *.tif *.tiff"), ("Alle", "*")])
        if p:
            v_img.set(p)
            name = Path(p).name
            lbl_img.configure(text=name if len(name) < 14 else name[:11] + "…", text_color=TEXT)

    def clear_image():
        v_img.set("")
        lbl_img.configure(text="Kein Bild", text_color=MUTED)

    def use_logo():
        v_photo.set(False)
        v_img.set(str(LOGO_FILE))
        lbl_img.configure(text="Mein Logo", text_color=TEXT)

    soft_button(r, "Bild wählen …", choose_image, 110).pack(side="left")
    if LOGO_FILE.exists():
        soft_button(r, "Mein Logo", use_logo, 86).pack(side="left", padx=(6, 0))
    soft_button(r, "✕", clear_image, 32).pack(side="left", padx=(6, 10))
    lbl_img.pack(side="left", fill="x", expand=True)
    r = row(c, (10, 0))
    switch(r, "Fotomodus (Graustufen rastern)", v_photo).pack(side="left")

    _, c = card(col_b, "Etikett")

    def change_kind(choice):
        state["len"][len_key(state.get("kind_prev", "Normal"))] = v_len.get()
        state["kind_prev"] = choice
        v_len.set(state["len"][len_key(choice)])
        show_kind()

    state["kind_prev"] = v_kind.get()
    kind_seg = segmented(c, list(KIND), v_kind, change_kind)
    kind_seg.pack(fill="x", pady=(0, 10))
    r = len_row = row(c, (0, 0))
    lbl_len_title = ctk.CTkLabel(r, text="Länge", font=F_BODY, text_color=TEXT)
    lbl_len_title.pack(side="left")
    lbl_len = ctk.CTkLabel(r, text="", font=F_BODY, text_color=MUTED)
    lbl_len.pack(side="left", padx=(6, 0))
    def preset():
        if v_kind.get() == "Normal":
            v_len.set(MODELS[v_model.get()][1])
            if is_wide():
                v_h.set(MODELS[v_model.get()][2])
        else:
            v_len.set(CABLE_TOTAL_MM)
            v_flag.set(CABLE_FLAG_MM)
            v_side.set("Rechts" if CABLE_SIDE == "right" else "Links")
            v_double.set(True)

    def len_range():
        return (20, 50) if is_wide() else (10, 150)

    def step_len(d):
        try:
            cur = int(v_len.get())
        except (tk.TclError, ValueError):
            cur = 28
        lo, hi = len_range()
        v_len.set(max(lo, min(hi, cur + d)))

    def step_h(d):
        try:
            cur = int(v_h.get())
        except (tk.TclError, ValueError):
            cur = 30
        v_h.set(max(10, min(80, cur + d)))

    btn_preset = soft_button(r, "28 mm", preset, 84)
    btn_preset.pack(side="right")
    soft_button(r, "+", lambda: step_len(1), 30).pack(side="right", padx=(0, 8))
    soft_button(r, "−", lambda: step_len(-1), 30).pack(side="right", padx=(0, 4))
    sl_len = ctk.CTkSlider(c, from_=10, to=150, number_of_steps=140, variable=v_len,
                           button_color=ACCENT, button_hover_color=ACCENT_HOVER,
                           progress_color=ACCENT)
    sl_len.pack(fill="x", pady=(8, 0))

    height_box = ctk.CTkFrame(c, fg_color="transparent")
    r = row(height_box, (12, 0))
    ctk.CTkLabel(r, text="Höhe", font=F_BODY, text_color=TEXT).pack(side="left")
    lbl_h = ctk.CTkLabel(r, text="", font=F_BODY, text_color=MUTED)
    lbl_h.pack(side="left", padx=(6, 0))
    soft_button(r, "+", lambda: step_h(1), 30).pack(side="right")
    soft_button(r, "−", lambda: step_h(-1), 30).pack(side="right", padx=(0, 4))
    ctk.CTkSlider(height_box, from_=10, to=80, number_of_steps=70, variable=v_h,
                  button_color=ACCENT, button_hover_color=ACCENT_HOVER,
                  progress_color=ACCENT).pack(fill="x", pady=(8, 0))

    cable_box = ctk.CTkFrame(c, fg_color="transparent")
    r = row(cable_box, (12, 0))
    ctk.CTkLabel(r, text="Fahne (bedruckt)", font=F_BODY, text_color=TEXT).pack(side="left")
    lbl_flag = ctk.CTkLabel(r, text="", font=F_BODY, text_color=MUTED)
    lbl_flag.pack(side="left", padx=(6, 0))
    ctk.CTkSlider(cable_box, from_=10, to=80, number_of_steps=70, variable=v_flag,
                  button_color=ACCENT, button_hover_color=ACCENT_HOVER,
                  progress_color=ACCENT).pack(fill="x", pady=(8, 0))
    r = row(cable_box, (10, 0))
    ctk.CTkLabel(r, text="Fahne", font=F_BODY, text_color=TEXT).pack(side="left")
    segmented(r, ["Links", "Rechts"], v_side).pack(side="left", padx=(8, 0))
    r = row(cable_box, (10, 0))
    switch(r, "Text in beiden Fahnenhälften (2 × 37 mm)", v_double).pack(side="left")

    def show_kind():
        cable = v_kind.get() == "Kabel"
        wide = is_wide()
        lo, hi = len_range()
        val = v_len.get()
        sl_len.configure(from_=lo, to=hi, number_of_steps=hi - lo)
        v_len.set(max(lo, min(hi, val)))
        if wide:
            kind_seg.pack_forget()
            height_box.pack(fill="x", after=sl_len)
            lbl_len_title.configure(text="Breite")
            m = MODELS[v_model.get()]
            btn_preset.configure(text=f"{m[1]}×{m[2]} mm")
        else:
            height_box.pack_forget()
            kind_seg.pack(fill="x", pady=(0, 10), before=len_row)
            lbl_len_title.configure(text="Gesamtlänge" if cable else "Länge")
            btn_preset.configure(text="74+35 mm" if cable else f"{MODELS[v_model.get()][1]} mm")
        if state.get("canvas") is not None:
            state["canvas"].configure(height=230 if wide else 170)
        if cable:
            cable_box.pack(fill="x", after=cable_anchor)
        else:
            cable_box.pack_forget()

    cable_anchor = ctk.CTkFrame(c, fg_color="transparent", height=0)
    cable_anchor.pack(fill="x")
    for text, var in (("Rahmen", v_border), ("Invertieren (weiß auf schwarz)", v_invert),
                      ("Um 180° drehen", v_rot)):
        r = row(c, (10, 0))
        switch(r, text, var).pack(side="left")
    # Kästchen und Kreis zum Abhaken
    r = row(c, (10, 0))
    switch(r, "Kästchen (☐) zum Abhaken", v_checkbox).pack(side="left")
    r = row(c, (10, 0))
    switch(r, "Kreis (○) zum Abhaken", v_circle).pack(side="left")
    # Position der Grafik: links oder rechts
    r = row(c, (8, 0))
    ctk.CTkLabel(r, text="Position Kästchen/Kreis", font=F_BODY, text_color=TEXT).pack(side="left")
    segmented(r, ["Links", "Rechts"], v_symbol_side).pack(side="left", padx=(8, 0))
    # Feinjustierung der Grafik
    sym_txt = {}

    def show_sym_offset():
        for key, var in (("x", v_sym_offx), ("y", v_sym_offy)):
            v = var.get()
            sym_txt[key].configure(text=f"{v:+.1f} mm" if v else "0 mm")

    def change_sym_offset(key, d):
        var, lim = (v_sym_offx, 10.0) if key == "x" else (v_sym_offy, 5.0)
        var.set(0.0 if d is None else max(-lim, min(lim, round(var.get() + d, 1))))
        show_sym_offset()

    for key, label, hint in (("x", "X", "← / →"), ("y", "Y", "↑ / ↓")):
        r = row(c, (4, 0))
        ctk.CTkLabel(r, text=label, font=F_BODY, width=18, text_color=TEXT).pack(side="left")
        soft_button(r, "−", lambda k=key: change_sym_offset(k, -0.5), 30).pack(side="left", padx=(6, 0))
        sym_txt[key] = ctk.CTkLabel(r, text="0 mm", font=F_BODY, width=64, text_color=TEXT)
        sym_txt[key].pack(side="left")
        soft_button(r, "+", lambda k=key: change_sym_offset(k, 0.5), 30).pack(side="left")
        ctk.CTkLabel(r, text=hint, font=F_SMALL, text_color=MUTED).pack(side="left", padx=(10, 0))
    r = row(c, (4, 0))
    soft_button(r, "Grafik-Position zurücksetzen",
                lambda: (change_sym_offset("x", None), change_sym_offset("y", None)),
                190).pack(side="left")
    ctk.CTkLabel(c, text="Schritt 0,5 mm · nur für Kästchen/Kreis", font=F_SMALL,
                 text_color=MUTED, anchor="w").pack(fill="x", pady=(2, 0))
    show_sym_offset()

    ctk.CTkLabel(c, text="Position korrigieren (gesamtes Etikett)", font=F_BODY, text_color=TEXT,
                 anchor="w").pack(fill="x", pady=(14, 0))
    off_txt = {}

    def show_offset():
        for key, var in (("x", v_offx), ("y", v_offy)):
            v = var.get()
            off_txt[key].configure(text=f"{v:+.1f} mm" if v else "0 mm")

    def change_offset(key, d):
        var, lim = (v_offx, 10.0) if key == "x" else (v_offy, 5.0)
        var.set(0.0 if d is None else max(-lim, min(lim, round(var.get() + d, 1))))
        state["offset"][model()] = [v_offx.get(), v_offy.get()]
        show_offset()

    for key, label, hint in (("x", "X", "← links / rechts →"), ("y", "Y", "↑ oben / unten ↓")):
        r = row(c, (6, 0))
        ctk.CTkLabel(r, text=label, font=F_BODY, width=18, text_color=TEXT).pack(side="left")
        soft_button(r, "−", lambda k=key: change_offset(k, -0.5), 30).pack(side="left", padx=(6, 0))
        off_txt[key] = ctk.CTkLabel(r, text="0 mm", font=F_BODY, width=64, text_color=TEXT)
        off_txt[key].pack(side="left")
        soft_button(r, "+", lambda k=key: change_offset(k, 0.5), 30).pack(side="left")
        ctk.CTkLabel(r, text=hint, font=F_SMALL, text_color=MUTED).pack(side="left", padx=(10, 0))
    r = row(c, (6, 0))
    soft_button(r, "Position zurücksetzen", lambda: (change_offset("x", None), change_offset("y", None)),
                170).pack(side="left")
    ctk.CTkLabel(c, text="Schritt 0,5 mm · wird für jeden Drucker gemerkt", font=F_SMALL,
                 text_color=MUTED, anchor="w").pack(fill="x", pady=(4, 0))
    show_offset()
    show_kind()

    # Stapeldruck
    stapel_card, c = card(right, "Stapeldruck (Excel / CSV)", pady=(12, 0))
    r = row(c, (0, 0))
    lbl_table = ctk.CTkLabel(r, text="Keine Datei geladen", font=F_SMALL, text_color=MUTED, anchor="w")
    merge_box = ctk.CTkFrame(c, fg_color="transparent")
    v_merge = tk.StringVar(value="Untereinander")
    batch_box = ctk.CTkFrame(c, fg_color="transparent")
    PICK_TEXT, PICK_QR, PICK_BC = "Spalte in Text einfügen", "QR aus Spalte", "Barcode aus Spalte"
    v_pick_bc = tk.StringVar(value=PICK_BC)

    def bc_col(name):
        v_pick_bc.set(PICK_BC)
        ent_bc.delete(0, "end")
        if name != "– kein Barcode –":
            ent_bc.insert(0, "{" + name + "}")
        v_bc.set(ent_bc.get())

    v_pick_text = tk.StringVar(value=PICK_TEXT)
    v_pick_qr = tk.StringVar(value=PICK_QR)

    def insert_col(name):
        v_pick_text.set(PICK_TEXT)
        txt.insert("insert", "{" + name + "}")
        schedule()

    def qr_col(name):
        v_pick_qr.set(PICK_QR)
        ent_qr.delete(0, "end")
        if name != "– kein QR –":
            ent_qr.insert(0, "{" + name + "}")
        v_qr.set(ent_qr.get())

    menu_kw = dict(font=F_SMALL, fg_color=SOFT, button_color=SOFT, button_hover_color=SOFT_HOVER,
                   text_color=ACCENT, dropdown_font=F_BODY, height=30)
    om_text = ctk.CTkOptionMenu(batch_box, variable=v_pick_text, values=["-"], command=insert_col,
                                **menu_kw)
    om_text.pack(side="left", fill="x", expand=True, pady=(10, 0))
    om_qr = ctk.CTkOptionMenu(batch_box, variable=v_pick_qr, values=["-"], command=qr_col, **menu_kw)
    om_qr.pack(side="left", fill="x", expand=True, padx=(8, 0), pady=(10, 0))
    om_bc = ctk.CTkOptionMenu(batch_box, variable=v_pick_bc, values=["-"], command=bc_col, **menu_kw)
    om_bc.pack(side="left", fill="x", expand=True, padx=(8, 0), pady=(10, 0))
    btn_all = ctk.CTkButton(r, text="Alle drucken", font=F_BTN, height=34, width=150, corner_radius=10,
                            fg_color=ACCENT, hover_color=ACCENT_HOVER)

    def read_files(paths) -> list:
        parts, errors = [], []
        for p in paths:
            try:
                names, rows = load_table(p)
                parts.append((Path(p).name, names, rows))
            except Exception as e:  # noqa: BLE001
                errors.append(f"{Path(p).name}: {e}")
        if errors:
            messagebox.showerror("Nicht alle Dateien konnten gelesen werden",
                                 "\n".join(errors) + ("\n\nDie übrigen Dateien wurden geladen." if parts else ""))
        return parts

    def show_table(parts, keep_row=False):
        state["parts"] = parts
        side = v_merge.get() == "Nebeneinander" and len(parts) > 1
        names, rows = merge_side(parts) if side else merge_tables(parts)
        state["table"] = (names, rows, ", ".join(p[0] for p in parts))
        if not keep_row:
            state["row"] = 0
        state["row"] = min(state.get("row", 0), len(rows) - 1)
        om_text.configure(values=names)
        om_qr.configure(values=["– kein QR –"] + names)
        om_bc.configure(values=["– kein Barcode –"] + names)
        if len(parts) == 1:
            name = parts[0][0]
            info = f"{name if len(name) < 20 else name[:17] + '…'}  ·  {len(rows)} Zeilen"
        else:
            info = f"{len(parts)} Dateien {'nebeneinander' if side else 'untereinander'}  ·  {len(rows)} Zeilen"
        lbl_table.configure(text=info, text_color=TEXT)
        if len(parts) > 1:
            merge_box.pack(fill="x", pady=(10, 0), before=batch_box) if batch_box.winfo_manager() \
                else merge_box.pack(fill="x", pady=(10, 0))
        else:
            merge_box.pack_forget()
        root.after(50, fit_height)
        if "{" not in txt.get("1.0", "end"):
            txt.delete("1.0", "end")
            txt.insert("1.0", "{" + names[0] + "}")
        batch_box.pack(fill="x")
        btn_add.pack(side="left", padx=(0, 6), after=btn_load)
        btn_all.pack(side="right")
        nav.pack(side="left", padx=(12, 0))
        schedule()

    def ask_files(title):
        return filedialog.askopenfilenames(
            title=title, filetypes=[("Excel / CSV", "*.xlsx *.xlsm *.csv *.txt"), ("Alle", "*")])

    def load_file():
        paths = ask_files("Excel- oder CSV-Dateien wählen (mehrere mit Cmd-Klick)")
        if paths:
            parts = read_files(paths)
            if parts:
                show_table(parts)

    def add_file():
        paths = ask_files("Weitere Excel- oder CSV-Dateien anhängen")
        if paths:
            parts = read_files(paths)
            if parts:
                show_table(state.get("parts", []) + parts, keep_row=True)

    def clear_file():
        state["table"] = None
        state["parts"] = []
        btn_add.pack_forget()
        merge_box.pack_forget()
        lbl_table.configure(text="Keine Datei geladen", text_color=MUTED)
        batch_box.pack_forget()
        btn_all.pack_forget()
        nav.pack_forget()
        schedule()

    def fit_height():
        root.update_idletasks()
        need, have = root.winfo_reqheight(), root.winfo_height()
        if need > have:
            h = min(need + 8, root.winfo_screenheight() - 80)
            root.geometry(f"{root.winfo_width()}x{h}")

    def change_merge(_=None):
        if state.get("parts"):
            show_table(state["parts"], keep_row=True)

    ctk.CTkLabel(merge_box, text="Dateien verbinden", font=F_BODY, text_color=TEXT).pack(side="left")
    segmented(merge_box, ["Untereinander", "Nebeneinander"], v_merge, change_merge).pack(
        side="left", padx=(8, 0))
    ctk.CTkLabel(merge_box, text="Nebeneinander = Zeile 1 + Zeile 1 auf ein Etikett", font=F_SMALL,
                 text_color=MUTED).pack(side="left", padx=(10, 0))

    btn_load = soft_button(r, "Datei laden …", load_file, 110)
    btn_load.pack(side="left", padx=(0, 6))
    btn_add = soft_button(r, "+ Datei", add_file, 70)
    soft_button(r, "✕", clear_file, 32).pack(side="left", padx=(0, 10))
    lbl_table.pack(side="left", fill="x", expand=True)

    # --- Rechte Spalte: Vorschau + Drucker (+ Stapeldruck darunter) -------
    stapel_card.pack_forget()

    pv_card = ctk.CTkFrame(right, fg_color=CARD, corner_radius=14, border_width=1, border_color=BORDER)
    pv_card.pack(fill="x", pady=(0, 12))
    r = ctk.CTkFrame(pv_card, fg_color="transparent")
    r.pack(fill="x", padx=16, pady=(12, 0))
    ctk.CTkLabel(r, text="VORSCHAU", font=F_CAP, text_color=MUTED).pack(side="left")
    nav = ctk.CTkFrame(r, fg_color="transparent")

    def move_row(d):
        if state["table"]:
            state["row"] = (state["row"] + d) % len(state["table"][1])
            schedule()

    soft_button(nav, "◀", lambda: move_row(-1), 28).pack(side="left")
    ctk.CTkLabel(nav, textvariable=v_row, font=F_SMALL, text_color=TEXT, width=110).pack(side="left")
    soft_button(nav, "▶", lambda: move_row(1), 28).pack(side="left")
    ctk.CTkLabel(r, textvariable=v_info, font=F_SMALL, text_color=MUTED).pack(side="right")
    canvas = tk.Canvas(pv_card, highlightthickness=0, bd=0,
                       height=230 if is_wide() else 170)
    state["canvas"] = canvas
    canvas.pack(fill="x", padx=16, pady=(6, 14))
    lbl_notes = ctk.CTkLabel(pv_card, textvariable=v_notes, font=F_SMALL, text_color=WARN,
                             wraplength=560, justify="left")

    _, c = card(right, "Drucker", pady=(0, 0))

    def change_model(choice):
        if state["busy"]:
            v_model.set(state["model_prev"])
            return
        prev = state["model_prev"]
        state["addrs"][MODELS[prev][0]] = state["address"]
        state["len"][key_for(v_kind.get(), MODELS[prev][0])] = v_len.get()
        state["model_prev"] = choice
        if is_wide() and v_kind.get() == "Kabel":
            v_kind.set("Normal")
            state["kind_prev"] = "Normal"
        if MODELS[prev][0] in state["h"]:
            state["h"][MODELS[prev][0]] = v_h.get()
        if model() in state["h"]:
            v_h.set(state["h"][model()])
        state["address"] = state["addrs"][model()]
        v_media.set("Schwarze Markierung" if state["media"][model()] == "black" else "Lücke")
        v_offx.set(state["offset"][model()][0])
        v_offy.set(state["offset"][model()][1])
        show_offset()
        v_len.set(state["len"][len_key()])
        show_kind()
        set_busy(False, "Noch nicht verbunden" if not state["address"]
                 else "Bekannter Drucker – noch nicht geprüft", "idle")
        if model() == "fichero" and not lib_ok:
            v_printer.set("Paket „fichero-printer“ fehlt – nur Vorschau möglich")
            dot.configure(text_color=DOT["error"])
        save_cfg()

    state["model_prev"] = v_model.get()
    r = row(c, (0, 4))
    ctk.CTkLabel(r, text="Modell", font=F_BODY, text_color=TEXT).pack(side="left")
    segmented(r, list(MODELS), v_model, change_model).pack(side="left", padx=(8, 0))
    r = row(c, (8, 0))
    dot = ctk.CTkLabel(r, text="●", font=ctk.CTkFont(size=16), text_color=DOT["idle"])
    dot.pack(side="left")
    ctk.CTkLabel(r, textvariable=v_printer, font=F_BODY, text_color=TEXT).pack(side="left", padx=(6, 0))
    btn_scan = soft_button(r, "Drucker suchen", None, 130)
    btn_scan.pack(side="right")
    btn_disc = soft_button(r, "Trennen", None, 80)
    btn_disc.pack(side="right", padx=(0, 8))

    def change_media(choice):
        state["media"][model()] = MEDIA_DE.get(choice, "gap")
        save_cfg()

    r = row(c, (12, 0))
    ctk.CTkLabel(r, text="Trennung", font=F_BODY, text_color=TEXT).pack(side="left")
    segmented(r, list(MEDIA_DE), v_media, change_media).pack(side="left", padx=(8, 0))
    ctk.CTkLabel(r, text="wie die Etiketten auf der Rolle getrennt sind", font=F_SMALL,
                 text_color=MUTED).pack(side="left", padx=(10, 0))

    r = row(c, (12, 0))
    ctk.CTkLabel(r, text="Dichte", font=F_BODY, text_color=TEXT).pack(side="left")
    segmented(r, list(DENSITY), v_density).pack(side="left", padx=(8, 18))
    ctk.CTkLabel(r, text="Kopien", font=F_BODY, text_color=TEXT).pack(side="left")

    def change_copies(d):
        v_copies.set(max(1, min(50, v_copies.get() + d)))

    soft_button(r, "−", lambda: change_copies(-1), 30).pack(side="left", padx=(8, 0))
    ctk.CTkLabel(r, textvariable=v_copies, font=F_BODY, width=30, text_color=TEXT).pack(side="left")
    soft_button(r, "+", lambda: change_copies(1), 30).pack(side="left")

    btn_print = ctk.CTkButton(r, text="Drucken", font=F_BTN, height=40, width=120, corner_radius=10,
                              fg_color=ACCENT, hover_color=ACCENT_HOVER)
    btn_print.pack(side="right")
    btn_save = soft_button(r, "Als PNG", None, 90)
    btn_save.pack(side="right", padx=(10, 8))
    stapel_card.pack(fill="x", pady=(12, 0))

    # --- Logik -------------------------------------------------------------
    def current_label(row_idx: int | None = None) -> Label:
        def safe_int(var, default):
            try:
                return int(var.get())
            except (tk.TclError, ValueError):
                return default
        lb = Label(
            length_mm=max(10, min(WIDE_HEAD_MM if is_wide() else 200, safe_int(v_len, 30))),
            height_px=max(10, min(80, safe_int(v_h, 30))) * DOTS_PER_MM if is_wide() else HEAD_PX,
            text=txt.get("1.0", "end-1c"),
            font=v_font.get(), bold=v_bold.get(),
            font_size=max(6, safe_int(v_size, 40)), auto_size=v_auto.get(),
            align=ALIGN.get(v_align.get(), "center"), qr=v_qr.get(), image_path=v_img.get(),
            barcode=v_bc.get(), barcode_type="ean13" if v_bctype.get() == "EAN-13" else "code128",
            photo_mode=v_photo.get(), border=v_border.get(), invert=v_invert.get(),
            rotate180=v_rot.get(), kind="normal" if is_wide() else KIND.get(v_kind.get(), "normal"),
            flag_mm=safe_int(v_flag, 40), flag_side="right" if v_side.get() == "Rechts" else "left",
            double=v_double.get(), offset_x_mm=v_offx.get(), offset_y_mm=v_offy.get(),
            checkbox=v_checkbox.get(), circle=v_circle.get(),
            symbol_side="right" if v_symbol_side.get() == "Rechts" else "left",
            symbol_offset_x_mm=v_sym_offx.get(), symbol_offset_y_mm=v_sym_offy.get())
        if state["table"]:
            rows = state["table"][1]
            row = rows[(state["row"] if row_idx is None else row_idx) % len(rows)]
            lb = replace(lb, text=fill_placeholders(lb.text, row), qr=fill_placeholders(lb.qr, row),
                         barcode=fill_placeholders(lb.barcode, row),
                         notes=[])
        return lb

    def themed(pair):
        return pair[1] if ctk.get_appearance_mode() == "Dark" else pair[0]

    def redraw():
        state["job"] = None
        lb = current_label()
        img = render_label(lb)
        state["label_img"] = (img, lb)
        if lb.auto_size and v_size.get() != lb.font_size:
            v_size.set(lb.font_size)
        sl_size.configure(state="disabled" if lb.auto_size else "normal",
                          button_color=BORDER if lb.auto_size else ACCENT)
        lbl_len.configure(text=f"{v_len.get() if is_wide() else lb.length_mm} mm")
        lbl_flag.configure(text=f"{min(lb.flag_mm, lb.length_mm)} mm")
        if state["table"]:
            v_row.set(f"Zeile {state['row'] + 1} / {len(state['table'][1])}")
            btn_all.configure(text="Abbrechen" if state["batch"]
                              else f"Alle {len(state['table'][1])} drucken")
        v_notes.set("⚠  " + "  ".join(lb.notes) if lb.notes else "")
        if lb.notes:
            lbl_notes.pack(anchor="w", padx=16, pady=(0, 10), after=canvas)
        else:
            lbl_notes.pack_forget()
        if is_wide():
            breite = str(lb.height_px // DOTS_PER_MM)
            lbl_h.configure(text=f"{breite} mm")
        else:
            breite = "12,5" if lb.kind == "cable" else str(MODELS[v_model.get()][2])
        shown_len = v_len.get() if is_wide() else lb.length_mm
        v_info.set(f"{shown_len} × {breite} mm  ·  {img.width} × {img.height} Punkte")

        canvas.configure(bg=themed(TRAY))
        cw, ch = max(canvas.winfo_width(), 200), max(canvas.winfo_height(), 150)
        z = min((cw - 60) / img.width, (ch - 60) / img.height, 6)
        zoom = int(z) if z >= 1 else max(z, 0.2)

        def scaled(im):
            size = (max(1, round(im.width * zoom)), max(1, round(im.height * zoom)))
            return im.resize(size, Image.NEAREST if zoom >= 1 else Image.LANCZOS).convert("RGB")

        big = scaled(img)
        state["preview"] = ImageTk.PhotoImage(big)
        canvas.delete("all")
        x0, y0 = (cw - big.width) // 2, (ch - big.height) // 2
        pad = 0 if is_wide() else round(2 * zoom)
        shadow = "#0b0c0e" if ctk.get_appearance_mode() == "Dark" else "#d7dbe2"
        top, bot = y0 - pad - 6, y0 + big.height + pad + 6
        if lb.kind == "cable":
            fx0, fx1 = x0 + round(lb.flag_region[0] * zoom), x0 + round(lb.flag_region[1] * zoom)
            inset = (bot - top) // 5
            parts = [(fx0 - (6 if fx0 == x0 else 0), top, fx1 + (6 if fx1 == x0 + big.width else 0), bot)]
            if fx0 > x0:
                parts.append((x0 - 6, top + inset, fx0, bot - inset))
            if fx1 < x0 + big.width:
                parts.append((fx1, top + inset, x0 + big.width + 6, bot - inset))
        else:
            hx = round(max(0, v_len.get() - WIDE_HEAD_MM) * DOTS_PER_MM / 2 * zoom) if is_wide() else 0
            parts = [(x0 - 6 - hx, top, x0 + big.width + 6 + hx, bot)]
        for a, b, c_, d in parts:
            canvas.create_rectangle(a + 3, b + 4, c_ + 3, d + 4, fill=shadow, outline="")
        for a, b, c_, d in parts:
            canvas.create_rectangle(a, b, c_, d, fill="white", outline=themed(BORDER))
        if lb.kind == "cable":
            crop = img.crop((lb.flag_region[0], 0, lb.flag_region[1], img.height))
            big_f = scaled(crop)
            state["preview"] = ImageTk.PhotoImage(big_f)
            canvas.create_image(fx0, y0, anchor="nw", image=state["preview"])
            if lb.double:
                mid = (fx0 + fx1) // 2
                canvas.create_line(mid, top, mid, bot, fill="#9ca3af", dash=(4, 4))
        else:
            canvas.create_image(x0, y0, anchor="nw", image=state["preview"])
        if not (lb.text.strip() or lb.qr.strip() or lb.barcode.strip() or lb.image_path):
            hx = x0 + round((lb.flag_region[0] + lb.flag_region[1]) * zoom / 2)
            canvas.create_text(hx, y0 + big.height // 2, text="Text eingeben …", fill="#9ca3af",
                               font=(None, 15))

    def schedule(*_):
        if state["job"]:
            root.after_cancel(state["job"])
        state["job"] = root.after(120, redraw)

    for var in (v_len, v_font, v_bold, v_size, v_auto, v_align, v_qr, v_bc, v_bctype, v_offx, v_offy, v_img, v_photo,
                v_border, v_invert, v_rot, v_kind, v_flag, v_side, v_double, v_h,
                v_checkbox, v_circle, v_symbol_side, v_sym_offx, v_sym_offy):
        var.trace_add("write", schedule)
    txt.bind("<KeyRelease>", schedule)
    canvas.bind("<Configure>", schedule)

    def save_cfg():
        state["len"][len_key()] = v_len.get()
        if model() in state["h"]:
            state["h"][model()] = v_h.get()
        state["addrs"][model()] = state["address"]
        data = {"printer": v_model.get(), "address": state["addrs"]["fichero"],
                "p22_address": state["addrs"]["p22"], "p22_length_mm": state["len"]["NormalP22"],
                "b1_address": state["addrs"]["b1"], "b1_length_mm": state["len"]["NormalB1"],
                "m110_address": state["addrs"]["m110"], "m110_length_mm": state["len"]["NormalM110"],
                "b1_height_mm": state["h"]["b1"], "m110_height_mm": state["h"]["m110"],
                "length_mm": state["len"]["Normal"],
                "cable_length_mm": state["len"]["Kabel"], "kind": v_kind.get(),
                "flag_mm": v_flag.get(), "flag_side": v_side.get(), "double": v_double.get(),
                "font": v_font.get(),
                "bold": v_bold.get(), "font_size": v_size.get(), "auto_size": v_auto.get(),
                "align": ALIGN.get(v_align.get(), "center"), "border": v_border.get(),
                "rotate180": v_rot.get(), "density": v_density.get(),
                "media": state["media"], "barcode_type": v_bctype.get(), "offset": state["offset"],
                "checkbox": v_checkbox.get(), "circle": v_circle.get(),
                "symbol_side": v_symbol_side.get(),
                "symbol_offset_x_mm": v_sym_offx.get(), "symbol_offset_y_mm": v_sym_offy.get(),
                "appearance": APPEARANCE.get(v_appearance.get(), "system"),
                "version": APP_VERSION}
        try:
            CONFIG_FILE.write_text(json.dumps(data, indent=2))
        except OSError:
            pass

    def set_busy(busy: bool, msg: str = "", kind: str | None = None):
        state["busy"] = busy
        for b in (btn_scan, btn_print):
            b.configure(state="disabled" if busy else "normal")
        btn_disc.configure(state="disabled" if busy or not state["address"] else "normal")
        btn_print.configure(text="Bitte warten …" if busy else "Drucken")
        if not busy:
            state["batch"] = False
        btn_all.configure(state="normal" if (not busy or state["batch"]) else "disabled")
        if state["table"]:
            btn_all.configure(text="Abbrechen" if state["batch"]
                              else f"Alle {len(state['table'][1])} drucken")
        if msg:
            v_printer.set(msg)
        dot.configure(text_color=DOT[kind or ("busy" if busy else "idle")])

    def need_lib() -> bool:
        if model() in ("p22", "b1", "m110"):
            return True
        if not lib_ok:
            messagebox.showerror(
                "Bibliothek fehlt",
                "Das Paket „fichero-printer“ ist nicht installiert.\n"
                "Bitte das Programm über start.command starten.")
        return lib_ok

    def scan():
        if state["busy"] or not need_lib():
            return
        set_busy(True, f"Suche {v_model.get()} … (bis zu 8 Sekunden)")
        if model() == "m110":
            worker.submit(PrinterWorker.m110_scan(state["address"]), "scan")
        elif model() == "b1":
            worker.submit(PrinterWorker.b1_scan(state["address"]), "scan")
        elif model() == "p22":
            worker.submit(PrinterWorker.p22_scan(state["address"]), "scan")
        else:
            worker.submit(PrinterWorker.scan_and_info(state["address"]), "scan")

    def do_print():
        if state["busy"] or not need_lib() or not state["label_img"]:
            return
        img, lb = state["label_img"]
        printable = to_print_orientation(img, lb.rotate180, upright=is_wide())
        n = max(1, min(50, v_copies.get()))
        set_busy(True, f"Drucke {n} Etikett{'en' if n > 1 else ''} …")
        PrinterWorker.set_media(state["media"][model()])
        dens = DENSITY.get(v_density.get(), 2)
        if model() == "m110":
            worker.submit(PrinterWorker.m110_print(state["address"], printable, dens, n), "print")
        elif model() == "b1":
            worker.submit(PrinterWorker.b1_print(state["address"], printable, dens, n), "print")
        elif model() == "p22":
            worker.submit(PrinterWorker.p22_print(
                state["address"], printable, dens, n, *paper_mm(lb)), "print")
        else:
            worker.submit(PrinterWorker.print_image(state["address"], printable, dens, n), "print")

    def paper_mm(lb: Label) -> tuple[float, float]:
        width = 12.5 if lb.kind == "cable" else MODELS[v_model.get()][2]
        return width, float(max(10, lb.length_mm))

    def save_png():
        if not state["label_img"]:
            return
        p = filedialog.asksaveasfilename(defaultextension=".png", filetypes=[("PNG", "*.png")],
                                         initialfile="etikett.png")
        if p:
            state["label_img"][0].save(p)

    def print_all():
        if state["batch"]:
            state["cancel"] = True
            btn_all.configure(text="Breche ab …", state="disabled")
            return
        if state["busy"] or not need_lib() or not state["table"]:
            return
        rows = state["table"][1]
        n, copies = len(rows), max(1, min(50, v_copies.get()))
        total = n * copies
        if not messagebox.askyesno("Stapeldruck",
                                   f"{n} Etiketten" + (f" × {copies} Kopien" if copies > 1 else "")
                                   + f" drucken?\n\nInsgesamt {total} Etikett{'en' if total > 1 else ''}."):
            return
        images = []
        for i in range(n):
            lb = current_label(i)
            images.append(to_print_orientation(render_label(lb), lb.rotate180, upright=is_wide()))
        state["cancel"] = False
        state["batch"] = True
        set_busy(True, f"Starte Stapeldruck ({n} Etiketten) …")
        PrinterWorker.set_media(state["media"][model()])
        dens = DENSITY.get(v_density.get(), 2)
        progress = lambda msg: results.put(("progress", msg))  # noqa: E731
        cancelled = lambda: state["cancel"]  # noqa: E731
        if model() == "m110":
            worker.submit(PrinterWorker.m110_many(state["address"], images, dens, copies,
                                                  progress, cancelled), "batch")
        elif model() == "b1":
            worker.submit(PrinterWorker.b1_many(state["address"], images, dens, copies,
                                                  progress, cancelled), "batch")
        elif model() == "p22":
            worker.submit(PrinterWorker.p22_many(state["address"], images, dens, copies,
                                                 *paper_mm(current_label(0)), progress, cancelled), "batch")
        else:
            worker.submit(PrinterWorker.print_many(state["address"], images, dens, copies,
                                                   progress, cancelled), "batch")

    def disconnect():
        if state["busy"]:
            return
        state["address"] = None
        state["addrs"][model()] = None
        save_cfg()
        set_busy(False, "Getrennt – der Drucker ist frei für andere Geräte", "idle")

    def has_content() -> bool:
        return bool(txt.get("1.0", "end-1c").strip() or v_qr.get().strip()
                    or v_bc.get().strip() or v_img.get())

    def clear_text():
        txt.delete("1.0", "end")
        txt.focus_set()
        schedule()

    def new_label():
        if (has_content() or state["table"]) and not messagebox.askyesno(
                "Neues Projekt", "Alles löschen und ein neues Projekt beginnen?\n\n"
                "Text, QR-Code, Barcode, Bild und die geladenen Stapeldruck-Dateien werden entfernt."):
            return
        if state["table"]:
            clear_file()
        txt.delete("1.0", "end")
        for ent, var in ((ent_qr, v_qr), (ent_bc, v_bc)):
            ent.delete(0, "end")
            var.set("")
        txt.focus_set()
        root.update_idletasks()
        for ent in (ent_qr, ent_bc):
            if not ent.get() and hasattr(ent, "_activate_placeholder"):
                ent._activate_placeholder()
        clear_image()
        txt.focus_set()
        schedule()

    soft_button(header_actions, "Text löschen", clear_text, 100).pack(side="left")
    ctk.CTkButton(header_actions, text="＋ Neues Projekt", command=new_label, font=F_BTN, height=30,
                  width=130, corner_radius=8, fg_color=ACCENT, hover_color=ACCENT_HOVER).pack(
        side="left", padx=(8, 0))
    root.bind_all("<Command-n>", lambda e: new_label())
    root.bind_all("<Control-n>", lambda e: new_label())

    btn_all.configure(command=print_all)
    btn_disc.configure(command=disconnect, state="normal" if state["address"] else "disabled")
    btn_scan.configure(command=scan)
    btn_print.configure(command=do_print)
    btn_save.configure(command=save_png)

    def explain(exc: Exception) -> str:
        name = type(exc).__name__
        msg = str(exc)
        if name == "M110NotFound":
            return (msg + " Eingeschaltet und direkt per USB-Kabel (ohne Hub) verbunden? "
                    "Details: ~/Library/Logs/Drucker Studio M110-Diagnose.txt")
        if name == "M110Error":
            return "M110: " + msg
        if name == "USBError" or name == "USBTimeoutError":
            return "USB-Fehler beim M110: " + msg
        if name == "B1NotFound":
            return "Kein Niimbot B1 gefunden – eingeschaltet und Niimbot-App geschlossen?"
        if name == "B1Timeout":
            return "Der B1 antwortet nicht – aus- und einschalten, dann erneut versuchen."
        if name == "B1Error":
            return "B1: " + (msg or "Verbindung fehlgeschlagen")
        if name == "P22NotFound":
            return ("Kein P22 gefunden – eingeschaltet, Labelnize-App geschlossen und "
                    "nicht in den Mac-Bluetooth-Einstellungen verbunden?")
        if name == "P22NotReady":
            return "Nicht bereit: " + msg
        if name == "P22Timeout":
            return "Der P22 antwortet nicht – aus- und einschalten, dann erneut versuchen."
        if name == "PrinterNotFound":
            return "Kein Drucker gefunden – eingeschaltet und in der Handy-App getrennt?"
        if name == "PrinterNotReady":
            return "Nicht bereit: " + status_de(msg.split(":", 1)[-1])
        if name == "PrinterTimeout":
            return "Keine Antwort – Drucker aus- und einschalten, dann erneut versuchen."
        if "Bluetooth" in msg or "CBManager" in msg or "powered off" in msg.lower():
            return "Bluetooth ist aus oder dem Terminal nicht erlaubt (Datenschutz → Bluetooth)."
        return f"Fehler: {msg or name}"

    def choose_device(options, tag):
        top = ctk.CTkToplevel(root, fg_color=CARD)
        top.title("Phomemo M110 auswählen")
        top.geometry(f"560x340+{root.winfo_rootx() + 380}+{root.winfo_rooty() + 160}")
        top.transient(root)
        ctk.CTkLabel(top, text="Welches Gerät ist dein Phomemo M110?", font=F_BTN,
                     text_color=TEXT).pack(anchor="w", padx=16, pady=(14, 2))
        ctk.CTkLabel(top, text="Meist „LabelPrinter“, „Phomemo“ oder „USB seriell“. Andere Drucker bitte nicht wählen.",
                     font=F_SMALL, text_color=MUTED).pack(anchor="w", padx=16)
        bar = ctk.CTkFrame(top, fg_color="transparent")
        bar.pack(side="bottom", fill="x", padx=16, pady=(0, 14))
        lb = tk.Listbox(top, activestyle="none", highlightthickness=0, bd=0, exportselection=False,
                        font=(None, 13), height=6, bg=themed(CARD), fg=themed(TEXT),
                        selectbackground=themed(ACCENT), selectforeground="white")
        lb.pack(fill="both", expand=True, padx=16, pady=10)
        for text_, _addr in options:
            lb.insert("end", text_)
        lb.selection_set(0)

        def ok(_=None):
            sel = lb.curselection()
            if not sel:
                return
            state["address"] = options[sel[0]][1]
            state["addrs"]["m110"] = state["address"]
            save_cfg()
            top.destroy()
            if tag == "print":
                do_print()
            elif tag == "batch":
                print_all()
            else:
                scan()

        def cancel(_=None):
            top.destroy()
            set_busy(False, "Kein M110 ausgewählt", "idle")

        ctk.CTkButton(bar, text="Diesen nehmen", command=ok, font=F_BODY, height=32, corner_radius=8,
                      fg_color=ACCENT, hover_color=ACCENT_HOVER).pack(side="right")
        soft_button(bar, "Abbrechen", cancel, 90).pack(side="right", padx=(0, 8))
        lb.bind("<Double-Button-1>", ok)
        top.bind("<Return>", ok)
        top.bind("<Escape>", cancel)
        top.protocol("WM_DELETE_WINDOW", cancel)
        top.after(150, lambda: (top.grab_set(), lb.focus_set()))

    def akku(b) -> str:
        return f"  ·  Akku {b} %" if isinstance(b, int) and b >= 0 else ""

    def poll():
        try:
            while True:
                tag, fut = results.get_nowait()
                if tag == "progress":
                    v_printer.set(fut)
                    continue
                exc = fut.exception()
                if exc and type(exc).__name__ == "M110Choose":
                    set_busy(False, "Bitte den M110 auswählen …", "busy")
                    choose_device(exc.options, tag)
                    continue
                if exc:
                    log.error("Fehler bei %s: %s", tag, explain(exc))
                    if type(exc).__name__ not in ("PrinterNotReady", "P22NotReady"):
                        state["address"] = None
                    set_busy(False, explain(exc), "error")
                    continue
                if tag == "scan":
                    addr, battery, status = fut.result()
                    state["address"] = addr
                    set_busy(False, f"Verbunden{akku(battery)}  ·  {status}", "ok")
                elif tag == "batch":
                    addr, battery, done, total = fut.result()
                    state["address"] = addr
                    msg = (f"Stapeldruck fertig ✓  {done} Etiketten" if done == total
                           else f"Abgebrochen nach {done} von {total} Etiketten")
                    set_busy(False, f"{msg}{akku(battery)}", "ok" if done == total else "idle")
                else:
                    addr, battery = fut.result()
                    state["address"] = addr
                    set_busy(False, f"Fertig gedruckt ✓{akku(battery)}", "ok")
                save_cfg()
        except queue.Empty:
            pass
        root.after(150, poll)

    def on_close():
        save_cfg()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.bind("<Command-p>" if sys.platform == "darwin" else "<Control-p>", lambda e: do_print())

    def arrow(event, d):
        if isinstance(root.focus_get(), (tk.Text, tk.Entry, tk.Listbox)):
            return None
        step = d * (10 if event.state & 0x1 else 1)
        if is_wide() and event.keysym in ("Up", "Down"):
            step_h(step)
        else:
            step_len(step)
        return "break"

    for key, d in (("<Right>", 1), ("<Up>", 1), ("<Left>", -1), ("<Down>", -1)):
        root.bind_all(key, lambda e, d=d: arrow(e, d))

    def leave_text(event):
        if not isinstance(event.widget, (tk.Text, tk.Entry, tk.Listbox)):
            try:
                if isinstance(root.focus_get(), (tk.Text, tk.Entry)):
                    root.focus_set()
            except (KeyError, tk.TclError):
                pass

    root.bind_all("<Button-1>", leave_text, add="+")
    if not lib_ok and model() == "fichero":
        v_printer.set("Paket „fichero-printer“ fehlt – nur Vorschau möglich")
        dot.configure(text_color=DOT["error"])
    root.after(100, redraw)
    root.after(150, poll)
    root.mainloop()


# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--testbild":
        lb = Label(text="Gewürze\nOregano", qr="https://example.com", border=True)
        render_label(lb).save(sys.argv[2])
        print("gespeichert:", sys.argv[2], lb.notes)
    else:
        run_gui()