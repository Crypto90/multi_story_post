import { locale, type Text } from './language'

/** All times travel as UTC. People see and enter them in the time zone chosen in the settings. */

const partsOf = (date: Date, tz: string) => {
  const format = new Intl.DateTimeFormat('en-GB', {
    timeZone: tz, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  })
  const parts = Object.fromEntries(format.formatToParts(date).map((p) => [p.type, p.value])) as Record<string, string>
  parts.year = parts.year.padStart(4, '0') // while a year is typed, it is 0002 for a moment
  return parts
}

/** "2026-03-29" in the given zone */
export const dayKey = (date: Date | string, tz: string) => {
  const p = partsOf(new Date(date), tz)
  return `${p.year}-${p.month}-${p.day}`
}

/** "18:30" in the given zone */
export const clockTime = (date: Date | string, tz: string) => {
  const p = partsOf(new Date(date), tz)
  return `${p.hour}:${p.minute}`
}

/** Turn a wall-clock date and time of a zone into UTC. */
export function toUtc(day: string, time: string, tz: string): Date {
  const wall = Date.parse(`${day}T${time}:00Z`)
  let guess = wall
  for (let i = 0; i < 3; i++) {
    const p = partsOf(new Date(guess), tz)
    const shown = Date.parse(`${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}:${p.second}Z`)
    if (shown === wall) break
    guess += wall - shown
  }
  return new Date(guess)
}

export const addDays = (day: string, count: number) => {
  const date = new Date(`${day}T12:00:00Z`)
  date.setUTCDate(date.getUTCDate() + count)
  return date.toISOString().slice(0, 10)
}

/** 0 = Monday */
export const weekday = (day: string) => (new Date(`${day}T12:00:00Z`).getUTCDay() + 6) % 7

export const monday = (day: string) => addDays(day, -weekday(day))

export const showDay = (day: string, style: Intl.DateTimeFormatOptions) =>
  new Intl.DateTimeFormat(locale(), { ...style, timeZone: 'UTC' }).format(new Date(`${day}T12:00:00Z`))

export const showMoment = (moment: string, tz: string) =>
  new Intl.DateTimeFormat(locale(), { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: tz }).format(new Date(moment))

/** The time zone of this device, or nothing when the browser does not know it. */
export const deviceZone = (): string => {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
    clockTime(new Date(), zone)
    return zone ?? ''
  } catch {
    return ''
  }
}

/** Whether the clocks of two zones agree at a moment. Berlin and Paris have two names and one time. */
export const sameClock = (at: Date, one: string, other: string) => dayKey(at, one) === dayKey(at, other) && clockTime(at, one) === clockTime(at, other)

export const zoneName = (zone: string) => zone.replaceAll('_', ' ')

export const WEEKDAYS: Text[] = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']

export const seconds = (value: number) => `${Math.floor(value / 60)}:${String(Math.floor(value % 60)).padStart(2, '0')}`

/** "1.5", or "1,5" in German. With `digits`, there are always as many behind the point. */
export const decimal = (value: number, digits?: number) =>
  new Intl.NumberFormat(locale(), { minimumFractionDigits: digits, maximumFractionDigits: digits ?? 1, useGrouping: false }).format(value)

export const bytes = (value: number) =>
  value > 1e9 ? `${decimal(value / 1e9, 1)} GB` : value > 1e6 ? `${decimal(value / 1e6, 1)} MB` : `${Math.max(1, Math.round(value / 1e3))} KB`
