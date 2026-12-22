import { useSyncExternalStore } from 'react'

const listen = (changed: () => void) => {
  addEventListener('hashchange', changed)
  return () => removeEventListener('hashchange', changed)
}

/** "#/compose/12?day=2026-01-02" becomes page "compose", id "12" and the query. */
export function useRoute() {
  const hash = useSyncExternalStore(listen, () => location.hash)
  const [path, query = ''] = hash.replace(/^#\/?/, '').split('?')
  const [page = '', id = ''] = path.split('/')
  return { page: page || 'plan', id, query: new URLSearchParams(query), key: hash }
}

export const go = (path: string) => {
  location.hash = `/${path}`
}
