"""Media library and the pipeline that makes one file fit every platform."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

from .config import Config
from .scrub import scrub

IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}
PHOTO_TYPES = {".heic", ".heif", ".hif", ".avif"}  # what new phones take; they become a JPEG when they are uploaded
VIDEO_TYPES = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm", ".mkv": "video/x-matroska", ".m4v": "video/mp4"}
DOCUMENT_TYPES = {".pdf": "application/pdf"}
MIMES = {**IMAGE_TYPES, **VIDEO_TYPES, **DOCUMENT_TYPES}
# What ffprobe has to find inside. Playlists (concat, HLS) would pull other files of the server into a post.
IMAGE_CODECS = {"mjpeg": ".jpg", "png": ".png", "apng": ".png", "webp": ".webp", "gif": ".gif"}
VIDEO_CONTAINERS = {"mov", "matroska", "avi", "mpegts", "flv", "mpeg"}
FITS = ("auto", "blur", "crop", "none")
PIPELINE = 5  # raise this when the output of prepare() changes, so cached files are not reused
MB = 1024 * 1024

# Phones record in HDR. Shown as it is on a normal screen it looks pale. White paper has 203 nits there (ITU-R BT.2408):
# up to 70 % of that everything keeps its color, and only the bright rest is pressed together.
HDR = {"arib-std-b67", "smpte2084"}
HDR_PHOTO = {16: "smpte2084", 18: "arib-std-b67"}  # the numbers that stand for them in a HEIC file (ITU-T H.273)
TONEMAP = (
    "zscale=tin={hdr}:min=2020_ncl:pin=2020:p=2020:t=linear:npl=203,format=gbrpf32le,zscale=p=709,"
    "tonemap=tonemap=mobius:param=0.7:desat=0,zscale=t=709:m=709:r=limited,format=yuv420p,"
)


class MediaError(Exception):
    """The file cannot be used; the message is shown to the user."""


@dataclass(frozen=True)
class MediaRule:
    """What one post type accepts. Aspect is width / height."""

    kinds: tuple[str, ...] = ("image", "video")  # and "document": one PDF, which always stands alone
    min_count: int = 0
    max_count: int = 1
    max_videos: int = 0  # 0 = only max_count counts
    mixed: bool = True  # images and videos in one post
    min_aspect: float = 0
    max_aspect: float = 0
    target_aspect: float = 0  # where auto-fit goes; 0 = nearest allowed edge
    max_width: int = 1920
    image_mb: float = 8
    video_mb: float = 512
    min_seconds: float = 0
    max_seconds: float = 0
    slack: float = 0.5  # how much longer a video may be, because most sites round. 0 where the rest would be cut off
    image_format: str = "jpeg"  # jpeg | keep
    still_seconds: float = 0  # turn an image into a clip of this length when only video is accepted
    alike: bool = False  # every file gets the shape of the first one
    bind: bool = False  # the pictures become the pages of one PDF
    document_mb: float = 100
    max_pages: int = 300

    def public(self) -> dict:
        return {
            "kinds": list(self.kinds), "min_count": self.min_count, "max_count": self.max_count, "max_videos": self.max_videos, "mixed": self.mixed,
            "min_aspect": self.min_aspect, "max_aspect": self.max_aspect, "target_aspect": self.target_aspect,
            "image_mb": self.image_mb, "video_mb": self.video_mb, "min_seconds": self.min_seconds,
            "max_seconds": self.max_seconds, "still_seconds": self.still_seconds, "alike": self.alike,
        }

    def like(self, first: dict) -> MediaRule:
        """The rule for all files of a post whose first one is this."""
        if not self.alike or not first["width"] or not first["height"]:
            return self
        aspect = _aspect_goal(self, first["width"], first["height"]) or first["width"] / first["height"]
        return replace(self, min_aspect=aspect, max_aspect=aspect, target_aspect=aspect)


async def _run(*args: str, timeout: float = 3600, patient: bool = False) -> bytes:
    """``patient`` work only gets the time that nothing else needs."""
    try:
        process = await asyncio.create_subprocess_exec(
            *(("nice", "-n", "19") if patient else ()), *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True,  # when the container stops, only Castwerk is told, and it continues this post later
        )
    except FileNotFoundError as error:
        raise MediaError(f"{args[0]} is not installed here, use the container image") from error
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException as error:
        if process.returncode is None:
            process.kill()
            await process.wait()
        if isinstance(error, TimeoutError):
            raise MediaError(f"{args[0]} took too long") from error
        raise
    if process.returncode:
        tail = err.decode(errors="replace").strip().splitlines()[-3:]
        raise MediaError(f"{Path(args[0]).name} failed: {' / '.join(tail)}")
    return out


def _pillow():
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = 105_000_000  # Pillow refuses twice as much. New phones take photos with 200 megapixels.
    return Image


def _too_large(path: Path) -> bool:
    """A tiny file can need gigabytes of memory, so this looks at the size it claims before anything opens it for real."""
    Image = _pillow()
    try:
        with Image.open(path) as image:
            return image.width * image.height > (210_000_000 if image.format in ("JPEG", "MPO") else 100_000_000)
    except Image.DecompressionBombError:
        return True
    except Exception:  # damaged: ffprobe says so
        return False


async def _pdf(command: str, *paths: Path) -> dict | None:
    try:
        return json.loads(await _run(sys.executable, "-m", "castwerk.pdf", command, *map(str, paths), timeout=300))
    except MediaError as error:
        said = str(error).rpartition(" / ")[2].rpartition(": ")[2]
        raise MediaError(said if said.startswith(("this PDF", "the first page")) else "this PDF is damaged or too large") from error


async def probe(path: Path) -> dict:
    """Read what the file really is. The extension alone is never trusted."""
    suffix = path.suffix.lower()
    if suffix in DOCUMENT_TYPES:
        return {"kind": "document", "suffix": suffix, "duration": 0, "has_audio": False, **await _pdf("look", path)}
    if suffix in IMAGE_TYPES and await asyncio.to_thread(_too_large, path):
        raise MediaError("this picture has too many pixels, make it smaller first")
    # The rotation of a phone photo is a property of its first frame, that of a video belongs to the stream.
    frames = ["-max_pixels", "210000000", "-show_frames", "-read_intervals", "%+#1"] if suffix in IMAGE_TYPES else []
    try:
        raw = await _run(
            "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-print_format", "json",
            "-show_format", "-show_streams", *frames, str(path), timeout=60,
        )
    except MediaError as error:
        if "ffprobe failed" in str(error):
            raise MediaError("this file is damaged, or it is not a picture or video") from error
        raise
    info = json.loads(raw)
    video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if not video or not video.get("width"):
        raise MediaError("this file holds no picture or video")
    codec, container = video.get("codec_name", ""), info.get("format", {}).get("format_name", "")
    picture = codec in IMAGE_CODECS and (container.endswith("_pipe") or container in ("image2", "gif", "apng"))
    if picture != (suffix in IMAGE_TYPES) or not picture and container.split(",")[0] not in VIDEO_CONTAINERS:
        raise MediaError("the content of this file does not match its name")
    width, height = int(video["width"]), int(video["height"])
    ratio = str(video.get("sample_aspect_ratio", "1:1"))
    if re.fullmatch(r"[1-9]\d*:[1-9]\d*", ratio) and ratio != "1:1":
        num, den = map(int, ratio.split(":"))
        width = round(width * num / den)
    sides = [*video.get("side_data_list", []), *(side for frame in info.get("frames", []) for side in frame.get("side_data_list", []))]
    rotation = next((side["rotation"] for side in sides if "rotation" in side), 0)
    if round(abs(float(rotation))) % 180 == 90:
        width, height = height, width
    duration = float(info.get("format", {}).get("duration") or video.get("duration") or 0)
    animated = codec == "gif" and int(video.get("nb_frames") or 2) > 1 and duration > 0.15
    still = picture and not animated
    late = container.startswith("matroska") and float(info["format"].get("start_time") or 0) > 1  # cut out of a stream
    if not picture and (duration <= 0 or late):  # recorded by a browser: the file does not say how long it is
        duration = await _measure(path)
    return {
        "kind": "image" if still else "video",
        "suffix": IMAGE_CODECS[codec] if picture else suffix,  # a PNG that is called .jpg is common
        "width": width,
        "height": height,
        "duration": 0 if still else round(duration, 2),
        "has_audio": any(s.get("codec_type") == "audio" for s in info.get("streams", [])),
        "video_codec": codec,
        "audio_codec": next((s.get("codec_name", "") for s in info.get("streams", []) if s.get("codec_type") == "audio"), ""),
        "pix_fmt": video.get("pix_fmt", ""),
        "container": container,
        "square": ratio in ("1:1", "0:1", "N/A"),
        "hdr": video.get("color_transfer") if video.get("color_transfer") in HDR and not still else "",
    }


async def _measure(path: Path) -> float:
    """The length of a video by its last frame."""
    times = await _run("ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path))
    seconds = [float(time) for time in re.findall(rb"^-?\d+(?:\.\d+)?", times, re.M)]
    length = max(seconds, default=0) - min(seconds, default=0)
    if length <= 0:
        raise MediaError("the length of this video cannot be read, save it as MP4 first")
    return length + length / (len(seconds) - 1)


def upright(path: Path) -> bool:
    """Turn a PNG or WebP that only says how it should be turned, because ffmpeg does not look at that. JPEG is fine as it is."""
    from PIL import ImageOps

    Image = _pillow()
    if _too_large(path):
        return False
    part = path.with_name(f"part-{path.name}")
    try:
        with Image.open(path, formats=("PNG", "WEBP")) as image:
            if image.getexif().get(0x0112, 1) in (0, 1) or getattr(image, "is_animated", False):
                return False
            more = {"lossless": True} if image.format == "WEBP" else {}
            turned = ImageOps.exif_transpose(image)
            turned.save(part, image.format, icc_profile=image.info.get("icc_profile"), exif=b"", **more)
        os.replace(part, path)
        return True
    except Exception as error:  # not one of these, or damaged: probe() says what is wrong
        part.unlink(missing_ok=True)
        if isinstance(error, OSError) and error.errno:  # the disk is full
            raise
        return False


def photo_to_jpeg(source: Path, target: Path) -> None:
    """HEIC and AVIF: no platform takes them, and neither do all browsers. The colors of the photo are kept."""
    from PIL import ImageOps
    from pillow_heif import register_heif_opener

    Image = _pillow()
    register_heif_opener()
    try:
        with Image.open(source, formats=("HEIF", "AVIF")) as image:
            if hdr := HDR_PHOTO.get((image.info.get("nclx_profile") or {}).get("transfer_characteristics", 0)):
                _hdr_photo(source, hdr, target)
                return
            picture = ImageOps.exif_transpose(image)
            if picture.has_transparency_data:  # white, and not the colors that nobody was meant to see
                picture = Image.alpha_composite(Image.new("RGBA", picture.size, "white"), picture.convert("RGBA"))
            picture = picture.convert("RGB")
            if image.format == "AVIF" and (hdr := _curve(source)) in HDR:
                _tonemap(picture.tobytes(), "rgb24", picture.size, hdr, target)
                return
            picture.save(target, "JPEG", quality=95, subsampling=0, icc_profile=image.info.get("icc_profile"), exif=b"")
    except MediaError:
        target.unlink(missing_ok=True)
        raise
    except Exception as error:  # damaged files raise almost anything
        target.unlink(missing_ok=True)
        if isinstance(error, OSError) and error.errno:
            raise
        raise MediaError("this photo is damaged or too large") from error


def _curve(source: Path) -> str:
    """How bright the numbers in an AVIF are. Pillow does not tell."""
    found = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_transfer", "-of", "csv=p=0", str(source)],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=60, start_new_session=True,
    )
    return found.stdout.decode(errors="replace").strip().split("\n")[0].strip(",\r ")


def _hdr_photo(source: Path, hdr: str, target: Path) -> None:
    """Some cameras take photos in HDR. Their numbers mean other colors, so they get the same conversion as an HDR video."""
    from pillow_heif import open_heif

    photo = open_heif(source, convert_hdr_to_8bit=False)
    layout = {"RGB;16": "rgb48le", "RGBA;16": "rgba64le", "RGB": "rgb24", "RGBA": "rgba"}[photo.mode]
    width, height = photo.size
    pixels, line = memoryview(photo.data), width * {"rgb48le": 6, "rgba64le": 8, "rgb24": 3, "rgba": 4}[layout]
    rows = b"".join(pixels[row * photo.stride : row * photo.stride + line] for row in range(height))
    _tonemap(rows, layout, (width, height), hdr, target)


def _tonemap(rows: bytes, layout: str, size: tuple[int, int], hdr: str, target: Path) -> None:
    chain = f"scale=out_color_matrix=bt2020:out_range=tv,format=yuv444p10le,{TONEMAP.format(hdr=hdr)}format=yuvj420p"
    done = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", layout, "-s", f"{size[0]}x{size[1]}", "-i", "pipe:0",
         "-vf", chain, "-frames:v", "1", "-q:v", "2", str(target)], input=rows, capture_output=True, timeout=300, start_new_session=True,
    )
    if done.returncode:
        raise MediaError("this HDR photo cannot be converted, save it as JPG first")


async def thumbnail(source: Path, target: Path, kind: str, duration: float = 0) -> None:
    if kind == "document":
        part = target.with_suffix(f".{secrets.token_hex(4)}.part.jpg")
        try:
            await _pdf("draw", source, part)
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)
        return
    seek = ["-ss", f"{min(1.0, duration / 3):.2f}"] if kind == "video" and duration else []
    part = target.with_suffix(f".{secrets.token_hex(4)}.part.jpg")  # two requests may ask for the same one
    try:
        await _run(
            "ffmpeg", "-y", "-v", "error", *seek, "-i", str(source), "-frames:v", "1",
            "-vf", "scale='min(640,iw)':-2:flags=lanczos,format=yuvj420p", "-q:v", "4", str(part), timeout=120,
        )
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def check(rule: MediaRule, items: list[dict], fit: str = "auto") -> tuple[list[str], list[str]]:
    """Return (errors, notes) for a list of media against a rule, before anything is rendered."""
    errors: list[str] = []
    notes: list[str] = []
    documents = sum(item["kind"] == "document" for item in items)
    if len(items) < rule.min_count:
        needs = "a PDF or at least one picture" if "document" in rule.kinds else "at least one image or video"
        errors.append(f"needs {needs}" if rule.min_count == 1 else f"needs at least {rule.min_count} files")
    if len(items) > rule.max_count:
        errors.append("takes no media" if rule.max_count == 0 else f"takes at most {rule.max_count} file{'s' if rule.max_count > 1 else ''}")
    elif rule.max_videos and sum(item["kind"] == "video" for item in items) > rule.max_videos:
        errors.append(f"takes at most {rule.max_videos} video{'s' if rule.max_videos > 1 else ''}")
    kinds = {item["kind"] for item in items}
    if items:
        rule = rule.like(items[0])
    if documents and "document" in rule.kinds and len(items) > 1:
        errors.append("a PDF has to be the only file")
    elif len(kinds) > 1 and not rule.mixed:
        errors.append("cannot mix images and videos")
    for item in items:
        if item["kind"] not in rule.kinds:
            if item["kind"] == "image" and rule.still_seconds:
                notes.append(f"{item['name']}: the image becomes a {rule.still_seconds:g} second video")
            else:
                names = " or ".join("PDF" if kind == "document" else kind for kind in rule.kinds)
                errors.append(f"{item['name']}: only {names} files are accepted" if rule.max_count else f"{item['name']}: no files are accepted")
                continue
        if item["kind"] == "document":
            if item["pages"] > rule.max_pages:
                errors.append(f"{item['name']}: more than {rule.max_pages} pages")
            if item["size"] > rule.document_mb * MB:
                errors.append(f"{item['name']}: larger than {rule.document_mb:g} MB")
            continue
        if item["kind"] == "video":
            if rule.max_seconds and item["duration"] > rule.max_seconds + rule.slack:
                errors.append(f"{item['name']}: longer than {rule.max_seconds:g} seconds")
            if rule.min_seconds and item["duration"] < rule.min_seconds:
                errors.append(f"{item['name']}: shorter than {rule.min_seconds:g} seconds")
        if _aspect_goal(rule, item["width"], item["height"]):
            if fit == "none":
                errors.append(f"{item['name']}: this shape is not accepted, choose blur or crop")
            else:
                notes.append(f"{item['name']}: will be {'cropped' if fit == 'crop' else 'fitted with a blurred border'}")
    return errors, notes


def _aspect_goal(rule: MediaRule, width: int, height: int) -> float:
    """The aspect ratio to convert to, or 0 when the picture already fits."""
    if not width or not height:
        return 0
    aspect = width / height
    low, high = rule.min_aspect, rule.max_aspect
    if (not low or aspect >= low * 0.99) and (not high or aspect <= high * 1.01):
        return 0
    if rule.target_aspect:
        return rule.target_aspect
    return low if low and aspect < low else high


# A transparent picture gets a white background instead of random colours.
WHITE = "format=rgba,split[a][b];[a]drawbox=c=white@1:replace=1:t=fill[w];[w][b]overlay=format=auto,"
SQUARE = "scale=iw*sar:ih,setsar=1,"  # camcorders store pixels that are not square


def _even(value: float) -> int:
    return max(2, int(round(value / 2)) * 2)


def _filters(info: dict, rule: MediaRule, fit: str) -> tuple[str, bool]:
    """Build the filter graph. Returns (graph, whether the picture changes)."""
    width, height = info["width"], info["height"]
    goal = _aspect_goal(rule, width, height) if fit != "none" else 0
    if not goal:
        if width <= rule.max_width:
            return "", False
        return f"scale={_even(rule.max_width)}:-2:flags=lanczos,setsar=1", True
    if fit == "crop":
        box_w, box_h = (width, width / goal) if width / height < goal else (height * goal, height)
    else:
        box_w, box_h = (height * goal, height) if width / height < goal else (width, width / goal)
    # Never blow a small picture up more than needed, never exceed the platform width.
    scale = min(1.0, rule.max_width / box_w)
    if box_w * scale < 720:
        scale = min(720, rule.max_width) / box_w
    box_w, box_h = _even(box_w * scale), _even(box_h * scale)
    if fit == "crop":
        graph = f"scale={box_w}:{box_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={box_w}:{box_h},setsar=1"
        return graph, True
    graph = (
        f"split=2[back][front];"
        f"[back]scale={box_w}:{box_h}:force_original_aspect_ratio=increase,crop={box_w}:{box_h},"
        f"boxblur=luma_radius='min(h,w)/20':luma_power=2,eq=brightness=-0.08[blur];"
        f"[front]scale={box_w}:{box_h}:force_original_aspect_ratio=decrease:flags=lanczos[sharp];"
        f"[blur][sharp]overlay=(W-w)/2:(H-h)/2,setsar=1"
    )
    return graph, True


def _white(item: dict) -> str:
    """A white background for a picture. It needs several copies in memory, which are gigabytes for the 200 megapixels of a new phone."""
    shrink = (40_000_000 / (item["width"] * item["height"])) ** 0.5
    return (f"scale=iw*{shrink:.5f}:ih*{shrink:.5f}:flags=lanczos," if shrink < 1 else "") + WHITE


class Pipeline:
    def __init__(self, config: Config) -> None:
        self.config = config
        self._locks: dict[str, asyncio.Lock] = {}
        # One encode at a time keeps a small server usable. Pictures and mere copies do not queue up behind a long video.
        # Work for posts that are due in hours has its own place, so that a clip for right now does not wait behind it.
        self._videos, self._pictures, self._early = asyncio.Semaphore(1), asyncio.Semaphore(2), asyncio.Semaphore(1)

    async def prepare(self, item: dict, rule: MediaRule, fit: str = "auto", early: bool = False) -> Path:
        """Return a file that satisfies ``rule``; the original when it already does."""
        source = self.config.media_dir / item["file"]
        if not source.is_file():
            raise MediaError(f"{item['name']} is missing from the media library")
        key = hashlib.sha256(f"{PIPELINE}|{item['sha256']}|{rule}|{fit}".encode()).hexdigest()[:24]
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            for suffix in (".jpg", ".jpeg", ".png", ".webp", ".mp4", ".pdf"):
                cached = self.config.cache_dir / f"{key}{suffix}"
                if cached.is_file():
                    os.utime(cached)
                    return cached
            if item["kind"] == "document":
                return await self._document(source, item, rule, self.config.cache_dir / f"{key}.pdf")
            if item["kind"] == "image" and "image" in rule.kinds:
                return await self._image(source, item, rule, fit, self.config.cache_dir / f"{key}.jpg")
            return await self._video(source, item, rule, fit, self.config.cache_dir / f"{key}.mp4", early)

    async def _document(self, source: Path, item: dict, rule: MediaRule, target: Path) -> Path:
        if "document" not in rule.kinds:
            raise MediaError(f"{item['name']}: a PDF cannot be used here")
        return await self._write_pdf(target, rule, "clean", source)

    async def bind(self, pictures: list[Path], rule: MediaRule) -> Path:
        """One PDF with a page for each picture."""
        key = hashlib.sha256("|".join([str(PIPELINE), *(path.name for path in pictures)]).encode()).hexdigest()[:24]
        async with self._locks.setdefault(key, asyncio.Lock()):
            target = self.config.cache_dir / f"{key}.pdf"
            if target.is_file():
                os.utime(target)
                return target
            return await self._write_pdf(target, rule, "bind", *pictures)

    async def _write_pdf(self, target: Path, rule: MediaRule, command: str, *sources: Path) -> Path:
        part = target.with_suffix(".part.pdf")
        try:
            async with self._pictures:
                await _pdf(command, *([part, *sources] if command == "bind" else [*sources, part]))
            if part.stat().st_size > rule.document_mb * MB:
                raise MediaError(f"the PDF is larger than {rule.document_mb:g} MB")
            os.replace(part, target)
            return target
        finally:
            part.unlink(missing_ok=True)

    async def _image(self, source: Path, item: dict, rule: MediaRule, fit: str, target: Path) -> Path:
        graph, changed = _filters(item, rule, fit)
        small = source.stat().st_size <= rule.image_mb * MB
        right_format = item["mime"] == "image/jpeg" or (rule.image_format == "keep" and item["mime"] in ("image/png", "image/webp"))
        if not changed and small and right_format:
            original = await asyncio.to_thread(source.read_bytes)
            clean = await asyncio.to_thread(scrub, original)
            if clean == original:
                return source
            if clean:
                part = target.with_suffix(f".part{source.suffix}")
                try:
                    await asyncio.to_thread(part.write_bytes, clean)
                    os.replace(part, target.with_suffix(source.suffix))
                finally:
                    part.unlink(missing_ok=True)
                return target.with_suffix(source.suffix)
        part = target.with_suffix(".part.jpg")
        chain = f"{_white(item)}{SQUARE}{graph + ',' if graph else ''}"
        try:
            for quality in (2, 4, 7, 12, 18):
                async with self._pictures:
                    await _run(
                        "ffmpeg", "-y", "-v", "error", "-i", str(source), "-frames:v", "1",
                        "-filter_complex", f"{chain}format=yuvj444p" if quality == 2 else f"{chain}format=yuvj420p",
                        "-q:v", str(quality), str(part), timeout=300,
                    )
                if part.stat().st_size <= rule.image_mb * MB:
                    os.replace(part, target)
                    return target
        finally:
            part.unlink(missing_ok=True)
        raise MediaError(f"{item['name']} stays above {rule.image_mb:g} MB")

    async def _video(self, source: Path, item: dict, rule: MediaRule, fit: str, target: Path, early: bool) -> Path:
        still = item["kind"] == "image"
        info = await probe(source)
        graph, changed = _filters(item, rule, fit)
        # Even then the file is written anew: it may hold a position or a user name in places that ffprobe does not show.
        copy = (  # the picture is fine as it is, so a long video is ready in seconds instead of an hour
            not still and not changed and info["square"] and not info["hdr"] and info["video_codec"] == "h264" and info["pix_fmt"] in ("yuv420p", "yuvj420p")
            and "mp4" in info["container"] and source.stat().st_size <= rule.video_mb * MB * 0.97
        )
        duration = rule.still_seconds if still else info["duration"]
        inputs = ["-i", str(source)]
        silent = still or not info["has_audio"]
        if silent:  # several platforms reject a video without an audio track
            inputs += ["-f", "lavfi", "-t", f"{max(duration, 0.1):g}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
        first = TONEMAP.format(hdr=info["hdr"]) if info["hdr"] else _white(item) if item["mime"].startswith("image/") else ""
        chain = f"[0:v]{first}{SQUARE}{graph + ',' if graph else ''}scale=trunc(iw/2)*2:trunc(ih/2)*2"
        if still:  # repeat the finished frame; "-loop" as an input option does not work for a GIF
            chain += f",settb=1/30,loop=loop=-1:size=1,setpts=N,fps=30,trim=duration={duration:g}"
        chain += ",format=yuv420p[v]"
        # Cap the bitrate so that the result fits the size limit with some headroom. The encoder may use up one
        # second more than the clip has, because its buffer holds that much.
        budget = int(rule.video_mb * MB * 8 * 0.92 / (duration + 1)) - 192_000
        cap = min(max(budget, 300_000), 16_000_000)
        part = target.with_suffix(".part.mp4")
        picture = ["-map", "0:v:0", "-c:v", "copy"] if copy else [
            "-filter_complex", chain, "-map", "[v]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-maxrate", str(cap), "-bufsize", str(cap),
            "-profile:v", "high", "-fpsmax", "60",
        ]
        sound = ["-c:a", "copy"] if copy and info["audio_codec"] == "aac" else ["-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2"]
        try:
            async with self._pictures if copy else self._early if early else self._videos:
                await _run(
                    "ffmpeg", "-y", "-v", "error", *inputs, *picture, "-map", "1:a" if silent else "0:a:0", *sound,
                    *(["-shortest"] if silent else []), "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
                    "-movflags", "+faststart", str(part), timeout=4 * 3600, patient=early,
                )
            if part.stat().st_size > rule.video_mb * MB:
                raise MediaError(f"{item['name']} stays above {rule.video_mb:g} MB, use a shorter video")
            os.replace(part, target)
            return target
        finally:
            part.unlink(missing_ok=True)  # half a video must not fill the disk

    def prune(self, keep_bytes: int) -> int:
        """Drop the least recently used rendered files above the limit; originals are never touched."""
        files = []
        for file in self.config.cache_dir.iterdir():
            try:
                files.append((file.stat().st_mtime, file.stat().st_size, file))
            except FileNotFoundError:
                pass  # an encode has just finished and renamed it
        total = removed = 0
        busy = time.time() - 6 * 3600  # still being written or uploaded
        for touched, size, file in sorted(files, reverse=True):
            total += size
            if total > keep_bytes and touched < busy and not file.name.startswith("thumb-"):
                file.unlink(missing_ok=True)
                removed += 1
        return removed
