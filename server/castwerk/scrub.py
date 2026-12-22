"""Takes private details out of pictures without touching the picture itself.

A phone writes the place, the time and its model into every photo. Most platforms remove that, but Telegram files,
Discord and small servers do not, and nobody who posts a photo of the cat wants to publish a home address.
"""

from __future__ import annotations

import re
import struct

# In the picture data every FF is followed by 00 or a restart marker, so this finds the next real one.
MARKER = re.compile(rb"\xff[^\x00\xff\xd0-\xd7]")
PNG = b"\x89PNG\r\n\x1a\n"
PNG_PRIVATE = {b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"tIME"}


def _orientation(exif: bytes) -> int:
    """How the photo has to be turned, 1 = not at all."""
    order = {b"II": "<", b"MM": ">"}[exif[:2]]
    start = struct.unpack_from(order + "I", exif, 4)[0]
    for index in range(struct.unpack_from(order + "H", exif, start)[0]):
        tag, _, _, value = struct.unpack_from(order + "HHIH", exif, start + 2 + index * 12)
        if tag == 0x0112:
            return value
    return 1


def _jpeg(data: bytes) -> bytes | None:
    kept, at = [data[:2]], 2
    while True:
        while data[at:at + 2] == b"\xff\xff":  # padding
            at += 1
        if data[at] != 0xFF:
            return None
        marker = data[at + 1]
        if marker == 0xD9:  # what follows is a second picture or a small film of the camera
            return b"".join([*kept, data[at:at + 2]])
        end = at + 2 + struct.unpack_from(">H", data, at + 2)[0]
        body = data[at + 4:end]
        if marker == 0xE1 and body.startswith(b"Exif\0\0") and _orientation(body[6:]) not in (0, 1):
            return None
        private = 0xE1 <= marker <= 0xEF or marker == 0xFE
        if marker == 0xDA:
            found = MARKER.search(data, end)
            if not found:
                return None
            end = found.start()
        if not private or marker == 0xEE or marker == 0xE2 and body.startswith(b"ICC_PROFILE\0"):
            kept.append(data[at:end])
        at = end


def _png(data: bytes) -> bytes | None:
    kept, at = [PNG], len(PNG)
    while at < len(data):
        end = at + 12 + struct.unpack_from(">I", data, at)[0]
        name = data[at + 4:at + 8]
        if name not in PNG_PRIVATE:
            kept.append(data[at:end])
        if name == b"IEND":
            return b"".join(kept)
        at = end
    return None


def _webp(data: bytes) -> bytes | None:
    kept, at, size = [], 12, 8 + struct.unpack_from("<I", data, 4)[0]
    while at < min(size, len(data)):
        length = struct.unpack_from("<I", data, at + 4)[0]
        end = at + 8 + length + length % 2
        name, chunk = data[at:at + 4], data[at:end]
        if name == b"VP8X":
            chunk = chunk[:8] + bytes([chunk[8] & ~0x0C]) + chunk[9:]
        if name not in (b"EXIF", b"XMP "):
            kept.append(chunk)
        at = end
    body = b"WEBP" + b"".join(kept)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def scrub(data: bytes) -> bytes | None:
    """The same picture without its private details. None: it has to be drawn again, because it is turned or damaged."""
    try:
        if data[:2] == b"\xff\xd8":
            return _jpeg(data)
        if data[:8] == PNG:
            return _png(data)
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return _webp(data)
    except (IndexError, KeyError, struct.error):
        pass
    return None
