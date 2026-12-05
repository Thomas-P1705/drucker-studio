"""
Treiber für den Olympia P22 (baugleich Nelko P21/P22, App „Labelnize“) über Bluetooth LE.

Protokoll (öffentlich dokumentiert, siehe
https://github.com/merlinschumacher/nelko-p21-print und
https://github.com/hk7j6jhtpj-pixel/nelko-label-printer):

- GATT-Dienst ff00: Befehle → ff02 (write without response), Antworten ← ff01 (notify)
- Text-Befehle mit CRLF: SIZE, GAP, DIRECTION, DENSITY (1–15), CLS, BITMAP, PRINT,
  BATTERY?, CONFIG?
- Status: ESC ! ? → 1 Byte (0 = bereit), ESC ! o → 16 Byte Rolleninfo (NFC-Chip)
- Bitmap: 96 Punkte breit, 1 Bit pro Punkt, MSB zuerst, 0-Bit = schwarz
"""

from __future__ import annotations

import asyncio
import re
import time

from PIL import Image

SERVICE_UUID = "0000ff00-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000ff02-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000ff01-0000-1000-8000-00805f9b34fb"
NAME_RE = re.compile(r"p2[12]|nelko|olympia", re.I)

HEAD_DOTS = 96
WIDTH_BYTES = HEAD_DOTS // 8
CHUNK_PAUSE = 0.015
MAX_CHUNK = 180
PRINT_CHUNK = 180          # Druckdaten-Paketgröße (am P22 getestet)

CMD_READY = b"\x1b!?\r\n"
CMD_ROLL = b"\x1b!o\r\n"
CMD_BATTERY = b"BATTERY?\r\n"

# Fichero-Dichte 0/1/2 → P22-Dichte 1..15
DENSITY_MAP = {0: 8, 1: 12, 2: 15}
MEDIA = "gap"              # wird von Drucker Studio gesetzt: "gap" oder "black" (TSPL: BLINE)
BLACK_MARK_MM = 3.0        # übliche Höhe der schwarzen Markierung

STATUS_TEXT = {
    0x00: "bereit", 0x01: "Deckel offen", 0x02: "transportiert", 0x03: "Papierfehler",
    0x04: "kein Papier", 0x10: "pausiert", 0x20: "beschäftigt", 0x24: "Papier leer",
    0x30: "Akku schwach", 0x80: "überhitzt", 0x90: "kein Strom",
}
COLOR_TEXT = {2: "transparent", 3: "weiß", 4: "rosa", 5: "blau", 6: "gelb"}


class P22Error(Exception):
    """Basisfehler für den P22."""


class P22NotFound(P22Error):
    pass


class P22NotReady(P22Error):
    pass


class P22Timeout(P22Error):
    pass


def status_text(code: int | None) -> str:
    if code is None:
        return "keine Antwort"
    return STATUS_TEXT.get(code, f"Status 0x{code:02x}")


def crc16(data: bytes) -> bytes:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc.to_bytes(2, "big")


def parse_roll(block: bytes) -> dict:
    """16-Byte-Rolleninfo → {status, width, length, gap, color, tag}."""
    if len(block) < 16:
        return {}
    fmt = block[3] >> 4
    tag = block[2:14]
    has_tag = any(tag)
    return {
        "status": block[0],
        "valid": crc16(block[:14]) == block[14:16],
        "tag": has_tag,
        "width": block[13] if has_tag else 0,
        "length": block[11] if has_tag else 0,
        "gap": block[8] if (has_tag and fmt >= 2 and block[8]) else 5,
        "color": COLOR_TEXT.get(block[4], "") if has_tag else "",
    }


def pack_bitmap(img: Image.Image) -> bytes:
    """Hochkant-Bild (96 × N, schwarz auf weiß) → P22-Bitmap (0-Bit = schwarz)."""
    if img.width != HEAD_DOTS:
        raise ValueError(f"Bild muss {HEAD_DOTS} Punkte breit sein, nicht {img.width}")
    bw = img.convert("L").point(lambda v: 255 if v > 127 else 0).convert("1", dither=Image.Dither.NONE)
    data = bw.tobytes()          # PIL Modus „1“: 0-Bit = schwarz – genau wie der Drucker
    need = WIDTH_BYTES * img.height
    return data.ljust(need, b"\xff")[:need]


def build_job(img: Image.Image, width_mm: float, length_mm: float, gap_mm: float,
              density: int, copies: int) -> bytes:
    head = (
        CMD_ROLL
        + f"SIZE {width_mm:.1f} mm,{length_mm:.1f} mm\r\n".encode()
        + (f"BLINE {BLACK_MARK_MM:.1f} mm,0 mm\r\n" if MEDIA == "black"
           else f"GAP {gap_mm:.1f} mm,0 mm\r\n").encode()
        + b"DIRECTION 1,1\r\n"
        + f"DENSITY {max(1, min(15, density))}\r\n".encode()
        + b"CLS\r\n"
        + f"BITMAP 0,0,{WIDTH_BYTES},{img.height},1,".encode()
    )
    return head + pack_bitmap(img) + f"\r\nPRINT {max(1, copies)}\r\n".encode()


async def find_p22(timeout: float = 8.0) -> str:
    from bleak import BleakScanner
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    best = None
    for dev, adv in found.values():
        name = adv.local_name or dev.name or ""
        has_service = SERVICE_UUID in [u.lower() for u in (adv.service_uuids or [])]
        # ff00 nutzt auch der Phomemo M110 → bei reinem Dienst-Treffer M110-Namen ausschließen
        m110_like = name.upper().startswith(("M110", "M120", "M220", "M200")) or (
            10 <= len(name) <= 18 and name.isalnum() and name == name.upper()
            and any(c.isdigit() for c in name) and any(c.isalpha() for c in name))
        if NAME_RE.search(name) or (has_service and not m110_like):
            if best is None or (adv.rssi or -999) > best[1]:
                best = (dev.address, adv.rssi or -999)
    if not best:
        raise P22NotFound("Kein Olympia P22 gefunden.")
    return best[0]


class P22Client:
    def __init__(self, address: str):
        from bleak import BleakClient
        self.client = BleakClient(address, timeout=15.0)
        self.address = address
        self._rx = bytearray()
        self._event = asyncio.Event()
        self._chunk = 20

    async def __aenter__(self) -> "P22Client":
        await self.client.connect()
        await self.client.start_notify(NOTIFY_UUID, self._on_notify)
        mtu = getattr(self.client, "mtu_size", 23) or 23
        self._chunk = max(20, min(mtu - 3, MAX_CHUNK))
        self._resp = False
        self._wwr = True
        try:                                  # Schreiben mit Bestätigung, wenn der Drucker es kann
            for svc in self.client.services:
                for ch in svc.characteristics:
                    if ch.uuid.lower() == WRITE_UUID:
                        self._resp = "write" in ch.properties
                        self._wwr = "write-without-response" in ch.properties
        except Exception:  # noqa: BLE001
            pass
        return self

    async def __aexit__(self, *exc) -> None:
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass

    def _on_notify(self, _char, data: bytearray) -> None:
        self._rx.extend(data)
        self._event.set()

    async def write(self, data: bytes) -> None:
        for i in range(0, len(data), self._chunk):
            await self.client.write_gatt_char(WRITE_UUID, data[i:i + self._chunk], response=False)
            await asyncio.sleep(CHUNK_PAUSE)

    async def write_reliable(self, data: bytes) -> None:
        """Druckdaten. Getestet mit Firmware 0.0.8: 180-Byte-Pakete ohne Bestätigung,
        15 ms Pause. 20-Byte-Pakete ignoriert der Drucker, zu große werden abgeschnitten."""
        if self._wwr:
            mtu = getattr(self.client, "mtu_size", 0) or 0
            size = min(PRINT_CHUNK, mtu - 3) if mtu >= 63 else PRINT_CHUNK
            for i in range(0, len(data), size):
                await self.client.write_gatt_char(WRITE_UUID, data[i:i + size], response=False)
                await asyncio.sleep(CHUNK_PAUSE)
            return
        size = min(244, max(self._chunk, 20)) if self._resp else self._chunk
        i = 0
        while i < len(data):
            part = data[i:i + size]
            try:
                await self.client.write_gatt_char(WRITE_UUID, part, response=self._resp)
            except Exception:  # noqa: BLE001 – Paket zu groß oder Bestätigung nicht möglich
                if size > 20:                 # zuerst kleiner versuchen
                    size = max(20, size // 2)
                    continue
                if self._resp:                # dann ohne Bestätigung
                    self._resp = False
                    size = self._chunk
                    continue
                raise
            i += len(part)
            await asyncio.sleep(0.01 if self._resp else CHUNK_PAUSE)

    async def ask(self, cmd: bytes, length: int | None = None, timeout: float = 3.0) -> bytes:
        """Befehl senden; Antwort mit fester Länge oder bis CRLF lesen."""
        self._rx.clear()
        self._event.clear()
        await self.write(cmd)
        end = time.monotonic() + timeout
        while True:
            if length is not None and len(self._rx) >= length:
                return bytes(self._rx[:length])
            if length is None and self._rx.endswith(b"\r\n"):
                return bytes(self._rx)
            left = end - time.monotonic()
            if left <= 0:
                if self._rx:
                    return bytes(self._rx)
                raise P22Timeout("Der P22 antwortet nicht.")
            self._event.clear()
            try:
                await asyncio.wait_for(self._event.wait(), timeout=left)
            except asyncio.TimeoutError:
                pass

    async def ready_code(self) -> int | None:
        try:
            r = await self.ask(CMD_READY, 1)
        except P22Timeout:
            return None
        return r[0] if r else None

    async def roll(self) -> dict:
        try:
            return parse_roll(await self.ask(CMD_ROLL, 16))
        except P22Timeout:
            return {}

    async def battery(self) -> int:
        try:
            r = await self.ask(CMD_BATTERY)
        except P22Timeout:
            return -1
        if r.startswith(b"BATTERY ") and len(r) >= 10:
            b = r[8]
            return ((b >> 4) & 0x0F) * 10 + (b & 0x0F)
        return -1

    async def wait_ready(self, timeout: float = 30.0) -> int | None:
        end = time.monotonic() + timeout
        code = await self.ready_code()
        while code not in (0x00,) and time.monotonic() < end:
            if code not in (0x02, 0x20, None):   # transportiert / beschäftigt → weiter warten
                return code
            await asyncio.sleep(0.5)
            code = await self.ready_code()
        return code

    async def print_image(self, img: Image.Image, width_mm: float, length_mm: float,
                          density: int, copies: int) -> None:
        code = await self.wait_ready(10.0)
        if code != 0x00:
            raise P22NotReady(status_text(code))
        info = await self.roll()
        gap = info.get("gap", 5) or 5
        self._rx.clear()
        await self.write_reliable(build_job(img, width_mm, length_mm, gap, density, copies))
        # kurze Rückmeldung abwarten, dann bis wieder bereit
        await asyncio.sleep(1.0)
        code = await self.wait_ready(15.0 + 5.0 * copies)
        if code not in (0x00, None):
            raise P22NotReady(status_text(code))


# --- High-Level für Drucker Studio -------------------------------------------

async def scan_and_info(address: str | None):
    if not address:
        address = await find_p22()
    async with P22Client(address) as pc:
        battery = await pc.battery()
        code = await pc.ready_code()
        roll = await pc.roll()
    text = status_text(code)
    if roll.get("tag") and roll.get("length"):
        text += f"  ·  Rolle {roll['width']} × {roll['length']} mm"
        if roll.get("color"):
            text += f" {roll['color']}"
    return address, battery, text


async def print_image(address: str | None, img: Image.Image, density: int, copies: int,
                      width_mm: float, length_mm: float):
    if not address:
        address = await find_p22()
    async with P22Client(address) as pc:
        await pc.print_image(img, width_mm, length_mm, DENSITY_MAP.get(density, 15), copies)
        battery = await pc.battery()
    return address, battery


async def print_many(address: str | None, images: list, density: int, copies: int,
                     width_mm: float, length_mm: float, progress, cancelled):
    if not address:
        address = await find_p22()
    done = 0
    async with P22Client(address) as pc:
        for i, img in enumerate(images, 1):
            if cancelled():
                break
            progress(f"Drucke Etikett {i} von {len(images)} …")
            await pc.print_image(img, width_mm, length_mm, DENSITY_MAP.get(density, 15), copies)
            done += 1
        battery = await pc.battery()
    return address, battery, done, len(images)
