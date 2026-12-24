"""PDF files in the media library, and pictures that become the pages of one."""

import re

import pypdfium2 as pdfium
import pytest
from pdfs import LOCKED, PLAIN
from test_media import add, files, pipeline  # noqa: F401  (fixtures)

from castwerk import media
from castwerk.media import MediaError, MediaRule, check, probe, thumbnail

DOCUMENT = MediaRule(kinds=("image", "document"), min_count=1, max_count=5, alike=True, bind=True)


@pytest.fixture
def pdf(tmp_path):
    path = tmp_path / "slides.pdf"
    path.write_bytes(PLAIN)
    return path


def record(info: dict, name: str = "slides.pdf") -> dict:
    return {**info, "name": name, "file": name, "sha256": name, "mime": media.MIMES[info["suffix"]], "size": 1000}


def sizes(path) -> list[tuple[int, int]]:
    document = pdfium.PdfDocument(path)
    return [tuple(map(round, page.get_size())) for page in document]


async def test_what_is_in_a_pdf(pdf, tmp_path):
    info = await probe(pdf)
    assert (info["kind"], info["pages"], info["width"], info["height"]) == ("document", 2, 400, 533)
    await thumbnail(pdf, tmp_path / "thumb.jpg", "document")
    drawn = await probe(tmp_path / "thumb.jpg")
    assert (drawn["width"], drawn["height"]) == (810, 1080)
    assert not list(tmp_path.glob("*.part.*"))


@pytest.mark.parametrize(("content", "words"), [(LOCKED, "protected with a password"), (PLAIN[:200], "damaged"), (b"%PDF-1.7\n", "damaged"), (b"GIF89a", "damaged")])
async def test_a_pdf_that_cannot_be_read(tmp_path, content, words):
    (tmp_path / "bad.pdf").write_bytes(content)
    with pytest.raises(MediaError, match=words) as caught:
        await probe(tmp_path / "bad.pdf")
    assert str(caught.value).startswith("this PDF is")


async def test_the_author_stays_at_home(pdf, config, pipeline):  # noqa: F811
    (config.media_dir / "slides.pdf").write_bytes(PLAIN)
    path = await pipeline.prepare(record(await probe(pdf)), DOCUMENT)
    assert path.suffix == ".pdf" and sizes(path) == [(300, 400), (400, 300)]
    assert b"Jane" in PLAIN and not re.search(rb"Jane|Draft|pypdf", path.read_bytes())
    assert await pipeline.prepare(record(await probe(pdf)), DOCUMENT) == path  # not made twice


async def test_pictures_become_pages_of_the_same_shape(add, pipeline):  # noqa: F811
    items = [await add(name) for name in ("upright.jpg", "wide.jpg", "tall.jpg")]
    rule = DOCUMENT.like(items[0])
    pictures = [await pipeline.prepare(item, rule) for item in items]
    path = await pipeline.bind(pictures, rule)
    pages = sizes(path)
    assert len(pages) == 3 and pages[0] == (225, 300)  # the camera was turned, a PDF does not know that by itself
    assert all(abs(width / height - 0.75) < 0.01 for width, height in pages)
    assert await pipeline.bind(pictures, rule) == path and await pipeline.bind(pictures[::-1], rule) != path
    with pytest.raises(MediaError, match="larger than"):
        await pipeline.bind(pictures[:2], MediaRule(document_mb=0.001))


def test_the_rules():
    slides = {"kind": "document", "name": "slides.pdf", "width": 400, "height": 533, "duration": 0, "pages": 2, "size": 1000}
    photo = {"kind": "image", "name": "photo.jpg", "width": 1000, "height": 1000, "duration": 0, "pages": 0, "size": 1000}
    wide = {**photo, "name": "wide.jpg", "width": 2000}
    assert check(DOCUMENT, [slides]) == ([], []) and check(DOCUMENT, [photo]) == ([], [])
    assert check(DOCUMENT, [])[0] == ["needs a PDF or at least one picture"]
    assert "only file" in check(DOCUMENT, [slides, photo])[0][0]
    assert "more than 300 pages" in check(DOCUMENT, [{**slides, "pages": 301}])[0][0]
    assert "larger than 100 MB" in check(DOCUMENT, [{**slides, "size": 101 * media.MB}])[0][0]
    assert check(DOCUMENT, [photo, wide])[1] == ["wide.jpg: will be fitted with a blurred border"]
    assert check(MediaRule(max_count=3), [photo, slides])[0] == ["slides.pdf: only image or video files are accepted"]
