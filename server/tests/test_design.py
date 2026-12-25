"""The picture editor: what the server keeps of a design, how the texts get onto the picture, and the whole way through the interface.

The drawing happens in the browser, so its rules are measured there: a spy looks at the canvas before and after each text is drawn.
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn
from playwright.async_api import async_playwright, expect

from castwerk import app as app_module
from castwerk.app import COOKIE, create_app

WEB = Path(__file__).parents[2] / "web"
HEADER = {"X-Castwerk": "1"}
DESIGN = {"version": 1, "template": "news", "texts": {"headline": "Grüße 🎉"}}


# ---------------------------------------------------------------- the server


@pytest.fixture
async def client(config):
    config.web_dir.mkdir(exist_ok=True)
    app = create_app(config)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://castwerk.local", headers=HEADER) as client:
        app.state.db.set_setting("password", app_module.hash_password("correct horse battery"))
        client.cookies.set(COOKIE, app_module.Sessions(app.state.db).create())
        client.app = app
        yield client


async def add(client, path: Path) -> int:
    reply = await client.post("/api/media", params={"name": path.name}, content=path.read_bytes())
    assert reply.status_code == 200, reply.text
    assert reply.json()["design"] == ""
    return reply.json()["id"]


async def test_a_design_is_kept_with_its_picture(client, samples):
    picture, other = await add(client, samples / "square.png"), await add(client, samples / "wide.jpg")
    events = client.app.state.publisher.bus.subscribe()
    reply = await client.put(f"/api/media/{picture}/design", json=DESIGN)
    assert reply.status_code == 200 and json.loads(reply.json()["design"]) == DESIGN and "file" not in reply.json()
    assert events.get_nowait()["kind"] == "media"  # so that other windows show the button
    shown = {item["id"]: item["design"] for item in (await client.get("/api/media")).json()}
    assert json.loads(shown[picture]) == DESIGN and shown[other] == ""


@pytest.mark.parametrize(("sent", "status"), [
    ("[]", 422), ("7", 422), ('"version"', 422), ("{}", 422), ('{"version":"1"}', 422), ('{"version":true}', 422), ('{"version":1.5}', 422), ('{"version":0}', 422),
    ('{"version":1,"a":NaN}', 422), (r'{"version":1,"a":"\ud83c"}', 422), ("{", 422),
    (json.dumps({"version": 1, "a": "ü" * 9988 + "a"}, ensure_ascii=False), 200),  # 20,000 bytes
    (json.dumps({"version": 1, "a": "ü" * 9988 + "aa"}, ensure_ascii=False), 413),
])
async def test_only_a_design_is_kept(client, samples, sent, status):
    picture = await add(client, samples / "square.png")
    reply = await client.put(f"/api/media/{picture}/design", content=sent.encode(), headers={"Content-Type": "application/json"})
    assert reply.status_code == status, reply.text
    [item] = (await client.get("/api/media")).json()
    assert bool(item["design"]) == (status == 200)


async def test_only_pictures_have_a_design(client, samples):
    video = await add(client, samples / "wide.mp4")
    assert (await client.put(f"/api/media/{video}/design", json=DESIGN)).status_code == 409
    assert (await client.put("/api/media/99/design", json=DESIGN)).status_code == 404


# ---------------------------------------------------------------- the drawing

ENTRY = """
import '@fontsource-variable/bricolage-grotesque'
import '@fontsource-variable/schibsted-grotesk'
import * as color from '{src}/design/color'
import * as draw from '{src}/design/draw'
import * as model from '{src}/design/model'
import * as photo from '{src}/design/photo'
import * as type from '{src}/design/type'
Object.assign(window, {{ ...color, ...draw, ...model, ...photo, ...type }})
"""
# The test has its own idea of contrast, and looks at the pixels that the letters cover.
SPY = """
window.light = (r, g, b) => {
  const [x, y, z] = [r, g, b].map((v) => (v /= 255) <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
  return 0.2126 * x + 0.7152 * y + 0.0722 * z
}
window.between = (a, b) => (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)
const channels = (hex) => [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16))
window.ratio = (a, b) => between(light(...channels(a)), light(...channels(b)))
const { fillText, clearRect } = CanvasRenderingContext2D.prototype
let texts = []
CanvasRenderingContext2D.prototype.clearRect = function (...args) { texts = []; return clearRect.apply(this, args) } // a photo is drawn over the first try
CanvasRenderingContext2D.prototype.fillText = function (text, x, y) {
  const m = this.measureText(text), t = this.getTransform()
  const corners = [-m.actualBoundingBoxLeft, m.actualBoundingBoxRight].flatMap((dx) => [-m.actualBoundingBoxAscent, m.actualBoundingBoxDescent]
    .map((dy) => t.transformPoint(new DOMPoint(x + dx, y + dy))))
  const [xs, ys] = [corners.map((p) => p.x), corners.map((p) => p.y)]
  const box = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]
  const area = [Math.floor(box[0]), Math.floor(box[1]), Math.max(1, Math.ceil(box[2] - box[0]) + 1), Math.max(1, Math.ceil(box[3] - box[1]) + 1)]
  const before = this.getImageData(...area).data
  fillText.call(this, text, x, y)
  const alone = Object.assign(document.createElement('canvas'), { width: area[2], height: area[3] }).getContext('2d', { willReadFrequently: true })
  alone.setTransform(new DOMMatrix([1, 0, 0, 1, -area[0], -area[1]]).multiply(t))
  Object.assign(alone, { font: this.font, letterSpacing: this.letterSpacing, fillStyle: this.fillStyle })
  fillText.call(alone, text, x, y)
  const after = alone.getImageData(0, 0, area[2], area[3]).data
  const ink = channels(this.fillStyle), own = light(...ink)
  const [grounds, worst] = [new Map(), []]
  let hidden = 0 // letters on their own colour
  for (let i = 0; i < after.length; i += 4) {
    if (after[i] !== ink[0] || after[i + 1] !== ink[1] || after[i + 2] !== ink[2] || after[i + 3] < 255) continue
    if (before[i] === ink[0] && before[i + 1] === ink[1] && before[i + 2] === ink[2]) { hidden++; continue }
    const key = (before[i] << 16) | (before[i + 1] << 8) | before[i + 2]
    grounds.set(key, (grounds.get(key) ?? 0) + 1)
  }
  let count = 0
  for (const [key, n] of grounds) { const c = between(own, light(key >> 16, (key >> 8) & 255, key & 255)); worst.push([c, n]); count += n }
  worst.sort((a, b) => a[0] - b[0])
  let seen = 0
  const usual = worst.find(([, n]) => (seen += n) > count * 0.01)?.[0] ?? 99
  const size = parseFloat(this.font.match(/([\\d.]+)px/)[1])
  texts.push({ text, box, size, grounds: grounds.size, contrast: worst[0]?.[0] ?? 99, usual, hidden: hidden / (hidden + count || 1) })
}
window.paint = async (change, photo = null) => {
  const usual = fresh({ name: 'Kanal', color: '#ff6a3d' }, 'UTC')
  const design = { ...usual, ...change, texts: { ...usual.texts, ...change.texts }, picture: photo ? 1 : 0 }
  const size = SIZES[design.format], canvas = Object.assign(document.createElement('canvas'), size)
  await loadFonts(wordsOf(design))
  texts = []
  const long = draw(canvas.getContext('2d', { willReadFrequently: true }), design, size, photo && window[photo]())
  return { texts, long: [...long], canvas, design }
}
window.show = async (...args) => { const { texts, long } = await paint(...args); return { texts, long } }
const plate = (paint) => () => {
  const canvas = Object.assign(document.createElement('canvas'), { width: 1600, height: 1000 })
  paint((color, x = 0, y = 0, w = 1600, h = 1000) => { const ctx = canvas.getContext('2d'); ctx.fillStyle = color; ctx.fillRect(x, y, w, h) })
  return canvas
}
window.white = plate((fill) => fill('#fff'))
window.black = plate((fill) => fill('#000'))
window.dim = plate((fill) => fill('#445'))
window.checks = plate((fill) => { for (let x = 0; x < 40; x++) for (let y = 0; y < 25; y++) fill(['#fff', '#000', '#e33', '#3af'][(x + y) % 4], x * 40, y * 40, 40, 40) })
"""


def build(tmp: Path, script: str) -> None:
    if not (WEB / "node_modules/vite").is_dir() or not shutil.which("node"):
        pytest.skip("this needs the packages of the web interface, run: cd web && npm ci")
    done = subprocess.run(["node", "--input-type=module", "-e", script, str(tmp)], cwd=WEB, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.fixture(scope="session")
def pieces(tmp_path_factory) -> Path:
    """The drawing code on its own, with the fonts in it."""
    tmp = tmp_path_factory.mktemp("design")
    (WEB / "node_modules/.cache").mkdir(exist_ok=True)
    entry = WEB / f"node_modules/.cache/test-design-{os.getpid()}.ts"  # next to the fonts, or their names mean nothing
    entry.write_text(ENTRY.format(src=(WEB / "src").as_posix()))
    try:
        build(tmp, f"""
            const {{ build }} = await import('vite')
            await build({{ configFile: false, logLevel: 'error', publicDir: false, build: {{ target: 'es2022', outDir: process.argv[1], emptyOutDir: true,
              lib: {{ entry: {json.dumps(str(entry))}, formats: ['iife'], name: 'x', fileName: () => 'd.js', cssFileName: 'd' }} }} }})""")
    finally:
        entry.unlink()
    return tmp


@asynccontextmanager
async def chromium(**options):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=os.environ.get("CASTWERK_TEST_CHROMIUM") or None)
        try:
            context = await browser.new_context(**options)
            context.set_default_timeout(10_000)
            yield context
        finally:
            await browser.close()


@pytest.fixture
async def page(pieces):
    async with chromium(locale="de-DE") as context:
        page = await context.new_page()
        await page.set_content("<!DOCTYPE html><html lang=en></html>")
        await page.add_style_tag(path=pieces / "d.css")
        await page.add_script_tag(path=pieces / "d.js")
        await page.evaluate(f"() => {{ {SPY} }}")
        yield page


LOOKS = ["broadcast", "poster", "bold", "testcard", "ticket", "magazine"]
TEMPLATES = ["plan", "live", "news", "caption"]
SIZES = {"story": (1080, 1920), "portrait": (1080, 1350), "square": (1080, 1080), "wide": (1920, 1080)}
DAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
GAMES = ["Hollow Knight: Silksong", "", "Weihnachtsspezialprogramm mit Überraschungsgästen", "Just Chatting & Kaffee ☕", "Elden Ring 🎮", "Community-Turnier", "Zelda"]
FULL = {
    "rows": [{"day": day, "time": "20:00" if game else "", "what": game} for day, game in zip(DAYS, GAMES, strict=True)],
    "texts": {
        "heading": "Sendeplan", "line": "4. – 10. Januar", "title": "Wir bauen den größten Turm der Welt", "game": "Minecraft", "channel": "twitch.tv/crypto90",
        "headline": "Der Shop ist endlich offen!",
        "text": "Ab heute gibt es Shirts, Tassen und Sticker, gedruckt in Österreich. Die ersten 50 Bestellungen bekommen eine Überraschung dazu 🎁",
        "small": "Link in der Bio", "caption": "Endlich fertig: mein neues Setup!",
    },
}
LONG = {
    "rows": [{"day": "Donnerstag", "time": "ab 20 Uhr", "what": "Weihnachtsspezialprogramm mit Überraschungsgästen, Verlosung und Übertragungswagen"}] * 7,
    "texts": {name: "Weihnachtsspezialprogramm: Überraschungsgäste, Ägyptenreise, Glühweinverkostung. " * 8 for name in FULL["texts"]},
}
FEW = {
    "rows": [{"day": "", "time": "", "what": "Zelda"}, {"day": "Sa", "time": "", "what": ""}, *[{"day": "", "time": "", "what": ""}] * 5], "daysOff": False,
    "texts": {**dict.fromkeys(FULL["texts"], ""), "heading": "Plan", "channel": "Ä", "headline": "Ü", "caption": "gÖj"},
}
COLORS = ["#ff6a3d", "#ffffff", "#000000", "#ffe600", "#1b36d1", "#777777", "#00c26e"]


def bare(text: str) -> str:
    """Without what may change when a text is set: capitals, spaces and the hyphens of divided words."""
    return re.sub(r"[\s-]", "", text.replace("ß", "ss")).lower()


@pytest.mark.parametrize("look", LOOKS)
async def test_every_text_can_be_read(page, look):
    """In every template and format, with short and long texts and difficult colours."""
    number = 0
    for template in TEMPLATES:
        for form, (width, height) in SIZES.items():
            for content in (FULL, LONG, FEW):
                number += 1
                more = {"color": COLORS[number % 7], "place": ["top", "middle", "bottom"][number % 3]}
                shown = await page.evaluate("(design) => show(design)", {**content, "look": look, "template": template, "format": form, **more})
                texts, where = shown["texts"], f"{look} {template} {form} {number}"
                assert texts, where
                top, bottom = (0.14 * height, 0.8 * height) if form == "story" else (20, height - 20)
                for text in texts:
                    left, up, right, down = text["box"]
                    assert left >= 20 and right <= width - 20 and up >= top and down <= bottom, (where, text)
                    assert text["size"] >= (36 if form == "wide" else 30), (where, text)
                    assert text["contrast"] >= 4.5, (where, text)
                    assert not text["hidden"], (where, text)  # no letter touches another one, such as an “Ü” below a “g”
                    assert text["grounds"] <= 1, (where, text)  # a text that leaves its field would stand on two colours
                if content is not LONG:
                    assert shown["long"] == [], where


@pytest.mark.parametrize("look", LOOKS)
async def test_every_text_can_be_read_on_a_photo(page, look):
    for photo in ("white", "black", "checks"):
        for template in ("plan", "live", "news", "caption"):
            shown = await page.evaluate("([design, photo]) => show(design, photo)", [{**FULL, "look": look, "template": template, "color": "#ff6a3d"}, photo])
            assert shown["texts"]
            for text in shown["texts"]:
                assert text["usual"] >= 4.5, (look, photo, template, text)


async def test_a_photo_is_only_covered_as_far_as_needed(page):
    """A dark photo needs less darkening than a bright one."""
    left = """async (photo) => {
        const { canvas } = await paint({ look: 'magazine', template: 'news', texts: { headline: 'Hallo', text: '', small: '' } }, photo)
        return Math.max(...canvas.getContext('2d').getImageData(100, 900, 60, 60).data.filter((_, i) => i % 4 < 3))
    }"""
    assert await page.evaluate(left, "dim") > 0x44 * 0.8  # nearly as it was
    assert 40 < await page.evaluate(left, "white") < 130


async def test_colours_follow_from_the_main_one(page):
    """legible() changes a colour only when it has to, and always finds one."""
    found = await page.evaluate("""() => {
        const steps = ['00', '55', 'aa', 'ff'], all = steps.flatMap((r) => steps.flatMap((g) => steps.map((b) => `#${r}${g}${b}`)))
        const bad = []
        for (const ground of all) for (const ink of all) {
          const color = legible(ink, ground)
          if (ratio(color, ground) < 4.5 || (ratio(ink, ground) >= 4.5 && color !== ink)) bad.push([ground, ink, color])
        }
        return bad.slice(0, 5)
    }""")
    assert found == []


@pytest.mark.parametrize("look", LOOKS)
async def test_a_long_text_gets_smaller_then_wraps_then_is_cut(page, look):
    async def lines(**texts):
        shown = await page.evaluate("(design) => show(design)", {**FULL, "look": look, "template": "news", "texts": {"headline": "", "text": "", "small": "", **texts}})
        return shown["texts"], shown["long"]

    [short], _ = await lines(headline="Pause")
    [word], cut = await lines(headline="Weihnachtsspezialprogramm")
    assert word["size"] < short["size"] and bare(word["text"]) == "weihnachtsspezialprogramm" and not cut  # smaller, and in one piece
    several, cut = await lines(headline="Weihnachtsspezialprogramm mit Überraschungsgästen und Verlosung")
    assert len(several) > 1 and not cut and not any(line["text"].endswith("-") for line in several)
    divided, cut = await lines(headline="Weihnachtsspezialprogrammüberraschungsgästeverlosungsteilnehmer")
    assert len(divided) > 1 and not cut and bare("".join(line["text"] for line in divided)) == "weihnachtsspezialprogrammüberraschungsgästeverlosungsteilnehmer"
    assert all(line["text"].endswith("-") for line in divided[:-1]) and len(divided[-1]["text"]) > 2
    many, cut = await lines(headline="Weihnachtsspezialprogramm und mehr. " * 12)
    assert cut == ["headline"] and many[-1]["text"].endswith("…") and not any("…" in line["text"] for line in many[:-1])


async def test_nothing_of_a_text_is_lost(page):
    for look in LOOKS:
        for template, names in {"live": ["title", "game", "channel"], "news": ["headline", "text", "small"], "caption": ["caption"], "plan": ["heading", "line"]}.items():
            shown = await page.evaluate("(design) => show(design)", {**FULL, "look": look, "template": template})
            everything = bare("".join(line["text"] for line in shown["texts"]))
            for name in names:
                assert bare(FULL["texts"][name]) in everything, (look, name)


@pytest.mark.parametrize("look", LOOKS)
async def test_the_rows_of_a_plan(page, look):
    async def rows(**change):
        shown = await page.evaluate("(design) => show(design)", {**FULL, "look": look, "template": "plan", "texts": {"heading": "", "line": ""}, **change})
        return shown["texts"], shown["long"]

    texts, _ = await rows(daysOff=True)
    found = sorted((round(text["box"][1] + text["box"][3]) // 2, text["text"].lower()) for text in texts)
    words = [text for _, text in found]
    assert [word for word in words if word in map(str.lower, DAYS)] == [day.lower() for day in DAYS]  # all seven, in their order
    assert words.count("20:00") == 6 and words.count("–") == 1
    heights = {text["size"] for text in texts if text["text"] == "20:00"}
    assert len(heights) == 1

    texts, _ = await rows(daysOff=False)
    assert "di" not in [text["text"].lower() for text in texts] and "–" not in [text["text"] for text in texts]
    texts, _ = await rows(daysOff=True, rows=[{"day": "", "time": "", "what": ""}] * 7)
    assert texts == []
    _, long = await rows(rows=[*FULL["rows"][:6], {"day": "So", "time": "", "what": "Weihnachtsspezialprogramm " * 6}])
    assert long == ["row6"]  # the form marks this row


async def test_emoji(page):
    family = "👨‍👩‍👧‍👦"
    shown = await page.evaluate("(design) => show(design)", {"look": "poster", "template": "news", "texts": {"headline": family * 25, "text": "", "small": ""}})
    lines = [line["text"] for line in shown["texts"]]
    assert len(lines) > 1 and all(set(line.replace(family, "")) <= {"…"} and family in line for line in lines), lines  # never cut in half
    colors = await page.evaluate("""async () => {
        const { canvas } = await paint({ look: 'poster', template: 'news', color: '#888888', texts: { headline: '🎮🎉🍕', text: '', small: '' } })
        const { data } = canvas.getContext('2d').getImageData(84, 340, 900, 400)
        let strong = 0
        for (let i = 0; i < data.length; i += 4) if (Math.max(data[i], data[i + 1], data[i + 2]) - Math.min(data[i], data[i + 1], data[i + 2]) > 80) strong++
        return strong
    }""")
    assert colors > 2000  # on a grey picture only the emoji have colours


async def test_chinese_lines_may_end_anywhere(page):
    texts = {"headline": "今夜八時から新しいゲームを配信します。みんな来てね。", "text": "", "small": ""}
    shown = await page.evaluate("(design) => show(design)", {"look": "poster", "template": "news", "texts": texts})
    assert len(shown["texts"]) > 1 and not any(re.search("-$|^。", line["text"]) for line in shown["texts"])
    assert shown["texts"][0]["size"] > 100  # a text without spaces is not one endless word that has to be made small


async def test_the_preview_is_the_finished_picture(page):
    """The same pixels, PNG for flat colours and JPEG for a photo, in full size."""
    for photo, kind in ((None, "image/png"), ("checks", "image/jpeg")):
        found = await page.evaluate("""async ([content, photo]) => {
            const { canvas, design } = await paint({ ...content, look: 'broadcast', format: 'portrait' }, photo)
            const file = await finish(design, photo && window[photo](), 'x')
            const again = Object.assign(document.createElement('canvas'), { width: canvas.width, height: canvas.height }), ctx = again.getContext('2d')
            const image = await createImageBitmap(file)
            ctx.drawImage(image, 0, 0)
            const [a, b] = [canvas, again].map((one) => one.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data)
            let most = 0, sum = 0
            for (let i = 0; i < a.length; i++) { const d = Math.abs(a[i] - b[i]); sum += d; if (d > most) most = d }
            return { type: file.type, size: [image.width, image.height], most, mean: sum / a.length }
        }""", [FULL, photo])
        assert found["type"] == kind and found["size"] == [1080, 1350]
        assert found["most"] == 0 if photo is None else found["mean"] < 1.5


async def test_letters_are_loaded_before_drawing(page):
    """The fonts come in parts. Without waiting, a canvas would take another font for the first picture."""
    assert not await page.evaluate("() => document.fonts.check('700 40px \"Bricolage Grotesque Variable\"', 'ő')")
    await page.evaluate("() => show({ template: 'news', texts: { headline: 'Győr' } })")
    for font in ("Bricolage Grotesque Variable", "Schibsted Grotesk Variable"):
        assert await page.evaluate("(font) => document.fonts.check(`700 40px \"${font}\"`, 'Aő')", font)


async def test_stored_designs_are_read_with_care(page):
    read = "(stored) => read(stored, fresh({ name: 'Kanal', color: '#123456' }, 'UTC'))"
    for useless in ("", "{", "[]", "7", '{"template":"live"}', '{"version":2,"template":"live"}'):
        assert await page.evaluate(read, useless) is None, useless
    odd = {
        "version": 1, "template": "constructor", "format": "wide", "look": 5, "color": "red", "picture": -1, "shift": 900, "place": "left", "week": "x",
        "rows": [{"day": 5, "what": "a" * 500}, "x"], "texts": {"heading": ["x"], "text": "b" * 5000},
    }
    usual = {"template": "plan", "format": "wide", "look": "broadcast", "color": "#123456", "picture": 0, "shift": 50, "place": "bottom"}
    design = await page.evaluate(read, json.dumps(odd))
    assert {name: design[name] for name in usual} == usual
    assert len(design["rows"]) == 7 and design["rows"][0]["day"] == "" and len(design["rows"][0]["what"]) == 160 and design["rows"][1]["day"] == "Tue"
    assert design["texts"]["heading"] == "" and len(design["texts"]["text"]) == 700
    # The largest design a form can make fits into what the server takes, also when every letter needs three bytes.
    largest = """() => {
        const design = fresh(undefined, 'UTC')
        design.rows = design.rows.map(() => ({ day: '語'.repeat(CELLS.day), time: '語'.repeat(CELLS.time), what: '語'.repeat(CELLS.what) }))
        for (const name in TEXTS) design.texts[name] = '語'.repeat(TEXTS[name])
        return JSON.stringify(design)
    }"""
    assert len((await page.evaluate(largest)).encode()) < 20_000


@pytest.mark.parametrize(("change", "name"), [
    ({}, "Stream plan 2027-01-04"),  # the Monday of the week it is for
    ({"week": "2026-12-21"}, "Stream plan 2026-12-31"),  # an old plan that was changed without a new week
    ({"format": "square"}, "Stream plan 2027-01-04 square"),
    ({"template": "live"}, "Live now 2026-12-31"),
])
async def test_file_names(page, change, name):
    for photo, ending in ((False, "png"), (True, "jpg")):
        found = await page.evaluate("([change, photo]) => fileName({ ...fresh(undefined, 'UTC'), week: '2027-01-04', ...change }, '2026-12-31', photo)", [change, photo])
        assert found == f"{name}.{ending}"


# ---------------------------------------------------------------- the interface


@pytest.fixture(scope="session")
def interface(tmp_path_factory) -> Path:
    tmp = tmp_path_factory.mktemp("interface")
    build(tmp, "const { build } = await import('vite')\nawait build({ logLevel: 'error', build: { outDir: process.argv[1], emptyOutDir: true } })")
    return tmp


@asynccontextmanager
async def opened(config, interface, **options):
    """The real server with the real interface, somebody is signed in."""
    config.web_dir = interface
    app = create_app(config)
    app.state.db.set_setting("password", app_module.hash_password("correct horse battery"))
    app.state.db.update("brands", 1, name="crypto90", color="#7C3AED")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    base = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    try:
        async with chromium(base_url=base, locale="en-GB", **options) as context:
            await context.add_cookies([{"name": COOKIE, "value": app_module.Sessions(app.state.db).create(), "url": base}])
            page = await context.new_page()
            page.errors = []
            page.on("pageerror", lambda error: page.errors.append(str(error)))
            page.db = app.state.db
            page.files = lambda: app.state.db.all("SELECT * FROM media ORDER BY id")
            yield page
            assert page.errors == []
    finally:
        server.should_exit = True
        await task


def words(page):
    return page.get_by_label("Heading"), page.get_by_label("What you play in row 1")


async def save(page) -> None:
    await page.get_by_role("button", name="Save the picture").click()
    await expect(page.get_by_role("dialog", name="Saved in your media")).to_be_visible()


async def test_from_the_plan_to_the_post_and_to_the_next_week(config, interface):
    async with opened(config, interface) as page:
        page.db.insert("accounts", brand_id=1, platform="instagram", label="Insta", created_at="2026-01-01T00:00:00Z", status="connected")
        await page.goto("/#/media")
        await page.get_by_role("button", name="Make a picture").click()
        heading, first = words(page)
        assert await page.get_by_label("Main colour").input_value() == "#7c3aed"  # that of the brand
        await heading.fill("Sendeplan")
        await first.fill("Zelda")

        # A wrong click loses nothing.
        await page.get_by_role("link", name="Planner").click()
        await expect(heading).to_have_count(0)
        await page.goto("/#/design")
        await expect(first).to_have_value("Zelda")
        await page.reload()
        await expect(first).to_have_value("Zelda")

        await save(page)
        [item] = page.files()
        assert re.fullmatch(r"Stream plan \d{4}-\d\d-\d\d\.png", item["name"]) and (item["width"], item["height"]) == (1080, 1920)
        assert json.loads(item["design"])["rows"][0]["what"] == "Zelda"

        # Another format keeps the texts.
        await page.get_by_role("button", name="Save another format").click()
        await expect(page.get_by_role("button", name="Portrait 4:5")).to_be_focused()
        await expect(first).to_have_value("Zelda")
        await save(page)
        assert [(item["width"], item["height"]) for item in page.files()] == [(1080, 1920), (1080, 1350)]
        assert page.files()[1]["name"].endswith(" portrait.png")

        await page.get_by_role("button", name="Use in a new post").click()
        await expect(page.locator(".tile img")).to_have_attribute("src", "/api/media/2/thumb")
        await page.get_by_role("button", name="Make a picture").click()  # the way from the composer to the editor
        await expect(first).to_have_value("")  # what was saved is not offered as unsaved

        # Next week: open it again, change one row, and the first file stays as it is.
        await page.goto("/#/media")
        await page.locator(".tile").last.click()
        await page.get_by_role("button", name="Change the picture").click()
        await expect(heading).to_have_value("Sendeplan")
        await expect(first).to_have_value("Zelda")
        before = page.files()[0]
        await first.fill("Mario Kart")
        await page.get_by_role("button", name="Next week").click()
        await save(page)
        assert page.files()[0] == before and len(page.files()) == 3
        old, design = json.loads(before["design"]), json.loads(page.files()[2]["design"])
        assert design["rows"][0]["what"] == "Mario Kart" and design["texts"]["heading"] == "Sendeplan" and design["texts"]["line"] != old["texts"]["line"]


async def test_a_photo_and_what_happens_when_it_is_deleted(config, interface, samples):
    async with opened(config, interface) as page:
        await page.goto("/#/media")
        await page.locator(".drop input[type=file]").set_input_files(samples / "wide.jpg")
        await page.locator(".tile").click()
        await page.get_by_role("button", name="Put text on it").click()
        await expect(page.get_by_role("button", name="Picture with caption")).to_have_attribute("aria-pressed", "true")
        await page.get_by_label("Text", exact=True).fill("Hallo")
        await expect(page.get_by_label("Part of the picture that is shown")).to_be_visible()
        await save(page)
        made = page.files()[1]
        assert made["mime"] == "image/jpeg" and made["name"].endswith(".jpg") and json.loads(made["design"])["picture"] == 1

        await page.evaluate("() => fetch('/api/media/1', { method: 'DELETE', headers: { 'X-Castwerk': '1' } })")
        await page.goto("/#/design/2")
        await expect(page.get_by_text("The picture in the background was deleted.")).to_be_visible()
        await expect(page.get_by_label("Text", exact=True)).to_have_value("Hallo")
        await save(page)
        assert page.files()[-1]["mime"] == "image/png" and json.loads(page.files()[-1]["design"])["picture"] == 0


async def test_a_lost_answer_does_not_store_the_picture_twice(config, interface):
    async with opened(config, interface) as page:
        await page.goto("/#/design")
        await page.route("**/design", lambda route: route.abort())
        await page.get_by_role("button", name="Save the picture").click()
        await expect(page.locator(".toast.bad")).to_be_visible()
        assert len(page.files()) == 1
        await page.unroute("**/design")
        await save(page)
        assert len(page.files()) == 1 and page.files()[0]["design"]


async def test_too_long_texts_are_marked_in_the_form(config, interface):
    async with opened(config, interface) as page:
        await page.goto("/#/design")
        row = page.get_by_label("What you play in row 3")
        await row.fill("Weihnachtsspezialprogramm mit Überraschungsgästen, Verlosung, Glühwein, Übertragungswagen und noch viel mehr")
        await expect(row).to_have_attribute("aria-invalid", "true")
        await expect(page.get_by_text("This is too long.")).to_be_visible()
        await row.fill("Zelda")
        await expect(page.get_by_text("This is too long.")).to_have_count(0)


async def test_the_editor_on_a_phone(config, interface):
    """The preview stays in sight while somebody types, nothing is wider than the screen, and every field says what it is for."""
    async with opened(config, interface, viewport={"width": 390, "height": 844}, has_touch=True) as page:
        await page.goto("/#/design")
        for template in ("Live now", "Announcement", "Picture with caption", "Stream plan"):
            await page.get_by_role("button", name=template).click()
            for form in ("Story 9:16", "Portrait 4:5", "Square 1:1", "Wide 16:9"):
                await page.get_by_role("button", name=form).click()
                assert await page.evaluate("() => document.documentElement.scrollWidth") == 390, (template, form)
            nameless = await page.evaluate("""() => [...document.querySelectorAll('main input, main textarea, main button')]
                .filter((e) => !e.labels?.length && !e.ariaLabel && !e.textContent.trim() && !e.querySelector('[role=img][aria-label]')).length""")
            assert nameless == 0, template
        await page.get_by_role("button", name="Story 9:16").click()
        await page.get_by_label("What you play in row 7").focus()
        preview, field = await page.locator("button.show canvas").bounding_box(), await page.get_by_label("What you play in row 7").bounding_box()
        assert 0 <= preview["y"] and preview["y"] + preview["height"] < field["y"] and preview["height"] < 844 * 0.3
        assert field["y"] + field["height"] < 844
