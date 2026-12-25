/** Sets text into a box: as large as it fits, down to a size that can still be read. Then words are divided, and the rest is cut off with “…”. */
type Ctx = CanvasRenderingContext2D

export type Face = { font: 'display' | 'text'; weight: number; leading: number; track?: number; caps?: boolean }
/** The largest and the smallest size, and how many lines there may be. `alone`: down to this size one line is better than two. */
export type Wish = { max: number; min: number; lines: number; alone?: number; balance?: boolean }
export type Setting = { lines: string[]; size: number; face: Face; width: number; height: number; cut: boolean }

const FAMILY = { display: '"Bricolage Grotesque Variable"', text: '"Schibsted Grotesk Variable"' }
const fontOf = (face: Face, size: number) => `${face.weight} ${size}px ${FAMILY[face.font]}, system-ui, sans-serif`

const widths = new Map<string, number>()
const caps = new Map<string, number>()

/** The fonts come in parts, one for each group of letters. A canvas does not wait for them, it takes another font. */
export async function loadFonts(text: string): Promise<void> {
  const fonts = Object.values(FAMILY).map((family) => `700 40px ${family}`)
  if (fonts.every((font) => document.fonts.check(font, text || 'A'))) return
  await Promise.all(fonts.map((font) => document.fonts.load(font, text || 'A'))).catch(() => {}) // the font of the device is better than no picture
  await document.fonts.ready
  widths.clear()
  caps.clear()
}

function use(ctx: Ctx, face: Face, size: number) {
  ctx.font = fontOf(face, size)
  ctx.letterSpacing = `${(face.track ?? 0) * size}px` // Safari does not know it and leaves the letters as they are
}

function widthOf(ctx: Ctx, text: string, face: Face, size: number): number {
  const key = `${face.font}${face.weight} ${face.track ?? 0} ${size} ${text}`
  let width = widths.get(key)
  if (width === undefined) {
    use(ctx, face, size)
    width = ctx.measureText(text).width
    if (widths.size > 20_000) widths.clear()
    widths.set(key, width)
  }
  return width
}

const segmenter = 'Segmenter' in Intl ? new Intl.Segmenter() : null
/** An emoji can be many characters long. */
const signs = (text: string) => (segmenter ? Array.from(segmenter.segment(text), (part) => part.segment) : [...text])

/** The pieces of a line. One ends after a space, after the hyphen in a word, and between Chinese or Japanese signs. */
const PIECES = /.*?(?:\s(?=\S)|\p{L}[-/](?=\p{L})|[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}](?=[^\p{P}\s])|.$)/gsu

type Fits = (text: string) => boolean

const VOWEL = /[aeiouyäöüàáâèéêëìíîòóôùúûæøå]/i
/** Good enough for most words: a syllable starts with one consonant and a vowel, and “sch”, “ch” and the like stay together. */
const syllable = (all: string[], at: number) =>
  !VOWEL.test(all[at]) && VOWEL.test(all[at + 1] ?? '') && !/[ctsp]h$|ck$|qu$/i.test(all[at - 1] + all[at]) && all.slice(0, at).some((sign) => VOWEL.test(sign))

function divide(word: string, fits: Fits): [string, string] {
  const all = signs(word)
  let most = 1
  while (most < all.length - 1 && fits(`${all.slice(0, most + 1).join('')}-`)) most++
  const letters = all.every((sign) => /^[\p{L}\p{P}\s]+$/u.test(sign))
  let count = most
  if (letters) while (count > 2 && (all.length - count < 3 || !syllable(all, count))) count--
  if (count < 3) count = most
  const [start, rest] = [all.slice(0, count).join(''), all.slice(count).join('')]
  return [/\p{L}$/u.test(start) && /^\p{L}/u.test(rest) ? `${start}-` : start, rest]
}

/** The lines of a text, or null when a word is too long for a line and must not be divided. */
function wrap(text: string, fits: Fits, force: boolean): string[] | null {
  const lines: string[] = []
  for (const paragraph of text.split('\n')) {
    let line = ''
    for (let word of paragraph.trim().match(PIECES) ?? []) {
      if (fits((line + word).trimEnd())) {
        line += word
        continue
      }
      if (line) lines.push(line.trimEnd())
      while (!fits(word.trimEnd())) {
        if (!force) return null
        const [start, rest] = divide(word, fits)
        lines.push(start)
        word = rest
      }
      line = word
    }
    lines.push(line.trimEnd())
  }
  return lines
}

function shorten(line: string, fits: Fits): string {
  const all = signs(line)
  const short = () => `${all.join('').replace(/[\s.,;:–-]+$/, '')}…`
  while (all.length && !fits(short())) all.pop()
  return short()
}

/** How far an “Ü” reaches above the line and a “g” below it, as parts of the size. */
const REACH = { display: [0.88, 0.19], text: [0.985, 0.22] }
/** Tight lines look good until the dots of an “Ü” meet the “g” above them. */
function roomy(face: Face, texts: string[]): Face {
  const all = texts.join(' ')
  const emoji = /\p{Extended_Pictographic}/u.test(all)
  if (!emoji && !/\p{Lu}\p{M}/u.test(all.normalize('NFD'))) return face
  const [above, below] = REACH[face.font]
  return { ...face, leading: Math.max(face.leading, (emoji ? 0.94 : above) + (/[gjpqyç,;Q]/.test(all) ? below : 0.02) + 0.015) }
}

/** One size for all of these texts, so that the rows of a list look alike. */
export function setAll(ctx: Ctx, texts: string[], usual: Face, wish: Wish, width: number, height: number): Setting[] {
  const all = texts.map((text) => (usual.caps ? text.toLocaleUpperCase() : text).trim())
  const face = roomy(usual, all)
  const fitsAt = (size: number, room = width): Fits => (text) => inkWidth(ctx, text, face, size) <= room
  const linesAt = (text: string, size: number, lines: number) => {
    const found = wrap(text, fitsAt(size), false)
    return found && found.length <= lines && found.length * face.leading * size <= height + 0.5 ? found : null
  }
  const largest = (from: number, to: number, lines: number) => {
    const sizes = [from]
    while (sizes.at(-1)! * 0.96 > to) sizes.push(Math.round(sizes.at(-1)! * 9.6) / 10)
    if (from > to) sizes.push(to)
    let [low, high] = [0, sizes.length]
    while (low < high) {
      const middle = (low + high) >> 1
      if (all.every((text) => linesAt(text, sizes[middle], lines))) high = middle
      else low = middle + 1
    }
    return sizes[low]
  }
  const max = Math.max(wish.max, wish.min)
  const size = (wish.alone && largest(max, wish.alone, 1)) || largest(max, wish.min, wish.lines) || wish.min
  const fits = fitsAt(size)
  return all.map((text) => {
    let lines = wrap(text, fits, true)!
    const room = Math.max(1, Math.min(wish.lines, Math.floor((height + 0.5) / (face.leading * size))))
    const cut = lines.length > room
    if (cut) lines = [...lines.slice(0, room - 1), shorten(lines[room - 1], fits)]
    else if (wish.balance && lines.length > 1) lines = balance(text, lines, width, (narrow) => fitsAt(size, narrow))
    return { lines, size, face, cut, height: lines.length * face.leading * size, width: Math.max(...lines.map((line) => inkWidth(ctx, line, face, size))) }
  })
}
export const setOne = (ctx: Ctx, text: string, face: Face, wish: Wish, width: number, height: number) => setAll(ctx, [text], face, wish, width, height)[0]

/** Lines of about the same length, and no single word in the last one. */
function balance(text: string, lines: string[], width: number, fitsIn: (width: number) => Fits): string[] {
  let [best, low, high] = [lines, width * 0.4, width]
  for (let step = 0; step < 6; step++) {
    const middle = (low + high) / 2
    const found = wrap(text, fitsIn(middle), false)
    if (found?.length === lines.length) [best, high] = [found, middle]
    else low = middle
  }
  return best
}

/** Without the space that the last letter would have after it. */
const inkWidth = (ctx: Ctx, line: string, face: Face, size: number) => (line ? widthOf(ctx, line, face, size) - (face.track ?? 0) * size : 0)

/** How high a capital letter is, as a part of the size. Text looks centred when its capitals are. */
function capOf(ctx: Ctx, face: Face): number {
  if (!caps.has(face.font)) {
    use(ctx, { ...face, track: 0 }, 100)
    caps.set(face.font, ctx.measureText('H').actualBoundingBoxAscent / 100)
  }
  return caps.get(face.font)!
}

export type Align = 'left' | 'center' | 'right'
/** `x` is the left end, the middle or the right end of the lines, `y` the top of the first one. */
export function write(ctx: Ctx, { lines, size, face }: Setting, x: number, y: number, align: Align, ink: string, slant = 0) {
  const lead = face.leading * size
  const first = y + lead / 2 + (capOf(ctx, face) * size) / 2
  const long = lines.map((line) => inkWidth(ctx, line, face, size))
  ctx.save()
  use(ctx, face, size)
  ctx.fillStyle = ink
  lines.forEach((line, index) => {
    if (!line) return
    ctx.save()
    ctx.translate(x - (align === 'left' ? 0 : align === 'center' ? long[index] / 2 : long[index]), first + index * lead)
    ctx.transform(1, 0, -slant, 1, 0, 0)
    ctx.fillText(line, 0, 0)
    ctx.restore()
  })
  ctx.restore()
}
