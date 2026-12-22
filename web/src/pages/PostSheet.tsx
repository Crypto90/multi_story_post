import { useCallback, useEffect, useState } from 'react'
import { del, get, post as send } from '../api'
import { BrowserScreen, PhoneScreen } from '../Live'
import { withScheme } from '../link'
import { go } from '../route'
import { useStore } from '../store'
import { clockTime, showMoment } from '../time'
import type { LogLine, Post, Target } from '../types'
import { Badge, Empty, Field, Icon, Sheet, Status } from '../ui'
import { keepAs } from './Composer'

export function PostSheet({ id, onClose }: { id: number; onClose: () => void }) {
  const store = useStore()
  const post = store.posts.find((item) => item.id === id)
  if (!post) return <Sheet title="Post" onClose={onClose}><Empty title="This post no longer exists"><p>It was deleted, or it is over and older than the last 500 posts.</p></Empty></Sheet>
  const started = post.targets.some((target) => ['running', 'done', 'uncertain', 'waiting'].includes(target.status))
  const duplicate = async () => {
    let copy: Post | undefined
    if (await store.act(async () => { copy = await send<Post>(`/posts/${id}/duplicate`); await store.reload('posts') }, 'Copied as a draft')) go(`compose/${copy!.id}`)
  }
  const remove = async () => {
    if (confirm(started ? 'Remove this post from Castwerk? What is already online stays online.' : 'Delete this post?') && (await store.act(() => del(`/posts/${id}`), 'Post deleted'))) {
      sessionStorage.removeItem(keepAs(id))
      onClose()
    }
  }
  return (
    <Sheet
      title={post.scheduled_at ? showMoment(post.scheduled_at, store.settings.timezone) : 'Draft'} wide={760} onClose={onClose}
      footer={
        <>
          <button className="btn quiet danger" style={{ marginRight: 'auto' }} onClick={remove}>Delete</button>
          <button className="btn" onClick={duplicate}><Icon name="copy" size={17} />Duplicate</button>
          {!started && <a className="btn main-action" href={`#/compose/${id}`}>Edit</a>}
        </>
      }
    >
      <div className="stack">
        {post.title && <h3>{post.title}</h3>}
        {post.text && <p className="pre">{post.text}</p>}
        {post.link && <a href={post.link} target="_blank" rel="noreferrer">{post.link}</a>}
        {post.media.length > 0 && (
          <div className="tiles" style={{ gridTemplateColumns: 'repeat(auto-fill, 84px)' }}>
            {post.media.map((file, index) => <div key={index} className="tile"><img src={`/api/media/${file}/thumb`} alt="" /></div>)}
          </div>
        )}
        {post.repeat && <p className="small muted row"><Icon name="repeat" size={15} />Repeats: {({ daily: 'every day', weekdays: 'Monday to Friday', weekly: 'every week', biweekly: 'every two weeks', monthly: 'every month' } as Record<string, string>)[post.repeat]}</p>}
      </div>
      <div>{post.targets.map((target) => <TargetRow key={target.id} post={post} target={target} />)}</div>
      {!post.targets.length && <p className="muted">No account is selected yet.</p>}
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
  const own = target.options.media as number[] | undefined
  // The limits of an account and a second try move a post to a later time than the planned one.
  const later = status === 'queued' && !target.error && target.due_at && Math.abs(Date.parse(target.due_at) - Date.parse(post.scheduled_at ?? target.due_at)) >= 60_000
  return (
    <article className="target">
      <div className="row">
        <Badge platform={platform} size={30} />
        <div className="grow"><div className="clip" style={{ fontWeight: 600 }}>{account?.label}</div><div className="small muted">{platform?.name}, {type?.label ?? target.post_type}</div></div>
        <Status value={status} />
      </div>
      {own && (own.length > 0 || post.media.length > 0) && <p className="small muted">{own.length ? `Has its own ${own.length === 1 ? 'file' : `${own.length} files`} instead of the ones above` : 'Goes out without the images and videos above'}</p>}
      {status === 'queued' && store.state.pause && Date.parse(target.due_at!) <= Date.now() && <p className="note warn">Castwerk is paused. This goes out when you end the pause.</p>}
      {later && <p className="note warn">Later than planned: {showMoment(target.due_at!, store.settings.timezone)} at the earliest.{target.hint && ` ${target.hint}`}</p>}
      {target.error && <p className={`note ${status === 'queued' ? 'warn' : status === 'cancelled' ? '' : 'bad'}`}>{target.error}{status === 'queued' && target.due_at && ` Next try at ${clockTime(target.due_at, store.settings.timezone)}.`}</p>}
      {target.hint && !later && <p className="small muted">{target.hint}</p>}
      {target.url && <a className="row" style={{ gap: 6 }} href={target.url} target="_blank" rel="noreferrer"><Icon name="out" size={15} /><span className="clip">{target.url}</span></a>}

      <div className="row wrap">
        {status === 'waiting' && visible && <button className="btn small main-action" onClick={() => setLive(true)}><Icon name={method === 'phone' ? 'phone' : 'window'} size={16} />Open the {method === 'phone' ? 'phone' : 'window'}</button>}
        {canHelp && ['waiting', 'queued', 'failed', 'missed'].includes(status) && <button className={`btn small ${status === 'waiting' && !visible ? 'main-action' : ''}`} disabled={busy} onClick={() => run('assist', 'Filling it in for you')}>{status === 'waiting' && target.shot ? 'Fill in again' : 'Fill in, I press the button'}</button>}
        {['waiting', 'uncertain', 'failed', 'missed'].includes(status) && <button className="btn small" disabled={busy} onClick={() => setConfirming(true)}>It is online</button>}
        {['waiting', 'uncertain'].includes(status) && <button className="btn small" disabled={busy} onClick={() => run('confirm', undefined, { posted: false })}>It is not online</button>}
        {['failed', 'missed', 'cancelled'].includes(status) && <button className="btn small" disabled={busy} onClick={() => run('retry', store.state.pause ? 'It goes out when you end the pause' : 'Trying again')}>Post it now</button>}
        {['draft', 'queued', 'failed', 'missed', 'cancelled'].includes(status) && <button className="btn small" disabled={busy} title="Do everything except the last click and show a picture" onClick={() => run('rehearse', 'Rehearsal started')}>Rehearse</button>}
        {['queued', 'waiting', 'failed', 'missed'].includes(status) && <button className="btn small quiet" disabled={busy} onClick={() => run('cancel', 'Skipped')}>Skip this one</button>}
        {status !== 'draft' || target.shot ? <button className="btn small quiet" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Hide log' : 'Show log'}</button> : null}
      </div>
      {open && <Log target={target} />}

      {live && (
        <Sheet title={`${account?.label}: finish the post`} wide={1180} onClose={() => setLive(false)} footer={
          <>
            <button className="btn" onClick={() => run('confirm', undefined, { posted: false }).then((ok) => ok && setLive(false))}>I did not post it</button>
            <button className="btn main-action" onClick={() => run('confirm', 'Marked as posted', { posted: true }).then((ok) => ok && setLive(false))}>I posted it</button>
          </>
        }>
          {method === 'phone' ? <PhoneScreen accountId={target.account_id} /> : <BrowserScreen accountId={target.account_id} />}
        </Sheet>
      )}
      {confirming && <Confirm onClose={() => setConfirming(false)} onDone={async (url) => (await run('confirm', 'Marked as posted', { posted: true, url })) && setConfirming(false)} />}
    </article>
  )
}

function Confirm({ onClose, onDone }: { onClose: () => void; onDone: (url: string) => void }) {
  const [url, setUrl] = useState('')
  return (
    <Sheet title="Mark as posted" onClose={onClose} footer={<button className="btn main-action" onClick={() => onDone(withScheme(url))}>It is online</button>}>
      <Field label="Address of the post" help="Optional, so you find it again later">{(field) => <input id={field} className="input" type="url" autoFocus placeholder="https://" value={url} onChange={(e) => setUrl(e.target.value)} />}</Field>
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
  if (!lines) return <p className="muted small">Loading …</p>
  return (
    <div className="stack">
      {lines.length ? <ul className="logs">{lines.map((line) => <li key={line.id}><span className="muted" title={showMoment(line.at, store.settings.timezone)}>{clockTime(line.at, store.settings.timezone)}</span><span className={line.level}>{line.message}</span></li>)}</ul> : <p className="muted small">Nothing happened yet.</p>}
      {shot && <a className="shotlink" href={`/api/shots/${shot}`} target="_blank" rel="noreferrer"><img src={`/api/shots/${shot}`} alt="What Castwerk saw last" /></a>}
    </div>
  )
}
