"""Photos and videos lose their private details, and nothing else."""

import hashlib
import struct
import subprocess
import zlib

import pytest

from castwerk.media import MediaRule, Pipeline, probe
from castwerk.scrub import scrub

ANY = MediaRule(max_count=1, image_format="keep", video_mb=100)
SECRET = b"52.5200N 13.4050E"


def ffmpeg(*args) -> bytes:
    return subprocess.run(["ffmpeg", "-y", "-v", "error", *map(str, args)], check=True, capture_output=True, timeout=60).stdout


def pixels(path) -> bytes:
    return ffmpeg("-i", path, "-f", "rawvideo", "-pix_fmt", "rgb24", "-")


def exif(turn: int, order: str = "<") -> bytes:
    head = b"II*\0" if order == "<" else b"MM\0*"
    entry = struct.pack(order + "HHIHH", 0x0112, 3, 1, turn, 0)
    return b"Exif\0\0" + head + struct.pack(order + "IH", 8, 1) + entry + b"\0\0\0\0" + SECRET


def segment(marker: int, body: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


@pytest.fixture
def prepared(config):
    """Put a file into the library and send it through the pipeline."""

    async def run(name: str, data: bytes, mime: str, rule: MediaRule = ANY):
        source = config.media_dir / name
        source.write_bytes(data)
        item = {**await probe(source), "name": name, "file": name, "sha256": hashlib.sha256(data).hexdigest(), "mime": mime}
        return source, await Pipeline(config).prepare(item, rule)

    return run


@pytest.mark.parametrize("order", ["<", ">"])
async def test_photo(samples, prepared, order):
    plain = (samples / "wide.jpg").read_bytes()
    private = segment(0xE1, exif(1, order)) + segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0" + SECRET) + segment(0xED, SECRET) + segment(0xFE, SECRET)
    colors = segment(0xE2, b"ICC_PROFILE\0\1\1colors")
    photo = plain[:2] + private + colors + plain[2:] + b"\xff\xd8" + segment(0xE1, exif(1)) + b"\xff\xd9"  # a second picture at the end
    source, target = await prepared("photo.jpg", photo, "image/jpeg")
    clean = target.read_bytes()
    assert SECRET in photo and SECRET not in clean and b"ICC_PROFILE" in clean and clean.endswith(b"\xff\xd9")
    assert pixels(source) == pixels(target)
    assert await prepared("photo.jpg", photo, "image/jpeg") == (source, target)  # from the cache


@pytest.mark.parametrize("turn", [2, 3, 6, 8])
async def test_a_turned_photo_is_really_turned(samples, prepared, turn):
    plain = (samples / "wide.jpg").read_bytes()
    _, target = await prepared("turned.jpg", plain[:2] + segment(0xE1, exif(turn)) + plain[2:], "image/jpeg")
    info = await probe(target)
    assert SECRET not in target.read_bytes() and b"Exif" not in target.read_bytes()
    assert (info["width"], info["height"]) == ((720, 1280) if turn in (6, 8) else (1280, 720))
    assert pixels(target) != pixels(samples / "wide.jpg")


async def test_png(samples, prepared):
    def chunk(name: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))

    plain = (samples / "square.png").read_bytes()
    photo = plain[:33] + chunk(b"tEXt", b"Place\0" + SECRET) + chunk(b"eXIf", exif(1)[6:]) + plain[33:]
    source, target = await prepared("shot.png", photo, "image/png")
    assert SECRET not in target.read_bytes() and target.suffix == ".png" and pixels(source) == pixels(target)


async def test_webp(tmp_path, samples, prepared):
    ffmpeg("-i", samples / "square.png", "-c:v", "libwebp", tmp_path / "plain.webp")
    plain = (tmp_path / "plain.webp").read_bytes()
    head = b"VP8X" + struct.pack("<I", 10) + bytes([0x0C, 0, 0, 0]) + (799).to_bytes(3, "little") * 2
    body = b"WEBP" + head + plain[12:] + b"EXIF" + struct.pack("<I", len(SECRET)) + SECRET + b"\0"
    source, target = await prepared("shot.webp", b"RIFF" + struct.pack("<I", len(body)) + body, "image/webp")
    clean = target.read_bytes()
    assert SECRET not in clean and clean[20] == 0 and len(clean) == 8 + struct.unpack_from("<I", clean, 4)[0]
    assert pixels(source) == pixels(target)


@pytest.mark.parametrize("name", ["wide.jpg", "square.png"])
async def test_a_clean_file_is_used_as_it_is(samples, prepared, name):
    data = scrub((samples / name).read_bytes())
    source, target = await prepared(name, data, "image/jpeg" if name.endswith("jpg") else "image/png")
    assert source == target


@pytest.mark.parametrize("data", [
    b"", b"\xff", b"\xff\xd8", b"\xff\xd8\xff", b"\xff\xd8\xff\xe1\0\x10Exif\0\0II", b"\xff\xd8\xff\xda\0\4ab", b"\xff\xd8abcdef",
    b"\x89PNG\r\n\x1a\n", b"\x89PNG\r\n\x1a\n\0\0", b"\x89PNG\r\n\x1a\n\xff\xff\xff\xffIDAT", b"RIFF\xff\0\0\0WEBPVP8X", b"GIF89a",
])
def test_damaged_files_are_left_to_ffmpeg(data):
    assert scrub(data) is None


async def test_video(tmp_path, samples, prepared):
    place = tmp_path / "place.mp4"
    details = ["-metadata", "location=+52.5200+013.4050/", "-metadata", "com.android.model=Pixel 9"]
    ffmpeg("-i", samples / "wide.mp4", "-c", "copy", "-movflags", "use_metadata_tags", *details, place)
    source, target = await prepared("place.mp4", place.read_bytes(), "video/mp4")
    assert b"+52.5200" in source.read_bytes() and b"+52.5200" not in target.read_bytes() and b"Pixel 9" not in target.read_bytes()
    assert pixels(source) == pixels(target)


async def test_a_video_with_details_that_ffprobe_does_not_show(samples, prepared):
    """Video editors write an XMP block into a box of its own, with the path of the project and sometimes a position."""
    data = (samples / "wide.mp4").read_bytes()
    note = b"uuid" + bytes.fromhex("be7acfcb97a942e89c71999491e3afac") + b"<x:xmpmeta>C:\\Users\\Real Name exif:GPSLatitude=52.52"
    source, target = await prepared("edited.mp4", data + struct.pack(">I", len(note) + 4) + note, "video/mp4")
    assert b"Real Name" in source.read_bytes() and b"Real Name" not in target.read_bytes() and pixels(source) == pixels(target)


async def test_a_silent_video_gets_sound_without_a_new_picture(tmp_path, samples, prepared):
    silent = tmp_path / "silent.mp4"
    ffmpeg("-i", samples / "tall.mp4", "-an", "-c", "copy", silent)
    source, target = await prepared("silent.mp4", silent.read_bytes(), "video/mp4")
    info = await probe(target)
    assert info["audio_codec"] == "aac" and abs(info["duration"] - 4) < 0.2 and pixels(source) == pixels(target)


async def test_a_plain_video_keeps_its_picture(samples, prepared):
    source, target = await prepared("wide.mp4", (samples / "wide.mp4").read_bytes(), "video/mp4")
    assert source != target and pixels(source) == pixels(target)
