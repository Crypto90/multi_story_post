import { contrast, legible, lightness, tone } from './color'
import { shownRows, type LookName, type Part, type Template } from './model'
import type { Box, Item, Piled, Stage } from './stage'
import { setAll, setOne, type Face, type Setting } from './type'

type Look = { ground: (main: string, photo: boolean) => string } & Record<Template, (stage: Stage) => void>

const HEAVY: Face = { font: 'display', weight: 800, leading: 0.95, track: -0.025 }
const LOUD: Face = { ...HEAVY, caps: true, leading: 0.88, track: -0.015 }
const FINE: Face = { font: 'display', weight: 300, leading: 1, track: -0.03 }
const STRONG: Face = { font: 'text', weight: 750, leading: 1.1, track: -0.01 }
const PLAIN: Face = { font: 'text', weight: 500, leading: 1.28 }
const LABEL: Face = { font: 'text', weight: 700, leading: 1.15, track: 0.07, caps: true }

const WHITE = '#ffffff'
/** The better one of a dark and a light text colour. */
const onto = (ground: string, dark: string, light = WHITE) => legible(contrast(light, ground) >= contrast(dark, ground) || contrast(light, ground) >= 4.5 ? light : dark, ground)
/** A shape has to stand out from its ground, also when somebody chooses black or white. */
const between = (main: string, low: number, high: number) => { const light = lightness(main); return light < low || light > high ? tone(main, Math.min(high, Math.max(low, light))) : main }
const inside = ({ x, y, w, h }: Box, side: number, above = 0): Box => ({ x: x + side, y: y + above, w: w - 2 * side, h: h - 2 * above })
const strip = (box: Box, from: number, h: number): Box => ({ ...box, y: box.y + from, h })

/** Sizes below which nobody can read a text on a phone. A wide picture is shown smaller there. */
const small = (s: Stage, size: number) => (s.wide ? size * 1.2 : size)

function areas(s: Stage, share: number, gap: number, left = 0.36): [Box, Box] {
  const { x, y, w, h } = s.safe
  if (s.wide) return [{ x, y, w: w * left, h }, { x: x + w * (left + 0.05), y, w: w * (0.95 - left), h }]
  return [{ x, y, w, h: h * share }, { x, y: y + h * share + gap, w, h: h * (1 - share) - gap }]
}

// ---------------------------------------------------------------- pieces

const item = (s: Stage, part: Part & keyof Stage['design']['texts'], face: Face, ink: string, max: number, min: number, lines: number, more: Partial<Piled> = {}): Piled => ({
  part, text: s.design.texts[part], face, ink, wish: { max, min: small(s, min), lines, balance: true }, ...more,
})

type Cells = { part: Part; day: Setting; time: Setting; what: Setting; dayWidth: number; timeWidth: number; index: number }
type List = { gap: number; most: number; faces: { day: Face; time: Face; what: Face }; size?: number; room: number; paint: (box: Box, cells: Cells) => void; at?: 'top' | 'middle' | 'bottom' }

/** The rows of a plan. All days, all times and all games have one size each, and stand below each other. `room` is what a row needs besides its texts. */
function list(s: Stage, area: Box, { gap, most, faces, size = 0.5, room, paint, at = 'top' }: List) {
  const rows = shownRows(s.design)
  if (!rows.length) return
  const h = Math.min(most, (area.h - gap * (rows.length - 1)) / rows.length)
  const free = area.h - rows.length * (h + gap) + gap
  const top = area.y + (at === 'top' ? 0 : at === 'middle' ? free / 2 : free)
  const w = area.w - room
  const min = small(s, 30)
  const wish = { max: Math.min(84, h * size), min, lines: 2, alone: Math.max(min, h * size * 0.62) }
  const side = { ...wish, max: wish.max * 0.86, alone: min } // what is played matters most
  const widest = (settings: Setting[]) => Math.max(...settings.map((setting) => setting.width))
  const day = setAll(s.ctx, rows.map(({ row }) => row.day), faces.day, side, w * 0.27, h * 0.88)
  const time = setAll(s.ctx, rows.map(({ row }) => row.time), faces.time, side, w * 0.22, h * 0.88)
  const [dayWidth, timeWidth] = [widest(day), widest(time)]
  const left = w - dayWidth - timeWidth
  // A single long title must not make all the others small, so the titles that need two lines share a size of their own.
  const long = rows.map(({ row }) => setOne(s.ctx, row.what, faces.what, { ...wish, max: wish.alone }, left, h * 0.88).lines.length > 1)
  const groups = [false, true].map((group) => setAll(s.ctx, rows.map(({ row }, i) => (long[i] === group ? row.what : '')), faces.what, group ? { ...wish, alone: undefined } : wish, left, h * 0.88))
  const what = rows.map((_, i) => groups[Number(long[i])][i])
  rows.forEach(({ index }, i) => paint({ x: area.x, y: top + i * (h + gap), w: area.w, h }, { part: `row${index}`, day: day[i], time: time[i], what: what[i], dayWidth, timeWidth, index: i }))
}

type Band = { face: Face; ink: string; on: string; max: number; side: number; above: number; align?: 'left' | 'center'; slant?: number }
/** The caption is set first, then `paint` draws a band that is as high as it needs. */
function caption(s: Stage, { face, ink, on, max, side, above, align, slant }: Band, paint: (box: Box) => void) {
  const words = item(s, 'caption', face, ink, max, 40, 7, { on, align, slant })
  if (!words.text.trim()) return
  const { x, y, w, h } = s.safe
  const setting = s.set(words, w - 2 * side, h * 0.75 - 2 * above)
  const box = { x, y, w, h: setting.height + 2 * above }
  box.y += (h - box.h) * { top: 0, middle: 0.5, bottom: 1 }[s.design.place]
  paint(box)
  s.put(words, setting, inside(box, side))
}

// ---------------------------------------------------------------- the looks

/** Graphics of a sports channel: dark, slanted, loud. */
const broadcast: Look = (() => {
  const LEAN = 0.16
  const colors = (s: Stage) => {
    const main = between(s.design.color, 0.55, 0.95)
    // On a photo a coloured text would need so much darkening that nothing is left of the photo.
    return { main, onMain: onto(main, s.ground), panel: tone(s.design.color, 0.28, 0.028), accent: s.photo ? WHITE : main }
  }
  /** A field across the whole picture that rises to the right, with two thin lines along its lower end. */
  const field = (s: Stage, from: number, to: number, color: string, rise = 60) => {
    const across = (y: number, h: number, c: string) => s.shape(c, [-9, y + rise], [s.w + 9, y - rise], [s.w + 9, y - rise + h], [-9, y + rise + h])
    across(from, to - from, color)
    across(to + 16, 12, color)
    across(to + 40, 5, color)
  }
  /** The place below the texts of a story, which the apps cover with their buttons, must not look forgotten. */
  const ending = (s: Stage) => {
    if (s.tall && !s.photo) [0, 1, 2].forEach((n) => s.shape(tone(s.design.color, 0.21 + n * 0.035, 0.025), [-9, s.h - 210 + n * 80], [s.w + 9, s.h - 330 + n * 80], [s.w + 9, s.h], [-9, s.h]))
  }
  const tag = (s: Stage, spec: Item, box: Box, color: string, at: 'left' | 'right' = 'left') => {
    if (!spec.text.trim()) return
    const setting = s.set(spec, box.w - 70, box.h * 0.8)
    const w = setting.width + 60
    const place = { x: at === 'left' ? box.x : box.x + box.w - w, y: box.y, w, h: box.h }
    s.slab(place, box.h * LEAN, color)
    s.put({ ...spec, on: color, align: 'left' }, setting, inside(place, 30 + (box.h * LEAN) / 2), 'middle')
  }
  return {
    ground: (main) => tone(main, 0.17, 0.018),
    plan(s) {
      const { main, onMain, panel } = colors(s)
      const [head, rows] = areas(s, s.tall ? 0.25 : 0.27, s.tall ? 46 : 34)
      const lineH = small(s, s.tall ? 72 : 62)
      const title = item(s, 'heading', LOUD, onMain, s.tall ? 190 : 160, 46, s.wide ? 3 : 2, { on: main, slant: LEAN })
      if (s.wide) {
        const edge = rows.x - 80
        s.shape(main, [0, 0], [edge, 0], [edge - 150, s.h], [0, s.h])
        s.shape(main, [edge + 18, 0], [edge + 32, 0], [edge - 118, s.h], [edge - 132, s.h])
        const box = { ...head, w: edge - 170 - head.x }
        s.text(title, { ...box, h: box.h - lineH - 40 }, 'bottom')
        tag(s, item(s, 'line', STRONG, WHITE, 44, 30, 1), strip(box, box.h - lineH, lineH), s.ground)
      } else {
        ending(s)
        field(s, s.photo && s.tall ? head.y - 30 : -200, head.y + head.h - lineH * 0.7, main, 34)
        s.text(title, { ...head, h: head.h - lineH - 34 }, 'middle')
        tag(s, item(s, 'line', STRONG, WHITE, 44, 30, 1), strip(head, head.h - lineH, lineH), s.ground)
      }
      list(s, rows, {
        gap: s.tall ? 14 : 11, most: 190, room: 188, at: s.wide ? 'middle' : 'top', faces: { day: { ...LOUD, track: 0 }, time: { ...STRONG, weight: 600 }, what: STRONG },
        paint(box, { part, day, time, what, dayWidth, timeWidth }) {
          const lean = box.h * LEAN
          const block = { ...box, w: dayWidth + 50 }
          s.slab({ ...box, w: box.w - lean }, lean, panel)
          if (dayWidth) s.slab(block, lean, main)
          s.put({ part, ink: onMain, on: main, align: 'center', slant: LEAN }, day, { ...block, x: block.x + lean / 2 })
          const from = box.x + (dayWidth ? block.w : 0) + lean + 24
          s.put({ part, ink: WHITE, on: panel }, what, { ...box, x: from, w: what.width })
          s.put({ part, ink: main, on: panel, align: 'right' }, time, { ...box, x: box.x + box.w - timeWidth - lean - 22, w: timeWidth })
        },
      })
    },
    live(s) {
      const { main, onMain, accent } = colors(s)
      const { x, y, w, h } = s.safe
      ending(s)
      const markH = s.wide ? h * 0.5 : h * 0.36
      const top = s.tall ? y + 40 : y
      field(s, top, top + markH, main, s.wide ? 40 : 46)
      const mark = { x, y: top, w, h: markH }
      const lamp = markH * 0.13
      const live = s.set({ part: 'title', text: 'LIVE', face: { ...LOUD, leading: 0.8 }, ink: onMain, wish: { max: 700, min: 100, lines: 1 } }, w - lamp * 3.4, markH * 0.98)
      const start = s.wide ? x : x + (w - live.width - lamp * 3.4) / 2
      s.disc(start + lamp, top + markH / 2, lamp, onMain)
      s.ring(start + lamp, top + markH / 2, lamp * 1.55, lamp * 0.16, onMain)
      s.put({ part: 'title', ink: onMain, on: main, slant: LEAN }, live, { ...mark, x: start + lamp * 3.4 })
      const tagH = small(s, 84)
      const below = { x, y: top + markH + 100, w, h: y + h - top - markH - 100 }
      tag(s, item(s, 'channel', { ...STRONG, weight: 800 }, onMain, 50, 32, 1), strip(below, below.h - tagH, tagH), main)
      s.pile([
        item(s, 'title', { ...LOUD, leading: 0.96 }, WHITE, s.wide ? 120 : 116, 46, 3, { slant: LEAN * 0.6 }),
        item(s, 'game', STRONG, accent, 56, 32, 2, { gap: 26, share: 0.3 }),
      ], { ...below, h: below.h - tagH - 40 })
    },
    news(s) {
      const { main, onMain } = colors(s)
      const { x, y, w, h } = s.safe
      const edge = s.wide ? s.w * 0.86 : s.w
      ending(s)
      if (s.wide) s.shape(main, [edge + 110, 0], [s.w, 0], [s.w, s.h], [edge - 60, s.h])
      else field(s, -200, s.tall ? s.h * 0.1 : 24, main, s.tall ? 50 : 26)
      const top = s.wide ? y : s.tall ? y + 30 : y + 60
      ;[0, 1, 2].forEach((n) => s.slab({ x: x + n * 44, y: top, w: 26, h: 56 }, 18, n ? tone(main, lightness(main) - 0.12 * n) : main))
      const tagH = small(s, 80)
      const box = { x, y: top + 100, w: s.wide ? w * 0.8 : w, h: y + h - top - 100 }
      tag(s, item(s, 'small', STRONG, onMain, 42, 30, 1), strip(box, box.h - tagH, tagH), main)
      s.pile([
        item(s, 'headline', LOUD, WHITE, s.tall ? 230 : 190, 46, 5, { slant: LEAN }),
        item(s, 'text', PLAIN, tone(main, 0.93, 0.02), 54, 34, 18, { gap: 40, share: 0.45 }),
      ], { ...box, h: box.h - tagH - 44 }, s.wide ? 'middle' : 'top')
    },
    caption(s) {
      const { main, panel } = colors(s)
      caption(s, { face: { ...LOUD, leading: 0.96 }, ink: WHITE, on: panel, max: 104, slant: LEAN * 0.6, side: 50, above: 48 }, (box) => {
        const lean = 34
        s.slab({ x: -80, y: box.y, w: box.w + box.x + 90, h: box.h }, lean, panel)
        s.slab({ x: -80, y: box.y + box.h + 12, w: (box.w + box.x) * 0.6, h: 14 }, 3, main)
        s.slab({ x: box.x - 44, y: box.y, w: 30, h: box.h }, lean, main)
      })
    },
  }
})()

/** Swiss poster: light paper, large type at the left edge, and rows of simple shapes. */
const poster: Look = (() => {
  const colors = (s: Stage) => {
    const main = between(s.design.color, 0.42, 0.82)
    const ink = tone(s.design.color, 0.22, 0.03)
    return { main, onMain: onto(main, tone(main, 0.2, 0.03)), ink, soft: tone(main, 0.88, 0.07), accent: s.photo ? ink : legible(main, s.ground) }
  }
  type Shape = (s: Stage, x: number, y: number, t: number, color: string) => void
  const quarter = (right: boolean, low: boolean): Shape => (s, x, y, t, color) => {
    s.ctx.save()
    s.ctx.beginPath()
    s.ctx.rect(x, y, t, t)
    s.ctx.clip()
    s.disc(x + (right ? t : 0), y + (low ? t : 0), t, color)
    s.ctx.restore()
  }
  const SHAPES: Shape[] = [
    quarter(false, true),
    (s, x, y, t, color) => s.disc(x + t / 2, y + t / 2, t * 0.32, color),
    (s, x, y, t, color) => [0, 2, 4].forEach((n) => s.rect(x, y + (n * t) / 6, t, t / 6 + 0.5, color)),
    quarter(true, false),
    (s, x, y, t, color) => s.shape(color, [x, y + t], [x + t, y], [x + t, y + t]),
    quarter(true, true),
  ]
  /** Tiles from one corner on, to the right or downwards. */
  const tiles = (s: Stage, x: number, y: number, t: number, count: number, start = 0, down = false) => {
    const { main, ink, soft } = colors(s)
    const pairs = [[main, ink], [soft, main], [ink, soft], [soft, ink], [main, s.photo ? soft : s.ground], [ink, main]]
    for (let n = 0; n < count; n++) {
      const [place, [below, above]] = [[x + (down ? 0 : n * t), y + (down ? n * t : 0)] as const, pairs[(n + start) % pairs.length]]
      s.rect(...place, t + 0.5, t + 0.5, below)
      SHAPES[(n + start * 3) % SHAPES.length](s, ...place, t, above)
    }
  }
  const paper = (s: Stage): Box => {
    if (s.tall) {
      tiles(s, 0, 0, 270, 4)
      if (!s.photo) tiles(s, 0, s.h - 270, 270, 4, 3)
      return strip(s.safe, 40, s.safe.h - 40)
    }
    if (s.wide) {
      tiles(s, s.w - 216, 0, 216, 5, 0, true)
      return { ...s.safe, w: s.w - 216 - 90 - s.safe.x }
    }
    const t = s.design.format === 'square' ? s.w / 8 : s.w / 6
    tiles(s, 0, 0, t, s.w / t)
    return { ...s.safe, y: t + 56, h: s.h - t - 56 - 64 }
  }
  return {
    ground: (main) => tone(main, 0.965, 0.012),
    plan(s) {
      const { ink, accent } = colors(s)
      const all = paper(s)
      const [head, rows] = s.wide ? [{ ...all, w: all.w * 0.37 }, { ...all, x: all.x + all.w * 0.43, w: all.w * 0.57 }] : [strip(all, 0, all.h * 0.23), strip(all, all.h * 0.27, all.h * 0.73)]
      s.pile([
        item(s, 'heading', HEAVY, ink, 210, 46, s.wide ? 4 : 2),
        item(s, 'line', { ...STRONG, weight: 600 }, accent, 50, 32, 2, { gap: 14, share: 0.4 }),
      ], head)
      list(s, rows, {
        gap: 0, most: 180, room: 90, size: 0.44, at: s.wide ? 'top' : 'bottom', faces: { day: { ...STRONG, weight: 850 }, time: { ...STRONG, weight: 450 }, what: { ...STRONG, weight: 700 } },
        paint(box, { part, day, time, what, dayWidth, timeWidth, index }) {
          s.rect(box.x, box.y - (index ? 0 : 6), box.w, index ? 3 : 12, ink)
          s.put({ part, ink: accent }, day, { ...box, w: dayWidth })
          s.put({ part, ink }, time, { ...box, x: box.x + dayWidth + (dayWidth ? 45 : 0), w: timeWidth })
          s.put({ part, ink }, what, { ...box, x: box.x + dayWidth + timeWidth + (dayWidth ? 45 : 0) + (timeWidth ? 45 : 0), w: what.width })
        },
      })
    },
    live(s) {
      const { main, onMain, ink, accent, soft } = colors(s)
      const all = paper(s)
      const size = s.wide ? Math.min(all.h, all.w * 0.44) : all.h * (s.tall ? 0.52 : 0.47)
      const dot = { x: all.x, y: s.wide ? all.y + (all.h - size) / 2 : all.y, w: size, h: size }
      if (!s.wide) [0, 1, 2].forEach((n) => s.rect(dot.x + size + 36 + n * 60, dot.y + size * (0.12 + n * 0.29), s.w, size * 0.18, n === 1 ? main : soft))
      s.disc(dot.x + size / 2, dot.y + size / 2, size / 2, main)
      s.text({ part: 'title', text: 'LIVE', face: { ...HEAVY, track: -0.04 }, ink: onMain, on: main, align: 'center', wish: { max: 500, min: 60, lines: 1 } }, inside(dot, size * 0.1))
      const rest = s.wide ? { ...all, x: all.x + size + 80, w: all.w - size - 80 } : strip(all, size + 44, all.h - size - 44)
      const words = [
        item(s, 'title', HEAVY, ink, 130, 46, 4),
        item(s, 'game', { ...STRONG, weight: 600 }, accent, 56, 34, 2, { gap: 22, share: 0.25 }),
        item(s, 'channel', { ...STRONG, weight: 600 }, ink, 46, 32, 2, { gap: 22, share: 0.25 }),
      ]
      s.pile(words, rest, s.wide ? 'middle' : 'top')
    },
    news(s) {
      const { ink, accent } = colors(s)
      const all = paper(s)
      s.rect(all.x, all.y, all.w, 14, ink)
      const foot = s.set(item(s, 'small', { ...STRONG, weight: 600 }, accent, 42, 30, 2), all.w, all.h * 0.12)
      const footH = s.design.texts.small.trim() ? foot.height + 34 : 0
      if (footH) {
        s.rect(all.x, all.y + all.h - footH, all.w, 3, ink)
        s.put({ part: 'small', ink: accent }, foot, strip(all, all.h - foot.height, foot.height))
      }
      s.pile([
        item(s, 'headline', HEAVY, ink, s.tall ? 230 : 180, 46, 5),
        item(s, 'text', PLAIN, ink, 52, 34, 18, { gap: 36, share: 0.45 }),
      ], strip(all, 50, all.h - 50 - footH - 30))
    },
    caption(s) {
      const { main, ink } = colors(s)
      const sheet = tone(s.design.color, 0.965, 0.012)
      if (!s.photo) paper(s)
      caption(s, { face: HEAVY, ink, on: sheet, max: 110, side: 0, above: 56 }, (box) => {
        s.rect(0, box.y, s.w, box.h, sheet)
        s.rect(0, box.y, s.w, 14, ink)
        s.rect(0, box.y + box.h, s.w, 26, main)
      })
    },
  }
})()

/** Stickers on a wall: flat colour, thick outlines, hard shadows. */
const bold: Look = (() => {
  const colors = (s: Stage) => ({ ink: tone(s.design.color, 0.17, 0.03), paper: tone(s.design.color, 0.985, 0.008), tint: tone(s.design.color, 0.91, 0.08), wall: between(s.design.color, 0.4, 0.88) })
  const card = (s: Stage, box: Box, fill: string, radius = 26, line = 7, drop = 14) => {
    const { ink } = colors(s)
    s.round({ ...box, x: box.x + drop, y: box.y + drop }, radius, ink, line)
    s.round(box, radius, fill, line, ink)
  }
  /** Dots that get smaller away from two corners. */
  const dots = (s: Stage) => {
    if (s.photo) return
    const color = tone(s.ground, lightness(s.ground) - 0.07)
    const step = 44
    for (let row = 0; row * step < s.h + step; row++) for (let x = row % 2 ? step / 2 : 0; x < s.w + step; x += step) {
      const y = row * step
      const near = Math.min(Math.hypot(s.w - x, y), Math.hypot(x, s.h - y)) / (Math.min(s.w, s.h) * 0.75)
      if (near < 1) s.disc(x, y, 19 * (1 - near) + 2, color)
    }
  }
  /** A dark label as wide as its text. */
  const label = (s: Stage, spec: Item, box: Box, at: 'left' | 'center' | 'right', turn: number) => {
    if (!spec.text.trim()) return
    const { ink, paper } = colors(s)
    const setting = s.set(spec, box.w - 60, box.h * 0.82)
    const w = setting.width + 60
    const place = { ...box, w, x: box.x + (box.w - w) * { left: 0, center: 0.5, right: 1 }[at] }
    s.turned(place, turn, () => {
      s.round(place, 14, ink)
      s.put({ ...spec, ink: paper, on: ink, align: 'center' }, setting, place)
    })
  }
  const star = (s: Stage, x: number, y: number, radius: number, fill: string) => {
    const { ink } = colors(s)
    const path = (dx: number, dy: number) => {
      s.ctx.beginPath()
      for (let n = 0; n < 40; n++) {
        const [r, angle] = [n % 2 ? radius : radius * 0.86, (n * Math.PI) / 20]
        s.ctx.lineTo(x + dx + r * Math.cos(angle), y + dy + r * Math.sin(angle))
      }
      s.ctx.closePath()
    }
    s.ctx.lineJoin = 'round'
    s.ctx.lineWidth = 8
    s.ctx.strokeStyle = s.ctx.fillStyle = ink
    path(16, 16)
    s.ctx.fill()
    s.ctx.stroke()
    path(0, 0)
    s.ctx.fillStyle = fill
    s.ctx.fill()
    s.ctx.stroke()
  }
  const block = (s: Stage, spec: Item, box: Box, side: number, above: number, fill: string, turn = 0, at: 'top' | 'middle' | 'bottom' = 'top', below = 0): Box => {
    const setting = s.set(spec, box.w - 2 * side, box.h - 2 * above - below)
    const h = setting.height + 2 * above + below
    const place = { ...box, h, y: box.y + (box.h - h) * { top: 0, middle: 0.5, bottom: 1 }[at] }
    s.turned(place, turn, () => {
      card(s, place, fill)
      s.put({ ...spec, on: fill }, setting, { ...inside(place, side), h: h - below })
    })
    return place
  }
  return {
    ground: (main) => between(main, 0.4, 0.88),
    plan(s) {
      const { ink, paper, tint } = colors(s)
      dots(s)
      const [head, rows] = areas(s, s.tall ? 0.25 : 0.24, s.tall ? 40 : 30)
      const lineH = small(s, 74)
      const heading = item(s, 'heading', { ...HEAVY, leading: 0.95 }, ink, 180, 46, s.wide ? 4 : 2, { align: 'center' })
      const box = heading.text.trim() ? block(s, heading, { ...head, x: head.x + 8, w: head.w - 22, h: head.h - lineH * 0.55 }, 40, s.tall ? 40 : 28, paper, -2, s.wide ? 'middle' : 'top', 22) : strip(head, 0, lineH)
      label(s, item(s, 'line', STRONG, paper, 44, 30, 1), { ...head, y: box.y + box.h - lineH * 0.4, h: lineH }, 'right', 1.5)
      list(s, rows, {
        gap: s.tall ? 22 : 18, most: 172, room: 160, size: 0.5, at: s.tall ? 'bottom' : 'middle', faces: { day: { ...HEAVY, track: 0 }, time: { ...STRONG, weight: 600 }, what: STRONG },
        paint(box, { part, day, time, what, dayWidth, timeWidth }) {
          const body = { ...box, w: box.w - 9 }
          card(s, body, paper, 18, 5, 9)
          const left = { ...body, w: dayWidth ? dayWidth + 48 : 0 }
          const right = { ...body, x: body.x + body.w - timeWidth - 44, w: timeWidth + 44 }
          if (dayWidth) s.round(left, [18, 0, 0, 18], ink)
          if (time.width) s.round(right, [0, 18, 18, 0], tint, 5, ink)
          s.put({ part, ink: paper, on: ink, align: 'center' }, day, left)
          s.put({ part, ink, on: tint, align: 'center' }, time, right)
          s.put({ part, ink, on: paper }, what, { ...body, x: left.x + left.w + 26, w: what.width })
        },
      })
    },
    live(s) {
      const { ink, paper, tint } = colors(s)
      dots(s)
      const { x, y, w, h } = s.safe
      const size = s.wide ? h * 0.92 : h * (s.tall ? 0.52 : 0.5)
      const middle = s.wide ? [x + size / 2, y + h / 2] : [s.w / 2, y + size / 2]
      const face = { x: middle[0] - size * 0.36, y: middle[1] - size / 2, w: size * 0.72, h: size }
      s.turned(face, -8, () => {
        star(s, middle[0], middle[1], size / 2, paper)
        s.text({ part: 'title', text: 'LIVE', face: HEAVY, ink, on: paper, align: 'center', wish: { max: 500, min: 60, lines: 1 } }, face)
      })
      const rest = s.wide ? { x: x + size + 70, y, w: w - size - 84, h } : { x, y: y + size + 24, w: w - 14, h: h - size - 24 }
      const labelH = small(s, 78)
      const both = Number(!!s.design.texts.game.trim()) + Number(!!s.design.texts.channel.trim())
      const title = item(s, 'title', HEAVY, ink, 104, 46, 3, { align: 'center' })
      const room = { ...rest, h: rest.h - both * (labelH + 20) - 10 }
      const box = title.text.trim() ? block(s, title, room, 36, 32, tint, 0, s.wide ? 'middle' : 'top') : strip(room, 0, 0)
      let next = box.y + box.h + 30
      for (const part of ['game', 'channel'] as const) {
        const spec = item(s, part, STRONG, paper, 48, 32, 1)
        label(s, spec, { ...rest, y: next, h: labelH }, 'center', part === 'game' ? -1.5 : 1.2)
        if (spec.text.trim()) next += labelH + 18
      }
    },
    news(s) {
      const { ink, paper, tint } = colors(s)
      dots(s)
      const labelH = small(s, 78)
      const all = { ...s.safe, w: s.safe.w - 14 }
      const foot = s.design.texts.small.trim() ? labelH + 40 : 0
      const body = item(s, 'text', PLAIN, ink, 50, 34, 18)
      const share = body.text.trim() ? 0.54 : 1
      const headline = item(s, 'headline', { ...HEAVY, leading: 0.95 }, ink, s.tall ? 200 : 170, 46, 5)
      const room = { ...all, h: all.h - foot }
      const box = headline.text.trim() ? block(s, headline, strip(room, 0, room.h * share), 48, 46, paper, -1.2) : strip(room, 0, 0)
      const from = box.y + box.h + 44 - room.y
      const last = body.text.trim() ? block(s, body, strip(room, from, room.h - from - 14), 44, 34, tint) : box
      label(s, item(s, 'small', STRONG, paper, 42, 30, 1), { ...all, y: last.y + last.h + 38, h: labelH }, 'left', 1.2)
    },
    caption(s) {
      const { ink, paper } = colors(s)
      dots(s)
      caption(s, { face: { ...HEAVY, leading: 0.98 }, ink, on: paper, max: 110, side: 50, above: 46 }, (box) => card(s, { ...box, w: box.w - 14 }, paper))
    },
  }
})()

/** The picture that television showed before it had a programme. */
const testcard: Look = (() => {
  const colors = (s: Stage) => {
    const main = between(s.design.color, 0.55, 0.85)
    const bars = [[0.9, 70], [0.82, 45], [0.75, 20], [0.68, 0], [0.6, -25], [0.52, -50], [0.44, -75]].map(([light, turn]) => tone(main, light, 1, turn))
    return { main, bars, box: tone(s.design.color, 0.14, 0.01), ink: tone(s.design.color, 0.97, 0.01), line: tone(s.design.color, s.photo ? 0.95 : 0.46, 0.015), white: tone(s.design.color, 0.94, 0.01) }
  }
  const grid = (s: Stage) => {
    const { line, white, box } = colors(s)
    const step = s.w / (s.wide ? 16 : 9)
    if (!s.photo) {
      for (let x = step; x < s.w - 1; x += step) s.rect(x - 1.5, 0, 3, s.h, line)
      for (let y = (s.h % step) / 2 || step; y < s.h; y += step) s.rect(0, y - 1.5, s.w, 3, line)
    }
    for (let n = 0; n * step < s.w; n++) for (const y of [0, s.h - 26]) s.rect(n * step, y, step + 0.5, 26, n % 2 ? box : white)
  }
  const bars = (s: Stage, x: number, y: number, w: number, h: number) => colors(s).bars.forEach((color, n) => s.rect(x + (n * w) / 7, y, w / 7 + 0.5, h, color))
  type Panel = Piled & { fill: string; above: number }
  /** Filled strips below each other, one for each text. Returns the end of the last one. */
  const panels = (s: Stage, specs: Panel[], box: Box, side: number, at: 'top' | 'middle' = 'top'): number => {
    const shown = specs.filter((spec) => spec.text.trim())
    let left = box.h - shown.reduce((sum, spec) => sum + 2 * spec.above, 0)
    const settings = new Map<Panel, Setting>()
    for (const spec of [...shown.filter((spec) => spec.share), ...shown.filter((spec) => !spec.share)]) {
      const setting = s.set(spec, box.w - 2 * side, spec.share ? Math.min(left, box.h * spec.share) : left)
      settings.set(spec, setting)
      left -= setting.height
    }
    let y = box.y + (at === 'top' ? 0 : left / 2)
    for (const spec of shown) {
      const setting = settings.get(spec)!
      const place = { ...box, y, h: setting.height + 2 * spec.above }
      s.rect(place.x, place.y - 0.5, place.w, place.h + 1, spec.fill)
      s.put({ ...spec, on: spec.fill }, setting, inside(place, side))
      y += place.h
    }
    return y
  }
  return {
    ground: (main) => tone(main, 0.36, 0.012),
    plan(s) {
      const { bars: seven, box: black, ink, white } = colors(s)
      grid(s)
      const { x, y, w, h } = s.safe
      s.ring(s.w / 2, y + h / 2, Math.min(s.w, s.h) * (s.tall ? 0.6 : 0.47), 9, white)
      const [head, rows] = areas(s, s.tall ? 0.23 : 0.22, 24)
      if (s.tall) bars(s, x, 90, w, 130)
      const align = s.wide ? 'left' as const : 'center' as const
      const end = panels(s, [
        { ...item(s, 'heading', { ...LOUD, track: 0.01 }, ink, 150, 46, s.wide ? 4 : 2, { align }), fill: black, above: s.tall ? 38 : 26 },
        { ...item(s, 'line', { ...LABEL, track: 0.03 }, black, 40, 30, 2, { align, share: 0.35 }), fill: white, above: 14 },
      ], head, 34)
      if (s.wide) bars(s, x, end, head.w, y + h - end)
      list(s, rows, {
        gap: s.tall ? 14 : 10, most: 180, room: 148, size: 0.46, at: s.wide ? 'middle' : 'top', faces: { day: { ...LOUD, track: 0 }, time: { ...STRONG, weight: 600 }, what: STRONG },
        paint(box, { part, day, time, what, dayWidth, timeWidth, index }) {
          const color = seven[index % 7]
          const left = { ...box, w: dayWidth ? dayWidth + 44 : 0 }
          const right = { ...box, x: box.x + box.w - timeWidth - 40, w: timeWidth + 40 }
          if (dayWidth) s.rect(left.x, left.y, left.w, left.h, color)
          const from = left.x + left.w + (dayWidth ? 7 : 0)
          s.rect(from, box.y, (time.width ? right.x - 7 : box.x + box.w) - from, box.h, black)
          if (time.width) s.rect(right.x, right.y, right.w, right.h, black)
          s.put({ part, ink: onto(color, black, ink), on: color, align: 'center' }, day, left)
          s.put({ part, ink, on: black, align: 'center' }, time, right)
          s.put({ part, ink, on: black }, what, { ...box, x: from + 24, w: what.width })
        },
      })
    },
    live(s) {
      const { box: black, ink, white, main } = colors(s)
      grid(s)
      const { x, y, w, h } = s.safe
      const size = s.wide ? h : h * (s.tall ? 0.6 : 0.55)
      const [cx, cy] = [s.wide ? x + size / 2 : s.w / 2, y + size / 2]
      const circle = { x: cx - size / 2, y: cy - size / 2, w: size, h: size }
      s.ctx.save()
      s.ctx.beginPath()
      s.ctx.arc(cx, cy, size / 2, 0, 2 * Math.PI)
      s.ctx.clip()
      bars(s, circle.x, circle.y, size, size * 0.32)
      s.rect(circle.x, circle.y + size * 0.32, size, size * 0.36, black)
      for (let n = 0; n < 7; n++) s.rect(circle.x + (n * size) / 7, circle.y + size * 0.68, size / 7 + 0.5, size * 0.16, tone(main, 0.15 + n * 0.13, 0.015))
      s.rect(circle.x, circle.y + size * 0.84, size, size * 0.16, main)
      s.ctx.restore()
      s.ring(cx, cy, size / 2, 10, white)
      s.text({ part: 'title', text: 'LIVE', face: { ...LOUD, leading: 0.8, track: 0.02 }, ink, on: black, align: 'center', wish: { max: 500, min: 60, lines: 1 } }, { ...circle, x: circle.x + size * 0.09, w: size * 0.82, y: circle.y + size * 0.32, h: size * 0.36 })
      const rest = s.wide ? { x: x + size + 70, y, w: w - size - 70, h } : { x, y: y + size + 34, w, h: h - size - 34 }
      const align = s.wide ? 'left' as const : 'center' as const
      panels(s, [
        { ...item(s, 'title', { ...HEAVY, leading: 0.98, track: -0.01 }, ink, 100, 46, 4, { align }), fill: black, above: 28 },
        { ...item(s, 'game', STRONG, black, 46, 32, 2, { align, share: 0.25 }), fill: white, above: 14 },
        { ...item(s, 'channel', STRONG, black, 46, 32, 2, { align, share: 0.25 }), fill: main, above: 14 },
      ], rest, 32, s.wide ? 'middle' : 'top')
    },
    news(s) {
      const { box: black, ink, white, main } = colors(s)
      grid(s)
      const { x, y, w, h } = s.safe
      s.ring(s.w / 2, y + h / 2, Math.min(s.w, s.h) * (s.tall ? 0.6 : 0.47), 9, white)
      const strong = s.tall ? 130 : 60
      const top = s.tall ? y : y + strong
      bars(s, x, s.tall ? y - strong - 40 : y, w, strong)
      panels(s, [
        { ...item(s, 'headline', { ...LOUD, leading: 0.92 }, ink, s.tall ? 190 : 150, 46, 5), fill: black, above: 46 },
        { ...item(s, 'text', PLAIN, black, 50, 34, 18, { share: 0.42 }), fill: white, above: 36 },
        { ...item(s, 'small', STRONG, black, 42, 30, 2, { share: 0.12 }), fill: main, above: 14 },
      ], { x, y: top, w, h: y + h - top }, 44, s.tall ? 'middle' : 'top')
    },
    caption(s) {
      const { box: black, ink } = colors(s)
      if (!s.photo) grid(s)
      caption(s, { face: { ...LOUD, leading: 0.96, track: 0 }, ink, on: black, max: 100, side: 44, above: 48 }, (box) => {
        s.rect(box.x, box.y, box.w, box.h, black)
        bars(s, box.x, box.y, box.w, 22)
      })
    },
  }
})()

/** An entrance ticket: paper with holes to tear it along. */
const ticket: Look = (() => {
  const colors = (s: Stage) => {
    const paper = tone(s.design.color, 0.975, 0.014)
    return { paper, ink: tone(s.design.color, 0.24, 0.04), accent: legible(between(s.design.color, 0.3, 0.75), paper), soft: tone(s.design.color, 0.8, 0.04) }
  }
  const HOLE = 32
  /** The outline has a half circle on both sides at the height of the line to tear, or above and below it. */
  const sheet = (s: Stage, { x, y, w, h }: Box, cut: number, across = true) => {
    const { paper, soft } = colors(s)
    const { ctx } = s
    const r = 30
    ctx.save()
    ctx.shadowColor = 'rgb(0 0 0 / 35%)'
    ctx.shadowBlur = 50 * (ctx.getTransform().a || 1)
    ctx.shadowOffsetY = 18 * (ctx.getTransform().a || 1)
    ctx.beginPath()
    ctx.moveTo(x + r, y)
    if (!across) ctx.arc(cut, y, HOLE, Math.PI, 0, true)
    ctx.arcTo(x + w, y, x + w, y + r, r)
    if (across) ctx.arc(x + w, cut, HOLE, -Math.PI / 2, Math.PI / 2, true)
    ctx.arcTo(x + w, y + h, x + w - r, y + h, r)
    if (!across) ctx.arc(cut, y + h, HOLE, 0, Math.PI, true)
    ctx.arcTo(x, y + h, x, y + h - r, r)
    if (across) ctx.arc(x, cut, HOLE, Math.PI / 2, -Math.PI / 2, true)
    ctx.arcTo(x, y, x + r, y, r)
    ctx.closePath()
    ctx.fillStyle = paper
    ctx.fill()
    ctx.restore()
    ctx.save()
    ctx.setLineDash([4, 18])
    ctx.lineCap = 'round'
    ctx.lineWidth = 7
    ctx.strokeStyle = soft
    ctx.beginPath()
    if (across) { ctx.moveTo(x + HOLE + 20, cut); ctx.lineTo(x + w - HOLE - 14, cut) } else { ctx.moveTo(cut, y + HOLE + 20); ctx.lineTo(cut, y + h - HOLE - 14) }
    ctx.stroke()
    ctx.restore()
  }
  const stripes = (s: Stage) => {
    if (s.photo) return
    const color = tone(s.ground, lightness(s.ground) - 0.035)
    for (let x = -s.h; x < s.w; x += 76) s.shape(color, [x, s.h], [x + s.h, 0], [x + s.h + 38, 0], [x + 38, s.h])
  }
  const barcode = (s: Stage, x: number, y: number, w: number, h: number) => {
    const { ink } = colors(s)
    const lines = '3112122311213211123121131221131212311221321121312211231121'
    const unit = w / [...lines].reduce((sum, n) => sum + Number(n), 0)
    let at = x
    ;[...lines].forEach((n, index) => { if (index % 2 === 0) s.rect(at, y, Number(n) * unit, h, ink); at += Number(n) * unit })
  }
  /** Draws the ticket and returns the space above and below the line to tear, or left and right of it. */
  const card = (s: Stage, share: number): [Box, Box] => {
    stripes(s)
    const { x, y, w, h } = s.safe
    if (s.wide) {
      const cut = x + w * share
      sheet(s, { x: 60, y: 60, w: s.w - 120, h: s.h - 120 }, cut, false)
      return [{ x: x + 10, y: y + 20, w: cut - x - 70, h: h - 40 }, { x: cut + 70, y: y + 20, w: x + w - cut - 80, h: h - 40 }]
    }
    const cut = y + h * share
    if (s.tall) {
      sheet(s, { x: 50, y: y - 70, w: s.w - 100, h: h + 70 + 190 }, cut)
      barcode(s, x + 16, y + h + 50, w - 32, 90)
    } else sheet(s, { x: 40, y: 40, w: s.w - 80, h: s.h - 80 }, cut)
    const side = s.tall ? 16 : 20
    return [{ x: x + side, y: y + 8, w: w - 2 * side, h: cut - y - 48 }, { x: x + side, y: cut + 36, w: w - 2 * side, h: y + h - cut - 36 }]
  }
  return {
    ground: (main) => between(main, 0.42, 0.78),
    plan(s) {
      const { paper, ink, accent, soft } = colors(s)
      const [head, rows] = card(s, s.wide ? 0.37 : 0.27)
      s.pile([
        item(s, 'heading', { ...HEAVY, weight: 750 }, accent, 180, 46, s.wide ? 4 : 2, { on: paper, align: 'center' }),
        item(s, 'line', { ...LABEL, track: 0.04 }, ink, 42, 30, 2, { on: paper, align: 'center', gap: 24, share: 0.35 }),
      ], head, 'middle')
      list(s, rows, {
        gap: 0, most: 160, room: 90, size: 0.42, at: 'middle', faces: { day: { ...LABEL, track: 0.03 }, time: { ...STRONG, weight: 700 }, what: STRONG },
        paint(box, { part, day, time, what, dayWidth }) {
          const from = box.x + dayWidth + (dayWidth ? 34 : 0)
          s.put({ part, ink: accent, on: paper }, day, box)
          const words = s.put({ part, ink, on: paper }, what, { ...box, x: from, w: what.width })
          s.put({ part, ink, on: paper, align: 'right' }, time, box)
          const end = box.x + box.w - time.width - 18
          if (time.width) for (let x = end; x > words.x + words.w + 14; x -= 17) s.disc(x, box.y + box.h / 2 + what.size * 0.28, 2.5, soft)
        },
      })
    },
    live(s) {
      const { paper, ink, accent } = colors(s)
      const [head, rest] = card(s, s.wide ? 0.48 : 0.46)
      const stamp = { ...head, w: Math.min(head.w, head.h * 1.75) - 40 }
      stamp.h = Math.min(head.h - 60, stamp.w * 0.5)
      stamp.x = head.x + (head.w - stamp.w) / 2
      stamp.y = head.y + (head.h - stamp.h) / 2
      s.turned(stamp, -5, () => {
        s.round(stamp, 34, accent)
        s.round(inside(stamp, 12, 12), 24, accent, 5, paper)
        s.text({ part: 'title', text: 'LIVE', face: { ...HEAVY, leading: 0.8, track: 0 }, ink: paper, on: accent, align: 'center', wish: { max: 500, min: 60, lines: 1 } }, inside(stamp, 60, 30))
      })
      s.pile([
        item(s, 'title', { ...HEAVY, weight: 750 }, ink, 110, 46, 4, { on: paper, align: 'center' }),
        item(s, 'game', STRONG, accent, 52, 32, 2, { on: paper, align: 'center', gap: 26, share: 0.25 }),
        item(s, 'channel', { ...LABEL, caps: false, track: 0 }, ink, 44, 32, 2, { on: paper, align: 'center', gap: 26, share: 0.25 }),
      ], rest, 'middle')
    },
    news(s) {
      const { paper, ink, accent } = colors(s)
      const lower = s.design.texts.text.trim() || s.design.texts.small.trim()
      const [head, rest] = card(s, s.wide ? 0.5 : lower ? 0.5 : 0.8)
      s.pile([item(s, 'headline', { ...HEAVY, weight: 750 }, accent, 190, 46, 5, { on: paper, align: 'center' })], head, 'middle')
      s.pile([
        item(s, 'text', PLAIN, ink, 50, 34, 18, { on: paper, align: 'center' }),
        item(s, 'small', { ...LABEL, track: 0.03 }, accent, 38, 30, 2, { on: paper, align: 'center', gap: 34, share: 0.22 }),
      ], rest, 'middle')
    },
    caption(s) {
      const { paper, accent } = colors(s)
      stripes(s)
      caption(s, { face: { ...HEAVY, weight: 750, leading: 0.98 }, ink: accent, on: paper, max: 104, side: 100, above: 60, align: 'center' }, (box) => {
        sheet(s, { ...box, x: box.x - 30, w: box.w + 60 }, box.x + 40, false)
      })
    },
  }
})()

/** A quiet magazine: one tone, thin lines, light type in the middle. */
const magazine: Look = (() => {
  const colors = (s: Stage) => {
    const ink = s.photo ? tone(s.design.color, 0.96, 0.02) : tone(s.design.color, 0.32, 0.11)
    return { ink, accent: ink, sheet: s.photo ? tone(s.design.color, 0.2, 0.05) : s.ground }
  }
  const frame = (s: Stage) => {
    s.ctx.strokeStyle = colors(s).ink
    for (const [inset, line] of [[34, 5], [49, 2.5]]) {
      s.ctx.lineWidth = line
      s.ctx.strokeRect(inset, inset, s.w - 2 * inset, s.h - 2 * inset)
    }
  }
  return {
    ground: (main, photo) => (photo ? tone(main, 0.16, 0.03) : tone(main, 0.9, 0.06)),
    plan(s) {
      const { ink } = colors(s)
      frame(s)
      const [head, rows] = areas(s, s.tall ? 0.24 : 0.23, 20)
      s.pile([
        item(s, 'heading', FINE, ink, 190, 46, s.wide ? 4 : 2, { align: 'center' }),
        item(s, 'line', { ...LABEL, weight: 550 }, ink, 38, 30, 2, { align: 'center', gap: 26, share: 0.4 }),
      ], head, 'middle')
      list(s, inside(rows, s.wide ? 0 : 6), {
        gap: 0, most: 170, room: 80, size: 0.42, at: s.wide ? 'middle' : 'top', faces: { day: { ...LABEL, weight: 550, track: 0.05 }, time: { ...PLAIN, leading: 1.1 }, what: { font: 'display', weight: 450, leading: 1.08, track: -0.01 } },
        paint(box, { part, day, time, what, dayWidth, timeWidth }) {
          s.rect(box.x, box.y - 1.5, box.w, 3, ink)
          s.put({ part, ink }, day, box)
          s.put({ part, ink, align: 'center' }, what, { ...box, x: box.x + dayWidth + 40, w: box.w - dayWidth - timeWidth - 80 })
          s.put({ part, ink, align: 'right' }, time, box)
        },
      })
    },
    live(s) {
      const { ink } = colors(s)
      frame(s)
      const { x, y, w, h } = s.safe
      const size = s.wide ? h : h * (s.tall ? 0.56 : 0.5)
      const [cx, cy] = [s.wide ? x + size / 2 : s.w / 2, y + size / 2]
      for (let n = 0; n < 6; n++) s.ring(cx, cy, size * (0.5 - n * 0.022), 2 + n * 0.5, ink)
      s.text({ part: 'title', text: 'LIVE', face: { ...FINE, weight: 250, track: 0.02 }, ink, align: 'center', wish: { max: 500, min: 60, lines: 1 } }, { x: cx - size * 0.33, y: cy - size / 2, w: size * 0.66, h: size })
      s.pile([
        item(s, 'title', { ...FINE, weight: 400 }, ink, 100, 46, 4, { align: 'center' }),
        item(s, 'game', { ...PLAIN, leading: 1.15 }, ink, 50, 32, 2, { align: 'center', gap: 28, share: 0.25 }),
        item(s, 'channel', { ...LABEL, weight: 550, caps: false, track: 0.02 }, ink, 40, 32, 2, { align: 'center', gap: 28, share: 0.25 }),
      ], s.wide ? { x: x + size + 60, y, w: w - size - 60, h } : { x, y: y + size + 40, w, h: h - size - 40 }, 'middle')
    },
    news(s) {
      const { ink } = colors(s)
      frame(s)
      const [, text] = s.pile([
        item(s, 'headline', { ...FINE, leading: 0.98 }, ink, 210, 46, 5, { align: 'center' }),
        item(s, 'text', { ...PLAIN, weight: 450, leading: 1.35 }, ink, 48, 34, 18, { align: 'center', gap: 90, share: 0.42 }),
        item(s, 'small', { ...LABEL, weight: 550, track: 0.05 }, ink, 36, 30, 2, { align: 'center', gap: 60, share: 0.12 }),
      ], inside(s.safe, s.wide ? 120 : 10), 'middle')
      if (text) s.rect(s.w / 2 - 60, text.y - 46, 120, 2.5, ink)
    },
    caption(s) {
      const { ink, sheet } = colors(s)
      if (!s.photo) frame(s)
      caption(s, { face: { ...FINE, weight: 380 }, ink, on: sheet, max: 104, side: 70, above: 70, align: 'center' }, (box) => {
        s.rect(box.x, box.y, box.w, box.h, sheet)
        s.ctx.strokeStyle = ink
        s.ctx.lineWidth = 3
        s.ctx.strokeRect(box.x + 18, box.y + 18, box.w - 36, box.h - 36)
      })
    },
  }
})()

export const LOOK: Record<LookName, Look> = { broadcast, poster, bold, testcard, ticket, magazine }
