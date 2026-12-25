import { useState, type FormEvent } from 'react'
import { post } from '../api'
import { t } from '../language'
import { deviceZone } from '../time'
import { Field } from '../ui'
import { Restore, restored } from './Backup'

export function Gate({ fresh, onDone }: { fresh: boolean; onDone: () => void }) {
  const [password, setPassword] = useState('')
  const [again, setAgain] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [restoring, setRestoring] = useState(false)
  const [leaving, setLeaving] = useState(true) // an upload is not lost by a wrong click
  const back = restored.use((answer) => answer)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (fresh && password !== again) return setError(t('The two passwords are different.'))
    setBusy(true)
    setError('')
    try {
      await post(fresh ? '/setup' : '/login', { password, timezone: deviceZone() })
      restored.set(null) // what it says is over with the first sign-in
      onDone()
    } catch (problem) {
      setError((problem as Error).message)
    }
    setBusy(false)
  }

  if (fresh && restoring) return (
    <main className="gate">
      <div className="panel">
        <img src="/icon.svg" alt="" width={48} height={48} />
        <h1>{t('Restore a backup')}</h1>
        <Restore fresh onStep={(step) => setLeaving(step === 'choose' || step === 'confirm')} onDone={onDone} />
        {leaving && <button type="button" className="btn quiet" onClick={() => setRestoring(false)}>{t('Start without a backup')}</button>}
      </div>
    </main>
  )
  return (
    <main className="gate">
      <form className="panel" onSubmit={submit}>
        <img src="/icon.svg" alt="" width={48} height={48} />
        <div className="stack tight">
          <h1>{fresh ? t('Welcome to Castwerk') : 'Castwerk'}</h1>
          {fresh && <p className="muted">{t('Choose a password for this web interface. It protects the accounts you sign in to here, so use a long one.')}</p>}
        </div>
        {!fresh && back && (
          <div className="note stack tight" role="status">
            <p>{back.lost ? t('The backup is in place. Sign in with the password it was made with, or with the one from CASTWERK_PASSWORD if you have set that.') : back.keeps_password ? t('Castwerk is back. Sign in with the password from CASTWERK_PASSWORD.') : back.old ? t('The kept state is back. Sign in with the password it had.') : t('The backup is in place. Sign in with the password it was made with.')}</p>
            <p>{t('Castwerk is paused. Look through the planner before you end the pause.')}</p>
          </div>
        )}
        <Field label={t('Password')} help={fresh ? t('At least 10 characters') : undefined}>
          {(id) => <input id={id} className="input" type="password" autoFocus required minLength={fresh ? 10 : 1} autoComplete={fresh ? 'new-password' : 'current-password'} value={password} onChange={(e) => setPassword(e.target.value)} />}
        </Field>
        {fresh && (
          <Field label={t('Repeat the password')}>
            {(id) => <input id={id} className="input" type="password" required autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} />}
          </Field>
        )}
        {error && <p className="note bad" role="alert">{error}</p>}
        <button className="btn main-action" disabled={busy}>{fresh ? t('Create password') : t('Sign in')}</button>
        {fresh && <button type="button" className="btn quiet" onClick={() => { setLeaving(true); setRestoring(true) }}>{t('I have a backup')}</button>}
      </form>
    </main>
  )
}
