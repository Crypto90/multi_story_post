import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { get, signedOut } from './api'
import { settle } from './installation'
import { resume } from './uploads'
import type { Account, Brand, Media, Platform, Post, Settings, State } from './types'

type Data = {
  platforms: Platform[]
  brands: Brand[]
  accounts: Account[]
  posts: Post[]
  /** The newest files. `older` says that there are more, which loadOlder() adds. */
  media: Media[]
  older: boolean
  settings: Settings
  state: State
}
type Kind = 'platforms' | 'brands' | 'accounts' | 'posts' | 'media' | 'settings' | 'state'
type Toast = { id: number; text: string; bad: boolean }
type Store = Data & {
  reload: (...kinds: Kind[]) => Promise<void>
  say: (text: string, bad?: boolean) => void
  /** Run an action, show its error, return whether it worked. */
  act: (job: () => Promise<unknown>, done?: string) => Promise<boolean>
  onEvent: (handler: (event: LiveEvent) => void) => () => void
  toasts: Toast[]
  platform: (key: string) => Platform | undefined
  account: (id: number) => Account | undefined
  brand: (id: number) => Brand | undefined
  file: (id: number) => Media | undefined
  loadOlder: () => Promise<void>
  /** Make sure that file() knows these, however old they are. The files of all posts are known already. */
  want: (files: number[]) => void
  offline: boolean
}
export type LiveEvent = { kind: string; target?: number }

const PATHS: Record<Kind, string> = {
  platforms: '/platforms', brands: '/brands', accounts: '/accounts', posts: '/posts', media: '/media', settings: '/settings', state: '/state',
}
const RELOADS: Record<string, Kind[]> = {
  brands: ['brands'], accounts: ['accounts'], posts: ['posts'], target: ['posts', 'accounts'], media: ['media'], settings: ['settings', 'state'],
}
const PAGE = 500

/** The newest files, as many pages of them as asked for. */
async function loadMedia(pages: number): Promise<Pick<Data, 'media' | 'older'>> {
  const media: Media[] = []
  for (let page = 1; ; page++) {
    const next = await get<Media[]>(`${PATHS.media}?limit=${PAGE}&before=${media.at(-1)?.id ?? 0}`)
    media.push(...next)
    if (page >= pages || next.length < PAGE) return { media, older: next.length === PAGE }
  }
}

const filesOf = (post: Post) => [...post.media, ...post.targets.flatMap((target) => (target.options.media as number[] | undefined) ?? [])]

const Context = createContext<Store | null>(null)

export function useStore(): Store {
  const store = useContext(Context)
  if (!store) throw new Error('store is missing')
  return store
}

export function StoreProvider({ children, waiting }: { children: ReactNode; waiting: ReactNode }) {
  const [data, setData] = useState<Partial<Data>>({})
  const [toasts, setToasts] = useState<Toast[]>([])
  const [offline, setOffline] = useState(false)
  const pages = useRef(1)
  const [wanted, setWanted] = useState<number[]>([])
  const [extra, setExtra] = useState<Media[]>([])
  const listeners = useRef(new Set<(event: LiveEvent) => void>())
  const counter = useRef(0)

  const say = useCallback((text: string, bad = false) => {
    const id = ++counter.current
    setToasts((all) => [...all.slice(-3), { id, text, bad }])
    setTimeout(() => setToasts((all) => all.filter((toast) => toast.id !== id)), bad ? 9000 : 4000)
  }, [])

  const reload = useCallback(async (...kinds: Kind[]) => {
    const loaded = await Promise.all(kinds.map(async (kind) => (kind === 'media' ? loadMedia(pages.current) : { [kind]: await get(PATHS[kind]) })))
    const all: Partial<Data> = Object.assign({}, ...loaded)
    if (all.state && !settle(all.state.installation)) return // the page starts anew, because a backup was restored
    setData((old) => ({ ...old, ...all }))
  }, [])
  const loadOlder = useCallback(() => {
    pages.current += 1
    return reload('media')
  }, [reload])
  const want = useCallback((files: number[]) => setWanted((old) => (files.every((id) => old.includes(id)) ? old : [...new Set([...old, ...files])])), [])

  const act = useCallback(async (job: () => Promise<unknown>, done?: string) => {
    try {
      await job()
      if (done) say(done)
      return true
    } catch (error) {
      say(error instanceof Error ? error.message : String(error), true)
      return false
    }
  }, [say])

  const onEvent = useCallback((handler: (event: LiveEvent) => void) => {
    listeners.current.add(handler)
    return () => void listeners.current.delete(handler)
  }, [])

  useEffect(() => {
    const everything = () => reload(...(Object.keys(PATHS) as Kind[])).catch((error) => say(error.message, true))
    everything()
    resume({ say, reload })
    // Many events can arrive at once while a post goes out, so collect them for a moment.
    const wanted = new Set<Kind>()
    let timer = 0
    const flush = () => {
      const kinds = [...wanted]
      wanted.clear()
      timer = 0
      reload(...kinds).catch(() => {})
    }
    let source: EventSource
    let lost = false
    let ended = false
    let again = 0
    let pause = 2000
    const connect = () => {
      source = new EventSource('/api/events')
      source.onopen = () => {
        if (lost) everything()
        lost = false
        pause = 2000
        setOffline(false)
      }
      source.onerror = () => {
        lost = true
        setOffline(true)
        // The browser only tries again by itself after a lost connection, not after an answer such as 401 or 502.
        if (source.readyState === EventSource.CLOSED) reconnect()
      }
      source.onmessage = (message) => {
        const event = JSON.parse(message.data) as LiveEvent
        listeners.current.forEach((handler) => handler(event))
        RELOADS[event.kind]?.forEach((kind) => wanted.add(kind))
        if (wanted.size && !timer) timer = window.setTimeout(flush, 150)
      }
    }
    const reconnect = async () => {
      const state = await get<State>(PATHS.state).catch(() => null)
      if (ended) return
      if (state && !state.signed_in) return signedOut()
      again = window.setTimeout(connect, pause)
      pause = Math.min(pause * 2, 30_000)
    }
    connect()
    return () => {
      ended = true
      source.close()
      clearTimeout(timer)
      clearTimeout(again)
    }
  }, [reload, say])

  // With many files, a post may use some that are older than the loaded pages. What does not come back was deleted.
  useEffect(() => {
    if (!data.older || !data.media || !data.posts) return
    const known = new Set(data.media.map((item) => item.id))
    const missing = [...new Set([...data.posts.flatMap(filesOf), ...wanted])].filter((id) => !known.has(id))
    const parts = Array.from({ length: Math.ceil(missing.length / 100) }, (_, index) => missing.slice(index * 100, index * 100 + 100))
    let current = true
    Promise.all(parts.map((ids) => get<Media[]>(`${PATHS.media}?ids=${ids.join(',')}`))).then((found) => current && setExtra(found.flat()), () => {})
    return () => { current = false }
  }, [data.posts, data.media, data.older, wanted])

  const value = useMemo(() => {
    const ready = (Object.keys(PATHS) as Kind[]).every((kind) => data[kind] !== undefined)
    if (!ready) return null
    const all = data as Data
    const platforms = new Map(all.platforms.map((p) => [p.key, p]))
    const accounts = new Map(all.accounts.map((a) => [a.id, a]))
    const brands = new Map(all.brands.map((b) => [b.id, b]))
    const media = new Map([...extra, ...all.media].map((m) => [m.id, m]))
    return {
      ...all, reload, say, act, onEvent, toasts, offline, loadOlder, want,
      platform: (key: string) => platforms.get(key),
      account: (id: number) => accounts.get(id),
      brand: (id: number) => brands.get(id),
      file: (id: number) => media.get(id),
    } satisfies Store
  }, [data, extra, reload, say, act, onEvent, toasts, offline, loadOlder, want])

  return value ? <Context.Provider value={value}>{children}</Context.Provider> : <>{waiting}</>
}
