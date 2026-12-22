export type Theme = 'auto' | 'light' | 'dark'

export const theme = (): Theme => (localStorage.getItem('theme') as Theme) || 'auto'

/** Remembered per device, because a phone in bed and a bright office want different things. */
export function setTheme(value: Theme) {
  localStorage.setItem('theme', value)
  if (value === 'auto') delete document.documentElement.dataset.theme
  else document.documentElement.dataset.theme = value
}
