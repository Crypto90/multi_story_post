import { de } from './languages/de'

/** Every text of the interface. A text without a German translation does not compile. */
export type Text = keyof typeof de
export type Language = 'en' | 'de'

const TABLES: Record<Language, Partial<Record<Text, string>>> = { en: {}, de }
let current: Language = 'en'

/** The language of the settings, or when that is empty, the one of the browser. */
export function setLanguage(wanted: string) {
  const known = [wanted, ...navigator.languages.map((name) => name.slice(0, 2))].find((name): name is Language => name in TABLES)
  current = known ?? 'en'
  document.documentElement.lang = current
}

export const language = () => current

/** For dates and numbers. Somebody who reads English on a German computer expects 16:00 and not 04:00 PM. */
export const locale = () => navigator.languages.find((name) => name.startsWith(current)) ?? { en: 'en-GB', de: 'de' }[current]

/** The text in the language of the user, with {name} replaced by its value. */
export function t(text: Text, values: Record<string, string | number> = {}): string {
  return (TABLES[current][text] ?? text).replace(/\{(\w+)\}/g, (hole, name: string) => String(values[name] ?? hole))
}
