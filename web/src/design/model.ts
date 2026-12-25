import { locale, t, type Text } from '../language'
import { addDays, dayKey, monday, showDay } from '../time'

export const VERSION = 1

export const TEMPLATES = { plan: 'Stream plan', live: 'Live now', news: 'Announcement', caption: 'Picture with caption' } as const satisfies Record<string, Text>
export const FORMATS = { story: 'Story 9:16', portrait: 'Portrait 4:5', square: 'Square 1:1', wide: 'Wide 16:9' } as const satisfies Record<string, Text>
export const LOOKS = { broadcast: 'Broadcast', poster: 'Poster', bold: 'Sticker', testcard: 'Test card', ticket: 'Ticket', magazine: 'Magazine' } as const satisfies Record<string, Text>
export const PLACES = { top: 'Top', middle: 'Middle', bottom: 'Bottom' } as const satisfies Record<string, Text>
export type Template = keyof typeof TEMPLATES
export type Format = keyof typeof FORMATS
export type LookName = keyof typeof LOOKS
export type Place = keyof typeof PLACES

export const SIZES: Record<Format, { width: number; height: number }> = {
  story: { width: 1080, height: 1920 }, portrait: { width: 1080, height: 1350 }, square: { width: 1080, height: 1080 }, wide: { width: 1920, height: 1080 },
}

export type Row = { day: string; time: string; what: string }
export const ROWS = 7
/** How many characters each text may have. More than fits is allowed, so that a pasted text can be shortened. */
export const TEXTS = { heading: 120, line: 160, title: 160, game: 120, channel: 80, headline: 200, text: 700, small: 160, caption: 400 } as const
export const CELLS: Record<keyof Row, number> = { day: 40, time: 40, what: 160 }
export type TextName = keyof typeof TEXTS
/** A place where something is typed: one of the texts, or a row of the plan. */
export type Part = TextName | `row${number}`

export type Design = {
  version: number
  template: Template
  format: Format
  look: LookName
  color: string
  /** The id of a picture in the library, or 0 */
  picture: number
  /** Which part of the picture stays when it is cut: 0 is the left or upper end, 100 the other one */
  shift: number
  place: Place
  daysOff: boolean
  /** The Monday of the plan, for the name of the file */
  week: string
  rows: Row[]
  texts: Record<TextName, string>
}

const WEEK = [0, 1, 2, 3, 4, 5, 6]

/** "4 – 10 January" in the way of the reader's language */
export function weekText(start: string): string {
  const end = addDays(start, 6)
  const style = { day: 'numeric', month: 'long' } as const
  if (start.slice(0, 7) !== end.slice(0, 7)) return `${showDay(start, style)} – ${showDay(end, style)}` // the browser would add the years around New Year
  const [from, to] = [start, end].map((day) => new Date(`${day}T12:00:00Z`))
  return new Intl.DateTimeFormat(locale(), { ...style, timeZone: 'UTC' }).formatRange(from, to)
}

/** On Saturday and Sunday a plan is usually meant for the week that comes. */
export function planWeek(tz: string): string {
  return monday(addDays(dayKey(new Date(), tz), 2))
}

export function fresh(brand: { name: string; color: string } | undefined, tz: string): Design {
  const week = planWeek(tz)
  return {
    version: VERSION, template: 'plan', format: 'story', look: 'broadcast', color: brand?.color ?? '#ff6a3d', picture: 0, shift: 50, place: 'bottom', daysOff: true, week,
    rows: WEEK.map((day) => ({ day: showDay(addDays(week, day), { weekday: 'short' }), time: '', what: '' })),
    texts: { heading: t('Stream plan'), line: weekText(week), title: '', game: '', channel: brand?.name ?? '', headline: t('Big news'), text: '', small: '', caption: '' },
  }
}

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
const known = <T extends string>(value: unknown, list: Record<T, unknown>, other: T): T => (typeof value === 'string' && Object.hasOwn(list, value) ? (value as T) : other)
const words = (value: unknown, limit: number) => (typeof value === 'string' ? value.slice(0, limit) : '')

/** A stored design, or null when this version cannot read it. What is missing in it becomes the usual value. */
export function read(stored: string, usual: Design): Design | null {
  let found: unknown
  try {
    found = JSON.parse(stored)
  } catch {
    return null
  }
  if (!isRecord(found) || typeof found.version !== 'number' || found.version > VERSION) return null
  const { rows, texts, color, picture, shift, week } = found
  return {
    version: VERSION,
    template: known(found.template, TEMPLATES, usual.template), format: known(found.format, FORMATS, usual.format), look: known(found.look, LOOKS, usual.look),
    color: typeof color === 'string' && /^#[0-9a-f]{6}$/i.test(color) ? color : usual.color,
    picture: Number.isSafeInteger(picture) && (picture as number) > 0 ? (picture as number) : 0,
    shift: typeof shift === 'number' && shift >= 0 && shift <= 100 ? shift : 50,
    place: known(found.place, PLACES, usual.place),
    daysOff: found.daysOff !== false,
    week: typeof week === 'string' && /^\d{4}-\d\d-\d\d$/.test(week) ? week : usual.week,
    rows: usual.rows.map((row, index) => {
      const cells = Array.isArray(rows) && isRecord(rows[index]) ? rows[index] : null
      return cells ? { day: words(cells.day, CELLS.day), time: words(cells.time, CELLS.time), what: words(cells.what, CELLS.what) } : { ...row }
    }),
    texts: Object.fromEntries(Object.entries(TEXTS).map(([name, limit]) => [name, words(isRecord(texts) ? texts[name] : '', limit)])) as Design['texts'],
  }
}

/** The rows that are drawn, with their number in the form. */
export function shownRows({ rows, daysOff }: Design): { row: Row; index: number }[] {
  return rows.flatMap((row, index) => {
    const [day, time, what] = [row.day.trim(), row.time.trim(), row.what.trim()]
    if (time || what) return [{ row: { day, time, what }, index }]
    return day && daysOff ? [{ row: { day, time: '', what: '–' }, index }] : []
  })
}

/** Everything that is written on the picture, for loading the letters. Some looks use capitals. */
export const wordsOf = ({ rows, texts }: Design) => {
  const all = [...rows.flatMap((row) => Object.values(row)), ...Object.values(texts), 'LIVE–…'].join('')
  return all + all.toLocaleUpperCase()
}

/** "Stream plan 2027-01-04.png". A story has no addition, the other formats do: "… Square.png". */
export function fileName({ template, format, week }: Design, today: string, photo: boolean): string {
  const day = template === 'plan' && week >= monday(today) ? week : today
  const [shape] = t(FORMATS[format]).split(' ') // without its numbers, a file name must not have a colon
  return `${t(TEMPLATES[template])} ${day}${format === 'story' ? '' : ` ${shape}`}.${photo ? 'jpg' : 'png'}`
}
