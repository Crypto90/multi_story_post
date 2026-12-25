import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { del, get, post as send, put } from '../api'
import { t, type Text } from '../language'
import { PhoneForm } from '../Live'
import { useStore } from '../store'
import { setTheme, theme } from '../theme'
import { decimal, deviceZone, sameClock, showMoment, WEEKDAYS, zoneName } from '../time'
import type { ApiKey, Brand, Settings, Slot } from '../types'
import { Field, Icon, Segmented, Sheet, Switch } from '../ui'
import { Backup } from './Backup'
import { GoingLive } from './GoingLive'

export function SettingsPage({ onSignedOut }: { onSignedOut: () => void }) {
  const store = useStore()
  const save = (change: Partial<Settings>, done = t('Saved')) => store.act(async () => { await put('/settings', change); await store.reload('settings', 'state', 'posts') }, done)
  const signOut = async () => { if (await store.act(() => send('/logout'))) onSignedOut() }
  return (
    <>
      <div className="top"><h1>{t('Settings')}</h1><button className="btn quiet" onClick={signOut}>{t('Sign out')}</button></div>
      <div className="stack" style={{ gap: 18, maxWidth: 860 }}>
        <section className="panel"><Switch label={t('Pause everything')} help={t('Nothing is published until you turn this off. Posts that become too old meanwhile are marked as missed.')} checked={store.settings.pause} onChange={(pause) => save({ pause }, pause ? t('Paused') : t('Running again'))} /></section>
        <Appearance />
        <Brands />
        <General save={save} />
        <GoingLive />
        <Phone />
        <Keys />
        <Backup />
        <Password />
        <About />
      </div>
    </>
  )
}

const timesOf = (count: number) => (!count ? t('No posting times yet') : count === 1 ? t('1 posting time a week') : t('{count} posting times a week', { count }))
const accountsOf = (count: number) => (count === 1 ? t('1 account') : t('{count} accounts', { count }))

function Brands() {
  const store = useStore()
  const [open, setOpen] = useState<Brand | 'new' | null>(null)
  const current = open && open !== 'new' ? store.brand(open.id) : undefined
  return (
    <section className="panel stack">
      <div className="row"><h2 className="grow">{t('Brands and posting times')}</h2><button className="btn small" onClick={() => setOpen('new')}><Icon name="plus" size={16} />{t('Add brand')}</button></div>
      <p className="muted small">{t('A brand groups the accounts that belong together: a business, a channel, a client. Its posting times are what “Next free slot” fills.')}</p>
      <ul className="needs">
        {store.brands.map((brand) => (
          <li key={brand.id}>
            <span className="swatch" style={{ background: brand.color }} />
            <div className="grow"><b>{brand.name}</b><div className="small muted">{timesOf(brand.slots.length)}, {accountsOf(store.accounts.filter((account) => account.brand_id === brand.id).length)}</div></div>
            <button className="btn small" onClick={() => setOpen(brand)}>{t('Edit')}</button>
          </li>
        ))}
      </ul>
      {open && (open === 'new' || current) && <BrandSheet key={current?.id ?? 'new'} brand={current} onClose={() => setOpen(null)} />}
    </section>
  )
}

function BrandSheet({ brand, onClose }: { brand?: Brand; onClose: () => void }) {
  const store = useStore()
  const [name, setName] = useState(brand?.name ?? '')
  const [color, setColor] = useState(brand?.color ?? '#2f7de1')
  const [slots, setSlots] = useState<Slot[]>(brand?.slots ?? [])
  const [time, setTime] = useState('18:00')
  const [snippet, setSnippet] = useState({ name: '', text: '' })
  const add = (days: number[]) => setSlots((old) => [...old, ...days.filter((day) => !old.some((slot) => slot.weekday === day && slot.time === time)).map((weekday) => ({ weekday, time }))].sort((a, b) => a.time.localeCompare(b.time)))

  const save = async () => {
    const ok = await store.act(async () => {
      const typed = snippet.name.trim() || snippet.text.trim()
      if (typed && !(snippet.name.trim() && snippet.text.trim())) throw new Error(t('The text block needs a name and a text'))
      const saved = brand ? await put<Brand>(`/brands/${brand.id}`, { name, color }) : await send<Brand>('/brands', { name, color })
      await put(`/brands/${brand?.id ?? saved.id}/slots`, { slots })
      if (typed) await send('/snippets', { brand_id: brand?.id ?? saved.id, ...snippet })
      await store.reload('brands')
    }, t('Saved'))
    if (ok) onClose()
  }
  const remove = async () => { if (confirm(t('Delete the brand {name}?', { name: brand!.name })) && (await store.act(() => del(`/brands/${brand!.id}`), t('Brand deleted')))) onClose() }
  const addSnippet = (event: FormEvent) => {
    event.preventDefault()
    store.act(async () => { await send('/snippets', { brand_id: brand!.id, ...snippet }); await store.reload('brands'); setSnippet({ name: '', text: '' }) })
  }
  return (
    <Sheet title={brand ? brand.name : t('New brand')} wide={860} onClose={onClose} footer={
      <>
        {brand && store.brands.length > 1 && <button className="btn quiet danger" style={{ marginRight: 'auto' }} onClick={remove}>{t('Delete')}</button>}
        <button className="btn main-action" disabled={!name.trim()} onClick={save}>{t('Save')}</button>
      </>
    }>
      <div className="row" style={{ alignItems: 'end' }}>
        <div className="grow"><Field label={t('Name')}>{(id) => <input id={id} className="input" autoFocus={!brand} maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />}</Field></div>
        <Field label={t('Color')}>{(id) => <input id={id} className="input" style={{ width: 62, padding: 4 }} type="color" value={color} onChange={(e) => setColor(e.target.value)} />}</Field>
      </div>
      <div className="stack">
        <h3>{t('Posting times')}</h3>
        <div className="row wrap">
          <input className="input" style={{ width: 'auto' }} type="time" aria-label={t('Time')} value={time} onChange={(e) => e.target.value && setTime(e.target.value)} />
          <button type="button" className="btn small" onClick={() => add([0, 1, 2, 3, 4, 5, 6])}>{t('Every day')}</button>
          <button type="button" className="btn small" onClick={() => add([0, 1, 2, 3, 4])}>{t('Monday to Friday')}</button>
          <button type="button" className="btn small" onClick={() => add([5, 6])}>{t('Weekend')}</button>
        </div>
        <div className="slots">
          {WEEKDAYS.map((day, index) => (
            <div key={day}>
              <span className="label">{t(day)}</span>
              {slots.filter((slot) => slot.weekday === index).map((slot) => <span key={slot.time} className="slot">{slot.time}<button type="button" className="btn quiet icon small" aria-label={t('Remove {day} {time}', { day: t(day), time: slot.time })} onClick={() => setSlots(slots.filter((other) => other !== slot))}><Icon name="close" size={14} /></button></span>)}
              <button type="button" className="btn quiet small" aria-label={t('Add {time} on {day}', { time, day: t(day) })} onClick={() => add([index])}><Icon name="plus" size={14} />{time}</button>
            </div>
          ))}
        </div>
      </div>
      {brand && (
        <div className="stack">
          <h3>{t('Text blocks')}</h3>
          <p className="small muted">{t('Hashtags, links or a signature you need again and again. One click inserts them while writing.')}</p>
          {brand.snippets.map((item) => <div key={item.id} className="row"><b>{item.name}</b><span className="grow clip muted">{item.text}</span><button type="button" className="btn quiet icon small" aria-label={t('Delete {name}', { name: item.name })} onClick={() => store.act(() => del(`/snippets/${item.id}`))}><Icon name="trash" size={16} /></button></div>)}
          <form className="row wrap" onSubmit={addSnippet}>
            <input className="input" style={{ width: 150 }} required maxLength={80} placeholder={t('Name')} aria-label={t('Name of the text block')} value={snippet.name} onChange={(e) => setSnippet({ ...snippet, name: e.target.value })} />
            <input className="input grow" style={{ minWidth: 180 }} required placeholder="#streamer #live" aria-label={t('Text')} value={snippet.text} onChange={(e) => setSnippet({ ...snippet, text: e.target.value })} />
            <button className="btn">{t('Add')}</button>
          </form>
        </div>
      )}
    </Sheet>
  )
}

function General({ save }: { save: (change: Partial<Settings>) => void }) {
  const store = useStore()
  const [draft, setDraft] = useState(store.settings)
  const set = (change: Partial<Settings>) => setDraft({ ...draft, ...change })
  const zones = Intl.supportedValuesOf('timeZone')
  const { pause: _pause, ...rest } = draft
  const here = deviceZone()
  const abroad = here && !sameClock(new Date(), here, draft.timezone)
  return (
    <form className="panel stack" onSubmit={(event) => { event.preventDefault(); save(rest) }}>
      <h2>{t('Schedule and messages')}</h2>
      <div className="side-by-side">
        <Field label={t('Time zone')} help={abroad ? t('This device is set to {zone}', { zone: zoneName(here) }) : undefined}>{(id) => <select id={id} className="input" value={draft.timezone} onChange={(e) => set({ timezone: e.target.value })}>{!zones.includes(draft.timezone) && <option>{draft.timezone}</option>}{zones.map((zone) => <option key={zone}>{zone}</option>)}</select>}</Field>
        <Field label={t('Publish late posts up to')} help={t('If the computer was off, older posts are marked as missed.')}>
          {(id) => <select id={id} className="input" value={draft.grace_minutes} onChange={(e) => set({ grace_minutes: Number(e.target.value) })}>{[...new Set([15, 60, 180, 720, 1440, draft.grace_minutes])].sort((a, b) => a - b).map((value) => <option key={value} value={value}>{value < 60 ? t('{count} minutes late', { count: value }) : value === 60 ? t('1 hour late') : t('{count} hours late', { count: decimal(value / 60) })}</option>)}</select>}
        </Field>
      </div>
      <Field label={t('Message address')} help={t('Castwerk tells you when a post is ready for you or failed. Works with a Discord webhook, an ntfy topic such as https://ntfy.sh/your-secret-topic, or any address that takes a plain text message.')}>
        {(id) => <input id={id} className="input" type="url" autoComplete="off" placeholder="https://" value={draft.notify_url} onChange={(e) => set({ notify_url: e.target.value })} />}
      </Field>
      <div className="side-by-side">
        <Field label={t('Tell me')}>{(id) => <select id={id} className="input" value={draft.notify_on} onChange={(e) => set({ notify_on: e.target.value as Settings['notify_on'] })}><option value="problems">{t('When I am needed or something fails')}</option><option value="all">{t('About every post')}</option><option value="never">{t('Never')}</option></select>}</Field>
        <Field label={t('Space for converted files')} help={t('The oldest are deleted first. Your originals stay.')}>{(id) => <select id={id} className="input" value={draft.cache_gb} onChange={(e) => set({ cache_gb: Number(e.target.value) })}>{[...new Set([5, 10, 20, 50, 100, draft.cache_gb])].sort((a, b) => a - b).map((value) => <option key={value} value={value}>{value} GB</option>)}</select>}</Field>
      </div>
      <div className="row wrap"><button className="btn main-action">{t('Save')}</button>{store.settings.notify_url && <button type="button" className="btn" onClick={() => store.act(() => send('/settings/test-notification'), t('Test message sent'))}>{t('Send a test message')}</button>}</div>
    </form>
  )
}

const Phone = () => (
  <section className="panel stack">
    <h2>{t('Android phone')}</h2>
    <p className="muted small">{t('Some stories can only be posted from an app. Castwerk uses a phone in your network, an emulator or BlueStacks for them. Turn on wireless debugging in the developer options of the phone. For BlueStacks on the same computer, turn on Android Debug Bridge and use host.docker.internal:5555. An account can also have a phone of its own, see “Phone” on its card.')}</p>
    <PhoneForm />
  </section>
)

function Appearance() {
  const { act, settings } = useStore()
  const [value, setValue] = useState(theme)
  // Texts are fixed when they are drawn, so a new language needs a new page.
  const speak = async (language: Settings['language']) => {
    if (language !== settings.language && (await act(() => put('/settings', { language })))) location.reload()
  }
  return (
    <section className="panel stack">
      <div className="row wrap">
        <div className="grow" style={{ minWidth: 180 }}><h2>{t('Appearance')}</h2><p className="small muted">{t('Remembered on this device')}</p></div>
        <Segmented label={t('Appearance')} value={value} onChange={(next) => { setTheme(next); setValue(next) }} options={[['auto', t('Automatic')], ['light', t('Light')], ['dark', t('Dark')]]} />
      </div>
      <div className="row wrap">
        <div className="grow" style={{ minWidth: 180 }}><h3>{t('Language')}</h3><p className="small muted">{t('Also for messages on your phone or in Discord')}</p></div>
        <Segmented label={t('Language')} value={settings.language} onChange={speak} options={[['', t('Automatic')], ['en', 'English'], ['de', 'Deutsch']]} />
      </div>
    </section>
  )
}

function Keys() {
  const store = useStore()
  const [keys, setKeys] = useState<ApiKey[]>([])
  const [name, setName] = useState('')
  const [fresh, setFresh] = useState('')
  const load = useCallback(() => void get<ApiKey[]>('/keys').then(setKeys, () => {}), [])
  useEffect(load, [load])
  const add = (event: FormEvent) => {
    event.preventDefault()
    store.act(async () => { setFresh((await send<{ key: string }>('/keys', { name })).key); setName(''); load() })
  }
  const remove = (key: ApiKey) => confirm(t('Delete the key {name}? Scripts that use it stop working.', { name: key.name })) && store.act(async () => { await del(`/keys/${key.id}`); load() }, t('Key deleted'))
  const field = useRef<HTMLInputElement>(null)
  // Without https there is no navigator.clipboard.
  const byHand = () => {
    field.current?.select()
    if (document.execCommand('copy')) store.say(t('Copied'))
    else store.say(t('This browser does not let Castwerk copy. The key is selected now, copy it by hand.'), true)
  }
  const copy = () => (navigator.clipboard ? navigator.clipboard.writeText(fresh).then(() => store.say(t('Copied')), byHand) : byHand())
  return (
    <section className="panel stack">
      <h2>{t('API keys for scripts')}</h2>
      <p className="muted small">{t('With a key, your own scripts can upload files, plan posts and read their status. A key cannot open accounts or change settings. docs/API.md in the project shows examples.')}</p>
      {keys.map((key) => (
        <div key={key.id} className="row">
          <div className="grow"><b>{key.name}</b><div className="small muted">{key.scope === 'live' && `${t('Can only report that you are live.')} `}{key.used_at ? t('Ends with {ending}, last used {when}', { ending: key.ending, when: showMoment(key.used_at, store.settings.timezone) }) : t('Ends with {ending}, never used', { ending: key.ending })}</div></div>
          <button className="btn small quiet danger" onClick={() => remove(key)}>{t('Delete')}</button>
        </div>
      ))}
      <form className="row" onSubmit={add}>
        <input className="input grow" required maxLength={80} aria-label={t('Name of the key')} placeholder={t('What is it for? For example: stream script')} value={name} onChange={(e) => setName(e.target.value)} />
        <button className="btn">{t('Create key')}</button>
      </form>
      {fresh && (
        <Sheet title={t('Your new key')} onClose={() => setFresh('')} footer={<><button className="btn" onClick={copy}><Icon name="copy" size={17} />{t('Copy')}</button><button className="btn main-action" onClick={() => setFresh('')}>{t('I saved it')}</button></>}>
          <p>{t('Copy it now. Castwerk stores only a fingerprint of it and cannot show it again.')}</p>
          <input ref={field} className="input" readOnly aria-label={t('New key')} value={fresh} onFocus={(e) => e.target.select()} />
        </Sheet>
      )}
    </section>
  )
}

function Password() {
  const store = useStore()
  const [value, setValue] = useState({ current: '', password: '' })
  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (await store.act(() => send('/password', value), t('Password changed. Other devices are signed out.'))) setValue({ current: '', password: '' })
  }
  return (
    <form className="panel stack" onSubmit={save}>
      <h2>{t('Password of this web interface')}</h2>
      <div className="side-by-side">
        <Field label={t('Current password')}>{(id) => <input id={id} className="input" type="password" required autoComplete="current-password" value={value.current} onChange={(e) => setValue({ ...value, current: e.target.value })} />}</Field>
        <Field label={t('New password')} help={t('At least 10 characters')}>{(id) => <input id={id} className="input" type="password" required minLength={10} autoComplete="new-password" value={value.password} onChange={(e) => setValue({ ...value, password: e.target.value })} />}</Field>
      </div>
      <button className="btn" style={{ justifySelf: 'start' }}>{t('Change password')}</button>
    </form>
  )
}

function About() {
  const { state } = useStore()
  const parts: [Text, boolean | null | undefined, Text, Text][] = [
    ['Browser', state.browser, 'Ready', 'Missing: accounts that need a browser will not work'],
    ['Browser sandbox', state.sandbox, 'On', state.sandbox === false ? 'Off: start the container with the supplied seccomp file' : 'Known after the first window'],
    ['Video conversion', state.ffmpeg, 'Ready', 'Missing'],
    ['Phone tools', state.adb, 'Ready', 'Missing'],
  ]
  return (
    <section className="panel stack">
      <h2>Castwerk {state.version}</h2>
      <ul className="stack tight">{parts.map(([name, ok, good, bad]) => <li key={name} className="row"><span className={`dot ${ok ? '' : ok === null ? 'warn' : 'bad'}`} /><b>{t(name)}</b><span className="muted small">{t(ok ? good : bad)}</span></li>)}</ul>
    </section>
  )
}
