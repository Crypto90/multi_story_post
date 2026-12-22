import { useState, type FormEvent } from 'react'
import { post } from '../api'
import { deviceZone } from '../time'
import { Field } from '../ui'

export function Gate({ fresh, onDone }: { fresh: boolean; onDone: () => void }) {
  const [password, setPassword] = useState('')
  const [again, setAgain] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (fresh && password !== again) return setError('The two passwords are different.')
    setBusy(true)
    setError('')
    try {
      await post(fresh ? '/setup' : '/login', { password, timezone: deviceZone() })
      onDone()
    } catch (problem) {
      setError((problem as Error).message)
    }
    setBusy(false)
  }

  return (
    <main className="gate">
      <form className="panel" onSubmit={submit}>
        <img src="/icon.svg" alt="" width={48} height={48} />
        <div className="stack tight">
          <h1>{fresh ? 'Welcome to Castwerk' : 'Castwerk'}</h1>
          {fresh && <p className="muted">Choose a password for this web interface. It protects the accounts you sign in to here, so use a long one.</p>}
        </div>
        <Field label="Password" help={fresh ? 'At least 10 characters' : undefined}>
          {(id) => <input id={id} className="input" type="password" autoFocus required minLength={fresh ? 10 : 1} autoComplete={fresh ? 'new-password' : 'current-password'} value={password} onChange={(e) => setPassword(e.target.value)} />}
        </Field>
        {fresh && (
          <Field label="Repeat the password">
            {(id) => <input id={id} className="input" type="password" required autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} />}
          </Field>
        )}
        {error && <p className="note bad" role="alert">{error}</p>}
        <button className="btn main-action" disabled={busy}>{fresh ? 'Create password' : 'Sign in'}</button>
      </form>
    </main>
  )
}
