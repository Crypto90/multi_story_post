import './backup.css'
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { del, get, post as ask, send, signedOut, type ApiError } from '../api'
import { locale, t } from '../language'
import { shared } from '../shared'
import { useStore } from '../store'
import { bytes } from '../time'
import type { State } from '../types'
import { Field, Icon, Sheet, Switch } from '../ui'

type Overview = {
  /** Without pictures and videos */
  size: number
  media: number
  /** The state that was replaced last, by a backup or by bringing back another one. Null when there is none. */
  before: Kept | null
  /** Until the pause ends. Without `made_at`, somebody has brought back the state that was kept. */
  restored: { made_at: string | null; missed: number } | null
}
type Kept = { size: number; accounts: number; posts: number }
type Manifest = { made_at: string; castwerk: string; media: boolean; size: number; accounts: number; posts: number }
type Answer = { restarts: boolean; keeps_password: boolean; old?: boolean; /** The connection broke off before it could say anything */ lost?: boolean }

/** Set when Castwerk restarts with a backup or with the old state, for the sign-in that follows. */
export const restored = shared<Answer | null>(null)

const START = 1_100_000 // the first sealed piece holds what the backup says about itself
/** Before anybody has signed in, only the time zone of this device is known. */
const moment = (at: string, timeZone?: string) => new Intl.DateTimeFormat(locale(), { dateStyle: 'long', timeStyle: 'short', timeZone }).format(new Date(at))

export function Backup() {
  const store = useStore()
  const { act } = store
  const [overview, setOverview] = useState<Overview>()
  const [media, setMedia] = useState(true)
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [name, setName] = useState('')
  const [restoring, setRestoring] = useState(false)
  const [back, setBack] = useState<Answer>()
  const [going, setGoing] = useState(false)
  const load = useCallback(() => void get<Overview>('/backup').then(setOverview, () => {}), [])
  useEffect(load, [load, store.settings.pause])

  const make = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setName('')
    await act(async () => {
      const made = await ask<{ address: string; name: string }>('/backup', { password, media })
      const link = document.createElement('a')
      link.href = made.address
      link.download = made.name
      link.click()
      setPassword('')
      setName(made.name)
    })
    setBusy(false)
  }
  const goBack = async () => {
    if (!confirm(t('Bring back the kept state? Castwerk restarts with it and is paused afterwards. What is here now is kept in its place, but posts and designs that you have not saved are lost.'))) return
    setGoing(true)
    await act(async () => {
      const answer = { ...(await ask<Answer>('/backup/before')), old: true }
      restored.set(answer)
      setBack(answer)
    })
    setGoing(false)
  }
  const forget = async () => {
    if (!confirm(t('Delete the kept state? Then there is no way back to it.'))) return
    await act(() => del('/backup/before'), t('Deleted'))
    load()
  }
  return (
    <section className="panel stack">
      <h2>{t('Backup')}</h2>
      <p className="muted small">{t('One file with everything you need to go on, also on another computer: accounts with their sign-ins, posts, settings, pictures and videos. It is always encrypted, because whoever can open it can use all your accounts.')}</p>
      <form className="stack" onSubmit={make}>
        <Switch label={t('With pictures and videos')} help={overview && t('The file will take up about {size}.', { size: bytes(overview.size + (media ? overview.media : 0)) })} checked={media} onChange={setMedia} />
        <Field label={t('Password of this web interface')} help={t('It becomes the password of the file. If you change your password later, older files keep the old one.')}>
          {(id) => <input id={id} className="input" type="password" required autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />}
        </Field>
        <button className="btn" style={{ justifySelf: 'start' }} disabled={busy}><Icon name="download" size={17} />{busy ? t('Preparing …') : t('Download a backup')}</button>
      </form>
      {name && <p className="note" role="status">{t('The download of {name} has started. Keep the file and its password safe: without the password, nobody can open it, not even you.', { name })}</p>}
      <p className="muted small">{t('API keys, the script for OBS and screenshots are not in the file. Make new keys and download the script again after restoring. On another computer, an Android phone has to be connected again.')}</p>

      <div className="row wrap restore">
        <div className="grow" style={{ minWidth: 220 }}>
          <h3>{t('Restore a backup')}</h3>
          <p className="small muted">{t('Replaces everything in this installation with what is in the file.')}</p>
        </div>
        <button type="button" className="btn" onClick={() => setRestoring(true)}>{t('Choose a backup')}</button>
      </div>
      {overview?.restored && store.settings.pause && (
        <div className="note warn stack tight">
          <p>{overview.restored.made_at ? t('The backup from {moment} was restored.', { moment: moment(overview.restored.made_at, store.settings.timezone) }) : t('The kept state was brought back.')}</p>
          {overview.restored.missed > 0 && <p>{t('Posts that need a look, because their time has passed: {count}', { count: overview.restored.missed })}</p>}
          {overview.restored.made_at && <p>{t('The API keys and the script for OBS from before do not work any more. Make new ones if you used them.')}</p>}
          <p>{overview.restored.made_at ? t('If the backup came from another computer, make sure that Castwerk is switched off there. Look through the planner, then end the pause.') : t('Look through the planner, then end the pause.')}</p>
        </div>
      )}
      {overview?.before != null && (
        <div className="row wrap">
          <p className="grow small muted" style={{ minWidth: 220 }}>{t('The state that was replaced last is still kept. Accounts: {accounts}, posts: {posts}, size: {size}.', { ...overview.before, size: bytes(overview.before.size) })}</p>
          <button type="button" className="btn small" disabled={going} onClick={goBack}>{going ? t('Preparing …') : t('Bring back the kept state')}</button>
          <button type="button" className="btn small quiet danger" disabled={going} onClick={forget}>{t('Delete the kept state')}</button>
        </div>
      )}
      {restoring && <RestoreSheet kept={overview?.before} onClose={() => setRestoring(false)} />}
      {back && <Sheet title={t('Bring back the kept state')} onClose={() => setBack(undefined)}><Restart answer={back} onDone={signedOut} /></Sheet>}
    </section>
  )
}

const LOST: Answer = { restarts: true, keeps_password: false, lost: true }

/** The restored installation knows a password, but not this visitor. Until then the present one may still answer for a moment.
 *  When the answer to the decision got lost, nobody knows whether it arrived: after a minute with the present one it did not. */
function Restart({ answer, onDone, onNothing }: { answer: Answer | null; onDone: () => void; onNothing?: () => void }) {
  const sure = !answer?.lost
  useEffect(() => {
    const begin = Date.now()
    const timer = setInterval(() => void get<State>('/state').then((state) => {
      if (!state.setup && !state.signed_in) {
        if (!sure) restored.set(LOST)
        onDone()
      } else if (!sure && Date.now() - begin > 60_000) onNothing?.()
    }, () => {}), 1500)
    return () => clearInterval(timer)
  }, [onDone, onNothing, sure])
  if (!answer) return null
  if (answer.lost) return <p role="status">{t('The connection broke off. Looking whether Castwerk restarts with the backup …')}</p>
  return <p role="status">{answer.restarts ? t('Castwerk restarts with it now. This takes up to a minute, then you can sign in.') : t('Castwerk has ended itself. Start it again, then this page goes on by itself.')}</p>
}

function RestoreSheet({ kept, onClose }: { kept?: Kept | null; onClose: () => void }) {
  const { settings } = useStore()
  const [step, setStep] = useState<Step>('choose')
  const close = () => {
    if (step !== 'upload' || confirm(t('Stop restoring? Nothing has been changed so far.'))) onClose()
  }
  return <Sheet title={t('Restore a backup')} onClose={close}><Restore zone={settings.timezone} kept={kept} onStep={setStep} onDone={signedOut} /></Sheet>
}

type Step = 'choose' | 'confirm' | 'upload' | 'restart'

/** Choose a file, look at what it holds, replace everything. Also used before there is a password, so it must not need the store.
 *  `kept` is what the next restore deletes. */
export function Restore({ fresh, kept, zone, onStep, onDone }: { fresh?: boolean; kept?: Kept | null; zone?: string; onStep?: (step: Step) => void; onDone: () => void }) {
  const [step, setStep] = useState<Step>('choose')
  const [file, setFile] = useState<File>()
  const [password, setPassword] = useState('')
  const [found, setFound] = useState<Manifest>()
  const [share, setShare] = useState(0)
  const [answer, setAnswer] = useState<Answer | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const stop = useRef<AbortController>(undefined)
  const top = useRef<HTMLDivElement>(null)
  const go = (next: Step) => { setStep(next); onStep?.(next) }
  useEffect(() => top.current?.focus(), [step]) // what was in focus is gone, and a screen reader has to hear the next step
  useEffect(() => () => stop.current?.abort(), [])

  // A header only takes simple characters.
  const upload = <T,>(path: string, part: Blob) => {
    stop.current = new AbortController()
    return send<T>(path, part, file!.name, setShare, stop.current.signal, { 'X-Backup-Password': encodeURIComponent(password) })
  }
  const check = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      setFound(await upload<Manifest>('/restore?check=true', file!.slice(0, START)))
      go('confirm')
    } catch (problem) {
      setError((problem as Error).message)
    }
    setBusy(false)
  }
  const replace = async () => {
    setShare(0)
    setError('')
    setAnswer(null)
    go('upload')
    let decided = false
    try {
      const { token } = await upload<{ token: string }>('/restore', file!) // only unpacked and checked, so it could be stopped until here
      go('restart')
      decided = true
      const done = await ask<Answer>('/restore/now', { token })
      restored.set(done)
      setAnswer(done)
    } catch (problem) {
      if (stop.current?.signal.aborted) return go('confirm')
      if (decided && !(problem as ApiError).status) return setAnswer(LOST) // it may have arrived, <Restart> finds out
      setError((problem as Error).message)
      go('confirm')
    }
  }

  const nothing = useCallback(() => { setError(t('Nothing was changed, because the connection broke off. Try again.')); setStep('confirm'); onStep?.('confirm') }, [onStep])

  const problem = error && <p className="note bad" role="alert">{error}</p>
  if (step === 'restart') return (
    <div ref={top} tabIndex={-1} className="stack step">
      <p><b>{t('The backup is complete and everything in it is fine.')}</b></p>
      <Restart answer={answer} onDone={onDone} onNothing={nothing} />
    </div>
  )
  if (step === 'upload') return (
    <div ref={top} tabIndex={-1} className="stack step">
      <p role="status">{share < 1 ? t('Uploading and checking the backup. Keep this page open.') : t('Almost done: the last checks are running.')}</p>
      <div className="row"><progress className="grow restore-bar" value={share} max={1} aria-label={t('Upload')} /><span className="small muted">{`${Math.floor(share * 100)} %`}</span></div>
      <button type="button" className="btn" style={{ justifySelf: 'start' }} onClick={() => stop.current?.abort()}>{t('Stop the upload')}</button>
    </div>
  )
  if (step === 'confirm' && found) return (
    <div ref={top} tabIndex={-1} className="stack step">
      <dl className="facts">
        <dt>{t('Made on')}</dt><dd>{moment(found.made_at, zone)}</dd>
        <dt>{t('Accounts')}</dt><dd>{found.accounts}</dd>
        <dt>{t('Posts')}</dt><dd>{found.posts}</dd>
        <dt>{t('Pictures and videos')}</dt><dd>{found.media ? t('In the file') : t('Not in the file')}</dd>
        <dt>{t('Size')}</dt><dd>{bytes(found.size)}</dd>
      </dl>
      {!found.media && <p className="note">{t('Pictures and videos that are still in this installation are found again. All others are missing afterwards, and posts that use them need new ones.')}</p>}
      <div className="note warn stack tight">
        <p><b>{t('Does the backup come from another computer? Then switch off Castwerk there for good before you go on.')}</b></p>
        <p>{t('If both run, every planned post goes out twice.')}</p>
      </div>
      <p className="small muted">{t('Afterwards Castwerk is paused, so nothing goes out by itself. Posts whose time has passed are marked as missed, because they may be online already.')}</p>
      <p className="small">{t('API keys and the script for OBS stop working. Make new ones afterwards.')}</p>
      {!fresh && <p className="small muted">{t('Everything that is in this installation now is replaced. It is kept until the next restore, so you can go back to it.')}</p>}
      {!fresh && <p className="small">{t('Posts and designs that you have not saved are lost.')}</p>}
      {kept && <p className="note warn">{t('This deletes the state that is still kept from last time. Accounts: {accounts}, posts: {posts}. If that is the one you need, close this window and bring it back instead.', { accounts: kept.accounts, posts: kept.posts })}</p>}
      {problem}
      <div className="row wrap">
        <button type="button" className="btn main-action" onClick={replace}>{fresh ? t('Restore this backup') : t('Replace everything')}</button>
        <button type="button" className="btn" onClick={() => { setError(''); setFile(undefined); go('choose') }}>{t('Choose another file')}</button>
      </div>
    </div>
  )
  return (
    <form className="stack" onSubmit={check}>
      <Field label={t('Backup file')} help={t('Its name ends with .castwerk')}>
        {(id) => <input id={id} className="input file" type="file" required onChange={(e) => setFile(e.target.files?.[0])} />}
      </Field>
      <Field label={t('Password of the backup')} help={t('The password of the web interface at the time when the backup was made')}>
        {(id) => <input id={id} className="input" type="password" required autoComplete="off" value={password} onChange={(e) => setPassword(e.target.value)} />}
      </Field>
      {problem}
      <button className="btn main-action" disabled={busy || !file}>{busy ? t('Looking into the file …') : t('Next')}</button>
    </form>
  )
}
