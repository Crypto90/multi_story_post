import { useState } from 'react'
import { del } from '../api'
import { Dropzone, OlderFiles, pages, Tile } from '../Dropzone'
import { go } from '../route'
import { useStore } from '../store'
import { bytes, seconds, showMoment } from '../time'
import type { Media } from '../types'
import { Empty, Segmented, Sheet } from '../ui'

export function Library() {
  const store = useStore()
  const [kind, setKind] = useState<'all' | 'image' | 'video' | 'document'>('all')
  const [open, setOpen] = useState<Media | null>(null)
  const shown = store.media.filter((item) => kind === 'all' || item.kind === kind)
  return (
    <>
      <div className="top">
        <h1>Media</h1>
        <Segmented label="Kind" value={kind} onChange={setKind} options={[['all', 'All'], ['image', 'Images'], ['video', 'Videos'], ['document', 'PDF']]} />
      </div>
      <Dropzone />
      {shown.length ? <div className="tiles" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))' }}>{shown.map((item) => <Tile key={item.id} item={item} onClick={() => setOpen(item)} />)}</div>
        : !store.older && <Empty title="No files yet"><p>Everything you upload stays on your own machine and can be used in as many posts as you like.</p></Empty>}
      <OlderFiles />
      {open && (
        <Sheet title={open.name} wide={720} onClose={() => setOpen(null)} footer={
          <>
            <button className="btn quiet danger" onClick={async () => { if (confirm(`Delete “${open.name}” for good?`) && (await store.act(() => del(`/media/${open.id}`), 'File deleted'))) setOpen(null) }}>Delete</button>
            <button className="btn main-action" onClick={() => go(`compose?media=${open.id}`)}>Use in a new post</button>
          </>
        }>
          <div className="frame" style={{ aspectRatio: `${open.width} / ${open.height}`, maxHeight: '56dvh', borderRadius: 10 }}>
            {open.kind === 'video' ? <video src={`/api/media/${open.id}/file`} controls /> : <img src={`/api/media/${open.id}/${open.kind === 'document' ? 'thumb' : 'file'}`} alt="" />}
          </div>
          <p className="muted small">
            {open.kind === 'document' ? pages(open) : `${open.width}×${open.height}`}{open.kind === 'video' && `, ${seconds(open.duration)}${open.has_audio ? '' : ', no sound'}`}, {bytes(open.size)}, added {showMoment(open.created_at, store.settings.timezone)}
          </p>
        </Sheet>
      )}
    </>
  )
}
