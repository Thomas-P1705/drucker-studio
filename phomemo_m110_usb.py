"""
Treiber für den Phomemo M110 (auch M120/M220/M200) über USB.

Zwei Wege, automatisch gewählt:
1. Über den macOS-Drucker, den der Phomemo-Treiber anlegt (meist „LabelPrinter“,
   so druckt auch Labelife): Die Druckdaten gehen unverändert („raw“) per `lp` an
   diesen Drucker – macOS kümmert sich um den USB-Anschluss.
2. Direkt über USB (pyusb + libusb-package), falls kein solcher Drucker eingerichtet ist.
3. Über die serielle USB-Schnittstelle (/dev/cu.usbmodem…), als die sich viele M110 am Mac melden.
Findet die Automatik nichts Eindeutiges, kann man das Gerät aus einer Liste wählen
(Adresse „cups:<Name>“ oder „usb:<vid>:<pid>“).

Der M110 meldet sich per USB als Drucker-Gerät (USB-Druckerklasse 7, zusätzlich
eine serielle Schnittstelle). Die Druckdaten gehen an den Bulk-OUT-Endpunkt der
Drucker-Schnittstelle – angesprochen mit pyusb + libusb-package (kein Treiber nötig).

Druckbefehle wie im Open-Source-Projekt pyphomemo (MIT, github.com/mkuhlmann/pyphomemo)
bzw. phomemo-tools (vivier, „Dumping USB packets“):
  Geschwindigkeit 1B 4E 0D n, Dichte 1B 4E 04 n, Medium 1F 11 0A,
  Raster 1D 76 30 00 <Breite LE16> <Höhe LE16> <Daten>, Abschluss 1F F0 05 00 1F F0 03 00
Druckkopf 384 Punkte = 48 mm, Bit 1 = schwarz, MSB = linker Punkt, Etikett ungedreht.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from PIL import Image, ImageOps

HEAD_DOTS = 384
DENSITY_MAP = {0: 8, 1: 11, 2: 15}      # Hell / Normal / Dunkel → 1..15
SPEED = 0x05
MEDIA_GAPS = 0x0A
MEDIA_MARKS = 0x26                       # Etiketten mit schwarzer Markierung (phomemo-tools)
MEDIA = "gap"                            # wird von Drucker Studio gesetzt: "gap" oder "black"


def media_byte() -> int:
    return MEDIA_MARKS if MEDIA == "black" else MEDIA_GAPS
FOOTER = b"\x1f\xf0\x05\x00\x1f\xf0\x03\x00"
USB_CHUNK = 4096
DELAY_CMD = 0.03
DELAY_BEFORE_FOOTER = 0.30
DELAY_AFTER_FOOTER = 0.50
DELAY_BETWEEN_LABELS = 0.8

PRINTER_CLASS = 7
KNOWN_VENDORS = {0x0493}               # u. a. von phomemo-tools gezeigt (MAG Technology)
NAME_HINTS = ("phomemo", "m110", "m120", "m220", "m200", "q199", "labelprinter", "label printer", "qy")


class M110Choose(Exception):
    """Mehrere/unklare Kandidaten – Auswahl nötig. options = [(Anzeige, Adresse), …]"""

    def __init__(self, options):
        super().__init__("Bitte den M110 aus der Liste wählen.")
        self.options = options


class M110Error(Exception):
    pass


class M110NotFound(M110Error):
    pass


def _backend():
    try:
        import libusb_package
        be = libusb_package.get_libusb1_backend()
        if be is not None:
            return be
    except ImportError:
        pass
    import usb.backend.libusb1
    be = usb.backend.libusb1.get_backend()     # z. B. libusb aus Homebrew
    if be is None:
        raise M110Error("USB-Unterstützung fehlt (Paket „libusb-package“). "
                        "Bitte start.command bzw. „App erstellen.command“ erneut ausführen.")
    return be


def _text(dev, idx) -> str:
    if not idx:
        return ""
    try:
        import usb.util
        return usb.util.get_string(dev, idx) or ""
    except Exception:  # noqa: BLE001 – manche Geräte verweigern Texte
        return ""


VENDOR_CLASS = 0xFF
SKIP_CLASSES = {3, 8, 9, 0x0E, 0x01, 0x02, 0x0A, 0xE0}   # Tastatur/Maus, Speicher, Hub, Kamera, Audio, CDC, Bluetooth
DIAG_FILE = Path.home() / "Library/Logs/Drucker Studio M110-Diagnose.txt"
USB_PROBLEM = ""                                          # warum die USB-Suche nicht lief (für die Meldung)


def _has_bulk_out(intf) -> bool:
    try:
        return any((e.bEndpointAddress & 0x80) == 0 and (e.bmAttributes & 0x03) == 2 for e in intf)
    except Exception:  # noqa: BLE001
        return False


def _printer_interface(dev):
    """Drucker-Schnittstelle (Klasse 7), sonst eine Hersteller-Schnittstelle (Klasse 255) mit
    Ausgang – manche M110 melden sich nicht als „Drucker“. Solche Geräte werden nur in der
    Auswahlliste angeboten, nie automatisch gewählt (außer Name/Hersteller passt)."""
    fallback = (None, None)
    try:
        for cfg in dev:
            for intf in cfg:
                if intf.bInterfaceClass == PRINTER_CLASS:
                    return cfg, intf
                if intf.bInterfaceClass == VENDOR_CLASS and _has_bulk_out(intf) and fallback[1] is None:
                    fallback = (cfg, intf)
    except Exception:  # noqa: BLE001
        pass
    return fallback


def _dev_name(dev) -> str:
    name = f"{_text(dev, dev.iManufacturer)} {_text(dev, dev.iProduct)}".strip()
    return name or f"USB {dev.idVendor:04x}:{dev.idProduct:04x}"


def _all_usb():
    """Alle USB-Geräte (für Suche und Diagnose). Setzt USB_PROBLEM, wenn USB nicht nutzbar ist."""
    global USB_PROBLEM
    USB_PROBLEM = ""
    try:
        import usb.core
    except ImportError:
        USB_PROBLEM = "Paket „pyusb“ fehlt"
        return []
    try:
        be = _backend()
    except M110Error as e:
        USB_PROBLEM = str(e)
        return []
    try:
        return list(usb.core.find(find_all=True, backend=be))
    except Exception as e:  # noqa: BLE001
        USB_PROBLEM = f"USB-Liste nicht lesbar ({e})"
        return []


def usb_printers():
    """USB-Geräte, an die man Druckdaten schicken kann: [(Gerät, cfg, intf, Name, passt)]."""
    out = []
    for dev in _all_usb():
        if dev.bDeviceClass in SKIP_CLASSES or dev.idVendor == 0x05AC:   # 05ac = Apple (intern)
            continue
        name = _dev_name(dev)
        hit = dev.idVendor in KNOWN_VENDORS or any(h in name.lower() for h in NAME_HINTS)
        cfg, intf = _printer_interface(dev)
        if intf is None:
            continue
        out.append((dev, cfg, intf, name, hit))
    return out


# --- Serielle USB-Schnittstelle (macOS /dev/cu.*) -----------------------------
# Viele M110 melden sich am Mac nur als serielles USB-Gerät (wie ein Modem).
# Dann gehen die Druckdaten einfach an /dev/cu.usbmodem… bzw. /dev/cu.usbserial….

SERIAL_GLOBS = ("/dev/cu.usbmodem*", "/dev/cu.usbserial*", "/dev/cu.wchusbserial*", "/dev/cu.SLAB*",
                "/dev/ttyACM*", "/dev/ttyUSB*")


def _ioreg_serial_names() -> dict[str, str]:
    """macOS: /dev/cu.… → USB-Gerätename (aus ioreg)."""
    if sys.platform != "darwin":
        return {}
    try:
        r = _run(["ioreg", "-r", "-c", "IOUSBHostDevice", "-l", "-w0"])
    except (OSError, subprocess.SubprocessError):
        return {}
    names, vendor, product = {}, "", ""
    for line in r.stdout.splitlines():
        m = re.search(r'"(USB Product Name|USB Vendor Name|kUSBProductString|kUSBVendorString)" = "(.*)"', line)
        if m:
            if "Product" in m.group(1):
                product = m.group(2)
            else:
                vendor = m.group(2)
            continue
        m = re.search(r'"idVendor" = (\d+)', line)
        if m and not vendor:
            vendor = f"{int(m.group(1)):04x}"
        m = re.search(r'"IOCalloutDevice" = "(/dev/[^"]+)"', line)
        if m:
            names[m.group(1)] = f"{vendor} {product}".strip()
        if line.lstrip("| ").startswith("+-o") and "IOUSBHostDevice" in line:
            vendor = product = ""                       # neues Gerät beginnt
    return names


def serial_ports() -> list[tuple[str, str, bool]]:
    """[(Gerätedatei, Name, passt)] der seriellen USB-Schnittstellen."""
    import glob
    files = sorted({p for g in SERIAL_GLOBS for p in glob.glob(g)})
    if not files:
        return []
    names = _ioreg_serial_names()
    out = []
    for p in files:
        name = names.get(p, "")
        out.append((p, name, any(h in name.lower() for h in NAME_HINTS)))
    return out


def serial_send(path: str, data: bytes) -> None:
    import fcntl
    import termios
    import tty
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError as e:
        raise M110Error(f"{path} lässt sich nicht öffnen ({e.strerror}). "
                        "Phomemo-Software/Labelife schließen und erneut versuchen.") from e
    try:
        fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) & ~os.O_NONBLOCK)
        try:
            tty.setraw(fd)                               # Bytes unverändert senden (kein \n → \r\n)
            attrs = termios.tcgetattr(fd)
            attrs[4] = attrs[5] = termios.B115200
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
        except termios.error:
            pass
        for i in range(0, len(data), USB_CHUNK):
            part = memoryview(data)[i:i + USB_CHUNK]
            while part:
                n = os.write(fd, part)
                part = part[n:]
        try:
            termios.tcdrain(fd)
        except termios.error:
            pass
    finally:
        os.close(fd)


def diagnose() -> str:
    """Text mit allem, was gefunden wurde – zum Weiterschicken bei Problemen."""
    lines = ["macOS-Drucker:"]
    lines += [f"  {n}  →  {u}" for n, u in cups_queues()] or ["  (keine)"]
    lines.append("Serielle USB-Schnittstellen:")
    lines += [f"  {p}  {n or '(ohne Namen)'}{'  ← M110?' if h else ''}" for p, n, h in serial_ports()] or ["  (keine)"]
    lines.append("USB-Geräte:")
    devs = _all_usb()
    if USB_PROBLEM:
        lines.append(f"  USB-Suche nicht möglich: {USB_PROBLEM}")
    for dev in devs:
        classes = []
        try:
            for cfg in dev:
                for intf in cfg:
                    classes.append(f"{intf.bInterfaceClass}{'+out' if _has_bulk_out(intf) else ''}")
        except Exception:  # noqa: BLE001
            classes.append("?")
        lines.append(f"  {dev.idVendor:04x}:{dev.idProduct:04x}  {_dev_name(dev)}  "
                     f"[Klasse {dev.bDeviceClass}; Schnittstellen {', '.join(classes)}]")
    if not devs and not USB_PROBLEM:
        lines.append("  (keine)")
    return "\n".join(lines)


def find_usb(vidpid: str | None = None):
    """Sucht per USB. Mit vidpid („0493:b002“) genau dieses Gerät."""
    for dev, cfg, intf, name, hit in usb_printers():
        if vidpid:
            if f"{dev.idVendor:04x}:{dev.idProduct:04x}" == vidpid.lower():
                return dev, cfg, intf, name
        elif hit:
            return dev, cfg, intf, name
    raise M110NotFound("Kein M110 am USB gefunden.")


def pack_raster(img: Image.Image) -> tuple[bytes, int, int]:
    gray = img.convert("L")
    if gray.width > HEAD_DOTS:
        left = (gray.width - HEAD_DOTS) // 2
        gray = gray.crop((left, 0, left + HEAD_DOTS, gray.height))
    w = (gray.width + 7) // 8 * 8
    if w != gray.width:
        canvas = Image.new("L", (w, gray.height), 255)
        canvas.paste(gray, (0, 0))
        gray = canvas
    bw = ImageOps.invert(gray).point(lambda v: 255 if v >= 128 else 0).convert("1", dither=Image.Dither.NONE)
    return bw.tobytes(), w // 8, gray.height


class M110Usb:
    def __init__(self):
        self.dev = self.intf = self.ep = None
        self.name = ""

    def open(self, vidpid: str | None = None) -> "M110Usb":
        import usb.core
        import usb.util
        dev, cfg, intf, self.name = find_usb(vidpid)
        try:
            dev.set_configuration(cfg.bConfigurationValue)
        except usb.core.USBError:
            pass                                   # schon konfiguriert – ok
        n = intf.bInterfaceNumber
        try:
            if dev.is_kernel_driver_active(n):
                dev.detach_kernel_driver(n)
        except (NotImplementedError, usb.core.USBError):
            pass                                   # auf dem Mac nicht nötig
        try:
            usb.util.claim_interface(dev, n)
        except usb.core.USBError as e:
            raise M110Error(f"USB-Schnittstelle belegt ({e}). Phomemo-Software schließen und erneut versuchen.") from e
        ep = usb.util.find_descriptor(
            intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT)
        if ep is None:
            raise M110Error("Kein USB-Ausgang am Drucker gefunden.")
        self.dev, self.intf, self.ep = dev, intf, ep
        return self

    def close(self) -> None:
        if self.dev is None:
            return
        import usb.util
        try:
            usb.util.release_interface(self.dev, self.intf.bInterfaceNumber)
        except Exception:  # noqa: BLE001
            pass
        try:
            usb.util.dispose_resources(self.dev)
        except Exception:  # noqa: BLE001
            pass
        self.dev = None

    def write(self, data: bytes) -> None:
        for i in range(0, len(data), USB_CHUNK):
            self.ep.write(data[i:i + USB_CHUNK], timeout=10000)

    def print_image(self, img: Image.Image, density: int, copies: int = 1) -> None:
        raster, wb, h = pack_raster(img)
        for n in range(max(1, copies)):
            if n:
                time.sleep(DELAY_BETWEEN_LABELS)
            self.write(b"\x1b\x4e\x0d" + bytes([SPEED]))
            time.sleep(DELAY_CMD)
            self.write(b"\x1b\x4e\x04" + bytes([max(1, min(15, density))]))
            time.sleep(DELAY_CMD)
            self.write(b"\x1f\x11" + bytes([media_byte()]))
            time.sleep(DELAY_CMD)
            self.write(b"\x1d\x76\x30\x00" + wb.to_bytes(2, "little") + h.to_bytes(2, "little") + raster)
            time.sleep(DELAY_BEFORE_FOOTER)
            self.write(FOOTER)
            time.sleep(DELAY_AFTER_FOOTER)


# --- macOS-Drucksystem (CUPS) -------------------------------------------------

def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    env = dict(os.environ, LANG="C", LC_ALL="C")      # englische Ausgabe zum Auswerten
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=20, **kw)


def cups_queues() -> list[tuple[str, str]]:
    """Eingerichtete macOS-Drucker: [(Name, Geräteadresse)]."""
    try:
        r = _run(["lpstat", "-v"])
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in r.stdout.splitlines():
        m = re.match(r"^device for (.+?):\s*(.+)$", line.strip())
        if m:
            out.append((m.group(1), m.group(2)))
    return out


def cups_match(name: str, uri: str) -> bool:
    text = f"{name} {uri}".lower().replace("%20", " ")
    return any(h in text for h in NAME_HINTS)


def job_bytes(img: Image.Image, density: int) -> bytes:
    raster, wb, h = pack_raster(img)
    return (b"\x1b\x4e\x0d" + bytes([SPEED])
            + b"\x1b\x4e\x04" + bytes([max(1, min(15, density))])
            + b"\x1f\x11" + bytes([media_byte()])
            + b"\x1d\x76\x30\x00" + wb.to_bytes(2, "little") + h.to_bytes(2, "little") + raster
            + FOOTER)


def cups_send(queue: str, data: bytes) -> None:
    fd, path = tempfile.mkstemp(suffix=".bin", prefix="fichero_m110_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        r = _run(["lp", "-d", queue, "-o", "raw", "-t", "Drucker Studio", path])
        if r.returncode != 0:
            raise M110Error(f"macOS-Drucker „{queue}“ meldet: {(r.stderr or r.stdout).strip()}")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# --- Linux: Drucker-Gerätedatei (/dev/usb/lp0, Kernel-Treiber usblp) ---------

def lp_devices() -> list[tuple[str, str]]:
    """[(Gerätedatei, IEEE-1284-Kennung)] – z. B. ('/dev/usb/lp0', 'MFG:Phomemo;MDL:M110;')."""
    import glob
    out = []
    for dev in sorted(glob.glob("/dev/usb/lp*")):
        ident = ""
        try:
            ident = Path(f"/sys/class/usbmisc/{os.path.basename(dev)}/device/ieee1284_id").read_text(errors="ignore").strip()
        except OSError:
            pass
        out.append((dev, ident))
    return out


def lp_send(dev: str, data: bytes) -> None:
    try:
        with open(dev, "wb", buffering=0) as f:
            for i in range(0, len(data), USB_CHUNK):
                f.write(data[i:i + USB_CHUNK])
    except PermissionError as e:
        raise M110Error(f"Keine Schreibrechte auf {dev} – Benutzer zur Gruppe „lp“ hinzufügen.") from e


# --- Ziel bestimmen ----------------------------------------------------------

def resolve(address: str | None) -> tuple[str, str]:
    """Liefert (Adresse, Anzeigename). Wirft M110Choose, wenn der Nutzer wählen muss."""
    if address and address.startswith("cups:"):
        q = address[5:]
        if any(n == q for n, _ in cups_queues()):
            return address, f"macOS-Drucker „{q}“"
        address = None                                  # Drucker inzwischen entfernt
    if address and address.startswith("lp:"):
        if os.path.exists(address[3:]):
            return address, f"USB-Drucker {address[3:]}"
        address = None
    if address and address.startswith("ser:"):
        if os.path.exists(address[4:]):
            return address, f"USB (seriell) {address[4:]}"
        address = None                                  # Name ändert sich evtl. mit dem USB-Anschluss
    if address and address.startswith("usb:"):
        vidpid = address[4:]
        for dev, _c, _i, name, _h in usb_printers():
            if f"{dev.idVendor:04x}:{dev.idProduct:04x}" == vidpid:
                return address, f"USB {name}"
        address = None
    queues = cups_queues()
    usb_queues = [(n, u) for n, u in queues if u.lower().startswith("usb:")]
    hits = [(n, u) for n, u in usb_queues if cups_match(n, u)]
    if len(hits) == 1:
        return f"cups:{hits[0][0]}", f"macOS-Drucker „{hits[0][0]}“"
    lps = lp_devices()
    lp_hits = [(d, i) for d, i in lps if any(h in i.lower() for h in NAME_HINTS)]
    if not hits and len(lp_hits) == 1:
        return f"lp:{lp_hits[0][0]}", f"USB-Drucker {lp_hits[0][0]}"
    devices = [] if lps else usb_printers()          # usblp belegt das Gerät ohnehin
    usb_hits = [d for d in devices if d[4]]
    sers = serial_ports()
    ser_hits = [s for s in sers if s[2]]
    if not hits and not lp_hits and len(usb_hits) + len(ser_hits) == 1:
        if usb_hits:
            d = usb_hits[0]
            return f"usb:{d[0].idVendor:04x}:{d[0].idProduct:04x}", f"USB {d[3]}"
        return f"ser:{ser_hits[0][0]}", f"USB (seriell) {ser_hits[0][1] or ser_hits[0][0]}"
    options = [(f"macOS-Drucker: {n}  ({u.split('?')[0]})", f"cups:{n}") for n, u in usb_queues]
    options += [(f"USB-Drucker: {d}  ({i or 'ohne Kennung'})", f"lp:{d}") for d, i in lps]
    options += [(f"USB-Gerät: {d[3]}  ({d[0].idVendor:04x}:{d[0].idProduct:04x})",
                 f"usb:{d[0].idVendor:04x}:{d[0].idProduct:04x}") for d in devices]
    options += [(f"USB seriell: {n or 'unbekanntes Gerät'}  ({p})", f"ser:{p}") for p, n, _h in sers]
    if options:
        raise M110Choose(options)
    report = diagnose()
    print("--- M110 nicht gefunden ---\n" + report, flush=True)      # landet im Protokoll
    try:
        DIAG_FILE.parent.mkdir(parents=True, exist_ok=True)
        DIAG_FILE.write_text(report + "\n", encoding="utf-8")
    except OSError:
        pass
    hint = f" USB-Suche nicht möglich: {USB_PROBLEM}." if USB_PROBLEM else ""
    raise M110NotFound("Kein M110 gefunden – weder als macOS-Drucker, noch am USB, noch als "
                       f"serielle USB-Schnittstelle.{hint}")


# --- High-Level für Drucker Studio (blockierendes USB in eigenem Thread) -------

def _scan(address):
    addr, label = resolve(address)
    if addr.startswith("usb:"):                     # Zugriff einmal prüfen
        M110Usb().open(addr[4:]).close()
    elif addr.startswith("ser:"):
        fd = os.open(addr[4:], os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
        os.close(fd)
    return addr, -1, label


def _print_all(address, images, density, copies, progress=None, cancelled=lambda: False):
    addr, _label = resolve(address)
    dens = DENSITY_MAP.get(density, 15)
    done = 0
    if addr.startswith("lp:"):
        for i, img in enumerate(images, 1):
            if cancelled():
                break
            if progress:
                progress(f"Drucke Etikett {i} von {len(images)} …")
            data = job_bytes(img, dens)
            for n in range(max(1, copies)):
                if n or i > 1:
                    time.sleep(DELAY_BETWEEN_LABELS)
                lp_send(addr[3:], data)
            done += 1
        return addr, done
    if addr.startswith("ser:"):
        for i, img in enumerate(images, 1):
            if cancelled():
                break
            if progress:
                progress(f"Drucke Etikett {i} von {len(images)} …")
            data = job_bytes(img, dens)
            for n in range(max(1, copies)):
                if n or i > 1:
                    time.sleep(DELAY_BETWEEN_LABELS)
                serial_send(addr[4:], data)
            done += 1
        return addr, done
    if addr.startswith("cups:"):
        queue = addr[5:]
        for i, img in enumerate(images, 1):
            if cancelled():
                break
            if progress:
                progress(f"Drucke Etikett {i} von {len(images)} …")
            data = job_bytes(img, dens)
            for _ in range(max(1, copies)):
                cups_send(queue, data)
            done += 1
        return addr, done
    p = M110Usb().open(addr[4:])
    try:
        for i, img in enumerate(images, 1):
            if cancelled():
                break
            if i > 1:
                time.sleep(DELAY_BETWEEN_LABELS)
            if progress:
                progress(f"Drucke Etikett {i} von {len(images)} …")
            p.print_image(img, dens, copies)
            done += 1
    finally:
        p.close()
    return addr, done


async def scan_and_info(address=None):
    return await asyncio.to_thread(_scan, address)


async def print_image(address, img, density, copies):
    addr, _ = await asyncio.to_thread(_print_all, address, [img], density, copies)
    return addr, -1


async def print_many(address, images, density, copies, progress, cancelled):
    addr, done = await asyncio.to_thread(_print_all, address, images, density, copies, progress, cancelled)
    return addr, -1, done, len(images)


if __name__ == "__main__":
    # Diagnose:  python3 phomemo_m110_usb.py
    print(diagnose())
