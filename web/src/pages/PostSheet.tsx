import { useCallback, useEffect, useState } from 'react'
import { del, get, post as send } from '../api'
import { fileAddress } from '../installation'
import { t, type Text } from '../language'
import { BrowserScreen, PhoneScreen } from '../Live'
import { withScheme } from '../link'
import { go } from '../route'
import { useStore } from '../store'
import { clockTime, showMoment } from '../time'
import type { LogLine, Post, Target } from '../types'
import { Badge, Empty, Field, Icon, Sheet, Status } from '../ui'
import { forget } from './Composer'

const REPEATS: Record<string, Text> = {
  daily: 'Repeats: every day', weekdays: 'Repeats: Monday to Friday', weekly: 'Repeats: every week', biweekly: 'Repeats: every two weeks', monthly: 'Repeats: every month',
}

/** Less room inside of the buttons on a phone, so that all three fit in one row. */
const FOOT = { paddingInline: 'min(14px, 2.4vw)' }

export function PostSheet({ id, onClose }: { id: number; onClose: () => void }) {
  const store = useStore()
  const post = store.posts.find((item) => item.id === id)
  if (!post) return <Sheet title={t('Post')} onClose={onClose}><Empty title={t('This post no longer exists')}><p>{t('It was deleted, or it is over and older than the last 500 posts.')}</p></Empty></Sheet>
  const started = post.targets.some((target) => ['running', 'done', 'uncertain', 'waiting'].includes(target.status))
  const duplicate = async () => {
    let copy: Post | undefined
    if (await store.act(async () => { copy = await send<Post>(`/posts/${id}/duplicate`); await store.reload('posts') }, t('Copied as a draft'))) go(`compose/${copy!.id}`)
  }
  const remove = async () => {
    if (confirm(started ? t('Remove this post from Castwerk? What is already online stays online.') : t('Delete this post?')) && (await store.act(() => del(`/posts/${id}`), t('Post deleted')))) {
      forget(id)
      onClose()
    }
  }
  return (
    <Sheet
      title={post.state === 'live' ? t('When you go live') : post.scheduled_at ? showMoment(post.scheduled_at, store.settings.timezone) : t('Draft')} wide={760} onClose={onClose}
      footer={
        <>
          <button className="btn quiet danger" style={{ ...FOOT, marginRight: 'auto' }} onClick={remove}>{t('Delete')}</button>
          <button className="btn" style={FOOT} onClick={duplicate}><Icon name="copy" size={17} />{t('Duplicate')}</button>
          {!started && <a className="btn main-action" style={FOOT} href={`#/compose/${id}`}>{t('Edit')}</a>}
        </>
      }
    >
      <div className="stack">
        {post.title && <h3>{post.title}</h3>}
        {post.text && <p className="pre">{post.text}</p>}
        {post.link && <a href={post.link} target="_blank" rel="noreferrer">{post.link}</a>}
        {post.media.length > 0 && (
          <div className="tiles" style={{ gridTemplateColumns: 'repeat(auto-fill, 84px)' }}>
            {post.media.map((file, index) => <div key={index} className="tile"><img src={fileAddress(file, 'thumb')} alt="" /></div>)}
          </div>
        )}
        {post.state === 'live' && <p className="small muted row"><Icon name="repeat" size={15} />{post.on_live === 'once' ? t('Goes out once, when your next stream starts') : t('Goes out every time your stream starts')}</p>}
        {post.repeat && <p className="small muted row"><Icon name="repeat" size={15} />{t(REPEATS[post.repeat])}</p>}
      </div>
      <div>{post.targets.map((target) => <TargetRow key={target.id} post={post} target={target} />)}</div>
      {!post.targets.length && <p className="muted">{t('No account is selected yet.')}</p>}
    </Sheet>
  )
}

function TargetRow({ post, target }: { post: Post; target: Target }) {
  const store = useStore()
  const [open, setOpen] = useState(false)
  const [live, setLive] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const account = store.account(target.account_id)
  const platform = store.platform(account?.platform ?? '')
  const type = platform?.types.find((item) => item.key === target.post_type)
  const method = type?.method ?? platform?.method
  const status = target.status

  const run = async (path: string, done?: string, body?: unknown) => {
    setBusy(true)
    const ok = await store.act(async () => { await send(`/targets/${target.id}/${path}`, body); await store.reload('posts', 'accounts') }, done)
    setBusy(false)
    return ok
  }
  const visible = method === 'browser' ? !!account?.window : method === 'phone'
  const canHelp = method !== 'token'
  const ready = visible && !!target.shot && !target.error // it is filled in already, and not only its time has come
  const own = target.options.media as number[] | undefined
  // The limits of an account and a second try move a post to a later time than the planned one.
  const later = status === 'queued' && !target.error && target.due_at && Math.abs(Date.parse(target.due_at) - Date.parse(post.scheduled_at ?? target.due_at)) >= 60_000
  return (
    <article className="target">
      <div className="row">
        <Badge platform={platform} size={30} />
        <div className="grow"><div className="clip" style={{ fontWeight: 600 }}>{account?.label}</div><div className="small muted">{platform?.name}, {type?.label ?? target.post_type}</div></div>
        <Status value={post.state === 'live' && status === 'draft' ? 'live' : status === 'running' && target.resume ? 'filling' : status} />
      </div>
      {own && (own.length > 0 || post.media.length > 0) && <p className="small muted">{!own.length ? t('Goes out without the images and videos above') : own.length === 1 ? t('Has its own file instead of the ones above') : t('Has its own {count} files instead of the ones above', { count: own.length })}</p>}
      {status === 'queued' && store.state.pause && Date.parse(target.due_at!) <= Date.now() && <p className="note warn">{t('Castwerk is paused. This goes out when you end the pause.')}</p>}
      {later && <p className="note warn">{t('Later than planned: {moment} at the earliest.', { moment: showMoment(target.due_at!, store.settings.timezone) })}{target.hint && ` ${target.hint}`}</p>}
      {target.error && <p className={`note ${status === 'queued' ? 'warn' : status === 'cancelled' ? '' : 'bad'}`}>{target.error}{status === 'queued' && target.due_at && ` ${t('Next try at {time}.', { time: clockTime(target.due_at, store.settings.timezone) })}`}</p>}
      {target.hint && !later && <p className="small muted">{target.hint}</p>}
      {target.url && <a className="row" style={{ gap: 6 }} href={target.url} target="_blank" rel="noreferrer"><Icon name="out" size={15} /><span className="clip">{target.url}</span></a>}

      <div className="row wrap">
        {status === 'waiting' && visible && <button className={`btn small ${ready ? 'main-action' : ''}`} onClick={() => setLive(true)}><Icon name={method === 'phone' ? 'phone' : 'window'} size={16} />{method === 'phone' ? t('Open the phone') : t('Open the window')}</button>}
        {canHelp && ['waiting', 'queued', 'failed', 'missed'].includes(status) && <button className={`btn small ${status === 'waiting' && !ready ? 'main-action' : ''}`} disabled={busy} onClick={() => run('assist', t('Filling it in for you'))}>{status === 'waiting' && target.shot ? t('Fill in again') : t('Fill in, I press the button')}</button>}
        {['waiting', 'uncertain', 'failed', 'missed'].includes(status) && <button className="btn small" disabled={busy} onClick={() => setConfirming(true)}>{t('It is online')}</button>}
        {['waiting', 'uncertain'].includes(status) && <button className="btn small" disabled={busy} onClick={() => run('confirm', undefined, { posted: false })}>{t('It is not online')}</button>}
        {['failed', 'missed', 'cancelled'].includes(status) && <button className="btn small" disabled={busy} onClick={() => run('retry', store.state.pause ? t('It goes out when you end the pause') : t('Trying again'))}>{t('Post it now')}</button>}
        {['draft', 'queued', 'failed', 'missed', 'cancelled'].includes(status) && <button className="btn small" disabled={busy} title={t('Do everything except the last click and show a picture')} onClick={() => run('rehearse', t('Rehearsal started'))}>{t('Rehearse')}</button>}
        {['queued', 'waiting', 'failed', 'missed'].includes(status) && <button className="btn small quiet" disabled={busy} onClick={() => run('cancel', t('Skipped'))}>{t('Skip this one')}</button>}
        {status !== 'draft' || target.shot || target.hint || target.error ? <button className="btn small quiet" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? t('Hide log') : t('Show log')}</button> : null}
      </div>
      {open && <Log target={target} />}

      {live && (
        <Sheet title={t('{account}: finish the post', { account: account?.label ?? '' })} wide={1180} onClose={() => setLive(false)} footer={
          <>
            <button className="btn" onClick={() => run('confirm', undefined, { posted: false }).then((ok) => ok && setLive(false))}>{t('I did not post it')}</button>
            <button className="btn main-action" onClick={() => run('confirm', t('Marked as posted'), { posted: true }).then((ok) => ok && setLive(false))}>{t('I posted it')}</button>
          </>
        }>
          {method === 'phone' ? <PhoneScreen accountId={target.account_id} /> : <BrowserScreen accountId={target.account_id} />}
        </Sheet>
      )}
      {confirming && <Confirm onClose={() => setConfirming(false)} onDone={async (url) => (await run('confirm', t('Marked as posted'), { posted: true, url })) && setConfirming(false)} />}
    </article>
  )
}

function Confirm({ onClose, onDone }: { onClose: () => void; onDone: (url: string) => void }) {
  const [url, setUrl] = useState('')
  return (
    <Sheet title={t('Mark as posted')} onClose={onClose} footer={<button className="btn main-action" onClick={() => onDone(withScheme(url))}>{t('It is online')}</button>}>
      <Field label={t('Address of the post')} help={t('Optional, so you find it again later')}>{(field) => <input id={field} className="input" type="url" autoFocus placeholder="https://" value={url} onChange={(e) => setUrl(e.target.value)} />}</Field>
    </Sheet>
  )
}

function Log({ target }: { target: Target }) {
  const store = useStore()
  const { onEvent } = store
  const [lines, setLines] = useState<LogLine[] | null>(null)
  const load = useCallback(() => void get<LogLine[]>(`/targets/${target.id}/log`).then(setLines, () => {}), [target.id])
  useEffect(() => {
    load()
    return onEvent((event) => event.target === target.id && load())
  }, [load, onEvent, target.id])
  const shot = target.shot || lines?.findLast((line) => line.shot)?.shot
  if (!lines) return <p className="muted small">{t('Loading …')}</p>
  return (
    <div className="stack">
      {lines.length ? <ul className="logs">{lines.map((line) => <li key={line.id}><span className="muted" title={showMoment(line.at, store.settings.timezone)}>{clockTime(line.at, store.settings.timezone)}</span><span className={line.level}>{line.message}</span></li>)}</ul> : <p className="muted small">{t('Nothing happened yet.')}</p>}
      {shot && <a className="shotlink" href={`/api/shots/${shot}`} target="_blank" rel="noreferrer"><img src={`/api/shots/${shot}`} alt={t('What Castwerk saw last')} /></a>}
    </div>
  )
}
