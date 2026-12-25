import { useState, type ReactNode } from 'react'
import { del, post as send, put } from '../api'
import { t, type Text } from '../language'
import { useStore } from '../store'
import { useLive } from '../stream'
import { showMoment } from '../time'
import type { LiveState } from '../types'
import { Field, Icon, Sheet, Switch } from '../ui'

/** A sentence with a link or a bold word in the place of its {gap}, wherever that is in this language. */
const Around = ({ text, children }: { text: Text; children: ReactNode }) => {
  const [before, after] = t(text).split('{gap}')
  return <>{before}{children}{after}</>
}

/** How Castwerk learns that the stream has started. */
export function GoingLive() {
  const store = useStore()
  const { act } = store
  const [live, setLive, load] = useLive()
  const [connecting, setConnecting] = useState(false)
  if (!live) return null

  const { twitch } = live
  const change = (values: Partial<LiveState>) => act(async () => setLive(await put<LiveState>('/live', values)), t('Saved'))
  const disconnect = () => confirm(live.scripts ? t('Disconnect Twitch? Posts that wait for your stream then only go out through OBS.') : t('Disconnect Twitch? Castwerk then does not notice any more when you go live.')) && act(async () => setLive(await del<LiveState>('/live/twitch')), t('Disconnected'))
  const script = () => act(async () => {
    const file = await send<{ name: string; content: string }>('/live/script', { address: location.origin })
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([file.content], { type: 'text/plain' }))
    link.download = file.name
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 1000)
    load()
  })
  return (
    <section className="panel stack">
      <div className="row wrap">
        <h2 className="grow">{t('Going live')}</h2>
        {live.live ? <span className="tag air">{t('You are live')}</span> : live.waiting ? <span className="tag air">{t('Your stream has just started')}</span> : (twitch.connected || live.scripts > 0) && <span className="tag">{t('Not live')}</span>}
      </div>
      <p className="muted small">{t('Posts with “When I go live” go out by themselves when your stream starts. Castwerk learns about it from Twitch, from OBS or from both.')}</p>

      <div className="row wrap">
        <div className="grow" style={{ minWidth: 220 }}>
          <h3>Twitch</h3>
          <p className="small muted">{twitch.connected ? t('Connected with {name}. Castwerk looks once a minute. Twitch usually shows a stream one to three minutes after it has started.', { name: twitch.login }) : t('Free and official. Fills in the title, the game and the link of your stream.')}</p>
        </div>
        {twitch.connected ? <button type="button" className="btn small quiet" onClick={disconnect}>{t('Disconnect')}</button> : <button type="button" className="btn" onClick={() => setConnecting(true)}>{t('Connect Twitch')}</button>}
      </div>
      {twitch.error && <p className="note bad">{twitch.error}</p>}

      <div className="row wrap">
        <div className="grow" style={{ minWidth: 220 }}>
          <h3>OBS</h3>
          <p className="small muted">{t('Works for every platform and needs no account. Download the script, then choose it in OBS under Tools, Scripts, plus sign.')}</p>
        </div>
        <button type="button" className="btn" onClick={script}><Icon name="download" size={17} />{t('Download the script')}</button>
      </div>
      {live.scripts > 0 && !live.heard && <p className="note">{t('The script has not reported anything yet. It does so as soon as you start a stream in OBS.')}</p>}
      {twitch.connected && live.scripts > 0 && <Switch label={t('Only when Twitch shows the stream too')} help={t('Keeps tests in OBS apart from real streams. Switch it off if you also stream to other platforms.')} checked={live.confirm} onChange={(confirm) => void change({ confirm })} />}

      <div className="side-by-side">
        <Field label={t('Wait after the start')} help={t('So that a short test sends nothing.')}>
          {(id) => <select id={id} className="input" value={live.delay} onChange={(e) => change({ delay: Number(e.target.value) })}>{[...new Set([0, 1, 2, 5, 10, live.delay])].sort((a, b) => a - b).map((value) => <option key={value} value={value}>{value === 0 ? t('Not at all') : value === 1 ? t('1 minute') : t('{count} minutes', { count: value })}</option>)}</select>}
        </Field>
        <Field label={t('A new stream after')} help={t('A start before that counts as the same stream.')}>
          {(id) => <select id={id} className="input" value={live.again} onChange={(e) => change({ again: Number(e.target.value) })}>{[...new Set([1, 2, 4, 8, 12, live.again])].sort((a, b) => a - b).map((value) => <option key={value} value={value}>{value === 1 ? t('1 hour') : t('{count} hours', { count: value })}</option>)}</select>}
        </Field>
      </div>
      {live.note && <p className="note">{live.note}</p>}
      {live.fired && <p className="small muted">{t('Last time posts went out: {when}', { when: showMoment(live.fired, store.settings.timezone) })}</p>}
      {connecting && <ConnectTwitch live={live} onChange={setLive} onClose={() => setConnecting(false)} />}
    </section>
  )
}

function ConnectTwitch({ live, onChange, onClose }: { live: LiveState; onChange: (live: LiveState) => void; onClose: () => void }) {
  const store = useStore()
  const { twitch } = live
  const [own, setOwn] = useState(!twitch.ready)
  const [id, setId] = useState('')
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const done = twitch.connected
  const begin = async () => {
    setBusy(true)
    await store.act(async () => onChange(await send<LiveState>('/live/twitch', { client_id: own ? id : '', client_secret: own ? secret : '' })))
    setBusy(false)
  }
  return (
    <Sheet title={t('Connect Twitch')} onClose={onClose} footer={
      done ? <button className="btn main-action" onClick={onClose}>{t('Done')}</button>
        : twitch.url ? <a className="btn main-action" href={twitch.url} target="_blank" rel="noreferrer"><Icon name="out" size={17} />{t('Open Twitch')}</a>
        : <button className="btn main-action" disabled={busy || (own && !id.trim())} onClick={begin}>{t('Continue')}</button>
    }>
      {done ? <p className="note">{t('Connected with {name}. Castwerk only asks whether you are live. It has no rights in your channel.', { name: twitch.login })}</p>
        : twitch.url ? (
          <>
            <p>{t('Open Twitch and confirm this code. This window notices by itself when you are done.')}</p>
            <p style={{ fontSize: 30, fontWeight: 700, letterSpacing: '.12em', textAlign: 'center' }}>{twitch.code}</p>
          </>
        ) : (
          <>
            {twitch.code_error && <p className="note bad">{twitch.code_error}</p>}
            {!own ? <p>{t('Castwerk opens a page of Twitch where you allow it to see whether you are live. That is all it may do.')}</p> : (
              <>
                <p>{t('Twitch wants every program to have an ID. Getting one is free and takes five minutes, once. Twitch asks for a mobile phone number for it, because two-factor authentication has to be on.')}</p>
                <ol className="steps">
                  <li><Around text="Open {gap}, sign in and choose “Register Your Application”."><a href="https://dev.twitch.tv/console/apps" target="_blank" rel="noreferrer">dev.twitch.tv/console/apps</a></Around></li>
                  <li>{t('Name: anything that nobody has used yet, for example “Castwerk” and your channel name.')}</li>
                  <li>{t('OAuth Redirect URLs: http://localhost, then “Add”.')}</li>
                  <li><Around text="Category: any that fits. Client Type: {gap}. It cannot be changed later."><b>Public</b></Around></li>
                  <li>{t('Create it, open “Manage” and copy the Client ID.')}</li>
                </ol>
                <Field label={t('Client ID')} required>{(field) => <input id={field} className="input" autoComplete="off" spellCheck={false} maxLength={100} value={id} onChange={(e) => setId(e.target.value.trim())} />}</Field>
                <details>
                  <summary className="small">{t('My app is of the type “Confidential”')}</summary>
                  <div style={{ paddingTop: 10 }}><Field label={t('Client secret')}>{(field) => <input id={field} className="input" type="password" autoComplete="off" maxLength={200} value={secret} onChange={(e) => setSecret(e.target.value)} />}</Field></div>
                </details>
              </>
            )}
            {twitch.ready && <button type="button" className="btn small quiet" style={{ justifySelf: 'start' }} onClick={() => setOwn(!own)}>{own ? t('Use the ID of Castwerk') : t('Use an ID of my own')}</button>}
          </>
        )}
    </Sheet>
  )
}
