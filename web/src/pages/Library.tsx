import { useState } from 'react'
import { del } from '../api'
import { Dropzone, OlderFiles, pages, Tile } from '../Dropzone'
import { fileAddress } from '../installation'
import { t } from '../language'
import { go } from '../route'
import { useStore } from '../store'
import { bytes, seconds, showMoment } from '../time'
import type { Media } from '../types'
import { Empty, Icon, Segmented, Sheet } from '../ui'

export function Library() {
  const store = useStore()
  const [kind, setKind] = useState<'all' | 'image' | 'video' | 'document'>('all')
  const [open, setOpen] = useState<Media | null>(null)
  const shown = store.media.filter((item) => kind === 'all' || item.kind === kind)
  return (
    <>
      <div className="top">
        <h1>{t('Media')}</h1>
        <Segmented label={t('Kind')} value={kind} onChange={setKind} options={[['all', t('All')], ['image', t('Images')], ['video', t('Videos')], ['document', 'PDF']]} />
        <button type="button" className="btn main-action" onClick={() => go('design')}><Icon name="write" size={17} />{t('Make a picture')}</button>
      </div>
      <Dropzone />
      {shown.length ? <div className="tiles" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))' }}>{shown.map((item) => <Tile key={item.id} item={item} onClick={() => setOpen(item)} />)}</div>
        : !store.older && <Empty title={t('No files yet')}><p>{t('Everything you upload stays on your own machine and can be used in as many posts as you like.')}</p></Empty>}
      <OlderFiles />
      {open && (
        <Sheet title={open.name} wide={720} onClose={() => setOpen(null)} footer={
          <>
            <button className="btn quiet danger" onClick={async () => { if (confirm(t('Delete “{name}” for good?', { name: open.name })) && (await store.act(() => del(`/media/${open.id}`), t('File deleted')))) setOpen(null) }}>{t('Delete')}</button>
            {open.design ? <button className="btn" onClick={() => go(`design/${open.id}`)}>{t('Change the picture')}</button>
              : open.kind === 'image' && <button className="btn" onClick={() => go(`design?picture=${open.id}`)}>{t('Put text on it')}</button>}
            <button className="btn main-action" onClick={() => go(`compose?media=${open.id}`)}>{t('Use in a new post')}</button>
          </>
        }>
          <div className="frame" style={{ aspectRatio: `${open.width} / ${open.height}`, maxHeight: '56dvh', borderRadius: 10 }}>
            {open.kind === 'video' ? <video src={fileAddress(open.id, 'file')} controls /> : <img src={fileAddress(open.id, open.kind === 'document' ? 'thumb' : 'file')} alt="" />}
          </div>
          <p className="muted small">
            {open.kind === 'document' ? pages(open) : `${open.width}×${open.height}`}{open.kind === 'video' && `, ${seconds(open.duration)}${open.has_audio ? '' : `, ${t('no sound')}`}`}, {bytes(open.size)}, {t('added {moment}', { moment: showMoment(open.created_at, store.settings.timezone) })}
          </p>
        </Sheet>
      )}
    </>
  )
}
