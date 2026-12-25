import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import {
  siBluesky, siDiscord, siFacebook, siInstagram, siKofi, siMastodon, siPinterest, siReddit, siSnapchat, siTelegram, siThreads, siTiktok, siTwitch, siX, siYoutube,
} from 'simple-icons'
import { t, type Text } from './language'
import { withScheme } from './link'
import { shared } from './shared'
import { useStore } from './store'
import type { Option, Options, Platform, TargetStatus } from './types'

const LOGOS: Record<string, string> = Object.fromEntries(
  Object.entries({
    bluesky: siBluesky, discord: siDiscord, facebook: siFacebook, instagram: siInstagram, kofi: siKofi, mastodon: siMastodon, pinterest: siPinterest,
    reddit: siReddit, snapchat: siSnapchat, telegram: siTelegram, threads: siThreads, tiktok: siTiktok, twitch: siTwitch, x: siX, youtube: siYoutube,
  }).map(([key, icon]) => [key, icon.path]),
)

export function Badge({ platform, size = 32 }: { platform?: Platform; size?: number }) {
  if (!platform) return null
  const dark = platform.key === 'snapchat'
  return (
    <span className="badge" style={{ width: size, height: size, background: platform.color, color: dark ? '#111' : '#fff', fontSize: size * 0.45, fontWeight: 800 }} title={platform.name}>
      {LOGOS[platform.key] ? <svg viewBox="0 0 24 24" aria-hidden><path d={LOGOS[platform.key]} /></svg> : platform.name.slice(0, 2).toLowerCase()}
      <span className="sr">{platform.name}</span>
    </span>
  )
}

const PATHS = {
  plan: 'M4 6.5h16M7 3v4m10-4v4M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1Zm3 6h3m-3 4h6',
  write: 'M4 20h4L19 9l-4-4L4 16v4Zm9-13 4 4',
  media: 'M4 5h16v14H4V5Zm0 11 5-5 4 4 2.5-2.5L20 17M15 9h.01',
  people: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Zm-6 9c0-3.5 2.5-6 6-6s6 2.5 6 6M16 4.5a3.5 3.5 0 0 1 0 6.5m2 3.5c2 .8 3 2.8 3 5.5',
  gear: 'M4 7h9m4 0h3M4 17h3m4 0h9M15 4.5v5M9 14.5v5',
  plus: 'M12 5v14M5 12h14',
  close: 'M6 6l12 12M18 6 6 18',
  left: 'M15 5l-7 7 7 7',
  right: 'M9 5l7 7-7 7',
  trash: 'M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5',
  window: 'M3 5h18v14H3V5Zm0 4h18M6 7h.01M9 7h.01',
  refresh: 'M20 11a8 8 0 0 0-14.5-4L4 9m0-5v5h5m-5 4a8 8 0 0 0 14.5 4L20 15m0 5v-5h-5',
  copy: 'M9 9h11v11H9V9Zm-4 6H4V4h11v1',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
  repeat: 'M17 3l3 3-3 3M4 11V9a3 3 0 0 1 3-3h13M7 21l-3-3 3-3m13-2v2a3 3 0 0 1-3 3H4',
  warn: 'M12 4 2.5 20h19L12 4Zm0 6v5m0 2.5h.01',
  phone: 'M8 3h8a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Zm3 15h2',
  play: 'M8 5v14l11-7L8 5Z',
  out: 'M14 5h5v5m0-5-8 8M10 6H5v13h13v-5',
  download: 'M12 4v11m0 0 4.5-4.5M12 15l-4.5-4.5M5 19.5h14',
} as const
export type IconName = keyof typeof PATHS

export const Icon = ({ name, size = 19 }: { name: IconName; size?: number }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={name === 'more' ? 3 : 1.8} strokeLinecap="round" strokeLinejoin="round" aria-hidden style={{ flex: 'none' }}>
    <path d={PATHS[name]} />
  </svg>
)

/** The open sheets, the last one on top. Everything outside of it is out of reach, also for screen readers. */
const sheets = shared<string[]>([])

/** Messages. The page and every sheet have a place for them, and the one on top shows them. */
export function Toasts({ sheet = '' }: { sheet?: string }) {
  const { toasts } = useStore()
  const top = sheets.use((open) => open.at(-1) ?? '')
  return (
    <div className="toasts" role="status">
      {top === sheet && toasts.map((toast) => <div key={toast.id} className={`toast ${toast.bad ? 'bad' : ''}`}>{toast.text}</div>)}
    </div>
  )
}

export function Sheet({ title, children, footer, onClose, wide, lead }: { title: ReactNode; children: ReactNode; footer?: ReactNode; onClose: () => void; wide?: number; lead?: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null)
  const name = useId()
  // A layout effect ends while the dialog is still in the page. Only then does closing it give the focus back to what opened it.
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    sheets.set([...sheets.get(), name])
    return () => {
      dialog.close()
      sheets.set(sheets.get().filter((open) => open !== name))
    }
  }, [name])
  return (
    <dialog ref={ref} aria-labelledby={name} onCancel={(event) => { if (event.target !== ref.current) return; event.preventDefault(); onClose() }} onPointerDown={(event) => event.target === ref.current && onClose()}>
      <div className="sheet" style={wide ? ({ '--wide': `${wide}px` } as React.CSSProperties) : undefined}>
        <header>
          {lead}
          <h2 id={name} className="clip">{title}</h2>
          <button type="button" className="btn quiet icon small" onClick={onClose} aria-label={t('Close')}><Icon name="close" /></button>
        </header>
        <div className="body">{children}</div>
        {footer && <footer>{footer}</footer>}
      </div>
      <Toasts sheet={name} />
    </dialog>
  )
}

export function Field({ label, help, children, required }: { label: string; help?: ReactNode; children: (id: string) => ReactNode; required?: boolean }) {
  const id = useId()
  return (
    <div className="field">
      <label htmlFor={id}>{label}{required && ' *'}</label>
      {children(id)}
      {help && <span className="help">{help}</span>}
    </div>
  )
}

export const Switch = ({ label, help, checked, onChange }: { label: string; help?: ReactNode; checked: boolean; onChange: (value: boolean) => void }) => (
  <label className="switch">
    <input type="checkbox" role="switch" checked={checked} onChange={(event) => onChange(event.target.checked)} />
    <span><span style={{ fontWeight: 600 }}>{label}</span>{help && <span className="small muted" style={{ display: 'block' }}>{help}</span>}</span>
  </label>
)

export function Segmented<T extends string>({ value, options, onChange, label, pairs }: { value: T; options: [T, string][]; onChange: (value: T) => void; label: string; /** Two in a row, for long words in a narrow place */ pairs?: boolean }) {
  return (
    <div className={`seg ${pairs ? 'pairs' : ''}`} role="group" aria-label={label}>
      {options.map(([key, name]) => <button type="button" key={key} aria-pressed={value === key} onClick={() => onChange(key)}>{name}</button>)}
    </div>
  )
}

/** The answers of a poll. A script may have sent them as one text with a line for each. */
export const answersOf = ({ answers }: Options): string[] => (Array.isArray(answers) ? answers.map(String) : String(answers ?? '').split('\n').filter(Boolean))

/** One field per answer. Empty ones are ignored. */
function Answers({ id, option, values, onChange }: { id: string; option: Option; values: string[]; onChange: (values: string[]) => void }) {
  const list = useRef<HTMLDivElement>(null)
  const rows = [...values, ...Array(Math.max(0, option.min_items - values.length)).fill('')] as string[]
  const more = rows.length < option.max_items
  const add = () => {
    onChange([...rows, ''])
    setTimeout(() => list.current?.querySelectorAll('input')[rows.length]?.focus())
  }
  return (
    <div ref={list} className="stack tight">
      {rows.map((value, index) => (
        <div key={index} className="row" style={{ gap: 6 }}>
          <input
            id={index ? undefined : id} className="input" value={value} aria-label={t('Answer {number}', { number: index + 1 })} placeholder={t('Answer {number}', { number: index + 1 })} autoComplete="off"
            onChange={(e) => onChange(rows.map((old, i) => (i === index ? e.target.value : old)))}
            onKeyDown={(e) => { if (e.key === 'Enter' && more && index === rows.length - 1 && value) { e.preventDefault(); add() } }}
          />
          {rows.length > option.min_items && <button type="button" className="btn quiet icon small" aria-label={t('Remove answer {number}', { number: index + 1 })} onClick={() => onChange(rows.filter((_, i) => i !== index))}><Icon name="close" size={15} /></button>}
        </div>
      ))}
      {more && <button type="button" className="btn small" style={{ justifySelf: 'start' }} onClick={add}>{t('Add an answer')}</button>}
      <span className="help">{t('Up to {count}, each with up to {length} characters.', { count: option.max_items, length: option.max_length })}{option.required && ` ${t('The same for all polls of this post.')}`}</span>
    </div>
  )
}

/** Renders the form fields a platform describes. */
export function OptionFields({ options, values, onChange, secret }: { options: Option[]; values: Options; onChange: (values: Options) => void; secret?: boolean }) {
  const set = (key: string, value: unknown) => onChange({ ...values, [key]: value })
  return (
    <>
      {options.map((option) => {
        const value = values[option.key] ?? option.default ?? ''
        if (option.kind === 'switch') return <Switch key={option.key} label={option.label} help={option.help} checked={Boolean(value)} onChange={(v) => set(option.key, v)} />
        return (
          <Field key={option.key} label={option.label} help={option.help} required={option.required}>
            {(id) =>
              option.kind === 'select' ? (
                <select id={id} className="input" value={String(value)} onChange={(e) => set(option.key, e.target.value)}>
                  {!option.choices.some((c) => c.value === String(value)) && <option value="">{t('Choose …')}</option>}
                  {option.choices.map((choice) => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
                </select>
              ) : option.kind === 'answers' ? (
                <Answers id={id} option={option} values={answersOf(values)} onChange={(answers) => set(option.key, answers)} />
              ) : option.kind === 'textarea' ? (
                <textarea id={id} className="input" value={String(value)} maxLength={option.max_length || undefined} onChange={(e) => set(option.key, e.target.value)} />
              ) : (
                <input
                  id={id} className="input" value={String(value)} maxLength={option.max_length || undefined} onChange={(e) => set(option.key, e.target.value)}
                  onBlur={() => option.key === 'link' && value && set(option.key, withScheme(String(value)))}
                  type={secret && /token|password|secret|key|webhook/i.test(option.key) ? 'password' : 'text'} autoComplete="off" spellCheck={!secret}
                  placeholder={option.kind === 'tags' ? t('one, two, three') : undefined}
                />
              )
            }
          </Field>
        )
      })}
    </>
  )
}

/** The current time, renewed by itself, so that "in 5 min" does not stay on the screen for hours. */
export function useNow(): number {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 20_000)
    return () => clearInterval(timer)
  }, [])
  return now
}

const STATUS: Record<TargetStatus | 'scheduled' | 'live' | 'filling', [Text, string]> = {
  filling: ['Filling in', 'air'],
  draft: ['Draft', ''], live: ['Waits for your stream', ''], scheduled: ['Planned', ''], queued: ['Planned', ''], running: ['On air now', 'air'], done: ['Posted', 'ok'], failed: ['Failed', 'bad'],
  uncertain: ['Check it', 'warn'], waiting: ['Your turn', 'air'], missed: ['Missed', 'warn'], cancelled: ['Cancelled', ''],
}
export const Status = ({ value }: { value: keyof typeof STATUS }) => <span className={`tag ${STATUS[value][1]}`}>{t(STATUS[value][0])}</span>

export const Empty = ({ title, children }: { title: string; children: ReactNode }) => <div className="empty"><h2>{title}</h2>{children}</div>
