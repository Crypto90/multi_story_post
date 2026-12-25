/** Colours that follow from one main colour. Lightness, strength and hue are those of OKLCH, where equal steps look equal. */
type Rgb = [number, number, number]
type Lch = [number, number, number]

const channels = (hex: string) => [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16)) as Rgb
const hexOf = (rgb: number[]) => `#${rgb.map((value) => Math.round(Math.min(255, Math.max(0, value))).toString(16).padStart(2, '0')).join('')}`
const linear = (value: number) => (value /= 255) <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
const gamma = (value: number) => 255 * (value <= 0.0031308 ? 12.92 * value : 1.055 * value ** (1 / 2.4) - 0.055)

/** As WCAG 2 defines them. */
const luminance = (hex: string) => {
  const [r, g, b] = channels(hex).map(linear)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
export function contrast(one: string, other: string): number {
  const [low, high] = [luminance(one), luminance(other)].sort((a, b) => a - b)
  return (high + 0.05) / (low + 0.05)
}

/** What a layer of `top` with this opacity makes of the colour below it. */
export const cover = (below: string, top: string, opacity: number) => hexOf(channels(below).map((value, i) => value + (channels(top)[i] - value) * opacity))

function toLch(hex: string): Lch {
  const [r, g, b] = channels(hex).map(linear)
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  const x = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s
  const y = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s
  return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, Math.hypot(x, y), Math.atan2(y, x)]
}

function fromLch([light, strong, hue]: Lch): string {
  // A screen cannot show every strong colour. A weaker one is better than another hue.
  for (let chroma = strong; ; chroma = chroma < 0.004 ? 0 : chroma * 0.94) {
    const [x, y] = [chroma * Math.cos(hue), chroma * Math.sin(hue)]
    const l = (light + 0.3963377774 * x + 0.2158037573 * y) ** 3
    const m = (light - 0.1055613458 * x - 0.0638541728 * y) ** 3
    const s = (light - 0.0894841775 * x - 1.291485548 * y) ** 3
    const rgb = [
      4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s, -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
    ]
    if (!chroma || rgb.every((value) => value > -0.001 && value < 1.001)) return hexOf(rgb.map(gamma))
  }
}

/** The same hue with another lightness. `strong` is the most colour it may have, `turn` goes on around the colour wheel. */
export function tone(hex: string, light: number, strong = 1, turn = 0): string {
  const [, own, hue] = toLch(hex)
  return fromLch([light, Math.min(own, strong), hue + (turn * Math.PI) / 180])
}

/** 0 is black and 1 is white. */
export const lightness = (hex: string) => toLch(hex)[0]

export const READABLE = 4.5
/** The colour closest to `ink` that can be read on every one of these grounds. */
export function legible(ink: string, ...grounds: string[]): string {
  const worst = (color: string) => Math.min(...grounds.map((ground) => contrast(color, ground)))
  if (worst(ink) >= READABLE) return ink
  const [light, strong, hue] = toLch(ink)
  for (let step = 0.02; step < 1; step += 0.02) {
    const found = [light + step, light - step].filter((l) => l > 0 && l < 1).map((l) => fromLch([l, strong, hue])).find((color) => worst(color) >= READABLE)
    if (found) return found
  }
  return worst('#000000') > worst('#ffffff') ? '#000000' : '#ffffff'
}
