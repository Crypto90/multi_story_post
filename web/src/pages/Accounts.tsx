import { useId, useState, type FormEvent } from 'react'
import { del, patch, post as send } from '../api'
import { t, type Text } from '../language'
import { BrowserScreen, PhoneForm, PhoneTag, usePhone } from '../Live'
import { useStore } from '../store'
import { showMoment } from '../time'
import type { Account, Method, Option, Options, Platform } from '../types'
import { Badge, Empty, Field, Icon, OptionFields, Sheet } from '../ui'
import { Checkup } from './Checkup'

const RISK = { low: ['Low risk', 'ok'], medium: ['Some risk', 'warn'], high: ['High risk', 'bad'] } as const
const METHOD: Record<Method, Text> = { browser: 'You sign in through a browser window', token: 'Official and free, with a key you create', phone: 'Through your Android phone' }

export function Accounts() {
  const store = useStore()
  const [adding, setAdding] = useState(false)
  const [editing, setEditing] = useState(0)
  const [window, setWindow] = useState(0)
  const [phone, setPhone] = useState(0)
  const edited = store.account(editing)
  const shown = store.account(window)
  const called = store.account(phone)

  const open = async (account: Account) => {
    if (await store.act(() => send(`/accounts/${account.id}/window`))) setWindow(account.id)
  }
  return (
    <>
      <div className="top"><h1>{t('Accounts')}</h1><button className="btn main-action" onClick={() => setAdding(true)}><Icon name="plus" />{t('Add account')}</button></div>
      {!store.accounts.length && <Empty title={t('No accounts yet')}><p>{t('Add as many as you like, also several of the same platform. Every account gets its own separate browser, so they never mix.')}</p></Empty>}
      {store.accounts.length > 0 && <Checkup />}
      {store.brands.map((brand) => {
        const accounts = store.accounts.filter((account) => account.brand_id === brand.id)
        if (!accounts.length) return null
        return (
          <section key={brand.id} className="stack">
            <h2 className="brandline"><span className="swatch" style={{ background: brand.color }} />{brand.name}</h2>
            <div className="grid">
              {accounts.map((account) => <AccountCard key={account.id} account={account} onOpen={() => open(account)} onEdit={() => setEditing(account.id)} onPhone={() => setPhone(account.id)} />)}
            </div>
          </section>
        )
      })}
      {adding && <AddSheet onClose={() => setAdding(false)} onAdded={(account, platform) => { setAdding(false); if (platform.method === 'browser') open(account) }} />}
      {edited && <EditSheet account={edited} onClose={() => setEditing(0)} />}
      {shown && <WindowSheet account={shown} onClose={() => setWindow(0)} />}
      {called && (
        <Sheet title={t('Phone of {name}', { name: called.label })} wide={560} onClose={() => setPhone(0)}>
          <p className="small muted">{t('The app on the phone posts with the account that is signed in there. For several accounts of one platform, connect a phone or emulator for each of them.')}</p>
          <PhoneForm accountId={called.id} onChange={() => store.reload('accounts')} />
        </Sheet>
      )}
    </>
  )
}

function AccountCard({ account, onOpen, onEdit, onPhone }: { account: Account; onOpen: () => void; onEdit: () => void; onPhone: () => void }) {
  const store = useStore()
  const platform = store.platform(account.platform)
  const [busy, setBusy] = useState(false)
  const check = async () => {
    setBusy(true)
    let found: Account | undefined
    if (await store.act(async () => { found = await send<Account>(`/accounts/${account.id}/check`) })) store.say(found!.status_note || (found!.status === 'connected' ? t('{name} is connected', { name: account.label }) : t('{name} is not signed in', { name: account.label })), found!.status !== 'connected' || !!found!.status_note)
    setBusy(false)
  }
  const trust = () => store.act(() => send(`/accounts/${account.id}/check?signed_in=true`), t('Saved. Rehearse a post to be sure.'))
  const browser = platform?.method === 'browser'
  const connected = account.status === 'connected'
  return (
    <article className="panel acc">
      <div className="row">
        <Badge platform={platform} size={38} />
        <div className="grow"><h3 className="clip">{account.label}</h3><div className="small muted clip">{account.handle || platform?.name}</div></div>
        {account.checking ? <span className="tag">{t('Being checked')}</span> : account.busy ? <span className="tag air">{t('On air')}</span> : connected ? <span className="tag ok">{t('Connected')}</span> : <span className="tag warn">{browser ? t('Not signed in') : t('Not connected')}</span>}
      </div>
      {account.status_note && <p className={`note ${connected ? 'warn' : 'bad'}`}>{account.status_note}</p>}
      <div className="row wrap">
        {browser && <button className={`btn small ${connected ? '' : 'main-action'}`} disabled={account.busy && !account.checking} onClick={onOpen}><Icon name="window" size={16} />{connected || account.window ? t('Open window') : t('Sign in')}</button>}
        {platform?.types.some((type) => type.method === 'phone') && <button className={`btn small ${browser ? 'quiet' : ''}`} onClick={onPhone}><Icon name="phone" size={16} />{t('Phone')}</button>}
        {browser && !connected && account.checked_at && <button className="btn small quiet" title={t('If the site shows you as signed in but Castwerk does not notice')} onClick={trust}>{t('I am signed in')}</button>}
        <button className="btn small quiet" disabled={busy || account.window} onClick={check}>{t('Check')}</button>
        <button className="btn small quiet" onClick={onEdit}>{t('Settings')}</button>
      </div>
      {account.checked_at && <p className="small muted">{t('Checked {when}', { when: showMoment(account.checked_at, store.settings.timezone) })}</p>}
    </article>
  )
}

function WindowSheet({ account, onClose }: { account: Account; onClose: () => void }) {
  const store = useStore()
  const [busy, setBusy] = useState(false)
  const finish = async () => {
    setBusy(true)
    let found: Account | undefined
    const ok = await store.act(async () => { found = await del<Account>(`/accounts/${account.id}/window`) })
    setBusy(false)
    if (!ok) return
    store.say(found!.status === 'connected' ? t('{name} is connected', { name: account.label }) : t('{name} is not signed in yet', { name: account.label }), found!.status !== 'connected')
    onClose()
  }
  return (
    <Sheet title={account.label} wide={1180} lead={<Badge platform={store.platform(account.platform)} size={28} />} onClose={onClose} footer={
      <>
        <span className="small muted grow" style={{ minWidth: 200 }}>{t('This is a real browser inside Castwerk. Sign in as usual, with your second factor. Castwerk stores the session, never your password.')}</span>
        <button className="btn main-action" disabled={busy} onClick={finish}>{busy ? t('Checking …') : t('Done, close the window')}</button>
      </>
    }>
      <BrowserScreen accountId={account.id} />
    </Sheet>
  )
}

const MODE = (platform: Platform): Option => ({
  key: 'mode', label: t('How posts are sent'), kind: 'select', help: t('With “I press the button”, Castwerk tells you when it is time. One click fills in the post, and you send it.'), default: '', required: false, max_length: 0, min_items: 0, max_items: 0,
  choices: [
    { value: '', label: platform.default_mode === 'assist' ? t('Recommended for {name} (I press the button)', { name: platform.name }) : t('Recommended for {name} (automatic)', { name: platform.name }) },
    { value: 'auto', label: t('Automatic') }, { value: 'assist', label: t('I press the button') },
  ],
})
const clean = (options: Options): Options => Object.fromEntries(Object.entries(options).filter(([, value]) => value !== ''))

/** A limit of the account. The browser refuses everything but whole numbers, and an empty field means the usual limit. */
const Limit = ({ label, help, max, value, onChange }: { label: string; help: string; max: number; value: unknown; onChange: (value: number | '') => void }) => (
  <Field label={label} help={help}>
    {(field) => (
      <input
        id={field} className="input" type="number" inputMode="numeric" min={0} max={max} step={1} value={String(value ?? '')} onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))}
        onWheel={(e) => e.currentTarget.blur()} // scrolling the page must not change the number
      />
    )}
  </Field>
)

function AddSheet({ onClose, onAdded }: { onClose: () => void; onAdded: (account: Account, platform: Platform) => void }) {
  const store = useStore()
  const [platform, setPlatform] = useState<Platform | null>(null)
  const [label, setLabel] = useState('')
  const [brand, setBrand] = useState(store.brands[0]?.id ?? 0)
  const [secrets, setSecrets] = useState<Options>({})
  const [options, setOptions] = useState<Options>({})
  const [busy, setBusy] = useState(false)

  if (!platform)
    return (
      <Sheet title={t('Add an account')} wide={720} onClose={onClose}>
        <div className="choose">{store.platforms.map((item) => <button key={item.key} onClick={() => setPlatform(item)}><Badge platform={item} size={30} />{item.name}</button>)}</div>
        <p className="small muted">{t('None of them costs money. Castwerk works with your own sign-in, or with a free official key where a platform offers one.')}</p>
      </Sheet>
    )

  const save = async () => {
    setBusy(true)
    let made: Account | undefined
    const ok = await store.act(async () => { made = await send<Account>('/accounts', { brand_id: brand, platform: platform.key, label, secrets, options: clean(options) }); await store.reload('accounts') })
    setBusy(false)
    if (ok && made) {
      if (made.status === 'needs_login') store.say(made.status_note || t('Saved, but the sign-in did not work'), true)
      onAdded(made, platform)
    }
  }
  const [risk, tone] = RISK[platform.risk]
  return (
    <Sheet title={t('Add {name}', { name: platform.name })} lead={<Badge platform={platform} size={30} />} onClose={onClose} footer={
      <>
        <button className="btn quiet" onClick={() => setPlatform(null)}>{t('Back')}</button>
        <button className="btn main-action" disabled={busy || !label.trim()} onClick={save}>{platform.method === 'browser' ? t('Save and sign in') : t('Save and check')}</button>
      </>
    }>
      <div className="stack tight"><div className="row wrap"><span className={`tag ${tone}`}>{t(risk)}</span><span className="small muted">{t(METHOD[platform.method])}</span></div><p className="small">{platform.risk_note}</p></div>
      <div className="side-by-side">
        <Field label={t('Name')} help={t('Only for you')} required>{(field) => <input id={field} className="input" autoFocus maxLength={80} value={label} onChange={(e) => setLabel(e.target.value)} placeholder={t('My {name}', { name: platform.name })} />}</Field>
        <Field label={t('Brand')}>{(field) => <select id={field} className="input" value={brand} onChange={(e) => setBrand(Number(e.target.value))}>{store.brands.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select>}</Field>
      </div>
      {platform.setup_help && <p className="note pre">{platform.setup_help}</p>}
      <OptionFields options={platform.credentials} values={secrets} onChange={setSecrets} secret />
      <OptionFields options={platform.account_options} values={options} onChange={setOptions} />
      {platform.method === 'phone' && <PhoneHint />}
    </Sheet>
  )
}

const PhoneHint = () => {
  const { phone } = usePhone()
  return <div className="row wrap"><PhoneTag phone={phone} />{phone && !phone.connected && <a className="small" href="#/settings">{t('Connect a phone in the settings')}</a>}</div>
}

function EditSheet({ account, onClose }: { account: Account; onClose: () => void }) {
  const store = useStore()
  const platform = store.platform(account.platform)!
  const [label, setLabel] = useState(account.label)
  const [brand, setBrand] = useState(account.brand_id)
  const [options, setOptions] = useState<Options>(account.options)
  const [secrets, setSecrets] = useState<Options>({})
  const form = useId()
  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (await store.act(async () => { await patch(`/accounts/${account.id}`, { label, brand_id: brand, options: clean(options), secrets }); await store.reload('accounts') }, t('Saved'))) onClose()
  }
  const remove = async () => {
    if (confirm(t('Remove {name}? Its sign-in and its planned posts are deleted. Nothing is deleted on {platform}.', { name: account.label, platform: platform.name })) && (await store.act(() => del(`/accounts/${account.id}`), t('Account removed')))) onClose()
  }
  return (
    <Sheet title={account.label} lead={<Badge platform={platform} size={30} />} onClose={onClose} footer={
      <>
        <button className="btn quiet danger" style={{ marginRight: 'auto' }} onClick={remove}>{t('Remove')}</button>
        <button className="btn main-action" form={form} disabled={!label.trim()}>{t('Save')}</button>
      </>
    }>
      <form id={form} className="stack" style={{ gap: 16 }} onSubmit={save}>
        <div className="side-by-side">
          <Field label={t('Name')}>{(field) => <input id={field} className="input" maxLength={80} value={label} onChange={(e) => setLabel(e.target.value)} />}</Field>
          <Field label={t('Brand')}>{(field) => <select id={field} className="input" value={brand} onChange={(e) => setBrand(Number(e.target.value))}>{store.brands.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select>}</Field>
        </div>
        <OptionFields options={[MODE(platform)]} values={options} onChange={setOptions} />
        <div className="side-by-side">
          <Limit label={t('Most posts in 24 hours')} help={platform.daily_limit ? t('Empty: {usual}. 0 means no limit.', { usual: platform.daily_limit }) : t('Empty or 0 means no limit.')} max={1000} value={options.daily_limit} onChange={(value) => setOptions({ ...options, daily_limit: value })} />
          <Limit label={t('Minutes between two posts')} help={platform.min_gap_minutes ? t('Empty: {usual}. 0 means no pause.', { usual: platform.min_gap_minutes }) : t('Empty or 0 means no pause.')} max={10080} value={options.min_gap_minutes} onChange={(value) => setOptions({ ...options, min_gap_minutes: value })} />
        </div>
        <OptionFields options={platform.account_options} values={options} onChange={setOptions} />
        {platform.credentials.length > 0 && <p className="small muted">{t('Leave the fields below empty to keep what is stored.')}</p>}
        <OptionFields options={platform.credentials.map((option) => ({ ...option, required: false }))} values={secrets} onChange={setSecrets} secret />
        <div className="note stack tight"><span className={`tag ${RISK[platform.risk][1]}`} style={{ justifySelf: 'start' }}>{t(RISK[platform.risk][0])}</span><span className="small">{platform.risk_note}</span></div>
      </form>
    </Sheet>
  )
}
