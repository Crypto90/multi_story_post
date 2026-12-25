import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { del, get, post as send, put } from '../api'
import { PhoneForm } from '../Live'
import { useStore } from '../store'
import { setTheme, theme } from '../theme'
import { deviceZone, sameClock, showMoment, WEEKDAYS, zoneName } from '../time'
import type { ApiKey, Brand, Settings, Slot } from '../types'
import { Field, Icon, Segmented, Sheet, Switch } from '../ui'
import { Backup } from './Backup'
import { GoingLive } from './GoingLive'

export function SettingsPage({ onSignedOut }: { onSignedOut: () => void }) {
  const store = useStore()
  const save = (change: Partial<Settings>, done = 'Saved') => store.act(async () => { await put('/settings', change); await store.reload('settings', 'state', 'posts') }, done)
  const signOut = async () => { if (await store.act(() => send('/logout'))) onSignedOut() }
  return (
    <>
      <div className="top"><h1>Settings</h1><button className="btn quiet" onClick={signOut}>Sign out</button></div>
      <div className="stack" style={{ gap: 18, maxWidth: 860 }}>
        <section className="panel"><Switch label="Pause everything" help="Nothing is published until you turn this off. Posts that become too old meanwhile are marked as missed." checked={store.settings.pause} onChange={(pause) => save({ pause }, pause ? 'Paused' : 'Running again')} /></section>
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

function Brands() {
  const store = useStore()
  const [open, setOpen] = useState<Brand | 'new' | null>(null)
  const current = open && open !== 'new' ? store.brand(open.id) : undefined
  return (
    <section className="panel stack">
      <div className="row"><h2 className="grow">Brands and posting times</h2><button className="btn small" onClick={() => setOpen('new')}><Icon name="plus" size={16} />Add brand</button></div>
      <p className="muted small">A brand groups the accounts that belong together: a business, a channel, a client. Its posting times are what “Next free slot” fills.</p>
      <ul className="needs">
        {store.brands.map((brand) => (
          <li key={brand.id}>
            <span className="swatch" style={{ background: brand.color }} />
            <div className="grow"><b>{brand.name}</b><div className="small muted">{brand.slots.length ? `${brand.slots.length} posting times a week` : 'No posting times yet'}, {store.accounts.filter((account) => account.brand_id === brand.id).length} accounts</div></div>
            <button className="btn small" onClick={() => setOpen(brand)}>Edit</button>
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
      if (typed && !(snippet.name.trim() && snippet.text.trim())) throw new Error('The text block needs a name and a text')
      const saved = brand ? await put<Brand>(`/brands/${brand.id}`, { name, color }) : await send<Brand>('/brands', { name, color })
      await put(`/brands/${brand?.id ?? saved.id}/slots`, { slots })
      if (typed) await send('/snippets', { brand_id: brand?.id ?? saved.id, ...snippet })
      await store.reload('brands')
    }, 'Saved')
    if (ok) onClose()
  }
  const remove = async () => { if (confirm(`Delete the brand ${brand!.name}?`) && (await store.act(() => del(`/brands/${brand!.id}`), 'Brand deleted'))) onClose() }
  const addSnippet = (event: FormEvent) => {
    event.preventDefault()
    store.act(async () => { await send('/snippets', { brand_id: brand!.id, ...snippet }); await store.reload('brands'); setSnippet({ name: '', text: '' }) })
  }
  return (
    <Sheet title={brand ? brand.name : 'New brand'} wide={860} onClose={onClose} footer={
      <>
        {brand && store.brands.length > 1 && <button className="btn quiet danger" style={{ marginRight: 'auto' }} onClick={remove}>Delete</button>}
        <button className="btn main-action" disabled={!name.trim()} onClick={save}>Save</button>
      </>
    }>
      <div className="row" style={{ alignItems: 'end' }}>
        <div className="grow"><Field label="Name">{(id) => <input id={id} className="input" autoFocus={!brand} maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />}</Field></div>
        <Field label="Color">{(id) => <input id={id} className="input" style={{ width: 62, padding: 4 }} type="color" value={color} onChange={(e) => setColor(e.target.value)} />}</Field>
      </div>
      <div className="stack">
        <h3>Posting times</h3>
        <div className="row wrap">
          <input className="input" style={{ width: 'auto' }} type="time" aria-label="Time" value={time} onChange={(e) => e.target.value && setTime(e.target.value)} />
          <button type="button" className="btn small" onClick={() => add([0, 1, 2, 3, 4, 5, 6])}>Every day</button>
          <button type="button" className="btn small" onClick={() => add([0, 1, 2, 3, 4])}>Monday to Friday</button>
          <button type="button" className="btn small" onClick={() => add([5, 6])}>Weekend</button>
        </div>
        <div className="slots">
          {WEEKDAYS.map((day, index) => (
            <div key={day}>
              <span className="label">{day}</span>
              {slots.filter((slot) => slot.weekday === index).map((slot) => <span key={slot.time} className="slot">{slot.time}<button type="button" className="btn quiet icon small" aria-label={`Remove ${day} ${slot.time}`} onClick={() => setSlots(slots.filter((other) => other !== slot))}><Icon name="close" size={14} /></button></span>)}
              <button type="button" className="btn quiet small" aria-label={`Add ${time} on ${day}`} onClick={() => add([index])}><Icon name="plus" size={14} />{time}</button>
            </div>
          ))}
        </div>
      </div>
      {brand && (
        <div className="stack">
          <h3>Text blocks</h3>
          <p className="small muted">Hashtags, links or a signature you need again and again. One click inserts them while writing.</p>
          {brand.snippets.map((item) => <div key={item.id} className="row"><b>{item.name}</b><span className="grow clip muted">{item.text}</span><button type="button" className="btn quiet icon small" aria-label={`Delete ${item.name}`} onClick={() => store.act(() => del(`/snippets/${item.id}`))}><Icon name="trash" size={16} /></button></div>)}
          <form className="row wrap" onSubmit={addSnippet}>
            <input className="input" style={{ width: 150 }} required maxLength={80} placeholder="Name" aria-label="Name of the text block" value={snippet.name} onChange={(e) => setSnippet({ ...snippet, name: e.target.value })} />
            <input className="input grow" style={{ minWidth: 180 }} required placeholder="#streamer #live" aria-label="Text" value={snippet.text} onChange={(e) => setSnippet({ ...snippet, text: e.target.value })} />
            <button className="btn">Add</button>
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
      <h2>Schedule and messages</h2>
      <div className="side-by-side">
        <Field label="Time zone" help={abroad ? `This device is set to ${zoneName(here)}` : undefined}>{(id) => <select id={id} className="input" value={draft.timezone} onChange={(e) => set({ timezone: e.target.value })}>{!zones.includes(draft.timezone) && <option>{draft.timezone}</option>}{zones.map((zone) => <option key={zone}>{zone}</option>)}</select>}</Field>
        <Field label="Publish late posts up to" help="If the computer was off, older posts are marked as missed.">
          {(id) => <select id={id} className="input" value={draft.grace_minutes} onChange={(e) => set({ grace_minutes: Number(e.target.value) })}>{[...new Set([15, 60, 180, 720, 1440, draft.grace_minutes])].sort((a, b) => a - b).map((value) => <option key={value} value={value}>{value < 60 ? `${value} minutes` : value === 60 ? '1 hour' : `${+(value / 60).toFixed(1)} hours`} late</option>)}</select>}
        </Field>
      </div>
      <Field label="Message address" help="Castwerk tells you when a post is ready for you or failed. Works with a Discord webhook, an ntfy topic such as https://ntfy.sh/your-secret-topic, or any address that takes a plain text message.">
        {(id) => <input id={id} className="input" type="url" autoComplete="off" placeholder="https://" value={draft.notify_url} onChange={(e) => set({ notify_url: e.target.value })} />}
      </Field>
      <div className="side-by-side">
        <Field label="Tell me">{(id) => <select id={id} className="input" value={draft.notify_on} onChange={(e) => set({ notify_on: e.target.value as Settings['notify_on'] })}><option value="problems">When I am needed or something fails</option><option value="all">About every post</option><option value="never">Never</option></select>}</Field>
        <Field label="Space for converted files" help="The oldest are deleted first. Your originals stay.">{(id) => <select id={id} className="input" value={draft.cache_gb} onChange={(e) => set({ cache_gb: Number(e.target.value) })}>{[...new Set([5, 10, 20, 50, 100, draft.cache_gb])].sort((a, b) => a - b).map((value) => <option key={value} value={value}>{value} GB</option>)}</select>}</Field>
      </div>
      <div className="row wrap"><button className="btn main-action">Save</button>{store.settings.notify_url && <button type="button" className="btn" onClick={() => store.act(() => send('/settings/test-notification'), 'Test message sent')}>Send a test message</button>}</div>
    </form>
  )
}

const Phone = () => (
  <section className="panel stack">
    <h2>Android phone</h2>
    <p className="muted small">Some stories can only be posted from an app. Castwerk uses a phone in your network, an emulator or BlueStacks for them. Turn on wireless debugging in the developer options of the phone. For BlueStacks on the same computer, turn on Android Debug Bridge and use host.docker.internal:5555. An account can also have a phone of its own, see “Phone” on its card.</p>
    <PhoneForm />
  </section>
)

function Appearance() {
  const [value, setValue] = useState(theme)
  return (
    <section className="panel row wrap">
      <div className="grow"><h2>Appearance</h2><p className="small muted">Remembered on this device</p></div>
      <Segmented label="Appearance" value={value} onChange={(next) => { setTheme(next); setValue(next) }} options={[['auto', 'Automatic'], ['light', 'Light'], ['dark', 'Dark']]} />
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
  const remove = (key: ApiKey) => confirm(`Delete the key ${key.name}? Scripts that use it stop working.`) && store.act(async () => { await del(`/keys/${key.id}`); load() }, 'Key deleted')
  const field = useRef<HTMLInputElement>(null)
  // Without https there is no navigator.clipboard.
  const byHand = () => {
    field.current?.select()
    if (document.execCommand('copy')) store.say('Copied')
    else store.say('This browser does not let Castwerk copy. The key is selected now, copy it by hand.', true)
  }
  const copy = () => (navigator.clipboard ? navigator.clipboard.writeText(fresh).then(() => store.say('Copied'), byHand) : byHand())
  return (
    <section className="panel stack">
      <h2>API keys for scripts</h2>
      <p className="muted small">With a key, your own scripts can upload files, plan posts and read their status. A key cannot open accounts or change settings. docs/API.md in the project shows examples.</p>
      {keys.map((key) => (
        <div key={key.id} className="row">
          <div className="grow"><b>{key.name}</b><div className="small muted">Ends with {key.ending}, {key.used_at ? `last used ${showMoment(key.used_at, store.settings.timezone)}` : 'never used'}</div></div>
          <button className="btn small quiet danger" onClick={() => remove(key)}>Delete</button>
        </div>
      ))}
      <form className="row" onSubmit={add}>
        <input className="input grow" required maxLength={80} aria-label="Name of the key" placeholder="What is it for? For example: stream script" value={name} onChange={(e) => setName(e.target.value)} />
        <button className="btn">Create key</button>
      </form>
      {fresh && (
        <Sheet title="Your new key" onClose={() => setFresh('')} footer={<><button className="btn" onClick={copy}><Icon name="copy" size={17} />Copy</button><button className="btn main-action" onClick={() => setFresh('')}>I saved it</button></>}>
          <p>Copy it now. Castwerk stores only a fingerprint of it and cannot show it again.</p>
          <input ref={field} className="input" readOnly aria-label="New key" value={fresh} onFocus={(e) => e.target.select()} />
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
    if (await store.act(() => send('/password', value), 'Password changed. Other devices are signed out.')) setValue({ current: '', password: '' })
  }
  return (
    <form className="panel stack" onSubmit={save}>
      <h2>Password of this web interface</h2>
      <div className="side-by-side">
        <Field label="Current password">{(id) => <input id={id} className="input" type="password" required autoComplete="current-password" value={value.current} onChange={(e) => setValue({ ...value, current: e.target.value })} />}</Field>
        <Field label="New password" help="At least 10 characters">{(id) => <input id={id} className="input" type="password" required minLength={10} autoComplete="new-password" value={value.password} onChange={(e) => setValue({ ...value, password: e.target.value })} />}</Field>
      </div>
      <button className="btn" style={{ justifySelf: 'start' }}>Change password</button>
    </form>
  )
}

function About() {
  const { state } = useStore()
  const parts: [string, boolean | null | undefined, string, string][] = [
    ['Browser', state.browser, 'Ready', 'Missing: accounts that need a browser will not work'],
    ['Browser sandbox', state.sandbox, 'On', state.sandbox === false ? 'Off: start the container with the supplied seccomp file' : 'Known after the first window'],
    ['Video conversion', state.ffmpeg, 'Ready', 'Missing'],
    ['Phone tools', state.adb, 'Ready', 'Missing'],
  ]
  return (
    <section className="panel stack">
      <h2>Castwerk {state.version}</h2>
      <ul className="stack tight">{parts.map(([name, ok, good, bad]) => <li key={name} className="row"><span className={`dot ${ok ? '' : ok === null ? 'warn' : 'bad'}`} /><b>{name}</b><span className="muted small">{ok ? good : bad}</span></li>)}</ul>
    </section>
  )
}
