import { contrast, cover, legible, READABLE } from './color'
import type { Design, Part } from './model'
import { setOne, write, type Align, type Face, type Setting, type Wish } from './type'

export type Box = { x: number; y: number; w: number; h: number }
export type At = 'top' | 'middle' | 'bottom'
/** `on` is the colour below the text. Without it the text stands directly on the background, which can be a photo. */
export type Item = { part: Part; text: string; face: Face; wish: Wish; ink: string; on?: string; align?: Align; slant?: number }
/** In a pile: `gap` is the space above it, `share` the most of the height it may take. The one without a share gets what is left. */
export type Piled = Item & { gap?: number; share?: number }

const CELL = 6 // The photo is judged in squares of this size. A single bright pixel does not make a text unreadable.

export class Stage {
  /** Where text may be. In a story the apps draw their own buttons over the rest. */
  readonly safe: Box
  readonly wide: boolean
  readonly tall: boolean
  readonly tooLong = new Set<Part>()
  ground = '#000000'
  private bare: (Box & { ink: string })[] = []

  constructor(readonly ctx: CanvasRenderingContext2D, readonly design: Design, readonly w: number, readonly h: number, readonly photo: HTMLCanvasElement | null) {
    this.wide = design.format === 'wide'
    this.tall = design.format === 'story'
    const [side, top, bottom] = this.tall ? [84, h * 0.14 + 28, h * 0.2 + 28] : this.wide ? [110, 92, 92] : design.format === 'portrait' ? [78, 84, 84] : [70, 70, 70]
    this.safe = { x: side, y: top, w: w - 2 * side, h: h - top - bottom }
  }

  // ------------------------------------------------------------ shapes

  rect(x: number, y: number, w: number, h: number, color: string) {
    this.ctx.fillStyle = color
    this.ctx.fillRect(x, y, w, h)
  }

  shape(color: string, ...points: [number, number][]) {
    this.ctx.fillStyle = color
    this.ctx.beginPath()
    points.forEach(([x, y]) => this.ctx.lineTo(x, y))
    this.ctx.fill()
  }

  /** A box whose upper end leans to the right. */
  slab({ x, y, w, h }: Box, lean: number, color: string) {
    this.shape(color, [x + lean, y], [x + w + lean, y], [x + w, y + h], [x, y + h])
  }

  round({ x, y, w, h }: Box, radius: number | number[], color: string, line = 0, lineColor = color) {
    this.ctx.beginPath()
    this.ctx.roundRect(x, y, w, h, radius)
    this.ctx.fillStyle = color
    this.ctx.fill()
    if (!line) return
    this.ctx.lineWidth = line
    this.ctx.strokeStyle = lineColor
    this.ctx.stroke()
  }

  disc(x: number, y: number, radius: number, color: string) {
    this.ctx.beginPath()
    this.ctx.arc(x, y, radius, 0, 2 * Math.PI)
    this.ctx.fillStyle = color
    this.ctx.fill()
  }

  ring(x: number, y: number, radius: number, line: number, color: string) {
    this.ctx.beginPath()
    this.ctx.arc(x, y, radius, 0, 2 * Math.PI)
    this.ctx.lineWidth = line
    this.ctx.strokeStyle = color
    this.ctx.stroke()
  }

  /** Everything in `job` is turned around the middle of the box. */
  turned({ x, y, w, h }: Box, degrees: number, job: () => void) {
    this.ctx.save()
    this.ctx.translate(x + w / 2, y + h / 2)
    this.ctx.rotate((degrees * Math.PI) / 180)
    this.ctx.translate(-x - w / 2, -y - h / 2)
    job()
    this.ctx.restore()
  }

  // ------------------------------------------------------------ text

  set = (item: Item, w: number, h: number) => setOne(this.ctx, item.text, item.face, item.wish, w, h)

  /** Draws a text that was set, and returns the place it takes. */
  put({ part, ink, on, align = 'left', slant }: Omit<Item, 'text' | 'face' | 'wish'>, setting: Setting, box: Box, at: At = 'middle'): Box {
    const free = box.h - setting.height
    const y = box.y + (at === 'top' ? 0 : at === 'middle' ? free / 2 : free)
    const share = align === 'left' ? 0 : align === 'center' ? 0.5 : 1
    const color = legible(ink, on ?? this.ground)
    if (setting.cut) this.tooLong.add(part)
    write(this.ctx, setting, box.x + box.w * share, y, align, color, slant)
    const used = { x: box.x + (box.w - setting.width) * share, y, w: setting.width, h: setting.height }
    if (!on && setting.lines.some(Boolean)) this.bare.push({ ...used, ink: color })
    return used
  }

  text = (item: Item, box: Box, at?: At) => this.put(item, this.set(item, box.w, box.h), box, at)

  /** Texts below each other. Returns their places, in the order of the texts, and nothing for an empty one. */
  pile(items: Piled[], box: Box, at: At = 'top'): (Box | undefined)[] {
    const shown = items.filter((item) => item.text.trim())
    const gaps = shown.slice(1).reduce((sum, item) => sum + (item.gap ?? 0), 0)
    const settings = new Map<Piled, Setting>()
    let left = box.h - gaps
    for (const item of shown.filter((item) => item.share)) {
      const setting = this.set(item, box.w, Math.min(left, box.h * item.share!))
      settings.set(item, setting)
      left -= setting.height
    }
    for (const item of shown.filter((item) => !item.share)) {
      const setting = this.set(item, box.w, left)
      settings.set(item, setting)
      left -= setting.height
    }
    // The large text may not have needed all of its space.
    for (const item of shown.filter((item) => item.share && left > 0)) {
      const before = settings.get(item)!
      const setting = this.set(item, box.w, before.height + left)
      settings.set(item, setting)
      left -= setting.height - before.height
    }
    let y = box.y + (at === 'top' ? 0 : at === 'middle' ? left / 2 : left)
    return items.map((item) => {
      const setting = settings.get(item)
      if (!setting) return undefined
      if (item !== shown[0]) y += item.gap ?? 0
      const used = this.put(item, setting, { x: box.x, y, w: box.w, h: setting.height }, 'top')
      y += setting.height
      return used
    })
  }

  // ------------------------------------------------------------ background

  /** The plain colour, or the photo with as much of that colour over it as the texts need. */
  background(paint: () => void) {
    if (this.photo) {
      paint() // tells which texts stand directly on the photo, and where
      this.drawPhoto(this.ctx, this.w, this.h)
      this.veil()
    } else this.rect(0, 0, this.w, this.h, this.ground)
    this.bare = []
    paint()
  }

  private drawPhoto(ctx: CanvasRenderingContext2D, w: number, h: number) {
    const photo = this.photo!
    ctx.fillStyle = this.ground // for a photo with see-through parts
    ctx.fillRect(0, 0, w, h)
    const scale = Math.max(w / photo.width, h / photo.height)
    const shift = this.design.shift / 100
    ctx.imageSmoothingQuality = 'high'
    ctx.drawImage(photo, (w - photo.width * scale) * shift, (h - photo.height * scale) * shift, photo.width * scale, photo.height * scale)
  }

  /** How much of the background colour has to lie over this part of the photo. */
  private needed(): number {
    const [w, h] = [Math.round(this.w / CELL), Math.round(this.h / CELL)]
    const small = Object.assign(document.createElement('canvas'), { width: w, height: h })
    const ctx = small.getContext('2d', { willReadFrequently: true })!
    this.drawPhoto(ctx, w, h)
    let most = 0
    for (const { ink, ...box } of this.bare) {
      const [x, y] = [Math.max(0, Math.floor(box.x / CELL) - 2), Math.max(0, Math.floor(box.y / CELL) - 2)]
      const { data } = ctx.getImageData(x, y, Math.min(w - x, Math.ceil(box.w / CELL) + 4), Math.min(h - y, Math.ceil(box.h / CELL) + 4))
      const light = contrast(ink, '#000000') > contrast(this.ground, '#000000')
      // The brightest red, green and blue of all pixels are at least as bad for a light text as any single pixel.
      const worst = light ? [0, 0, 0] : [255, 255, 255]
      for (let i = 0; i < data.length; i += 4) for (let c = 0; c < 3; c++) if (light ? data[i + c] > worst[c] : data[i + c] < worst[c]) worst[c] = data[i + c]
      const pixel = `#${worst.map((value) => value.toString(16).padStart(2, '0')).join('')}`
      // Dark letters on a half covered dark photo can be read, but look dirty, so a light cover is stronger than it had to be.
      const goal = light ? READABLE + 0.3 : 8
      while (most < 1 && contrast(ink, cover(pixel, this.ground, most)) < Math.min(goal, contrast(ink, this.ground))) most = Math.min(1, most + 0.01)
    }
    return most
  }

  private veil() {
    const most = Math.max(0.1, this.needed())
    const dark = contrast(this.ground, '#000000') < contrast(this.ground, '#ffffff')
    const least = dark ? Math.min(most, 0.1 + most * 0.35) : most
    const alpha = (value: number) => `${this.ground}${Math.round(value * 255).toString(16).padStart(2, '0')}`
    const veil = this.ctx.createLinearGradient(0, 0, 0, this.h)
    const at = (y: number, value: number) => veil.addColorStop(Math.min(1, Math.max(0, y / this.h)), alpha(value))
    const top = Math.min(this.h, ...this.bare.map((box) => box.y)) - 50
    const bottom = Math.max(0, ...this.bare.map((box) => box.y + box.h)) + 50
    if (this.bare.length) [[0, least], [top - 260, least], [top, most], [bottom, most], [bottom + 260, least], [this.h, least]].forEach(([y, value]) => at(y, value))
    else at(0, least)
    this.ctx.fillStyle = veil
    this.ctx.fillRect(0, 0, this.w, this.h)
  }
}
