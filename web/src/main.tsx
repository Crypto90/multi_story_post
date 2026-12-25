import '@fontsource-variable/bricolage-grotesque'
import '@fontsource-variable/schibsted-grotesk'
import './app.css'
import { StrictMode, useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { get, whenSignedOut } from './api'
import { setLanguage, t } from './language'
import { Shell } from './Shell'
import { StoreProvider } from './store'
import { setTheme, theme } from './theme'
import type { State } from './types'
import { Gate } from './pages/Gate'

function Root() {
  const [state, setState] = useState<State | null>(null)
  const [error, setError] = useState('')
  const load = useCallback(() => {
    get<State>('/state').then((found) => { setLanguage(found.language); setState(found); setError('') }, (problem) => setError(problem.message))
  }, [])
  useEffect(() => {
    whenSignedOut(() => setState((old) => (old ? { ...old, signed_in: false } : old)))
    load()
  }, [load])

  if (error) return <div className="gate"><div className="panel"><h1>{t('No connection')}</h1><p>{error}</p><button className="btn" onClick={load}>{t('Try again')}</button></div></div>
  if (!state) return <div className="gate" />
  if (!state.signed_in) return <Gate fresh={state.setup} onDone={load} />
  return <StoreProvider waiting={<div className="gate" />}><Shell onSignedOut={load} /></StoreProvider>
}

setTheme(theme())
setLanguage('')
createRoot(document.getElementById('root')!).render(<StrictMode><Root /></StrictMode>)
