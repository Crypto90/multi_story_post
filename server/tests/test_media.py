"""The pipeline with the real ffmpeg: every result is probed again. Clips are tiny, so this stays fast."""

import asyncio
import hashlib
import os
import struct
import subprocess
import time
import zlib
from pathlib import Path

import pytest

from castwerk import media
from castwerk.media import IMAGE_TYPES, MB, VIDEO_TYPES, MediaError, MediaRule, Pipeline, check, photo_to_jpeg, probe, thumbnail
from castwerk.scrub import scrub

STORY = MediaRule(min_aspect=9 / 16, max_aspect=9 / 16, max_width=360)
FEED = MediaRule(min_aspect=0.8, max_aspect=1.91, max_width=720)
CLIP = MediaRule(kinds=("video",), min_aspect=9 / 16, max_aspect=9 / 16, max_width=360, still_seconds=1.5)
ANY = MediaRule()


def ffmpeg(*args) -> bytes:
    return subprocess.run(["ffmpeg", "-y", "-v", "error", *map(str, args)], check=True, capture_output=True, timeout=60).stdout


def picture(path: Path, size: str) -> Path:
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size}", "-frames:v", "1", path)
    return path


def clip(path: Path, size: str, *extra: str, seconds: float = 0.6, sound: bool = True) -> Path:
    audio = ("-f", "lavfi", "-i", "sine=440") if sound else ()
    codecs = extra or ("-c:v", "libx264", "-pix_fmt", "yuv420p", *(("-c:a", "aac") if sound else ()))
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size}:rate=10", *audio, "-t", seconds, *codecs, path)
    return path


def turn(path: Path, orientation: int) -> None:
    """Write what a phone writes that was held upright: the EXIF orientation of a JPEG."""
    raw = path.read_bytes()
    tiff = b"II*\0" + struct.pack("<IHHHIHHI", 8, 1, 0x0112, 3, 1, orientation, 0, 0)
    block = b"Exif\0\0" + tiff
    path.write_bytes(raw[:2] + b"\xff\xe1" + struct.pack(">H", len(block) + 2) + block + raw[2:])


def pixel(path: Path, x: float, y: float) -> tuple[int, int, int]:
    """The colour at a place given as fractions of width and height."""
    return tuple(ffmpeg("-i", path, "-frames:v", "1", "-vf", f"crop=2:2:iw*{x}:ih*{y},scale=1:1,format=rgb24", "-f", "rawvideo", "-"))


@pytest.fixture(scope="session")
def files(tmp_path_factory):
    root = tmp_path_factory.mktemp("media")
    picture(root / "wide.jpg", "1280x720")
    picture(root / "tall.jpg", "360x640")
    picture(root / "odd.jpg", "301x201")
    picture(root / "panorama.jpg", "4000x200")
    picture(root / "tower.jpg", "120x2400")
    picture(root / "still.gif", "200x120")
    picture(root / "photo.webp", "300x200")
    ffmpeg("-f", "lavfi", "-i", "color=black@0.0:size=300x300,format=rgba", "-frames:v", "1", root / "clear.png")
    turn(picture(root / "upright.jpg", "400x300"), 6)
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=200x120:rate=5", "-t", "1", root / "moving.gif")
    clip(root / "wide.mp4", "640x360")
    clip(root / "tall.mp4", "360x640")
    clip(root / "silent.mp4", "360x640", sound=False)
    clip(root / "small.webm", "160x90", "-c:v", "libvpx", "-c:a", "libvorbis")
    clip(root / "odd.mkv", "161x91", "-c:v", "ffv1", "-c:a", "aac")
    clip(root / "deep.mov", "320x180", "-c:v", "libx264", "-pix_fmt", "yuv420p10le", "-c:a", "pcm_s16le")
    ffmpeg("-display_rotation", "90", "-i", root / "wide.mp4", "-c", "copy", root / "phone.mp4")
    ffmpeg("-i", root / "wide.mp4", "-vf", "scale=180:144,setsar=16/11", "-c:v", "libx264", "-c:a", "copy", root / "camcorder.mp4")
    return root


@pytest.fixture
def pipeline(config):
    return Pipeline(config)


@pytest.fixture
def add(config, files):
    """Put a file into the media library and return its database record."""

    async def build(source) -> dict:
        source = files / source
        target = config.media_dir / source.name
        target.write_bytes(source.read_bytes())
        info = await probe(target)
        return {
            **info, "name": source.name, "file": source.name, "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "mime": IMAGE_TYPES.get(info["suffix"]) or VIDEO_TYPES[info["suffix"]], "size": target.stat().st_size,
        }

    return build


def assert_video(info: dict) -> None:
    """What every platform plays."""
    assert (info["video_codec"], info["audio_codec"], info["pix_fmt"]) == ("h264", "aac", "yuv420p")
    assert "mp4" in info["container"] and not info["width"] % 2 and not info["height"] % 2


# ---------------------------------------------------------------- reading files


@pytest.mark.parametrize(("name", "kind", "size", "sound"), [
    ("wide.jpg", "image", (1280, 720), False), ("still.gif", "image", (200, 120), False), ("photo.webp", "image", (300, 200), False),
    ("moving.gif", "video", (200, 120), False), ("wide.mp4", "video", (640, 360), True), ("silent.mp4", "video", (360, 640), False),
    ("small.webm", "video", (160, 90), True), ("phone.mp4", "video", (360, 640), True), ("camcorder.mp4", "video", (262, 144), True),
    ("upright.jpg", "image", (300, 400), False),
])
async def test_probe(files, name, kind, size, sound):
    info = await probe(files / name)
    assert (info["kind"], (info["width"], info["height"]), info["has_audio"]) == (kind, size, sound)
    assert bool(info["duration"]) == (kind == "video")


@pytest.mark.parametrize("content", [b"", b"hello", b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"GIF89a", b"\xff\xd8\xff\xe0", os.urandom(5000)])
@pytest.mark.parametrize("suffix", [".jpg", ".png", ".gif", ".mp4", ".mkv"])
async def test_not_media(tmp_path, content, suffix):
    (tmp_path / f"file{suffix}").write_bytes(content)
    with pytest.raises(MediaError) as error:
        await probe(tmp_path / f"file{suffix}")
    assert str(tmp_path) not in str(error.value)  # the message goes to the user


async def test_sound_only(tmp_path):
    ffmpeg("-f", "lavfi", "-i", "sine=440", "-t", "0.3", "-c:a", "aac", tmp_path / "song.mp4")
    with pytest.raises(MediaError, match="no picture or video"):
        await probe(tmp_path / "song.mp4")


@pytest.mark.parametrize(("source", "name"), [("wide.mp4", "video.jpg"), ("wide.jpg", "picture.mp4"), ("moving.gif", "gif.mp4")])
async def test_a_video_is_no_picture(tmp_path, files, source, name):
    (tmp_path / name).write_bytes((files / source).read_bytes())
    with pytest.raises(MediaError, match="does not match its name"):
        await probe(tmp_path / name)


async def test_the_real_type_of_a_picture_wins(tmp_path, files):
    (tmp_path / "saved.jpg").write_bytes((files / "clear.png").read_bytes())
    assert (await probe(tmp_path / "saved.jpg"))["suffix"] == ".png"


@pytest.mark.parametrize("text", ["ffconcat version 1.0\nfile 'secret.mp4'\n", "#EXTM3U\n#EXT-X-TARGETDURATION:9\n#EXTINF:1,\nsecret.mp4\n#EXT-X-ENDLIST\n"])
async def test_a_playlist_cannot_pull_other_files_into_a_post(tmp_path, files, text):
    (tmp_path / "secret.mp4").write_bytes((files / "wide.mp4").read_bytes())
    (tmp_path / "funny.mp4").write_text(text)
    with pytest.raises(MediaError):
        await probe(tmp_path / "funny.mp4")


async def test_missing_ffmpeg(files, monkeypatch):
    monkeypatch.setenv("PATH", "/nowhere")
    with pytest.raises(MediaError, match="not installed"):
        await probe(files / "wide.jpg")


@pytest.mark.parametrize("name", ["wide.jpg", "clear.png", "still.gif", "moving.gif", "tall.mp4", "phone.mp4"])
async def test_thumbnail(tmp_path, files, name):
    info = await probe(files / name)
    target = tmp_path / "thumb.jpg"
    await asyncio.gather(*(thumbnail(files / name, target, info["kind"], info["duration"]) for _ in range(4)))  # a grid asks more than once
    small = await probe(target)
    assert small["width"] <= 640 and abs(small["width"] / small["height"] - info["width"] / info["height"]) < 0.02
    assert [file.name for file in tmp_path.iterdir()] == ["thumb.jpg"]


# ---------------------------------------------------------------- what already fits


@pytest.mark.parametrize("name", ["tall.mp4", "phone.mp4"])
async def test_a_video_that_fits_is_not_encoded_again(add, pipeline, config, name):
    target = await pipeline.prepare(await add(name), STORY)
    pictures = [ffmpeg("-i", path, "-map", "0:v:0", "-c", "copy", "-f", "md5", "-") for path in (target, config.media_dir / name)]
    assert pictures[0] == pictures[1]


@pytest.mark.parametrize(("name", "rule"), [("clear.png", MediaRule(image_format="keep")), ("photo.webp", MediaRule(image_format="keep"))])
async def test_the_original_is_returned(add, pipeline, config, name, rule):
    assert await pipeline.prepare(await add(name), rule) == config.media_dir / name
    assert not list(config.cache_dir.iterdir())


@pytest.mark.parametrize(("name", "rule"), [("wide.jpg", MediaRule(max_width=1280, min_aspect=0.8, max_aspect=1.91)), ("tall.jpg", STORY), ("odd.jpg", ANY)])
async def test_a_photo_that_fits_is_not_encoded_again(add, pipeline, config, name, rule):
    item = await add(name)
    assert (await pipeline.prepare(item, rule)).read_bytes() == scrub((config.media_dir / name).read_bytes())


async def test_the_original_stays_untouched(add, pipeline, config):
    item = await add("wide.jpg")
    before = (config.media_dir / "wide.jpg").read_bytes()
    assert await pipeline.prepare(item, STORY) != config.media_dir / "wide.jpg"
    assert (config.media_dir / "wide.jpg").read_bytes() == before


# ---------------------------------------------------------------- every way to fit


@pytest.mark.parametrize("fit", ["auto", "blur", "crop"])
@pytest.mark.parametrize("name", ["wide.jpg", "odd.jpg", "panorama.jpg", "tower.jpg", "clear.png", "photo.webp", "still.gif", "upright.jpg"])
async def test_picture_becomes_story(add, pipeline, name, fit):
    info = await probe(await pipeline.prepare(await add(name), STORY, fit))
    assert (info["kind"], info["video_codec"], info["width"], info["height"]) == ("image", "mjpeg", 360, 640)


@pytest.mark.parametrize("fit", ["auto", "blur", "crop"])
@pytest.mark.parametrize("name", ["wide.mp4", "small.webm", "odd.mkv", "deep.mov", "moving.gif", "camcorder.mp4"])
async def test_video_becomes_story(add, pipeline, name, fit):
    item = await add(name)
    info = await probe(await pipeline.prepare(item, STORY, fit))
    assert_video(info)
    assert (info["width"], info["height"]) == (360, 640) and abs(info["duration"] - item["duration"]) < 0.3


@pytest.mark.parametrize(("name", "aspect"), [("wide.jpg", 1.777), ("panorama.jpg", 1.91), ("tower.jpg", 0.8), ("tall.jpg", 0.8)])
async def test_the_nearest_allowed_shape(add, pipeline, name, aspect):
    info = await probe(await pipeline.prepare(await add(name), FEED))
    assert abs(info["width"] / info["height"] - aspect) < 0.01 and info["width"] <= 720


async def test_a_wanted_shape(add, pipeline):
    info = await probe(await pipeline.prepare(await add("panorama.jpg"), MediaRule(min_aspect=0.8, max_aspect=1.91, target_aspect=1, max_width=500)))
    assert info["width"] == info["height"] == 500


async def test_fit_none_keeps_the_shape(add, pipeline):
    info = await probe(await pipeline.prepare(await add("wide.jpg"), STORY, "none"))
    assert (info["width"], info["height"]) == (360, 202)  # still not wider than allowed


async def test_crop_fills_and_blur_shows_everything(add, pipeline, tmp_path, config):
    source = config.media_dir / "flag.png"  # red, green, blue from left to right
    ffmpeg("-f", "lavfi", "-i", "color=red:size=200x200", "-f", "lavfi", "-i", "color=lime:size=200x200", "-f", "lavfi", "-i", "color=blue:size=200x200",
           "-filter_complex", "hstack=3", "-frames:v", "1", source)
    item = {**await probe(source), "name": "flag", "file": "flag.png", "sha256": "flag", "mime": "image/png"}
    cropped, fitted = await pipeline.prepare(item, STORY, "crop"), await pipeline.prepare(item, STORY, "blur")
    assert all(pixel(cropped, x, 0.5)[1] > 200 for x in (0.02, 0.5, 0.97))  # only the green middle
    left, middle, right = (pixel(fitted, x, 0.5) for x in (0.1, 0.5, 0.9))
    assert left[0] > 200 and middle[1] > 200 and right[2] > 200


# ---------------------------------------------------------------- special files


async def test_photo_of_an_upright_phone(add, pipeline):
    item = await add("upright.jpg")
    assert check(MediaRule(min_aspect=0.75, max_aspect=0.75), [item]) == ([], [])  # not taken for a wide picture
    info = await probe(await pipeline.prepare(item, MediaRule(max_width=150)))
    assert (info["width"], info["height"]) == (150, 200)


async def test_rotated_phone_video(add, pipeline):
    info = await probe(await pipeline.prepare(await add("phone.mp4"), MediaRule(max_width=180)))
    assert_video(info)
    assert (info["width"], info["height"]) == (180, 320)


async def test_camcorder_pixels_become_square(add, pipeline):
    """1.82 wide in 9:16 leaves 198 of 640 rows. Taken for 1.25 it would be 288 rows and everybody would look thin."""
    path = await pipeline.prepare(await add("camcorder.mp4"), STORY)
    raw = ffmpeg("-i", path, "-frames:v", "1", "-vf", "crop=2:ih:10:0,scale=1:ih,format=rgb24", "-f", "rawvideo", "-")
    reds = [row for row in range(640) if raw[row * 3] > 215 and raw[row * 3 + 1] < 40]  # the sharp picture starts with a pure red bar
    assert 170 < reds[-1] - reds[0] < 215


@pytest.mark.parametrize("rule", [STORY, CLIP, ANY])
async def test_transparent_picture_gets_a_white_background(add, pipeline, rule):
    assert min(pixel(await pipeline.prepare(await add("clear.png"), rule), 0.5, 0.5)) > 240


@pytest.mark.parametrize("name", ["wide.jpg", "clear.png", "photo.webp", "still.gif", "upright.jpg"])
async def test_picture_becomes_a_clip(add, pipeline, name):
    item = await add(name)
    assert "becomes a 1.5 second video" in check(CLIP, [item])[1][0]
    info = await probe(await pipeline.prepare(item, CLIP))
    assert_video(info)
    assert (info["width"], info["height"]) == (360, 640) and 1.4 <= info["duration"] <= 1.7


async def test_silent_video_gets_a_sound_track(add, pipeline):
    info = await probe(await pipeline.prepare(await add("silent.mp4"), STORY))
    assert_video(info)
    assert info["has_audio"] and abs(info["duration"] - 0.6) < 0.2


@pytest.mark.parametrize("name", ["odd.mkv", "deep.mov", "small.webm"])
async def test_unusual_video_keeps_its_shape(add, pipeline, name):
    item = await add(name)
    info = await probe(await pipeline.prepare(item, ANY))
    assert_video(info)
    assert item["width"] - info["width"] in (0, 1) and item["height"] - info["height"] in (0, 1)


# ---------------------------------------------------------------- size limits


async def test_picture_below_the_size_limit(config, pipeline):
    source = config.media_dir / "noise.png"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=900x900,noise=alls=100:allf=t", "-frames:v", "1", source)
    item = {**await probe(source), "name": "noise", "file": "noise.png", "sha256": "noise", "mime": "image/png"}
    assert source.stat().st_size > 0.4 * MB
    path = await pipeline.prepare(item, MediaRule(image_mb=0.35))
    assert path.stat().st_size <= 0.35 * MB and (await probe(path))["width"] == 900
    with pytest.raises(MediaError, match="stays above"):
        await pipeline.prepare(item, MediaRule(image_mb=0.001))
    assert [file.name for file in config.cache_dir.iterdir()] == [path.name]


async def test_video_below_the_size_limit(config, pipeline):
    source = config.media_dir / "noise.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30,noise=alls=80:allf=t", "-f", "lavfi", "-i", "sine", "-t", "3",
           "-c:v", "libx264", "-crf", "12", "-preset", "ultrafast", "-pix_fmt", "yuv420p", source)
    item = {**await probe(source), "name": "noise", "file": "noise.mp4", "sha256": "noise", "mime": "video/mp4"}
    limit = 0.5
    assert source.stat().st_size > 2 * limit * MB
    path = await pipeline.prepare(item, MediaRule(video_mb=limit))
    assert path.stat().st_size <= limit * MB
    assert_video(await probe(path))
    with pytest.raises(MediaError, match="use a shorter video"):
        await pipeline.prepare(item, MediaRule(video_mb=0.02))


# ---------------------------------------------------------------- cache


async def test_rendered_once_for_all_accounts(add, pipeline, monkeypatch):
    item, renders, real = await add("wide.jpg"), [], media._run

    async def counted(*args, **more):
        renders.append(args[0])
        return await real(*args, **more)

    monkeypatch.setattr(media, "_run", counted)
    assert len({*await asyncio.gather(*(pipeline.prepare(item, STORY) for _ in range(5))), await pipeline.prepare(item, STORY)}) == 1
    assert renders == ["ffmpeg"]
    assert await pipeline.prepare(item, STORY, "crop") != await pipeline.prepare(item, STORY)


async def test_a_long_encode_does_not_hold_up_the_others(add, pipeline):
    async with pipeline._videos, asyncio.timeout(20):  # somebody is rendering an hour of video
        await pipeline.prepare(await add("wide.jpg"), STORY)
        await pipeline.prepare(await add("tall.mp4"), STORY)  # fits as it is


async def test_missing_original(add, pipeline, config):
    item = await add("wide.jpg")
    (config.media_dir / "wide.jpg").unlink()
    with pytest.raises(MediaError, match="missing from the media library"):
        await pipeline.prepare(item, STORY)


async def test_a_stopped_encode_leaves_no_finished_file(add, pipeline, config):
    item = await add("tall.mp4")
    task = asyncio.create_task(pipeline.prepare({**item, "duration": 60}, MediaRule(max_width=300)))
    while not any(config.cache_dir.iterdir()):  # the unfinished file
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not [file for file in config.cache_dir.iterdir() if ".part" not in file.name]
    assert (await pipeline.prepare(item, MediaRule(max_width=300))).is_file()  # and the lock is free again


def test_prune_drops_the_oldest_but_nothing_in_use(pipeline, config):
    def file(name: str, hours: float) -> None:
        (config.cache_dir / name).write_bytes(b"x" * 1000)
        os.utime(config.cache_dir / name, (time.time() - hours * 3600,) * 2)

    for name, hours in (("old.mp4", 90), ("older.mp4", 99), ("day.jpg", 24), ("thumb-1.jpg", 500), ("now.part.mp4", 0), ("hour.mp4", 1)):
        file(name, hours)
    assert pipeline.prune(3500) == 2
    assert {f.name for f in config.cache_dir.iterdir()} == {"day.jpg", "thumb-1.jpg", "now.part.mp4", "hour.mp4"}
    assert pipeline.prune(0) == 1  # an upload may still need the two recent ones
    assert {f.name for f in config.cache_dir.iterdir()} == {"thumb-1.jpg", "now.part.mp4", "hour.mp4"}


# ---------------------------------------------------------------- the check in the editor


def entry(kind="image", width=1000, height=1000, duration=0, name="a") -> dict:
    return {"kind": kind, "width": width, "height": height, "duration": duration, "name": name}


@pytest.mark.parametrize(("rule", "items", "fit", "problem"), [
    (MediaRule(min_count=1), [], "auto", "at least one"),
    (MediaRule(min_count=2, max_count=5), [entry()], "auto", "at least 2"),
    (MediaRule(max_count=0), [entry()], "auto", "takes no media"),
    (MediaRule(max_count=1), [entry(), entry()], "auto", "at most 1 file"),
    (MediaRule(max_count=9, mixed=False), [entry(), entry("video", duration=5)], "auto", "cannot mix"),
    (MediaRule(kinds=("video",)), [entry()], "auto", "only video"),
    (MediaRule(kinds=("image",)), [entry("video", duration=5)], "auto", "only image"),
    (MediaRule(max_seconds=60), [entry("video", duration=61)], "auto", "longer than 60"),
    (MediaRule(min_seconds=3), [entry("video", duration=2)], "auto", "shorter than 3"),
    (STORY, [entry()], "none", "not accepted"),
])
def test_check_finds(rule, items, fit, problem):
    errors, _notes = check(rule, items, fit)
    assert len(errors) == 1 and problem in errors[0]


def test_check_is_content():
    assert check(MediaRule(max_count=2, max_seconds=60), [entry(), entry("video", duration=60.2)]) == ([], [])
    errors, notes = check(STORY, [entry()], "crop")
    assert not errors and "cropped" in notes[0]


# ---------------------------------------------------------------- what phones record


def average(path: Path) -> tuple[int, int, int]:
    return tuple(ffmpeg("-i", path, "-frames:v", "1", "-vf", "scale=1:1:flags=area,format=rgb24", "-f", "rawvideo", "-")[:3])


async def test_an_hdr_video_keeps_its_colors(pipeline, config):
    """A gray card with a red half, recorded in HLG the way an iPhone does, compared with the same scene in SDR."""
    scene = ["-f", "lavfi", "-i", "color=0x808080:s=320x640:r=30:d=1", "-f", "lavfi", "-i", "color=0xc02020:s=320x640:r=30:d=1"]
    sdr, hdr = config.media_dir / "sdr.mp4", config.media_dir / "hdr.mov"
    ffmpeg(*scene, "-filter_complex", "hstack,format=yuv420p,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709", "-c:v", "libx264", sdr)
    to_hlg = (
        "hstack,format=gbrp,setparams=color_primaries=bt709:color_trc=bt709:colorspace=gbr,zscale=t=linear:npl=203,format=gbrpf32le,"
        "zscale=p=2020:t=arib-std-b67:m=2020_ncl:r=limited:npl=203,format=yuv420p10le"
    )
    ffmpeg(*scene, "-filter_complex", to_hlg, "-c:v", "libx265", "-x265-params", "log-level=error:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc", hdr)
    info = await probe(hdr)
    assert info["hdr"] == "arib-std-b67" and not (await probe(sdr))["hdr"]
    item = {**info, "name": "hdr", "file": "hdr.mov", "sha256": "hdr", "mime": "video/quicktime"}
    target = await pipeline.prepare(item, ANY)
    done = await probe(target)
    assert (done["video_codec"], done["pix_fmt"], done["hdr"]) == ("h264", "yuv420p", "")
    got, want = average(target), average(sdr)
    assert all(abs(a - b) < 12 for a, b in zip(got, want, strict=True)), (got, want)


def test_a_photo_of_an_iphone(tmp_path, samples):
    pillow_heif = pytest.importorskip("pillow_heif")
    from PIL import Image

    pillow_heif.register_heif_opener()
    exif = Image.Exif()
    exif[0x0110] = "iPhone 18"
    with Image.open(samples / "wide.jpg") as image:
        image.save(tmp_path / "photo.heic", quality=90, exif=exif, icc_profile=b"colors of the display")
        image.save(tmp_path / "photo.avif", quality=80)
    for name in ("photo.heic", "photo.avif"):
        photo_to_jpeg(tmp_path / name, tmp_path / "photo.jpg")
        data = (tmp_path / "photo.jpg").read_bytes()
        assert b"iPhone" not in data and (b"colors of the display" in data) == name.endswith("heic")
        assert all(abs(a - b) < 12 for a, b in zip(average(tmp_path / "photo.jpg"), average(samples / "wide.jpg"), strict=True))


async def test_a_photo_with_200_megapixels(pipeline, config):
    from PIL import Image

    Image.new("L", (16320, 12240), 128).save(config.media_dir / "huge.jpg", quality=30)
    info = await probe(config.media_dir / "huge.jpg")
    assert info["width"] * info["height"] == 199_756_800
    item = {**info, "name": "huge", "file": "huge.jpg", "sha256": "huge", "mime": "image/jpeg"}
    graph = media._white(item)
    assert graph.startswith("scale=iw*0.4474") and media._white({"width": 4000, "height": 3000}) == media.WHITE
    with Image.open(await pipeline.prepare(item, ANY)) as image:
        assert max(image.size) <= ANY.max_width


@pytest.mark.parametrize("curve", ["smpte2084", "arib-std-b67"])
def test_an_hdr_picture_as_avif(tmp_path, curve):
    pytest.importorskip("pillow_heif")
    scene = ["-f", "lavfi", "-i", "color=0x808080:s=320x320", "-f", "lavfi", "-i", "color=0xc02020:s=320x320"]
    to_hdr = (
        "hstack,format=gbrp,setparams=color_primaries=bt709:color_trc=bt709:colorspace=gbr,zscale=t=linear:npl=203,format=gbrpf32le,"
        f"zscale=p=2020:t={curve}:m=2020_ncl:r=limited:npl=203,format=yuv420p10le"
    )
    ffmpeg(*scene, "-frames:v", "1", "-filter_complex", to_hdr, "-c:v", "libaom-av1", "-still-picture", "1", "-cpu-used", "8", "-crf", "12",
           "-color_primaries", "bt2020", "-color_trc", curve, "-colorspace", "bt2020nc", tmp_path / "photo.avif")
    photo_to_jpeg(tmp_path / "photo.avif", tmp_path / "photo.jpg")
    for x, want in ((0.25, (128, 128, 128)), (0.75, (192, 32, 32))):
        got = pixel(tmp_path / "photo.jpg", x, 0.5)
        assert all(abs(a - b) < 30 for a, b in zip(got, want, strict=True)), (got, want)


def test_a_transparent_photo_gets_a_white_background(tmp_path):
    pytest.importorskip("pillow_heif").register_heif_opener()
    from PIL import Image

    logo = Image.new("RGBA", (200, 200), (0, 200, 0, 0))  # green that nobody sees
    logo.paste((200, 0, 0, 255), (50, 50, 150, 150))
    for name in ("logo.heic", "logo.avif"):
        logo.save(tmp_path / name, quality=95)
        photo_to_jpeg(tmp_path / name, tmp_path / "logo.jpg")
        assert min(pixel(tmp_path / "logo.jpg", 0.05, 0.05)) > 245 and pixel(tmp_path / "logo.jpg", 0.5, 0.5)[0] > 180


@pytest.mark.parametrize(("number", "curve"), [(16, "smpte2084"), (18, "arib-std-b67")])
def test_an_hdr_photo_of_a_camera(tmp_path, number, curve):
    """Gray and red as a camera writes them in HDR. Read as normal numbers they would be pale and brown."""
    pillow_heif = pytest.importorskip("pillow_heif")
    scene = ["-f", "lavfi", "-i", "color=0x808080:s=320x320", "-f", "lavfi", "-i", "color=0xc02020:s=320x320"]
    raw = ffmpeg(
        *scene, "-frames:v", "1", "-filter_complex",
        "hstack,format=gbrp,setparams=color_primaries=bt709:color_trc=bt709:colorspace=gbr,zscale=t=linear:npl=203,format=gbrpf32le,"
        f"zscale=p=2020:t={curve}:m=2020_ncl:r=limited:npl=203,format=yuv444p10le,scale=in_color_matrix=bt2020:in_range=tv,format=rgb48le", "-f", "rawvideo", "pipe:1",
    )
    photo = pillow_heif.from_bytes("RGB;16", (640, 320), raw)
    photo.save(tmp_path / "photo.hif", quality=95, color_primaries=9, transfer_characteristics=number, matrix_coefficients=9, full_range_flag=1)
    photo_to_jpeg(tmp_path / "photo.hif", tmp_path / "photo.jpg")
    for x, want in ((0.25, (128, 128, 128)), (0.75, (192, 32, 32))):
        got = pixel(tmp_path / "photo.jpg", x, 0.5)
        assert all(abs(a - b) < 25 for a, b in zip(got, want, strict=True)), (got, want)


async def test_an_hdr_video_that_does_not_name_its_primaries(pipeline, config):
    path = config.media_dir / "hdr.mov"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x568:r=10:d=1", "-pix_fmt", "yuv420p10le", "-c:v", "libx264", "-x264-params", "transfer=smpte2084", path)
    info = await probe(path)
    assert info["hdr"]
    target = await pipeline.prepare({**info, "name": "hdr", "file": "hdr.mov", "sha256": "bare", "mime": "video/quicktime"}, ANY)
    assert not (await probe(target))["hdr"]


def test_a_full_disk_is_no_damaged_photo(tmp_path, samples, monkeypatch):
    """Answering “damaged” would send the user looking in the wrong place, and a turned picture would be kept lying down."""
    pytest.importorskip("pillow_heif").register_heif_opener()
    from PIL import Image

    with Image.open(samples / "wide.jpg") as image:
        image.save(tmp_path / "photo.heic", quality=80)
        exif = Image.Exif()
        exif[0x0112] = 6
        image.save(tmp_path / "turned.png", exif=exif)
    real = Image.Image.save

    def full(self, target, *args, **more):
        real(self, target, *args, **more)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Image.Image, "save", full)
    with pytest.raises(OSError, match="No space"):
        photo_to_jpeg(tmp_path / "photo.heic", tmp_path / "photo.jpg")
    with pytest.raises(OSError, match="No space"):
        media.upright(tmp_path / "turned.png")
    assert sorted(file.name for file in tmp_path.iterdir()) == ["photo.heic", "turned.png"]


@pytest.mark.parametrize("data", [b"", b"no photo", b"\0\0\0\x18ftypheic\0\0\0\0mif1heic", b"%PDF-1.4"])
def test_a_damaged_photo(tmp_path, data):
    pytest.importorskip("pillow_heif")
    (tmp_path / "bad.heic").write_bytes(data)
    with pytest.raises(MediaError):
        photo_to_jpeg(tmp_path / "bad.heic", tmp_path / "bad.jpg")
    assert not (tmp_path / "bad.jpg").exists()


async def test_a_silent_recording_of_a_browser_keeps_its_length(pipeline, config):
    """MediaRecorder writes no length into the file. Taken as 0, the silent sound track would end the video at once."""
    live = ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x568:rate=10", "-t", "3", "-c:v", "libvpx", "-f", "webm", "-live", "1", "pipe:1")
    (config.media_dir / "live.webm").write_bytes(live)
    info = await probe(config.media_dir / "live.webm")
    assert 2.8 < info["duration"] < 3.2
    item = {**info, "name": "live", "file": "live.webm", "sha256": "live", "mime": "video/webm"}
    for stored in (info["duration"], 0):  # 0: uploaded before this was known
        target = await pipeline.prepare({**item, "duration": stored, "sha256": f"live{stored}"}, STORY)
        assert 2.8 < (await probe(target))["duration"] < 3.3
    assert check(MediaRule(max_seconds=2), [item])[0]


@pytest.mark.parametrize("live", [True, False])
async def test_the_length_of_a_piece_of_a_stream(config, live):
    """Its clock starts at 100 seconds, which does not make the clip 100 seconds longer."""
    path = config.media_dir / "piece.webm"
    data = ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=10", "-t", "4", "-output_ts_offset", "100", "-c:v", "libvpx", "-f", "webm",
                  *(["-live", "1", "pipe:1"] if live else ["-y", path]))
    if live:
        path.write_bytes(data)
    assert 3.8 < (await probe(path))["duration"] < 4.2


async def test_work_that_can_wait_runs_with_low_priority():
    assert int(await media._run("nice", patient=True)) == 19 and int(await media._run("nice")) < 19


async def test_a_stop_of_the_server_does_not_reach_ffmpeg(tmp_path):
    """tini tells the whole process group. ffmpeg would fail at once, and the post with it, instead of going on after the restart."""
    groups = (await media._run("sh", "-c", "ps -o pgid= -p $$")).split()
    assert int(groups[0]) != os.getpgrp()


async def test_a_failed_encode_leaves_nothing_behind(add, pipeline, config):
    item = await add("tall.mp4")
    with pytest.raises(MediaError, match="stays above"):
        await pipeline.prepare(item, MediaRule(max_width=300, video_mb=0.001))
    assert not list(config.cache_dir.iterdir())


def blank_png(size: int) -> bytes:
    """One colour, so it is tiny as a file and huge in memory."""
    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    packer = zlib.compressobj(9)
    rows = b"".join(packer.compress(b"\0" + b"\x80" * size) for _ in range(size)) + packer.flush()
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0)) + chunk(b"IDAT", rows) + chunk(b"IEND", b"")


async def test_a_picture_that_would_fill_the_memory(config):
    path = config.media_dir / "bomb.png"
    path.write_bytes(blank_png(10_100))
    with pytest.raises(MediaError, match="too many pixels"):
        await probe(path)


async def test_a_large_picture_is_drawn_smaller_first(pipeline, config):
    """The panorama of a phone: the result fits, and ffmpeg gets along with little memory."""
    path = config.media_dir / "large.png"
    path.write_bytes(blank_png(9_000))
    item = {**await probe(path), "name": "large", "file": "large.png", "sha256": "large", "mime": "image/png"}
    done = await probe(await pipeline.prepare(item, FEED))
    assert (done["width"], done["height"]) == (720, 720)
