import { useEffect, useMemo } from 'react'
import { put } from './api'
import { t, type Text } from './language'
import { go, useRoute } from './route'
import { useStore } from './store'
import { Icon, Toasts, useNow, type IconName } from './ui'
import { Accounts } from './pages/Accounts'
import { Composer } from './pages/Composer'
import { DesignPage } from './pages/Design'
import { Library } from './pages/Library'
import { Planner, openWork } from './pages/Planner'
import { PostSheet } from './pages/PostSheet'
import { SettingsPage } from './pages/Settings'

const PAGES: [string, Text, IconName][] = [
  ['plan', 'Planner', 'plan'], ['compose', 'New post', 'write'], ['media', 'Media', 'media'], ['accounts', 'Accounts', 'people'], ['settings', 'Settings', 'gear'],
]

export function Shell({ onSignedOut }: { onSignedOut: () => void }) {
  const store = useStore()
  const { page, id, query } = useRoute()
  const running = store.posts.flatMap((post) => post.targets).filter((target) => target.status === 'running')
  const waiting = useMemo(() => openWork(store.posts).length, [store.posts])
  const needLogin = store.accounts.filter((account) => account.status === 'needs_login').length
  const now = useNow()
  const shown = page === 'post' ? 'plan' : page === 'design' ? 'media' : page
  const title = t(PAGES.find(([name]) => name === shown)?.[1] ?? 'Planner')

  useEffect(() => {
    document.title = `${waiting ? `(${waiting}) ` : ''}${title} · Castwerk`
  }, [title, waiting])
  useEffect(() => { scrollTo(0, 0) }, [shown])

  const resume = () => store.act(async () => { await put('/settings', { pause: false }); await store.reload('settings', 'state') }, t('Running again'))
  const onAir = running.map((target) => store.platform(store.account(target.account_id)?.platform ?? '')?.name).filter(Boolean).join(', ')
  return (
    <div className="shell">
      <aside className="desk">
        <div className="logo"><img src="/icon.svg" alt="" />Castwerk</div>
        <nav className="nav" aria-label={t('Main')}>
          {PAGES.map(([name, label, icon]) => (
            <a key={name} href={`#/${name}`} aria-current={shown === name ? 'page' : undefined}>
              <Icon name={icon} />{t(label)}
              {name === 'plan' && waiting > 0 && <span className="count" title={t('Posts that need you')}>{waiting}</span>}
              {name === 'accounts' && needLogin > 0 && <span className="count" title={t('Accounts to sign in to')}>{needLogin}</span>}
            </a>
          ))}
        </nav>
        <div className="lamp">
          <div role="status">
            {running.length > 0 ? <><strong><span className="bulb on" />{running.every((target) => target.resume) ? t('Filling in') : t('On air')}</strong>{onAir}</>
              : store.state.pause ? <><strong><span className="bulb off" />{t('Paused')}</strong>{t('Nothing goes out')}</>
              : <strong><span className="bulb ready" />{t('Ready')}</strong>}
          </div>
          {!running.length && !store.state.pause && nextUp(store.posts, now)}
        </div>
      </aside>
      <main className="main">
        {store.offline && <p className="offline" role="alert">{t('The connection to Castwerk is lost. Trying again …')}</p>}
        {store.state.pause && (
          <div className="paused" role="status">
            <span className="grow"><b>{t('Paused.')}</b> {t('Nothing goes out until you end the pause.')}</span>
            <button className="btn small" onClick={resume}><Icon name="play" size={16} />{t('End the pause')}</button>
          </div>
        )}
        {shown === 'compose' ? <Composer key={id || 'new'} id={Number(id) || 0} query={query} />
          : page === 'design' ? <DesignPage key={id || 'new'} id={Number(id) || 0} query={query} />
          : shown === 'media' ? <Library />
          : shown === 'accounts' ? <Accounts />
          : shown === 'settings' ? <SettingsPage onSignedOut={onSignedOut} />
          : <Planner />}
      </main>
      {page === 'post' && <PostSheet id={Number(id)} onClose={() => go('plan')} />}
      <Toasts />
    </div>
  )
}

function nextUp(posts: { state: string; scheduled_at: string | null }[], now: number) {
  const next = Math.min(...posts.filter((post) => post.state === 'scheduled' && post.scheduled_at).map((post) => Date.parse(post.scheduled_at!)).filter((at) => at > now))
  if (!Number.isFinite(next)) return t('Nothing planned')
  const minutes = Math.round((next - now) / 60000)
  if (minutes < 60) return t('Next post in {count} min', { count: Math.max(1, minutes) })
  if (minutes < 2880) return t('Next post in {count} h', { count: Math.round(minutes / 60) })
  return t('Next post in {count} days', { count: Math.round(minutes / 1440) })
}
