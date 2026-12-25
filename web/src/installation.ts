const KEY = 'castwerk-installation'
let current = ''

/** The server says which installation this is. The ID changes with every restore, because the same numbers mean other posts and
 *  files then. So nothing that this tab still holds may survive it. Returns false when the page starts anew. */
export function settle(id = ''): boolean {
  const before = sessionStorage.getItem(KEY)
  if (id && before && before !== id) {
    sessionStorage.clear() // unsaved posts and designs
    location.reload()
    return false
  }
  if (id) sessionStorage.setItem(KEY, id)
  current = id
  return true
}

/** The browser keeps files for a day, so their address has to be another one after a restore. */
export const fileAddress = (id: number, kind: 'file' | 'thumb') => `/api/media/${id}/${kind}?${current}`
