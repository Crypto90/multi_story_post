"""Everything about PDF files. It runs as a process of its own, because a damaged file can crash the library that reads it.

    python -m castwerk.pdf look FILE                 number of pages, size of the first one
    python -m castwerk.pdf draw FILE PICTURE         the first page as a JPEG
    python -m castwerk.pdf clean FILE TARGET         the same pages without author, program and dates
    python -m castwerk.pdf bind TARGET PICTURE...    one page per JPEG
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageCms, ImageOps

PIXEL = 0.75  # points per pixel: 96 pixels are one inch
MEMORY = 2 * 1024**3


def _open(path: str) -> pdfium.PdfDocument:
    try:
        document = pdfium.PdfDocument(path)
    except pdfium.PdfiumError as error:
        raise SystemExit("this PDF is protected with a password" if "assword" in str(error) else "this PDF is damaged") from error
    if not len(document):
        raise SystemExit("this PDF has no pages")
    return document


def look(path: str) -> dict:
    document = _open(path)
    width, height = document[0].get_size()
    if min(width, height) < 1:
        raise SystemExit("the first page of this PDF is empty")
    return {"pages": len(document), "width": round(width / PIXEL), "height": round(height / PIXEL)}


def draw(path: str, target: str) -> None:
    page = _open(path)[0]
    page.render(scale=min(1080 / max(page.get_size()), 8)).to_pil().convert("RGB").save(target, "JPEG", quality=88)


def clean(path: str, target: str) -> None:
    source, copy = _open(path), pdfium.PdfDocument.new()
    copy.import_pages(source)
    copy.save(target)


def _plain(data: bytes) -> bytes:
    """A page of a PDF knows neither how the camera was held nor the wide colors of a phone, so both are applied here."""
    with Image.open(io.BytesIO(data), formats=("JPEG",)) as picture:
        profile = picture.info.get("icc_profile")
        wide = profile and "srgb" not in ImageCms.getProfileDescription(ImageCms.ImageCmsProfile(io.BytesIO(profile))).lower()
        if not wide and picture.mode in ("RGB", "L") and picture.getexif().get(0x0112, 1) in (0, 1):
            return data
        turned, out = ImageOps.exif_transpose(picture), io.BytesIO()
        if wide:
            turned = ImageCms.profileToProfile(turned, ImageCms.ImageCmsProfile(io.BytesIO(profile)), ImageCms.createProfile("sRGB"), outputMode="RGB")
        turned.convert("RGB").save(out, "JPEG", quality=95, subsampling=0, icc_profile=None)
        return out.getvalue()


def bind(target: str, *pictures: str) -> None:
    document, first = pdfium.PdfDocument.new(), None
    for path in pictures:
        data = _plain(Path(path).read_bytes())
        image = pdfium.PdfImage.new(document)
        image.load_jpeg(io.BytesIO(data), inline=True)  # as it is, so the quality stays
        across, down = image.get_px_size()
        first = first or (across * PIXEL, down * PIXEL)
        width, height = first[0], first[0] * down / across  # all pages are equally wide, whatever the pictures are
        if abs(height / first[1] - 1) < 0.02:
            height = first[1]
        image.set_matrix(pdfium.PdfMatrix().scale(width, height))
        page = document.new_page(width, height)
        page.insert_obj(image)
        page.gen_content()
    document.save(target)


def main() -> None:
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    name, *paths = sys.argv[1:]
    try:
        print(json.dumps({"look": look, "draw": draw, "clean": clean, "bind": bind}[name](*paths)))
    except (pdfium.PdfiumError, ImageCms.PyCMSError, MemoryError, OSError, ValueError) as error:
        raise SystemExit("this PDF is damaged or too large") from error


if __name__ == "__main__":
    main()
