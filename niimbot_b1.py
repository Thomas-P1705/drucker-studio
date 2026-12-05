"""
Treiber für den Niimbot B1 über Bluetooth LE.

Protokoll nach der Open-Source-Bibliothek niimbluelib (MIT, github.com/MultiMote/niimbluelib),
Klasse B1PrintTask:

- GATT-Dienst e7810a71-73ae-499d-8c15-faa9aef0c3f2, eine Eigenschaft für Schreiben + Meldungen
- Paket: 55 55 | Befehl | Länge | Daten | XOR-Prüfsumme (Befehl, Länge, Daten) | AA AA
- Ablauf: Dichte (0x21) → Etikettart (0x23) → Druckstart 7 Byte (0x01)
          → Seitenstart (0x03) → Seitengröße 6 Byte (0x13: Zeilen, Spalten, Kopien)
          → Bildzeilen (0x85 Punkte / 0x84 leer, ohne Antwort) → Seitenende (0xE3)
          → Druckstatus (0xA3) abfragen bis fertig → Druckende (0xF3)
- Druckkopf 384 Punkte (48 mm), 203 dpi, Dichte 1–5. Bit 1 = schwarz, MSB = linker Punkt.
- Das Etikett wird nicht gedreht (Druckrichtung „top“).
"""

from __future__ import annotations

import asyncio
import re
import time

from PIL import Image, ImageOps

SERVICE_UUID = "e7810a71-73ae-499d-8c15-faa9aef0c3f2"
CHAR_UUID = "bef8d6c9-9c21-4c9e-b632-bd58c1009f9f"
NAME_RE = re.compile(r"^B1([-_ ]|$)", re.I)

HEAD_DOTS = 384
DENSITY_MAP = {0: 2, 1: 3, 2: 5}      # Hell / Normal / Dunkel → 1..5
PACKET_GAP = 0.01
LABEL_GAP, LABEL_BLACK_MARK = 1, 2      # Etikettart (niimbluelib LabelType)
MEDIA = "gap"                           # wird von Drucker Studio gesetzt: "gap" oder "black"

# Befehle → erwartete Antwort
CONNECT, IN_CONNECT = 0xC1, 0xC2
SET_DENSITY, IN_SET_DENSITY = 0x21, 0x31
SET_LABEL_TYPE, IN_SET_LABEL_TYPE = 0x23, 0x33
PRINT_START, IN_PRINT_START = 0x01, 0x02
PAGE_START, IN_PAGE_START = 0x03, 0x04
SET_PAGE_SIZE, IN_SET_PAGE_SIZE = 0x13, 0x14
PAGE_END, IN_PAGE_END = 0xE3, 0xE4
PRINT_STATUS, IN_PRINT_STATUS = 0xA3, 0xB3
PRINT_END, IN_PRINT_END = 0xF3, 0xF4
PRINTER_INFO, IN_BATTERY = 0x40, 0x4A
BITMAP_ROW, EMPTY_ROW = 0x85, 0x84
IN_PRINT_ERROR = 0xDB


class B1Error(Exception):
    pass


class B1NotFound(B1Error):
    pass


class B1Timeout(B1Error):
    pass


def packet(cmd: int, data: bytes | list[int]) -> bytes:
    data = bytes(data)
    chk = cmd ^ len(data)
    for b in data:
        chk ^= b
    return b"\x55\x55" + bytes([cmd, len(data)]) + data + bytes([chk]) + b"\xaa\xaa"


def u16(n: int) -> list[int]:
    return [(n >> 8) & 0xFF, n & 0xFF]


def parse_packets(buf: bytearray) -> list[tuple[int, bytes]]:
    """Holt vollständige Pakete aus dem Puffer (entfernt sie)."""
    out = []
    while True:
        start = buf.find(b"\x55\x55")
        if start < 0:
            buf.clear()
            return out
        if start:
            del buf[:start]
        if len(buf) < 4:
            return out
        n = buf[3]
        total = 4 + n + 3
        if len(buf) < total:
            return out
        cmd, data = buf[2], bytes(buf[4:4 + n])
        del buf[:total]
        out.append((cmd, data))


def encode_rows(img: Image.Image) -> tuple[list[bytes], int, int]:
    """Etikett → Liste von Zeilen-Paketen, Zeilenzahl, Spaltenzahl."""
    gray = img.convert("L")
    if gray.width > HEAD_DOTS:                      # z. B. 50-mm-Etikett: Mitte nehmen
        left = (gray.width - HEAD_DOTS) // 2
        gray = gray.crop((left, 0, left + HEAD_DOTS, gray.height))
    cols = (gray.width + 7) // 8 * 8
    if cols != gray.width:
        canvas = Image.new("L", (cols, gray.height), 255)
        canvas.paste(gray, (0, 0))
        gray = canvas
    bw = ImageOps.invert(gray).point(lambda v: 255 if v >= 128 else 0).convert("1", dither=Image.Dither.NONE)
    raw = bw.tobytes()                              # Bit 1 = schwarz, MSB zuerst
    bpr = cols // 8
    rows = gray.height
    chunk = HEAD_DOTS // 8 // 3                     # 16 Bytes je Zählbereich

    packets: list[bytes] = []
    y = 0
    while y < rows:
        line = raw[y * bpr:(y + 1) * bpr]
        rep = 1
        while y + rep < rows and rep < 255 and raw[(y + rep) * bpr:(y + rep + 1) * bpr] == line:
            rep += 1
        if not any(line):
            packets.append(packet(EMPTY_ROW, u16(y) + [rep]))
        else:
            if len(line) <= chunk * 3:
                parts = [sum(bin(b).count("1") for b in line[i * chunk:(i + 1) * chunk]) & 0xFF
                         for i in range(3)]
            else:
                total = sum(bin(b).count("1") for b in line)
                parts = [0, total & 0xFF, (total >> 8) & 0xFF]
            packets.append(packet(BITMAP_ROW, u16(y) + parts + [rep] + list(line)))
        y += rep
    return packets, rows, cols


async def find_b1(timeout: float = 8.0) -> str:
    from bleak import BleakScanner
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    best = None
    for dev, adv in found.values():
        name = adv.local_name or dev.name or ""
        has_service = SERVICE_UUID in [u.lower() for u in (adv.service_uuids or [])]
        if NAME_RE.search(name) or (has_service and not re.match(r"^(B1[0-9]|B2|D|H|K|P)", name, re.I)):
            score = (bool(NAME_RE.search(name)), adv.rssi or -999)
            if best is None or score > best[1]:
                best = (dev.address, score)
    if not best:
        raise B1NotFound("Kein Niimbot B1 gefunden.")
    return best[0]


class B1Client:
    def __init__(self, address: str):
        self.address = address
        self.client = None
        self.char = CHAR_UUID
        self._buf = bytearray()
        self._inbox: list[tuple[int, bytes]] = []
        self._event = asyncio.Event()

    async def __aenter__(self) -> "B1Client":
        from bleak import BleakClient
        self.client = BleakClient(self.address, timeout=15.0)
        await self.client.connect()
        chosen = None
        for svc in self.client.services:
            if svc.uuid.lower() != SERVICE_UUID:
                continue
            for ch in svc.characteristics:
                if "notify" in ch.properties and "write-without-response" in ch.properties:
                    chosen = ch.uuid
        self.char = chosen or CHAR_UUID
        await self.client.start_notify(self.char, self._on_notify)
        try:
            await self.request(CONNECT, [1], {IN_CONNECT}, timeout=1.0)
        except B1Timeout:
            pass                                   # ältere Firmware antwortet nicht – egal
        return self

    async def __aexit__(self, *exc) -> None:
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    def _on_notify(self, _char, data: bytearray) -> None:
        self._buf.extend(data)
        self._inbox.extend(parse_packets(self._buf))
        self._event.set()

    async def write(self, data: bytes) -> None:
        await self.client.write_gatt_char(self.char, data, response=False)
        await asyncio.sleep(PACKET_GAP)

    async def request(self, cmd: int, data, expect: set[int], timeout: float = 2.0) -> bytes:
        self._inbox.clear()
        await self.write(packet(cmd, data))
        end = time.monotonic() + timeout
        while True:
            for i, (rc, rd) in enumerate(self._inbox):
                if rc == IN_PRINT_ERROR:
                    raise B1Error(f"Druckfehler {rd[0] if rd else '?'}")
                if rc in expect:
                    del self._inbox[:i + 1]
                    return rd
            left = end - time.monotonic()
            if left <= 0:
                raise B1Timeout(f"Keine Antwort auf Befehl 0x{cmd:02x}")
            self._event.clear()
            try:
                await asyncio.wait_for(self._event.wait(), timeout=left)
            except asyncio.TimeoutError:
                pass

    async def battery(self) -> int:
        try:
            d = await self.request(PRINTER_INFO, [10], {IN_BATTERY}, timeout=1.5)
        except B1Error:
            return -1
        if not d:
            return -1
        return d[0] * 25 if d[0] <= 4 else d[0]

    async def print_image(self, img: Image.Image, density: int, copies: int = 1) -> None:
        rows_pk, rows, cols = encode_rows(img)
        copies = max(1, copies)
        await self.request(SET_DENSITY, [max(1, min(5, density))], {IN_SET_DENSITY})
        await self.request(SET_LABEL_TYPE, [LABEL_BLACK_MARK if MEDIA == "black" else LABEL_GAP],
                           {IN_SET_LABEL_TYPE})
        await self.request(PRINT_START, u16(copies) + [0, 0, 0, 0, 0], {IN_PRINT_START})
        await self.request(PAGE_START, [1], {IN_PAGE_START})
        await self.request(SET_PAGE_SIZE, u16(rows) + u16(cols) + u16(copies), {IN_SET_PAGE_SIZE})
        for p in rows_pk:
            await self.write(p)
        await self.request(PAGE_END, [1], {IN_PAGE_END}, timeout=10.0)
        # warten, bis alle Kopien gedruckt sind
        end = time.monotonic() + 15.0 + 5.0 * copies
        while time.monotonic() < end:
            await asyncio.sleep(0.3)
            try:
                d = await self.request(PRINT_STATUS, [1], {IN_PRINT_STATUS}, timeout=2.0)
            except B1Timeout:
                continue
            if len(d) >= 10 and d[6]:
                raise B1Error(f"Druckfehler {d[6]}")
            if len(d) >= 2 and ((d[0] << 8) | d[1]) >= copies:
                break
        try:
            await self.request(PRINT_END, [1], {IN_PRINT_END}, timeout=3.0)
        except B1Timeout:
            pass


# --- High-Level für Drucker Studio -------------------------------------------

async def scan_and_info(address: str | None):
    if not address:
        address = await find_b1()
    async with B1Client(address) as pc:
        battery = await pc.battery()
    return address, battery, "bereit"


async def print_image(address: str | None, img: Image.Image, density: int, copies: int):
    if not address:
        address = await find_b1()
    async with B1Client(address) as pc:
        await pc.print_image(img, DENSITY_MAP.get(density, 3), copies)
        battery = await pc.battery()
    return address, battery


async def print_many(address: str | None, images: list, density: int, copies: int,
                     progress, cancelled):
    if not address:
        address = await find_b1()
    done = 0
    async with B1Client(address) as pc:
        for i, img in enumerate(images, 1):
            if cancelled():
                break
            progress(f"Drucke Etikett {i} von {len(images)} …")
            await pc.print_image(img, DENSITY_MAP.get(density, 3), copies)
            done += 1
        battery = await pc.battery()
    return address, battery, done, len(images)
