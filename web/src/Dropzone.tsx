import { useRef, useState, type ReactNode } from 'react'
import { useStore } from './store'
import { seconds } from './time'
import type { Media } from './types'
import { Icon } from './ui'
import { add, cancel, useUploads } from './uploads'

const TYPES = '.jpg,.jpeg,.png,.webp,.heic,.heif,.hif,.avif,.gif,.mp4,.mov,.m4v,.webm,.mkv,.pdf'

/** Upload area for the library, or for a post, or for one account (`pick`) of a post. */
export function Dropzone({ post = '', pick = '', children }: { post?: string; pick?: string; children?: ReactNode }) {
  const store = useStore()
  const input = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  const uploads = useUploads(post, pick)
  const [running] = uploads
  const take = (files: File[]) => add(files, post, pick, store)

  return (
    <div
      className={`drop ${over ? 'over' : ''}`}
      onDragOver={(event) => { if (event.dataTransfer.types.includes('Files')) { event.preventDefault(); setOver(true) } }}
      onDragLeave={() => setOver(false)}
      onDrop={(event) => { event.preventDefault(); setOver(false); take([...event.dataTransfer.files]) }}
    >
      {running ? (
        <>
          <span className="clip" style={{ maxWidth: '100%' }}>{running.share < 1 ? 'Uploading' : 'Reading'} {running.source.name}{uploads.length > 1 && `, ${uploads.length - 1} more to go`}</span>
          <progress value={running.share} max={1} aria-label="Upload" style={{ width: 'min(300px, 100%)', accentColor: 'var(--signal)' }} />
          <button type="button" className="btn quiet small" onClick={() => cancel(post, pick)}>Stop the upload</button>
        </>
      ) : (
        <>
          <span>Drop images, videos or a PDF here</span>
          <div className="row wrap" style={{ justifyContent: 'center' }}>
            <button type="button" className="btn small" onClick={() => input.current?.click()}>Choose files</button>
            {children}
          </div>
        </>
      )}
      <input ref={input} type="file" multiple hidden accept={TYPES} onChange={(event) => { const files = [...(event.target.files ?? [])]; event.target.value = ''; take(files) }} />
    </div>
  )
}

export const pages = (item: Media) => `${item.pages} page${item.pages === 1 ? '' : 's'}`

export function Tile({ item, onClick, pressed, children }: { item: Media; onClick?: () => void; pressed?: boolean; children?: ReactNode }) {
  const picture = <img src={`/api/media/${item.id}/thumb`} alt={item.name} loading="lazy" draggable={false} />
  const foot = <span className="foot"><span>{item.kind === 'document' ? 'PDF' : `${item.width}×${item.height}`}</span>{item.kind === 'document' && <span>{pages(item)}</span>}{item.kind === 'video' && <span>{seconds(item.duration)}</span>}</span>
  if (!onClick) return <div className="tile">{picture}{foot}{children}</div>
  return <button type="button" className="tile" style={{ padding: 0 }} aria-pressed={pressed} title={item.name} onClick={onClick}>{picture}{foot}{pressed && <span className="round corner" style={{ background: 'var(--signal)' }}><Icon name="plus" /></span>}</button>
}

/** The library starts with the newest files. */
export function OlderFiles() {
  const store = useStore()
  const [busy, setBusy] = useState(false)
  if (!store.older) return null
  const load = async () => {
    setBusy(true)
    await store.act(store.loadOlder)
    setBusy(false)
  }
  return <button type="button" className="btn" style={{ justifySelf: 'center' }} disabled={busy} onClick={load}>{busy ? 'Loading …' : 'Show older files'}</button>
}
