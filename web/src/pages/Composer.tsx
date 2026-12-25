import { useEffect, useMemo, useRef, useState } from 'react'
import { post as send, put } from '../api'
import { Dropzone, OlderFiles, pages, Tile } from '../Dropzone'
import { fileAddress } from '../installation'
import { t, type Text } from '../language'
import { holdsLink, withScheme } from '../link'
import { go } from '../route'
import { useStore } from '../store'
import { example, useLive } from '../stream'
import { addDays, clockTime, dayKey, deviceZone, sameClock, showMoment, toUtc, zoneName } from '../time'
import type { Account, Brand, Check, LiveState, Media, Options, Post, PostType } from '../types'
import { answersOf, Badge, Empty, Field, Icon, OptionFields, Segmented, Sheet, Switch } from '../ui'
import { cancel, collect, useWaiting, type Upload } from '../uploads'

type Pick = { account_id: number; post_type: string; options: Options }
type When = 'schedule' | 'queue' | 'now' | 'live'
type Draft = {
  brand_id: number; title: string; text: string; link: string; media: number[]; alts: Record<string, string>; picks: Pick[]
  when: When; day: string; time: string; repeat: string; until: string; streams: 'once' | 'always'
  /** Goes with a new post, so that sending it again after a lost answer does not make a second one. */
  key: string
  /** For a stored post: the version these changes were made to. */
  base: string
}
/** Where the browser keeps what was not saved: one new post, and the changes to each stored one. */
export const keepAs = (id: number) => (id ? `castwerk-unsaved-post-${id}` : 'castwerk-unsaved-post')
/** Changes to an older version of the post, until somebody has decided about them. */
const olderAs = (id: number) => `${keepAs(id)}-older`
export const forget = (id: number) => [keepAs(id), olderAs(id)].forEach((key) => sessionStorage.removeItem(key))
const kept = (key: string) => JSON.parse(sessionStorage.getItem(key) ?? 'null') as Draft | null
const keyOf = (pick: Pick) => `${pick.account_id}:${pick.post_type}`
const REPEATS: [string, Text][] = [['', 'Once'], ['daily', 'Every day'], ['weekdays', 'Monday to Friday'], ['weekly', 'Every week'], ['biweekly', 'Every two weeks'], ['monthly', 'Every month']]

export function Composer({ id, query }: { id: number; query: URLSearchParams }) {
  const store = useStore()
  const tz = store.settings.timezone
  const existing = store.posts.find((post) => post.id === id)

  const keep = keepAs(id)
  const [start] = useState(() => {
    const unsaved = kept(keep)
    if (existing) {
      const stored = fromPost(existing, tz, store.brand(existing.brand_id))
      const same = unsaved?.base === stored.base
      return { stored, unsaved: same ? unsaved : null, older: same ? kept(olderAs(id)) : unsaved ?? kept(olderAs(id)) }
    }
    const fresh: Draft = {
      brand_id: Number(localStorage.getItem('brand')) || store.brands[0]?.id || 0, title: '', text: '', link: '', media: [], alts: {}, picks: [],
      when: 'schedule', ...soon(tz), repeat: '', until: '', streams: 'always', key: randomKey(), base: '',
    }
    return { stored: null, unsaved: { ...fresh, ...unsaved }, older: null }
  })
  const { unsaved } = start
  const [stored, setStored] = useState(start.stored)
  const [draft, setDraft] = useState<Draft>(() => {
    if (stored) return unsaved ?? stored
    return { ...unsaved!, ...fromQuery(query, unsaved!, store.accounts) }
  })
  const [offer, setOffer] = useState(!!stored && !!unsaved)
  const [older, setOlder] = useState(start.older)
  const [tab, setTab] = useState(query.get('pick') ?? '')
  const [checks, setChecks] = useState<Check[]>([])
  const [library, setLibrary] = useState(false)
  const [busy, setBusy] = useState(false)
  const waiting = useWaiting(keep)
  const box = useRef<HTMLTextAreaElement>(null)
  const touched = useRef(false) // before somebody has clicked into the text, things are added at its end
  const [live] = useLive()
  const details = useRef<HTMLElement>(null)
  const set = (change: Partial<Draft>) => setDraft((old) => ({ ...old, ...change }))

  const changed = !!stored && !!existing && existing.updated_at !== draft.base
  const brand = store.brand(draft.brand_id) ?? store.brands[0]
  const accounts = store.accounts.filter((account) => account.brand_id === brand?.id || draft.picks.some((pick) => pick.account_id === account.id))
  const picks = draft.picks.filter((pick) => store.account(pick.account_id))
  const active = picks.find((pick) => keyOf(pick) === tab) ?? picks[0]
  const link = withScheme(draft.link)
  const targets = useMemo(
    () => picks.map((pick) => ({
      ...pick,
      options: { ...pick.options, ...(pick.options.link ? { link: withScheme(String(pick.options.link)) } : {}), ...(pick.options.answers ? { answers: answersOf(pick.options).filter((answer) => answer.trim()) } : {}), ...described({ ...draft.alts, ...ownAlt(pick) }) },
    })),
    [draft.picks, draft.alts, store.accounts],
  )

  const asked = query.toString()
  useEffect(() => {
    if (!asked) return
    setDraft((old) => ({ ...old, ...fromQuery(new URLSearchParams(asked), old, store.accounts) }))
    setOlder((old) => old && { ...old, ...fromQuery(new URLSearchParams(asked), old, store.accounts) }) // a new picture belongs into both versions
    history.replaceState(null, '', id ? `#/compose/${id}` : '#/compose') // used once, or coming back here would undo what was changed since
  }, [asked, id])
  useEffect(() => {
    if (id && !stored) return
    if (stored && JSON.stringify(draft) === JSON.stringify(stored)) sessionStorage.removeItem(keep)
    else sessionStorage.setItem(keep, JSON.stringify(draft))
  }, [draft, id, keep, stored])
  useEffect(() => {
    if (older) sessionStorage.setItem(olderAs(id), JSON.stringify(older))
    else sessionStorage.removeItem(olderAs(id))
  }, [older, id])
  useEffect(() => collect(keep, (files) => {
    setDraft((old) => files.reduce(attach, old))
    setOlder((old) => old && files.reduce(attach, old)) // they belong to those changes as well
  }), [keep])

  const { want } = store
  useEffect(() => want([...draft.media, ...draft.picks.flatMap((pick) => ownMedia(pick) ?? [])]), [want, draft.media, draft.picks])

  // Check while typing, but only once the typing pauses, and ignore answers that arrive late.
  useEffect(() => {
    if (!targets.length) return setChecks([])
    let current = true
    const timer = setTimeout(() => {
      send<Check[]>('/check', { title: draft.title, text: draft.text, link, media: draft.media, targets, action: draft.when })
        .then((found) => current && setChecks(found), () => {})
    }, 300)
    return () => {
      current = false
      clearTimeout(timer)
    }
  }, [targets, draft.title, draft.text, link, draft.media, draft.when, store.media])

  if (id && !existing) return <Empty title={t('This post no longer exists')}><a className="btn" href="#/plan">{t('Back to the planner')}</a></Empty>
  if (!store.accounts.length) return <Empty title={t('Add an account first')}><p>{t('A post needs at least one place to go.')}</p><a className="btn main-action" href="#/accounts">{t('Add an account')}</a></Empty>

  const checkOf = (pick: Pick) => checks.find((check) => check.account_id === pick.account_id && check.post_type === pick.post_type)
  const errors = picks.flatMap((pick) => (checkOf(pick)?.errors ?? []).map((error) => ({ pick, text: `${store.account(pick.account_id)?.label}: ${error}` })))
  const typeOf = (pick: Pick) => store.platform(store.account(pick.account_id)!.platform)?.types.find((type) => type.key === pick.post_type)
  const wantsTitle = picks.some((pick) => typeOf(pick)?.options.some((option) => option.key === 'title'))

  const toggle = (account: Account, type: PostType) => {
    const pick: Pick = { account_id: account.id, post_type: type.key, options: {} }
    const poll = picks.find((other) => isPoll(typeOf(other)) && other.options.answers)
    if (poll && isPoll(type)) pick.options.answers = poll.options.answers
    const has = picks.some((other) => keyOf(other) === keyOf(pick))
    set({ picks: has ? picks.filter((other) => keyOf(other) !== keyOf(pick)) : [...picks, pick] })
    if (has) cancel(keep, keyOf(pick))
    else setTab(keyOf(pick))
  }
  /** All polls of a post have the same answers, so they are typed once. */
  const change = (pick: Pick, options: Options) => set({
    picks: picks.map((other) => (keyOf(other) === keyOf(pick) ? { ...other, options }
      : options.answers !== pick.options.answers && isPoll(typeOf(pick)) && isPoll(typeOf(other)) ? { ...other, options: { ...other.options, answers: options.answers } } : other)),
  })
  const applyToSame = (pick: Pick) => {
    const platform = store.account(pick.account_id)!.platform
    set({ picks: picks.map((other) => (other.post_type === pick.post_type && store.account(other.account_id)!.platform === platform ? { ...other, options: { ...pick.options } } : other)) })
    store.say(t('Copied to the other accounts'))
  }
  const insert = (text: string) => {
    const at = touched.current && box.current ? box.current.selectionStart : draft.text.length
    const [before, after] = [draft.text.slice(0, at), draft.text.slice(at)]
    const added = (/\S$/.test(before) ? ' ' : '') + text + (/^\S/.test(after) ? ' ' : '')
    touched.current = true
    set({ text: before + added + after })
    requestAnimationFrame(() => box.current?.setSelectionRange(at + added.length, at + added.length))
  }

  const timed = draft.when === 'schedule' || draft.when === 'queue'
  const firstDay = draft.when === 'schedule' ? draft.day : dayKey(new Date(), tz)
  const save = async (action: 'draft' | When) => {
    const hole = action !== 'draft' && action !== 'live' && /\{(title|game|channel|link)\}/.exec(JSON.stringify([draft.text, link, wantsTitle && draft.title, targets]))
    if (hole && !confirm(t('Everybody will read {hole} in this post. Only a post with “When I go live” gets it filled in. Go on?', { hole: hole[0] }))) return
    setBusy(true) // until the page changes, or something typed in the meantime would be lost
    let saved: Post | undefined
    const ok = await store.act(async () => {
      const until = timed && draft.repeat ? draft.until : ''
      if (until && !(until >= firstDay && until.length === firstDay.length)) throw new Error(t('“Until” has to be after the day of the post'))
      const body = {
        brand_id: brand!.id, title: draft.title, text: draft.text, link, media: draft.media, targets, action, timezone: tz,
        scheduled_at: action === 'schedule' || (action === 'draft' && draft.when === 'schedule') ? toUtc(draft.day, draft.time, tz).toISOString() : null,
        on_live: draft.when === 'live' ? draft.streams : '', repeat: timed ? draft.repeat : '', repeat_until: until ? toUtc(until, '23:59', tz).toISOString() : null,
      }
      // The second half changes with the post. The same post sent again has the same key, a changed one counts as another post.
      const key = `${draft.key}-${fingerprint(JSON.stringify(body))}`
      saved = id ? await put<Post>(`/posts/${id}`, { ...body, base: draft.base }) : await send<Post>('/posts', body, { 'Idempotency-Key': key })
    })
    if (!ok || !saved) return setBusy(false)
    forget(id)
    localStorage.setItem('brand', String(brand!.id))
    await store.reload('posts').catch(() => {}) // the live connection brings it later
    store.say(action === 'draft' ? t('Draft saved') : action === 'now' ? (store.state.pause ? t('Saved. It goes out when you end the pause') : t('On its way')) : action === 'live' ? t('Saved. It goes out when your stream starts') : t('Planned for {moment}', { moment: showMoment(saved.scheduled_at!, tz) }))
    go(action === 'draft' || action === 'now' ? `post/${saved.id}` : 'plan')
  }
  // A description that is changed here counts for all accounts. Those that a script gave to one account stay otherwise.
  const describeAll = (alts: Record<string, string>) => set({
    alts,
    picks: draft.picks.map((pick) => (pick.options.alt ? { ...pick, options: { ...pick.options, alt: Object.fromEntries(Object.entries(ownAlt(pick)).filter(([file]) => alts[file] === draft.alts[file])) } } : pick)),
  })
  const showNewest = () => {
    const newest = fromPost(existing!, tz, store.brand(existing!.brand_id))
    if (JSON.stringify(draft) !== JSON.stringify(stored)) setOlder(draft) // only looking at the other version loses nothing
    setStored(newest)
    setDraft(newest)
    setOffer(false)
  }
  const reset = () => {
    cancel(keep)
    set({ title: '', text: '', link: '', media: [], alts: {}, picks: [], repeat: '', until: '', key: randomKey() })
  }

  const activeAccount = active && store.account(active.account_id)
  const activePlatform = activeAccount && store.platform(activeAccount.platform)
  const activeType = active && typeOf(active)
  const activeCheck = active && checkOf(active)
  const fixed = active && activeType && fitting(activeType, (ownMedia(active) ?? draft.media).map(store.file).filter((item) => item !== undefined))
  return (
    <>
      <div className="top">
        <h1>{id ? t('Edit post') : t('New post')}</h1>
        {!id && (draft.text || draft.media.length > 0 || picks.length > 0) && <button className="btn quiet" disabled={busy} onClick={reset}>{t('Clear')}</button>}
        {store.brands.length > 1 && (
          <select className="input" style={{ width: 'auto' }} aria-label={t('Brand')} value={brand?.id} disabled={busy} onChange={(e) => { picks.forEach((pick) => cancel(keep, keyOf(pick))); set({ brand_id: Number(e.target.value), picks: [] }) }}>
            {store.brands.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        )}
      </div>

      {stored && older ? (
        <div className="note row wrap" role="status">
          <span className="grow" style={{ minWidth: 220 }}>{t('This post was changed somewhere else in the meantime. You see the saved version, without your unsaved changes.')}</span>
          <button type="button" className="btn small" onClick={() => { setDraft({ ...older, base: stored.base }); setOlder(null); setOffer(false) }}>{t('Use my changes instead')}</button>
          <button type="button" className="btn small quiet" onClick={() => setOlder(null)}>{t('Forget them')}</button>
        </div>
      ) : stored && offer && (
        <div className="note row wrap" role="status">
          <span className="grow" style={{ minWidth: 220 }}>{t('These are the changes you have not saved yet.')}</span>
          <button type="button" className="btn small" onClick={() => { setDraft(stored); setOffer(false) }}>{t('Back to the saved post')}</button>
        </div>
      )}
      {changed && !busy && (
        <div className="note warn row wrap" role="status">
          <span className="grow" style={{ minWidth: 220 }}>{t('This post was changed somewhere else while you had it open here.')}</span>
          <button type="button" className="btn small" onClick={showNewest}>{t('Show that version')}</button>
          <button type="button" className="btn small" onClick={() => set({ base: existing!.updated_at })}>{t('Keep mine')}</button>
        </div>
      )}
      <div className="compose" inert={busy}>
        <div className="stack" style={{ gap: 18 }}>
          <section className="panel stack" aria-label={t('Content')}>
            <Field label={t('Text')}>
              {(field) => <textarea id={field} ref={box} className="input big" onFocus={() => { touched.current = true }} value={draft.text} onChange={(e) => set({ text: e.target.value })} placeholder={t('What do you want to say?')} />}
            </Field>
            {(brand?.snippets.length ?? 0) > 0 && (
              <div className="row wrap"><span className="label">{t('Insert')}</span>{brand!.snippets.map((snippet) => <button key={snippet.id} type="button" className="btn small" title={snippet.text} onClick={() => insert(snippet.text)}>{snippet.name}</button>)}</div>
            )}
            {draft.media.length > 0 && <MediaRow ids={draft.media} types={picks.filter((pick) => !ownMedia(pick)).map(typeOf)} alts={draft.alts} onIds={(media) => set({ media })} onAlt={describeAll} />}
            <Dropzone post={keep} brand={brand?.id}>
              {store.media.length > 0 && <button type="button" className="btn small" onClick={() => setLibrary(true)}>{t('From the library')}</button>}
            </Dropzone>
            <div className={wantsTitle ? 'side-by-side' : ''}>
              {wantsTitle && <Field label={t('Title')} help={t('For platforms that need one')}>{(field) => <input id={field} className="input" value={draft.title} maxLength={300} onChange={(e) => set({ title: e.target.value })} />}</Field>}
              <Field label={t('Link')} help={t('Optional')}>{(field) => <input id={field} className="input" type="url" inputMode="url" value={draft.link} placeholder="https://" onChange={(e) => set({ link: e.target.value })} onBlur={() => link !== draft.link && set({ link })} />}</Field>
            </div>
          </section>

          <section className="panel flush" aria-label={t('Where it goes')}>
            <div className="row" style={{ padding: '14px 16px 11px' }}><h2 className="grow">{t('Where it goes')}</h2>{picks.length > 0 && <span className="small muted">{t('{count} selected', { count: picks.length })}</span>}</div>
            <ul className="pick">
              {accounts.map((account) => {
                const platform = store.platform(account.platform)
                return (
                  <li key={account.id}>
                    <div className="who">
                      <Badge platform={platform} size={30} />
                      <div style={{ minWidth: 0 }}>
                        <div className="clip" style={{ fontWeight: 600 }}>{account.label}</div>
                        {account.status !== 'connected' && platform?.method !== 'phone' ? <a className="small" href="#/accounts">{t('Not signed in')}</a> : <div className="small muted clip">{platform?.name}</div>}
                      </div>
                    </div>
                    <div className="kinds">
                      {platform?.types.map((type) => {
                        const pick = picks.find((other) => other.account_id === account.id && other.post_type === type.key)
                        return <button key={type.key} type="button" className={`kind ${pick && checkOf(pick)?.errors.length ? 'bad' : ''}`} aria-pressed={!!pick} onClick={() => toggle(account, type)}>{type.label}</button>
                      })}
                    </div>
                  </li>
                )
              })}
              {!accounts.length && <li className="muted">{t('This brand has no accounts yet.')} <a href="#/accounts">{t('Add one')}</a></li>}
            </ul>
          </section>

          {active && activeAccount && activeType && (
            <section ref={details} className="panel flush" aria-label={t('Details per account')}>
              <div className="tabs" role="tablist">
                {picks.map((pick) => {
                  const account = store.account(pick.account_id)!
                  const check = checkOf(pick)
                  return (
                    <button key={keyOf(pick)} role="tab" aria-selected={pick === active} onClick={() => setTab(keyOf(pick))}>
                      <Badge platform={store.platform(account.platform)} size={18} />{account.label}, {typeOf(pick)?.label}
                      {check && <span className={`dot ${check.errors.length ? 'bad' : check.notes.length ? 'warn' : ''}`} title={check.errors.length ? t('Needs a fix') : t('Fine')} />}
                    </button>
                  )
                })}
              </div>
              <div className="stack" style={{ padding: 18 }}>
                {activeCheck?.errors.map((error) => <p key={error} className="note bad">{sentence(error)}</p>)}
                {fixed && <button type="button" className="btn small" style={{ justifySelf: 'start' }} onClick={() => change(active, { ...active.options, media: fixed })}>{fixed.length === 1 ? t('Only use {name} here', { name: store.file(fixed[0])?.name ?? '' }) : t('Only use the {count} files that fit here', { count: fixed.length })}</button>}
                {activeCheck?.notes.map((note) => <p key={note} className="note">{sentence(note)}</p>)}
                {activeType.note && <p className="small muted">{activeType.note}</p>}
                <Tailor key={keyOf(active)} post={keep} pick={active} type={activeType} draft={draft} onChange={(options) => change(active, options)} onAlt={describeAll} platformName={activePlatform!.name} accountMode={activeAccount.options.mode as string} />
                {picks.some((other) => other !== active && other.post_type === active.post_type && store.account(other.account_id)!.platform === activeAccount.platform) && (
                  <button type="button" className="btn small" style={{ justifySelf: 'start' }} onClick={() => applyToSame(active)}>{t('Use these details for all {platform} accounts', { platform: activePlatform!.name })}</button>
                )}
              </div>
            </section>
          )}
        </div>

        <aside className="preview-side">
          <section className="panel stack" aria-label={t('When')}>
            <Segmented pairs label={t('When')} value={draft.when} onChange={(when) => set({ when })} options={[['schedule', t('At a time')], ['queue', t('Next free slot')], ['live', t('When I go live')], ['now', t('Now')]]} />
            {draft.when === 'schedule' && (
              <div className="side-by-side" style={{ gridTemplateColumns: '1.3fr 1fr' }}>
                <Field label={t('Day')}>{(field) => <input id={field} className="input" type="date" value={draft.day} min={dayKey(new Date(), tz)} max={addDays(dayKey(new Date(), tz), 3650)} onChange={(e) => e.target.value && set({ day: e.target.value })} />}</Field>
                <Field label={t('Time')}>{(field) => <input id={field} className="input" type="time" value={draft.time} onChange={(e) => e.target.value && set({ time: e.target.value })} />}</Field>
              </div>
            )}
            {draft.when === 'queue' && !brand?.slots.length && <p className="note warn">{t('{brand} has no posting times yet.', { brand: brand?.name ?? '' })} <a href="#/settings">{t('Add some')}</a></p>}
            {draft.when === 'live' && <WhenLive live={live} streams={draft.streams} onStreams={(streams) => set({ streams })} onInsert={insert} />}
            {timed && (
              <div className={draft.repeat ? 'side-by-side' : ''}>
                <Field label={t('Repeat')}>{(field) => <select id={field} className="input" value={draft.repeat} onChange={(e) => set({ repeat: e.target.value })}>{REPEATS.map(([key, label]) => <option key={key} value={key}>{t(label)}</option>)}</select>}</Field>
                {draft.repeat && <Field label={t('Until')} help={t('Empty: no end')}>{(field) => <input id={field} className="input" type="date" value={draft.until} min={firstDay} onChange={(e) => set({ until: e.target.value })} />}</Field>}
              </div>
            )}
            {draft.when === 'now' && existing?.repeat && !existing.repeated && <p className="note warn">{t('This post repeats, and posting it now ends the repeats. To keep them, press Duplicate in the planner and post the copy.')}</p>}
            {timed && <Zone tz={tz} at={draft.when === 'schedule' ? toUtc(draft.day, draft.time, tz) : undefined} />}
            {errors.length > 0 && (
              <ul className="note bad stack tight">
                {errors.slice(0, 3).map(({ pick, text }) => <li key={text}><button type="button" className="plain" onClick={() => { setTab(keyOf(pick)); details.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }}>{text}</button></li>)}
                {errors.length > 3 && <li>{t('and {count} more', { count: errors.length - 3 })}</li>}
              </ul>
            )}
            <div className="stack tight">
              <button className="btn main-action" disabled={busy || waiting || !picks.length || errors.length > 0} onClick={() => save(draft.when)}>
                {waiting ? t('Waiting for the upload …') : draft.when === 'now' ? t('Post now') : draft.when === 'queue' ? t('Add to the queue') : draft.when === 'live' ? t('Wait for my stream') : t('Schedule')}
              </button>
              <button className="btn" disabled={busy || waiting} onClick={() => save('draft')}>{t('Save as draft')}</button>
            </div>
          </section>
          {active && activeType ? <Preview pick={active} type={activeType} draft={{ ...draft, link }} live={draft.when === 'live' ? live : undefined} /> : <div className="panel muted small">{t('Choose where the post goes to see how it will look.')}</div>}
        </aside>
      </div>
      {library && <LibrarySheet chosen={draft.media} onClose={() => setLibrary(false)} onChange={(media) => set({ media })} />}
    </>
  )
}

const HOLES: [string, Text][] = [['{title}', 'Title of the stream'], ['{game}', 'Game'], ['{link}', 'Link to the channel']]

/** Nothing tells Castwerk when the stream starts, so these posts would wait for ever. */
export function NotConnected({ live }: { live?: LiveState }) {
  if (!live || live.twitch.connected || live.heard) return null
  return (
    <p className="note warn">
      {live.scripts ? t('The script for OBS has not reported anything yet. Is it chosen in OBS?') : t('Castwerk does not know yet when you are live.')} <a href="#/settings">{live.scripts ? t('Look at the settings') : t('Connect Twitch or OBS')}</a>
    </p>
  )
}

/** A post that waits for the stream. */
function WhenLive({ live, streams, onStreams, onInsert }: { live?: LiveState; streams: Draft['streams']; onStreams: (streams: Draft['streams']) => void; onInsert: (text: string) => void }) {
  return (
    <>
      <Field label={t('How often')} help={live && (live.delay === 0
        ? t('It goes out as soon as Castwerk notices the start. A stream that breaks off and comes back counts as the same one.')
        : live.delay === 1
        ? t('It goes out about one minute after Castwerk notices the start. A stream that breaks off and comes back counts as the same one.')
        : t('It goes out about {count} minutes after Castwerk notices the start. A stream that breaks off and comes back counts as the same one.', { count: live.delay }))}>
        {(field) => <select id={field} className="input" value={streams} onChange={(e) => onStreams(e.target.value as Draft['streams'])}><option value="always">{t('Every time I go live')}</option><option value="once">{t('Only the next time')}</option></select>}
      </Field>
      <div className="stack tight">
        <span className="label">{t('Insert into the text')}</span>
        <div className="row wrap">{HOLES.map(([hole, label]) => <button key={hole} type="button" className="btn small" onClick={() => onInsert(hole)}>{t(label)}</button>)}</div>
        <span className="small muted">{t('Castwerk fills them in when the stream starts. They need the connection to Twitch, without it they stay empty.')}</span>
      </div>
      <NotConnected live={live} />
    </>
  )
}

/** In which time zone the times are, more clearly when this device has another one. */
function Zone({ tz, at }: { tz: string; at?: Date }) {
  const here = deviceZone()
  if (!here || [new Date(), at ?? new Date()].every((moment) => sameClock(moment, here, tz))) return <p className="small muted">{t('Times are in {zone}.', { zone: zoneName(tz) })}</p>
  return (
    <p className="note warn">
      {t('Times are in {zone}, but this device is set to {here}.', { zone: zoneName(tz), here: zoneName(here) })}{at && ` ${t('That is {moment} on this device.', { moment: showMoment(at.toISOString(), here) })}`} <a href="#/settings">{t('Change the time zone')}</a>
    </p>
  )
}

/** The suggested time for a post: the next full hour. */
function soon(tz: string) {
  const at = new Date(Date.now() + 3600_000)
  return { day: dayKey(at, tz), time: `${clockTime(at, tz).slice(0, 3)}00` }
}

// Without https, browsers have neither crypto.randomUUID nor crypto.subtle.
const randomKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('')
function fingerprint(text: string): string {
  let [a, b] = [0x811c9dc5, 0x9e3779b9]
  for (let i = 0; i < text.length; i++) {
    a = Math.imul(a ^ text.charCodeAt(i), 0x01000193)
    b = Math.imul(b ^ text.charCodeAt(i), 0x85ebca6b) ^ (b >>> 13)
  }
  return (a >>> 0).toString(16) + (b >>> 0).toString(16)
}

/** Descriptions of files that a script gave to one account only. */
const ownAlt = (pick: Pick) => (pick.options.alt ?? {}) as Record<string, string>
const described = (alt: Record<string, string>) => (Object.values(alt).some(Boolean) ? { alt } : {})

/** The files chosen for one account only. An empty list means that it gets none, nothing means the files of the post. */
const ownMedia = (pick: Pick) => pick.options.media as number[] | undefined

/** Puts an uploaded file where it belongs. */
function attach(draft: Draft, { pick, done }: Upload): Draft {
  if (!draft.picks.some((other) => keyOf(other) === pick && ownMedia(other))) return { ...draft, media: [...draft.media, done!.id] }
  return { ...draft, picks: draft.picks.map((other) => (keyOf(other) === pick && ownMedia(other) ? { ...other, options: { ...other.options, media: [...ownMedia(other)!, done!.id] } } : other)) }
}

/** The files this post type accepts, or null when it accepts all of them (or none). */
function fitting({ rule }: PostType, files: Media[]): number[] | null {
  const usable = files.filter((item) => rule.kinds.includes(item.kind) || (item.kind === 'image' && rule.still_seconds > 0))
  const right = usable.some((item) => item.kind === 'document') ? usable.filter((item) => item.kind === 'document').slice(0, 1) : usable
  let videos = 0
  const kept = (rule.mixed ? right : right.filter((item) => item.kind === right[0].kind))
    .filter((item) => item.kind !== 'video' || !rule.max_videos || ++videos <= rule.max_videos)
    .slice(0, rule.max_count)
  return kept.length && kept.length < files.length ? kept.map((item) => item.id) : null
}

/** A post that is a poll. A story may carry one too, but has a question of its own. */
const isPoll = (type?: PostType) => !!type?.options.some((option) => option.kind === 'answers' && option.required)

const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1)

function fromQuery(query: URLSearchParams, old: Draft, accounts: Account[]): Partial<Draft> {
  const day = query.get('day')
  const time = query.get('time')
  const brand = Number(query.get('brand'))
  const media = (query.get('media') ?? '').split(',').map(Number).filter(Boolean)
  const pick = old.picks.some((other) => keyOf(other) === query.get('pick') && accounts.some((account) => account.id === other.account_id)) && query.get('pick') // the files are only for this account
  const plus = (files: number[] = []) => [...new Set([...files, ...media])]
  return {
    ...(day && /^\d{4}-\d\d-\d\d$/.test(day) ? { day, when: 'schedule' as const } : {}),
    ...(time && /^\d\d:\d\d$/.test(time) ? { time } : {}),
    ...(brand && brand !== old.brand_id ? { brand_id: brand, picks: [] } : {}),
    ...(media.length && !pick ? { media: plus(old.media) } : {}),
    ...(media.length && pick ? { picks: old.picks.map((other) => (keyOf(other) === pick ? { ...other, options: { ...other.options, media: plus(ownMedia(other)) } } : other)) } : {}),
  }
}

function fromPost(post: Post, tz: string, brand?: Brand): Draft {
  const at = post.scheduled_at
  const past = !at || Date.parse(at) < Date.now()
  const alts: Record<string, string> = Object.assign({}, ...post.targets.map((target) => target.options.alt ?? {}))
  return {
    brand_id: post.brand_id, title: post.title, text: post.text, link: post.link, media: post.media,
    alts,
    picks: post.targets.map(({ account_id, post_type, options: { alt, ...options } }) => {
      const own = Object.fromEntries(Object.entries((alt ?? {}) as Record<string, string>).filter(([file, text]) => alts[file] !== text))
      return { account_id, post_type, options: Object.keys(own).length ? { ...options, alt: own } : options }
    }),
    when: post.on_live ? 'live' : !at && brand?.slots.length ? 'queue' : 'schedule', streams: post.on_live || 'always', ...(past ? soon(tz) : { day: dayKey(at, tz), time: clockTime(at, tz) }),
    repeat: post.repeat, until: post.repeat_until ? dayKey(post.repeat_until, tz) : '', key: '', base: post.updated_at,
  }
}

/** `types` are the places these files go to. */
function MediaRow({ ids, types, alts, onIds, onAlt }: { ids: number[]; types: (PostType | undefined)[]; alts: Record<string, string>; onIds: (ids: number[]) => void; onAlt: (alts: Record<string, string>) => void }) {
  const store = useStore()
  const [describe, setDescribe] = useState<Media | null>(null)
  const move = (index: number, step: number) => {
    const next = [...ids]
    next.splice(index + step, 0, ...next.splice(index, 1))
    onIds(next)
  }
  return (
    <>
      <div className="tiles">
        {ids.map((id, index) => {
          const item = store.file(id)
          if (!item) return null
          return (
            <div key={`${id}-${index}`} className="stack tight">
              <Tile item={item}><button type="button" className="round corner" aria-label={t('Remove {name}', { name: item.name })} onClick={() => onIds(ids.filter((_, i) => i !== index))}><Icon name="close" /></button></Tile>
              <div className="row" style={{ gap: 2 }}>
                {ids.length > 1 && <button type="button" className="btn quiet icon small" disabled={!index} aria-label={t('Move left')} onClick={() => move(index, -1)}><Icon name="left" size={15} /></button>}
                {item.kind !== 'document' && <button type="button" className="btn quiet small grow" style={{ padding: 0 }} title={alts[id] || (item.kind === 'image' ? t('Description for people who cannot see the picture') : t('Description for people who cannot see the video'))} onClick={() => setDescribe(item)}>{alts[id] ? t('Alt ✓') : t('Alt text')}</button>}
                {ids.length > 1 && <button type="button" className="btn quiet icon small" disabled={index === ids.length - 1} aria-label={t('Move right')} onClick={() => move(index, 1)}><Icon name="right" size={15} /></button>}
              </div>
            </div>
          )
        })}
      </div>
      {describe && (
        <Sheet title={describe.kind === 'image' ? t('Describe the picture') : t('Describe the video')} onClose={() => setDescribe(null)} footer={<button className="btn main-action" onClick={() => setDescribe(null)}>{t('Done')}</button>}>
          <Field label={t('Alt text')} help={t('Read aloud by screen readers. Used where the platform supports it.')}>
            {(field) => <textarea id={field} className="input" autoFocus maxLength={1000} value={alts[describe.id] ?? ''} onChange={(e) => onAlt({ ...alts, [describe.id]: e.target.value })} />}
          </Field>
          {types.length > 0 && !types.some((type) => type && describable(type, describe)) && (
            <p className="note">{describe.kind === 'image' ? t('Nothing you chose takes a description for pictures, so it will be left out.') : t('Nothing you chose takes a description for videos, so it will be left out.')}</p>
          )}
        </Sheet>
      )}
    </>
  )
}

/** Whether people get to see the description of this file. A picture that is shown as a video loses it. */
const describable = ({ rule, alt_text }: PostType, { kind }: Media) => rule.max_count > 0 && rule.kinds.includes(kind) && (alt_text === 'all' || alt_text === kind)

function LibrarySheet({ chosen, onChange, onClose }: { chosen: number[]; onChange: (ids: number[]) => void; onClose: () => void }) {
  const store = useStore()
  return (
    <Sheet title={t('Choose from the library')} wide={860} onClose={onClose} footer={<button className="btn main-action" onClick={onClose}>{t('Done')}</button>}>
      <div className="tiles">
        {store.media.map((item) => <Tile key={item.id} item={item} pressed={chosen.includes(item.id)} onClick={() => onChange(chosen.includes(item.id) ? chosen.filter((id) => id !== item.id) : [...chosen, item.id])} />)}
      </div>
      <OlderFiles />
    </Sheet>
  )
}

/** Everything that can differ from the shared content for one account. */
function Tailor({ post, pick, type, draft, onChange, onAlt, platformName, accountMode }: { post: string; pick: Pick; type: PostType; draft: Draft; onChange: (options: Options) => void; onAlt: (alts: Record<string, string>) => void; platformName: string; accountMode?: string }) {
  const store = useStore()
  const [library, setLibrary] = useState(false)
  const { options } = pick
  const without = (key: string) => {
    const { [key]: _gone, ...rest } = options
    return rest
  }
  const ownText = typeof options.text === 'string'
  const files = ownMedia(pick)
  const text = ownText ? (options.text as string) : draft.text
  const shaped = type.rule.max_count > 0 && (type.rule.min_aspect > 0 || type.rule.max_aspect > 0 || type.rule.alike)
  const mode = (options.mode as string) || accountMode || type.default_mode
  const fields = type.options.map((option) => (option.key === 'title' ? { ...option, help: option.help || t('Empty: the title above'), required: option.required && !draft.title } : option))
  return (
    <>
      <OptionFields options={fields} values={options} onChange={onChange} />
      {(type.max_text > 0 || type.needs_text) && <Switch label={t('Different text here')} checked={ownText} onChange={(on) => onChange(on ? { ...options, text: draft.text } : without('text'))} />}
      {ownText && (
        <Field label={t('Text for {platform}', { platform: platformName })} help={type.max_text ? t('{count} of {max} characters', { count: text.length, max: type.max_text }) : undefined}>
          {(field) => <textarea id={field} className="input" value={text} onChange={(e) => onChange({ ...options, text: e.target.value })} />}
        </Field>
      )}
      {type.rule.max_count > 0 && <Switch label={t('Different images or videos here')} checked={!!files} onChange={(on) => { cancel(post, keyOf(pick)); onChange(on ? { ...options, media: draft.media } : without('media')); if (on && store.media.length) setLibrary(true) }} />}
      {files && (
        <>
          {files.length > 0 ? <MediaRow ids={files} types={[type]} alts={draft.alts} onIds={(media) => onChange({ ...options, media })} onAlt={onAlt} /> : <p className="note">{t('No files here: this post goes out without images and videos.')}</p>}
          <Dropzone post={post} pick={keyOf(pick)} brand={store.account(pick.account_id)?.brand_id}>
            {store.media.length > 0 && <button type="button" className="btn small" onClick={() => setLibrary(true)}>{t('From the library')}</button>}
          </Dropzone>
        </>
      )}
      {shaped && (
        <Field label={t('If the shape does not fit')}>
          {(field) => (
            <select id={field} className="input" value={(options.fit as string) || 'auto'} onChange={(e) => onChange({ ...options, fit: e.target.value })}>
              <option value="auto">{t('Keep everything, blur the border')}</option>
              <option value="crop">{t('Fill the frame, cut the edges')}</option>
              <option value="none">{t('Do not change my file')}</option>
            </select>
          )}
        </Field>
      )}
      <Field label={t('How it is sent')} help={mode === 'assist' ? t('When it is time, Castwerk tells you. One click fills everything in, and you press the button.') : t('Castwerk does everything by itself.')}>
        {(field) => (
          <select id={field} className="input" value={(options.mode as string) || ''} onChange={(e) => onChange(e.target.value ? { ...options, mode: e.target.value } : without('mode'))}>
            <option value="">{(accountMode || type.default_mode) === 'assist' ? t('As set for the account (you press the button)') : t('As set for the account (automatic)')}</option>
            <option value="auto">{t('Automatic')}</option>
            <option value="assist">{t('I press the button')}</option>
          </select>
        )}
      </Field>
      {library && <LibrarySheet chosen={files ?? draft.media} onClose={() => setLibrary(false)} onChange={(media) => onChange({ ...options, media })} />}
    </>
  )
}

function Preview({ pick, type, draft, live }: { pick: Pick; type: PostType; draft: Draft; /** Only for a post that waits for the stream */ live?: LiveState }) {
  const store = useStore()
  const account = store.account(pick.account_id)!
  const [page, setPage] = useState(0)
  const ids = ownMedia(pick) ?? draft.media
  const files = type.rule.max_count ? ids.map((id) => store.file(id)).filter((item) => item !== undefined) : []
  const item = files[Math.min(page, files.length - 1)]
  const written = [(pick.options.text as string | undefined) ?? draft.text, (pick.options.title as string) || draft.title, String(pick.options.question ?? ''), draft.link]
  const [text, title, question, link] = written.map((part) => example(part, live))
  const hasTitle = type.options.some((option) => option.key === 'title')
  const answers = type.options.some((option) => option.kind === 'answers') ? answersOf(pick.options).filter((answer) => answer.trim()).map((answer) => example(answer, live)) : []
  const filled = [text, title, question, link].join() !== written.join()
  const frame = item && shape(type, item, (pick.options.fit as string) || 'auto', files[0])
  return (
    <section className="phone" aria-label={t('Preview')}>
      <div className="head">
        <Badge platform={store.platform(account.platform)} size={30} />
        <div className="grow"><div className="clip" style={{ fontWeight: 650 }}>{account.handle || account.label}</div><div className="small muted">{type.label}</div></div>
      </div>
      {item && frame && (
        <div className="frame" style={{ aspectRatio: String(frame.aspect), width: `min(100%, calc(44dvh * ${frame.aspect}))`, marginInline: 'auto' }}>
          {frame.how === 'blur' && <img className="blur" src={fileAddress(item.id, 'thumb')} alt="" />}
          {item.kind === 'video'
            ? <video key={item.id} className={frame.how === 'crop' ? 'fill' : ''} src={fileAddress(item.id, 'file')} poster={fileAddress(item.id, 'thumb')} controls muted playsInline preload="none" />
            : <img className={frame.how === 'crop' ? 'fill' : ''} src={fileAddress(item.id, item.kind === 'document' ? 'thumb' : 'file')} alt="" />}
          {item.kind === 'document' && <span className="pages">{pages(item)}</span>}
          {frame.aspect < 0.65 && item.kind === 'image' && <div className="safe" title={t('Buttons of the app cover the area above and below')} />}
          {files.length > 1 && <button type="button" className="pages" style={{ border: 0 }} onClick={() => setPage((page + 1) % files.length)}>{Math.min(page, files.length - 1) + 1} / {files.length}</button>}
        </div>
      )}
      {(hasTitle && title) || ((type.max_text > 0 || type.needs_text) && text) || link ? (
        <div className="copy" style={{ paddingTop: item ? 12 : 0 }}>
          {hasTitle && title && <b style={{ display: 'block' }}>{title}</b>}
          {(type.max_text > 0 || type.needs_text) && text}
          {link && !holdsLink(text, link) && <span style={{ display: 'block', color: 'var(--signal-text)' }}>{link}</span>}
        </div>
      ) : !item && !answers.length && <div className="copy muted">{t('Nothing to show yet.')}</div>}
      {answers.length > 0 && question && <div className="copy" style={{ paddingTop: 12 }}><b>{question}</b></div>}
      {answers.length > 0 && <ul className="poll">{answers.map((answer, index) => <li key={index}>{answer}</li>)}</ul>}
      {filled && <p className="copy small muted" style={{ paddingTop: 8 }}>{t('With an example instead of your real stream')}</p>}
    </section>
  )
}

/** The same decision the server makes when it prepares the file. */
function shape({ rule }: PostType, item: Media, fit: string, first = item): { aspect: number; how: 'keep' | 'blur' | 'crop' } {
  const aspect = item.width / item.height || 1
  if (item.kind === 'document') return { aspect, how: 'keep' }
  if (rule.alike && item !== first) {
    const goal = shape({ rule } as PostType, first, 'auto').aspect
    return Math.abs(aspect / goal - 1) <= 0.01 || fit === 'none' ? { aspect, how: 'keep' } : { aspect: goal, how: fit === 'crop' ? 'crop' : 'blur' }
  }
  const fits = (!rule.min_aspect || aspect >= rule.min_aspect * 0.99) && (!rule.max_aspect || aspect <= rule.max_aspect * 1.01)
  if (fits || fit === 'none') return { aspect, how: 'keep' }
  return { aspect: rule.target_aspect || (rule.min_aspect && aspect < rule.min_aspect ? rule.min_aspect : rule.max_aspect), how: fit === 'crop' ? 'crop' : 'blur' }
}
