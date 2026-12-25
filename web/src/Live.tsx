import RFB from '@novnc/novnc'
import { useCallback, useEffect, useRef, useState, type FormEvent, type PointerEvent } from 'react'
import { always, get, post, put } from './api'
import { t, type Text } from './language'
import { useStore } from './store'
import type { PhoneState } from './types'
import { Field, Icon, Switch } from './ui'

const KEYS: [Text, number, string][] = [['Enter', 0xff0d, 'Enter'], ['Tab', 0xff09, 'Tab'], ['Backspace', 0xff08, 'Backspace']]

/** The screen of the browser that runs inside the container. */
export function BrowserScreen({ accountId }: { accountId: number }) {
  const holder = useRef<HTMLDivElement>(null)
  const remote = useRef<RFB | null>(null)
  const [state, setState] = useState<'wait' | 'on' | 'off'>('wait')
  const [round, setRound] = useState(0)
  const [text, setText] = useState('')

  useEffect(() => {
    const url = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/accounts/${accountId}/screen`
    const rfb = new RFB(holder.current!, url, { shared: true, wsProtocols: ['binary'] })
    rfb.scaleViewport = true
    rfb.background = '#0c1311'
    rfb.qualityLevel = 7
    let current = true
    let open = true
    rfb.addEventListener('connect', () => { if (current) { setState('on'); rfb.focus() } })
    rfb.addEventListener('disconnect', () => { open = false; if (current) setState('off') })
    // Copying inside the remote browser reaches your own clipboard where the browser allows it.
    rfb.addEventListener('clipboard', (event) => navigator.clipboard?.writeText((event as CustomEvent<{ text: string }>).detail.text).catch(() => {}))
    remote.current = rfb
    return () => {
      current = false
      if (open) rfb.disconnect()
    }
  }, [accountId, round])

  const paste = () => {
    const rfb = remote.current
    if (!rfb || !text) return
    rfb.clipboardPasteFrom(text)
    // Give the remote clipboard a moment, then press Ctrl+V there.
    setTimeout(() => {
      rfb.sendKey(0xffe3, 'ControlLeft', true)
      rfb.sendKey(0x76, 'KeyV')
      rfb.sendKey(0xffe3, 'ControlLeft', false)
      rfb.focus()
    }, 120)
    setText('')
  }

  return (
    <div className="stack">
      <div className="screen">
        <div ref={holder} />
        {state !== 'on' && (
          <div className="cover">
            {state === 'wait' ? t('Connecting to the browser …') : <span className="stack" style={{ justifyItems: 'center' }}>{t('The browser window is closed.')}<button className="btn" onClick={() => { setState('wait'); setRound(round + 1) }}>{t('Connect again')}</button></span>}
          </div>
        )}
      </div>
      <form className="row wrap" onSubmit={(event) => { event.preventDefault(); paste() }}>
        <input className="input grow" style={{ minWidth: 180 }} type="password" autoComplete="off" value={text} onChange={(e) => setText(e.target.value)} aria-label={t('Text to paste into the browser')} placeholder={t('Click a field above, then paste text or a password here')} />
        <button className="btn" disabled={!text || state !== 'on'}>{t('Insert')}</button>
        {KEYS.map(([label, code, name]) => <button key={label} type="button" className="btn quiet" onClick={() => remote.current?.sendKey(code, name)}>{t(label)}</button>)}
      </form>
    </div>
  )
}

const BUTTONS: [string, Text][] = [['BACK', 'Back'], ['HOME', 'Home'], ['ENTER', 'Enter']]

/** The screen of the connected phone, as a picture every moment. Click to tap, drag to swipe. */
export function PhoneScreen({ accountId = 0 }: { accountId?: number }) {
  const store = useStore()
  const [picture, setPicture] = useState('')
  const [error, setError] = useState('')
  const [text, setText] = useState('')
  const start = useRef<{ x: number; y: number } | null>(null)

  useEffect(() => {
    let current = true
    let shown = ''
    let timer = 0
    const next = async () => {
      try {
        const reply = await fetch(`/api/phone/screen?account=${accountId}`, { headers: always() })
        if (!reply.ok) throw new Error((await reply.json()).detail)
        const url = URL.createObjectURL(await reply.blob())
        if (!current) return URL.revokeObjectURL(url)
        if (shown) URL.revokeObjectURL(shown)
        shown = url
        setPicture(url)
        setError('')
      } catch (problem) {
        if (current) setError((problem as Error).message)
      }
      if (current) timer = window.setTimeout(next, 500)
    }
    next()
    return () => {
      current = false
      clearTimeout(timer)
      if (shown) URL.revokeObjectURL(shown)
    }
  }, [])

  const spot = (event: PointerEvent<HTMLImageElement>) => {
    const box = event.currentTarget.getBoundingClientRect()
    const share = (value: number) => Math.min(1, Math.max(0, value))
    return { x: share((event.clientX - box.left) / box.width), y: share((event.clientY - box.top) / box.height) }
  }
  const touch = (body: object) => store.act(() => post(`/phone/touch?account=${accountId}`, body))
  const release = (event: PointerEvent<HTMLImageElement>) => {
    const from = start.current
    start.current = null
    if (!from) return
    const to = spot(event)
    const far = Math.hypot(to.x - from.x, to.y - from.y) > 0.03
    touch(far ? { kind: 'swipe', ...from, x2: to.x, y2: to.y } : { kind: 'tap', ...from })
  }

  return (
    <div className="stack">
      {error && <p className="note bad">{error}</p>}
      {picture ? (
        <img className="mirror" src={picture} alt={t('Screen of the phone')} draggable={false}
          onPointerDown={(event) => { event.currentTarget.setPointerCapture(event.pointerId); start.current = spot(event) }} onPointerUp={release} />
      ) : !error && <p className="muted">{t('Waiting for the picture of the phone …')}</p>}
      <form className="row wrap" onSubmit={(event) => { event.preventDefault(); if (text) touch({ kind: 'text', text }).then((ok) => ok && setText('')) }}>
        <input className="input grow" style={{ minWidth: 160 }} value={text} onChange={(e) => setText(e.target.value)} aria-label={t('Text to type on the phone')} placeholder={t('Tap a field, then type here')} />
        <button className="btn" disabled={!text}>{t('Type')}</button>
        {BUTTONS.map(([key, label]) => <button key={key} type="button" className="btn quiet" onClick={() => touch({ kind: 'key', text: key })}>{t(label)}</button>)}
      </form>
    </div>
  )
}

export function usePhone(accountId = 0) {
  const [phone, setPhone] = useState<PhoneState | null>(null)
  const refresh = useCallback(() => get<PhoneState>(`/phone?account=${accountId}`).then(setPhone, () => {}), [accountId])
  useEffect(() => void refresh(), [refresh])
  return { phone, setPhone, refresh }
}

/** Connect the phone of the installation, or the own phone of one account. */
export function PhoneForm({ accountId = 0, onChange }: { accountId?: number; onChange?: () => void }) {
  const store = useStore()
  const { phone, setPhone, refresh } = usePhone(accountId)
  const [address, setAddress] = useState<string | null>(null)
  const [pair, setPair] = useState({ pair_address: '', code: '' })
  const [pairing, setPairing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [screen, setScreen] = useState(false)
  const connect = async (to: string) => {
    setBusy(true)
    await store.act(async () => setPhone(await put<PhoneState>(`/phone?account=${accountId}`, { address: to, ...(pairing && to ? pair : {}) })))
    setBusy(false)
    setAddress(null)
    onChange?.()
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    connect(address ?? phone?.address ?? '')
  }
  return (
    <form className="stack" onSubmit={submit}>
      <div className="row wrap"><PhoneTag phone={phone} />{accountId > 0 && phone && <span className="small muted">{phone.own ? t('Own phone of this account') : t('The phone from the settings')}</span>}<button type="button" className="btn quiet icon small" aria-label={t('Check again')} onClick={refresh}><Icon name="refresh" size={16} /></button></div>
      {phone?.error && <p className="note warn">{phone.error}</p>}
      <Field label={t('Address')}>{(id) => <input id={id} className="input" placeholder="192.168.1.20:5555" value={address ?? phone?.address ?? ''} onChange={(e) => setAddress(e.target.value)} />}</Field>
      <Switch label={t('Pair first')} help={t('Needed once for a phone with Android 11 or newer. The phone shows a second address and a code.')} checked={pairing} onChange={setPairing} />
      {pairing && (
        <div className="side-by-side">
          <Field label={t('Pairing address')}>{(id) => <input id={id} className="input" required placeholder="192.168.1.20:37099" value={pair.pair_address} onChange={(e) => setPair({ ...pair, pair_address: e.target.value })} />}</Field>
          <Field label={t('Pairing code')}>{(id) => <input id={id} className="input" required inputMode="numeric" value={pair.code} onChange={(e) => setPair({ ...pair, code: e.target.value })} />}</Field>
        </div>
      )}
      <div className="row wrap">
        <button className="btn main-action" disabled={busy}>{busy ? t('Connecting …') : t('Connect')}</button>
        {phone?.connected && <button type="button" className="btn" onClick={() => setScreen(!screen)}>{screen ? t('Hide the screen') : t('Show the screen')}</button>}
        {accountId > 0 && phone?.own && <button type="button" className="btn quiet" disabled={busy} onClick={() => connect('')}>{t('Use the phone from the settings')}</button>}
      </div>
      {screen && phone?.connected && <PhoneScreen key={phone.address} accountId={accountId} />}
    </form>
  )
}

export const PhoneTag = ({ phone }: { phone: PhoneState | null }) =>
  !phone ? <span className="tag">{t('Checking …')}</span>
    : phone.connected ? <span className="tag ok"><Icon name="phone" size={14} />{phone.model}, Android {phone.android}</span>
    : <span className="tag warn">{phone.address ? t('Not reachable') : t('No phone')}</span>
