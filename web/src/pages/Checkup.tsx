import { useCallback, useEffect, useRef, useState } from 'react'
import { del, get, post as send, put } from '../api'
import { t, type Text } from '../language'
import { useStore } from '../store'
import { showMoment, WEEKDAYS } from '../time'
import type { Settings } from '../types'
import { Badge, Field, Icon, Segmented, Sheet } from '../ui'
import './checkup.css'

type Result = '' | 'waiting' | 'running' | 'passed' | 'failed' | 'skipped'
type One = { account_id: number; post_type: string }
type Check = One & {
  status: Result
  message: string
  hint: string
  shot: string
  checked_at: string | null
  /** Why it is not part of “Check everything” */
  alone: string
  /** Not even a good result says that the post type itself works */
  sign_in_only: boolean
}
type State = { running: boolean; current: One | null; left: number; waits: string; last_run: string | null; next_run: string | null; checks: Check[] }

/** The word, the color and the sign of a result. */
const LOOKS: Record<Result | 'alone' | 'signed_in', [Text, string, string]> = {
  passed: ['Works', 'ok', 'M5 12.5 10 17 19 7'],
  signed_in: ['The sign-in works', '', 'M5 12.5 10 17 19 7'],
  failed: ['Problem', 'bad', 'M6 6l12 12M18 6 6 18'],
  skipped: ['Not checked', 'warn', 'M12 5v8.5m0 5h.01'],
  running: ['Running now', 'air', 'M12 4a8 8 0 1 0 8 8'],
  waiting: ['Waiting for its turn', '', 'M6 12h.01M12 12h.01M18 12h.01'],
  alone: ['Not included', 'apart', 'M6 12h12'],
  '': ['Never checked', '', 'M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10Z'],
}
const lookOf = (check: Check) => LOOKS[check.status === 'passed' && check.sign_in_only ? 'signed_in' : check.status || (check.alone ? 'alone' : '')]
const Sign = ({ check }: { check: Check }) => (
  <svg className={check.status === 'running' ? 'turns' : ''} width={13} height={13} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={3.2} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    <path d={lookOf(check)[2]} />
  </svg>
)
const isProblem = (check: Check) => check.status === 'failed' || check.status === 'skipped'
const same = (one: One | null, other: One | null) => !!one && !!other && one.account_id === other.account_id && one.post_type === other.post_type

export function Checkup() {
  const store = useStore()
  const [state, setState] = useState<State | null>(null)
  const [all, setAll] = useState(false)
  const [open, setOpen] = useState<One | null>(null)
  const asked = useRef(0)
  const { onEvent, accounts, offline, settings } = store

  const load = useCallback(() => {
    const number = ++asked.current
    get<State>('/checkup').then((found) => number === asked.current && setState(found), () => {})
  }, [])
  useEffect(load, [load, accounts, offline, settings]) // the next run depends on the settings
  useEffect(() => {
    let timer = 0
    const end = onEvent((event) => {
      if (event.kind === 'checkup' && !timer) timer = window.setTimeout(() => { timer = 0; load() }, 150)
    })
    return () => { clearTimeout(timer); end() }
  }, [onEvent, load])

  const start = (body: Partial<One>) => store.act(async () => { await send('/checkup', body); load() })
  const stop = () => store.act(async () => { await del('/checkup'); load() }, state?.current ? t('The check that runs now is finished first') : t('Stopped'))

  const label = (one: One) => store.account(one.account_id)?.label ?? ''
  const typeOf = (one: One) => store.platform(store.account(one.account_id)?.platform ?? '')?.types.find((type) => type.key === one.post_type)
  const checks = state?.checks ?? []
  const count = (status: Result) => checks.filter((check) => check.status === status && !(status === 'passed' && check.sign_in_only)).length
  const shown = accounts
    .map((account) => ({ account, checks: checks.filter((check) => check.account_id === account.id && (all || isProblem(check))) }))
    .filter((group) => group.checks.length > 0)
  const opened = checks.find((check) => same(check, open))

  return (
    <section className="panel stack checkup">
      <div className="row wrap">
        <div className="grow intro">
          <h2>{t('Check-up')}</h2>
          <p className="small muted">{t('Tries the post types of your accounts with a sample, up to the last click. Nothing is published, and you see a changed website before your next post does.')}</p>
        </div>
        {state?.left
          ? <button className="btn" onClick={stop}>{t('Stop')}</button>
          : <button className="btn" disabled={!state || state.running} onClick={() => start({})}><Icon name="refresh" size={17} />{t('Check everything')}</button>}
      </div>
      <div role="status" className={state?.running ? 'note row wrap' : 'sr'}>
        {state?.current && <><span className="bulb on" /><b className="grow now">{t('Checking {account}: {type}', { account: label(state.current), type: typeOf(state.current)?.label ?? '' })}</b></>}
        {state?.running && !state.current && <span className="grow now">{state.waits || t('Starting …')}</span>}
        {!!state?.left && <span className="small muted">{state.left === 1 ? t('1 more to go') : t('{count} more to go', { count: state.left })}</span>}
      </div>
      {checks.length > 0 && (
        <div className="row wrap sum">
          {count('failed') > 0 && <span className="tag bad">{count('failed') === 1 ? t('1 problem') : t('{count} problems', { count: count('failed') })}</span>}
          {count('skipped') > 0 && <span className="tag warn">{t('{count} not checked', { count: count('skipped') })}</span>}
          {count('passed') > 0 && <span className="tag ok">{count('passed') === 1 ? t('1 works') : t('{count} work', { count: count('passed') })}</span>}
          <span className="small muted last">{state?.last_run ? t('Last run: {when}', { when: showMoment(state.last_run, store.settings.timezone) }) : t('Never run so far')}</span>
          <button className="btn small quiet" aria-expanded={all} onClick={() => setAll(!all)}>{all ? t('Show only problems') : t('Show all')}</button>
        </div>
      )}
      {shown.length > 0 && (
        <ul className="results">
          {shown.map((group) => (
            <li key={group.account.id}>
              <div className="row">
                <Badge platform={store.platform(group.account.platform)} size={26} />
                <b className="grow clip">{group.account.label}</b>
                {all && group.checks.some((check) => !check.alone) && (
                  <button
                    className="btn quiet icon small" disabled={state?.running} aria-label={t('Check {name}', { name: group.account.label })} title={t('Check {name}', { name: group.account.label })}
                    onClick={() => start({ account_id: group.account.id })}
                  ><Icon name="refresh" size={16} /></button>
                )}
              </div>
              <div className="marks">
                {group.checks.map((check) => (
                  <button key={check.post_type} className={`tag ${lookOf(check)[1]}`} title={t(lookOf(check)[0])} onClick={() => setOpen(check)}>
                    <Sign check={check} />{typeOf(check)?.label}<span className="sr">{t(lookOf(check)[0])}</span>
                  </button>
                ))}
              </div>
            </li>
          ))}
        </ul>
      )}
      {all && <Legend checks={checks} />}
      <Weekly next={state?.next_run} />
      {opened && (
        <CheckSheet
          check={opened} account={label(opened)} title={typeOf(opened)?.label ?? ''} onClose={() => setOpen(null)}
          onStart={() => start({ account_id: opened.account_id, post_type: opened.post_type })}
        />
      )}
    </section>
  )
}

/** What the signs mean, for those that are in the list. */
function Legend({ checks }: { checks: Check[] }) {
  const kinds = new Map(checks.map((check) => [lookOf(check)[0], check]))
  return <ul className="legend small muted">{[...kinds].map(([word, check]) => <li key={word}><Sign check={check} />{t(word)}</li>)}</ul>
}

function CheckSheet({ check, account, title, onStart, onClose }: { check: Check; account: string; title: string; onStart: () => void; onClose: () => void }) {
  const store = useStore()
  const [word, tone] = lookOf(check)
  const [missing, setMissing] = useState('') // pictures are deleted after 60 days
  const busy = check.status === 'waiting' || check.status === 'running'
  const begin = () => { if (!check.alone || confirm(`${check.alone}\n\n${t('Start it now?')}`)) onStart() }
  return (
    <Sheet title={title} lead={<Badge platform={store.platform(store.account(check.account_id)?.platform ?? '')} size={28} />} onClose={onClose} footer={
      <button className="btn main-action" disabled={busy} onClick={begin}>{check.status && !busy ? t('Check it again') : t('Check now')}</button>
    }>
      <b>{account}</b>
      <div className="row wrap">
        <span className={`tag ${tone}`}><Sign check={check} />{t(word)}</span>
        {!busy && check.checked_at && <span className="small muted">{t('As of {when}', { when: showMoment(check.checked_at, store.settings.timezone) })}</span>}
      </div>
      {!busy && check.message && <p className={`note pre ${tone === 'bad' || tone === 'warn' ? tone : ''}`}>{check.message}</p>}
      {!busy && check.hint && <p className="pre">{check.hint}</p>}
      {check.alone && <p className="small muted">{check.alone}</p>}
      {!busy && check.shot && check.shot !== missing && (
        <a className="shotlink" href={`/api/shots/${check.shot}`} target="_blank" rel="noreferrer">
          <img src={`/api/shots/${check.shot}`} alt={t('What Castwerk saw last')} onError={() => setMissing(check.shot)} />
        </a>
      )}
    </Sheet>
  )
}

function Weekly({ next }: { next?: string | null }) {
  const store = useStore()
  const { checkup, checkup_day: day, checkup_time: time, notify_url: address, notify_on: wanted } = store.settings
  const save = (change: Partial<Settings>) => store.act(async () => { await put('/settings', change); await store.reload('settings') }, t('Saved'))
  return (
    <div className="weekly">
      <div className="field">
        <span className="label">{t('Check automatically')}</span>
        <Segmented label={t('Check automatically')} value={checkup} onChange={(next) => save({ checkup: next })} options={[['never', t('Never')], ['weekly', t('Every week')]]} />
      </div>
      {checkup === 'weekly' && (
        <>
          <Field label={t('Day')}>
            {(id) => (
              <select id={id} className="input" value={day} onChange={(e) => save({ checkup_day: Number(e.target.value) })}>
                {WEEKDAYS.map((name, index) => <option key={name} value={index}>{t(name)}</option>)}
              </select>
            )}
          </Field>
          <Field label={t('Time')}>
            {(id) => (
              <input
                key={time} id={id} className="input" type="time" defaultValue={time} onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
                onBlur={(e) => e.target.value && e.target.value !== time && save({ checkup_time: e.target.value })}
              />
            )}
          </Field>
          <p className="small muted">{next && `${t('Next time: {when}.', { when: showMoment(next, store.settings.timezone) })} `}{address && wanted !== 'never' ? t('You get a message when there is a problem.') : <a href="#/settings">{t('Turn on messages in the settings, so that you hear about problems')}</a>}</p>
        </>
      )}
    </div>
  )
}
