import { ApiError, upload } from './api'
import { shared } from './shared'
import type { Media } from './types'

/** A file on its way. It belongs to a post, or to one account of a post (`pick`), or only to the library (both are empty). */
export type Upload = { id: number; post: string; pick: string; source: File; share: number; done?: Media }
type Helpers = { say: (text: string, bad?: boolean) => void; reload: (kind: 'media') => Promise<void> }

// Kept outside of the pages: an upload goes on while you look at another page, and its post has to know when you come back.
const queue = shared<Upload[]>([])
let counter = 0
let running: { id: number; stop: AbortController } | null = null

const forget = (gone: Upload[]) => queue.set(queue.get().filter((item) => !gone.some((other) => other.id === item.id)))

/** The files on their way to one place, the first one is running or runs next. */
export const useUploads = (post: string, pick: string) => queue.use((all) => all).filter((item) => item.post === post && item.pick === pick)

/** Whether files for this post or for one of its accounts are missing. */
export const useWaiting = (post: string) => queue.use((all) => all.some((item) => item.post === post))

/** Hands over the finished files of a post, also those that finished while another page was open. */
export function collect(post: string, take: (files: Upload[]) => void) {
  const look = () => {
    const files = queue.get().filter((item) => item.post === post && item.done)
    if (!files.length) return
    take(files)
    forget(files)
  }
  look()
  return queue.watch(look)
}

/** Stops the uploads for one place, or without `pick` all of a post. */
export function cancel(post: string, pick?: string) {
  const gone = queue.get().filter((item) => item.post === post && (pick === undefined || item.pick === pick))
  forget(gone)
  if (gone.some((item) => item.id === running?.id)) running?.stop.abort()
}

export function add(files: File[], post: string, pick: string, helpers: Helpers) {
  queue.set([...queue.get(), ...files.map((source) => ({ id: ++counter, post, pick, source, share: 0 }))])
  if (!running) work(helpers)
}

/** Goes on with what had to stop when the session ended. */
export function resume(helpers: Helpers) {
  if (!running) work(helpers)
}

/** Files go up one after another, so a home connection is not split between them. */
async function work({ say, reload }: Helpers) {
  for (let next; (next = queue.get().find((item) => !item.done)); ) {
    const { id, post, source } = next
    const stop = new AbortController()
    const change = (part: Partial<Upload>) => queue.set(queue.get().map((item) => (item.id === id ? { ...item, ...part } : item)))
    running = { id, stop }
    try {
      const done = await upload(source, (share) => change({ share }), stop.signal)
      await reload('media').catch(() => {})
      if (post) change({ done })
      else forget([next])
    } catch (error) {
      if (!stop.signal.aborted && error instanceof ApiError && error.status === 401) break // goes on after the next sign-in
      if (!stop.signal.aborted) say((error as Error).message, true)
      forget([next])
    }
  }
  running = null
}
