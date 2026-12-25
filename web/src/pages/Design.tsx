import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { get, put, upload } from '../api'
import { draw } from '../design/draw'
import {
  CELLS, FORMATS, fileName, fresh, LOOKS, PLACES, read, SIZES, TEMPLATES, TEXTS, weekText, wordsOf, type Design, type Format, type LookName, type Part, type Place, type Row, type Template, type TextName,
} from '../design/model'
import { finish, loadPhoto } from '../design/photo'
import { loadFonts } from '../design/type'
import { Dropzone, OlderFiles, Tile } from '../Dropzone'
import { fileAddress } from '../installation'
import { t, type Text } from '../language'
import { go } from '../route'
import { useStore } from '../store'
import { addDays, dayKey, monday } from '../time'
import type { Media } from '../types'
import { Empty, Field, Segmented, Sheet, Switch } from '../ui'
import './design.css'

const keysOf = <T extends string>(list: Record<T, Text>) => Object.entries(list) as [T, Text][]
/** Designs have their parts always in the same order. */
const same = (one: Design, other: Design) => JSON.stringify(one) === JSON.stringify(other)

/** The picture editor. With an id it opens what a picture was made from, with `picture` in the query it puts a text on that one. */
export function DesignPage({ id, query }: { id: number; query: URLSearchParams }) {
  const store = useStore()
  const [item, setItem] = useState<Media | null | undefined>(() => (id ? store.file(id) : null))
  const [problem, setProblem] = useState('')
  const load = () => {
    setProblem('')
    get<Media[]>(`/media?ids=${id}`).then(([found]) => setItem(found ?? null), (error) => setProblem(error.message))
  }
  useEffect(() => { if (id && !item) load() }, [id])

  if (problem) return <Empty title={t('The picture could not be loaded')}><p>{problem}</p><button type="button" className="btn" onClick={load}>{t('Try again')}</button></Empty>
  if (item === undefined) return null
  if (id && !item) return <Empty title={t('This picture no longer exists')}><a className="btn" href="#/media">{t('Back to the media')}</a></Empty>

  const usual = fresh(store.brand(Number(query.get('brand')) || Number(localStorage.getItem('brand'))) ?? store.brands[0], store.settings.timezone)
  const picture = Number(query.get('picture')) || 0
  const start = item ? read(item.design, usual) : picture ? { ...usual, template: 'caption' as const, picture } : usual
  if (!start) {
    return <Empty title={t('This picture cannot be changed')}><p>{t('It was not made with this editor, or with a newer version of it.')}</p><button type="button" className="btn" onClick={() => go(`design?picture=${id}`)}>{t('Put text on it')}</button></Empty>
  }
  return <Editor key={picture} item={item} start={start} keep={`castwerk-unsaved-design${id ? `-${id}` : picture ? `-on-${picture}` : ''}`} query={query} />
}

type Found = { id: number; tries: number; photo: HTMLCanvasElement | null; problem: '' | 'gone' | 'failed' }

async function findPhoto(id: number): Promise<Omit<Found, 'tries'>> {
  try {
    const [item] = await get<Media[]>(`/media?ids=${id}`) // the browser may still remember the file of a deleted picture
    return { id, photo: item ? await loadPhoto(id) : null, problem: item ? '' : 'gone' }
  } catch {
    return { id, photo: null, problem: 'failed' }
  }
}

/** The background picture of a design, or why it is missing. Another number in `tries` loads it again. */
function usePhoto(id: number, tries: number) {
  const [found, setFound] = useState<Found>({ id: 0, tries: 0, photo: null, problem: '' })
  useEffect(() => {
    if (!id) return setFound({ id, tries, photo: null, problem: '' })
    let current = true
    findPhoto(id).then((next) => current && setFound({ ...next, tries }))
    return () => { current = false }
  }, [id, tries])
  const ready = found.id === id && found.tries === tries
  return { photo: ready ? found.photo : null, problem: ready ? found.problem : '', loading: !ready }
}

/** The design as a picture. `width` makes it smaller, for the choice of looks. */
function Picture({ design, photo, width, label, className, onLong }: { design: Design; photo: HTMLCanvasElement | null; width?: number; label?: string; className?: string; onLong?: (parts: string) => void }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const full = SIZES[design.format]
  const size = width ? { width, height: Math.round((width * full.height) / full.width) } : full
  useEffect(() => {
    let current = true
    loadFonts(wordsOf(design)).then(() => {
      if (!current) return
      const long = draw(canvas.current!.getContext('2d')!, design, size, photo)
      onLong?.([...long].join(' '))
    })
    return () => { current = false }
  }, [design, photo, width])
  return <canvas ref={canvas} {...size} className={className} role="img" aria-label={label} aria-hidden={!label} />
}

/** The value of a moment ago: the small pictures of all looks do not have to follow every letter. */
function useLater<T>(value: T, pause: number): T {
  const [later, setLater] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setLater(value), pause)
    return () => clearTimeout(timer)
  }, [value, pause])
  return later
}

function Choice<T extends string>({ label, options, value, onChange }: { label: string; options: Record<T, Text>; value: T; onChange: (value: T) => void }) {
  return (
    <div className="field">
      <span className="label">{label}</span>
      <div className="kinds" role="group" aria-label={label}>
        {keysOf(options).map(([key, name]) => <button type="button" key={key} className="kind" aria-pressed={value === key} onClick={() => onChange(key)}>{t(name)}</button>)}
      </div>
    </div>
  )
}

/** `start` is what was saved, or the suggestion for a new picture. `keep` is where the browser keeps what was not saved. */
function Editor({ item, start, keep, query }: { item: Media | null; start: Design; keep: string; query: URLSearchParams }) {
  const store = useStore()
  const tz = store.settings.timezone
  const [unsaved] = useState(() => read(sessionStorage.getItem(keep) ?? '', start))
  const [base, setBase] = useState(start)
  const [design, setDesign] = useState(unsaved ?? start)
  const [offer, setOffer] = useState(!!item && !!unsaved)
  const [saved, setSaved] = useState(query.has('saved'))
  const [long, setLong] = useState('')
  const [lost, setLost] = useState(false)
  const [choosing, setChoosing] = useState(false)
  const [large, setLarge] = useState(false)
  const [busy, setBusy] = useState(false)
  const half = useRef<{ item: Media; design: Design } | null>(null)
  const top = useRef<HTMLDivElement>(null)
  const [tries, setTries] = useState(0)
  const { photo, problem, loading } = usePhoto(design.picture, tries)
  const later = useLater(design, 250)
  const set = (change: Partial<Design>) => setDesign((old) => ({ ...old, ...change }))

  useEffect(() => {
    if (same(design, base)) sessionStorage.removeItem(keep)
    else sessionStorage.setItem(keep, JSON.stringify(design))
  }, [design, base, keep])
  useEffect(() => {
    if (problem !== 'gone') return
    const without = (old: Design) => (old.picture === design.picture ? { ...old, picture: 0 } : old)
    setLost(true)
    setDesign(without)
    setBase(without) // or it would count as a change that somebody made
  }, [problem])

  /** The address of a saved picture. Back and a reload open what was saved, and still know for which post it is, and which
   *  other formats were made for that post just now. */
  const address = (id: number, saved = false) => {
    const rest = new URLSearchParams([...query].filter(([name]) => name !== 'saved' && name !== 'picture'))
    if (saved && query.has('post')) {
      const others = filesOf(query).filter((other) => other !== id && read(store.file(other)?.design ?? '', start)?.format !== design.format)
      rest.set('made', [...others, id].join())
    }
    if (saved) rest.set('saved', '1')
    return `#/design/${id}?${rest}`.replace(/\?$/, '')
  }
  const save = async () => {
    setBusy(true)
    let made: Media | undefined
    await store.act(async () => {
      if (half.current && !same(half.current.design, design)) half.current = null
      // When only the second step failed, the picture is there already and must not be stored twice.
      if (!half.current) {
        const file = await finish(design, photo, fileName(design, dayKey(new Date(), tz), !!photo))
        half.current = { item: await upload(file, () => {}, new AbortController().signal), design }
      }
      made = await put<Media>(`/media/${half.current.item.id}/design`, design)
      half.current = null
    })
    if (!made) return setBusy(false)
    // This page may be closed by now, or open again with something new in it.
    if (sessionStorage.getItem(keep) === JSON.stringify(design)) sessionStorage.removeItem(keep)
    await store.reload('media').catch(() => {}) // the live connection brings it later
    if (top.current) location.replace(address(made.id, true))
    else store.say(t('Saved in your media'))
  }
  const close = () => {
    setSaved(false)
    history.replaceState(null, '', address(item!.id))
  }
  const another = (format: Format) => {
    close()
    set({ format })
    setTimeout(() => top.current?.querySelector<HTMLElement>('[data-formats] [aria-pressed="true"]')?.focus()) // after the sheet gave the focus back
  }
  /** The first format in which this picture is not in the library yet. */
  const missing = () => {
    const designs = store.media.flatMap((other) => read(other.design, start) ?? [])
    return keysOf(FORMATS).map(([format]) => format).find((format) => !designs.some((other) => same({ ...other, shift: 0 }, { ...design, format, shift: 0 })))
  }
  const restart = () => {
    if (!confirm(t('Start over? What you changed here is lost.'))) return
    setDesign(base)
    setOffer(false)
    setLost(false)
  }

  const parts = long.split(' ')
  const cut = photo && Math.abs(photo.width / photo.height / (SIZES[design.format].width / SIZES[design.format].height) - 1) > 0.01
  const background = (
    <>
      <div className="field">
        <span className="label">{design.template === 'caption' ? t('Picture') : t('Picture in the background')}</span>
        <div className="row wrap">
          {design.picture > 0 && <img className="behind" src={fileAddress(design.picture, 'thumb')} alt={store.file(design.picture)?.name ?? ''} />}
          <button type="button" className="btn small" onClick={() => setChoosing(true)}>{design.picture ? t('Choose another picture') : t('Choose a picture')}</button>
          {design.picture > 0 && <button type="button" className="btn small quiet" onClick={() => set({ picture: 0 })}>{t('Remove it')}</button>}
        </div>
      </div>
      {cut && (
        <Field label={t('Part of the picture that is shown')}>
          {(field) => <input id={field} type="range" min={0} max={100} value={design.shift} onChange={(e) => set({ shift: Number(e.target.value) })} />}
        </Field>
      )}
    </>
  )
  return (
    <>
      <div className="top design-top">
        <h1>{item ? t('Change the picture') : t('Make a picture')}</h1>
        {!same(design, base) && <button type="button" className="btn quiet" disabled={busy} onClick={restart}>{t('Start over')}</button>}
      </div>
      {offer && (
        <div className="note row wrap" role="status">
          <span className="grow" style={{ minWidth: 220 }}>{t('These are the changes you have not saved yet.')}</span>
          <button type="button" className="btn small" disabled={busy} onClick={restart}>{t('Back to the saved picture')}</button>
        </div>
      )}
      {lost && <p className="note warn" role="status">{t('The picture in the background was deleted. The design goes on without it.')}</p>}
      <div className="design" ref={top} inert={busy}>
        <div className="stack" style={{ gap: 18 }}>
          <section className="panel stack" aria-label={t('Template and format')}>
            <Choice<Template> label={t('Template')} options={TEMPLATES} value={design.template} onChange={(template) => set({ template })} />
            <div data-formats><Choice<Format> label={t('Format')} options={FORMATS} value={design.format} onChange={(format) => set({ format })} /></div>
          </section>
          <section className="panel stack" aria-label={t('Texts')}>
            {design.template === 'caption' && background}
            <Texts design={design} long={parts as Part[]} tz={tz} onChange={set} />
          </section>
          <section className="panel stack" aria-label={t('Look')}>
            <div className="field">
              <span className="label">{t('Look')}</span>
              <div className="looks" role="group" aria-label={t('Look')}>
                {keysOf<LookName>(LOOKS).map(([look, name]) => (
                  <button type="button" key={look} aria-pressed={design.look === look} onClick={() => set({ look })}><LookPicture design={later} look={look} photo={photo} />{t(name)}</button>
                ))}
              </div>
            </div>
            <Field label={t('Main colour')} help={t('All other colours follow from it, so that the text can always be read.')}>
              {(field) => (
                <div className="row wrap">
                  <input id={field} type="color" className="input" value={design.color.toLowerCase()} onChange={(e) => set({ color: e.target.value })} />
                  {store.brands.map((brand) => (
                    <button type="button" key={brand.id} className="btn small" title={t('Use the colour of {brand}', { brand: brand.name })} onClick={() => set({ color: brand.color.toLowerCase() })}><span className="swatch" style={{ background: brand.color }} />{brand.name}</button>
                  ))}
                </div>
              )}
            </Field>
            {design.template !== 'caption' && background}
          </section>
        </div>
        <section className="side" aria-label={t('Preview')}>
          <button type="button" className="show" title={t('Show it large')} onClick={() => setLarge(true)}><Picture design={design} photo={photo} label={t('Preview of the picture. Press to show it large.')} onLong={setLong} /></button>
          <div className="stack">
            {problem === 'failed' && (
              <div className="note bad stack tight" role="status">
                <span>{t('The picture in the background could not be loaded.')}</span>
                <div className="row wrap">
                  <button type="button" className="btn small" onClick={() => setTries(tries + 1)}>{t('Try again')}</button>
                  <button type="button" className="btn small" onClick={() => set({ picture: 0 })}>{t('Go on without it')}</button>
                </div>
              </div>
            )}
            {long && <p className="small too-long" role="status">{t('A text is too long and ends with “…”.')}</p>}
            <button type="button" className="btn main-action" disabled={busy || loading || problem === 'failed'} onClick={save}>{busy ? t('Saving …') : t('Save the picture')}</button>
            {item && query.has('post') && same(design, base) && <button type="button" className="btn" disabled={busy} onClick={() => use(item, query)}>{t('Use in this post')}</button>}
            {item && <p className="small muted">{t('It becomes a new file. Posts with the old one keep it.')}</p>}
          </div>
        </section>
      </div>
      {choosing && <Chooser onClose={() => setChoosing(false)} onChoose={(picture) => { set({ picture, shift: 50 }); setTries(tries + 1); setLost(false); setChoosing(false) }} />}
      {large && <Sheet title={t('Preview')} wide={1100} onClose={() => setLarge(false)}><Picture className="design-large" design={design} photo={photo} label={t('Preview of the picture')} /></Sheet>}
      {saved && item && <Saved item={item} next={missing()} query={query} onAnother={another} onClose={close} />}
    </>
  )
}

const filesOf = (query: URLSearchParams) => (query.get('made') ?? '').split(',').map(Number).filter(Boolean)
/** Bring the picture to the post it was made for, or to a new one. */
const use = (item: Media, query: URLSearchParams) => {
  const made = filesOf(query)
  go(`compose/${query.get('post') ?? ''}?${new URLSearchParams({ media: (made.includes(item.id) ? made : [...made, item.id]).join(), pick: query.get('pick') ?? '' })}`)
}

function Saved({ item, next, query, onAnother, onClose }: { item: Media; next?: Format; query: URLSearchParams; onAnother: (format: Format) => void; onClose: () => void }) {
  return (
    <Sheet title={t('Saved in your media')} onClose={onClose} footer={
      <>
        {next && <button type="button" className="btn" onClick={() => onAnother(next)}>{t('Save another format')}</button>}
        <button type="button" className="btn main-action" autoFocus onClick={() => use(item, query)}>{query.has('post') ? t('Use in this post') : t('Use in a new post')}</button>
      </>
    }>
      <img className="saved-picture" src={fileAddress(item.id, 'file')} width={item.width} height={item.height} style={{ width: 'auto', height: 'auto' }} alt="" />
      <p className="muted small" style={{ textAlign: 'center' }}>{item.name}</p>
    </Sheet>
  )
}

function LookPicture({ design, look, photo }: { design: Design; look: LookName; photo: HTMLCanvasElement | null }) {
  const own = useMemo(() => ({ ...design, look }), [design, look])
  return <Picture design={own} photo={photo} width={design.format === 'wide' ? 320 : 200} />
}

const TOO_LONG: Text = 'This is too long. The picture shows the beginning and then “…”.'

/** The fields of the chosen template. `long` are the ones whose text does not fit. */
function Texts({ design, long, tz, onChange }: { design: Design; long: Part[]; tz: string; onChange: (change: Partial<Design>) => void }) {
  const field = (name: TextName, label: Text, { rows = 0, placeholder, more }: { rows?: number; placeholder?: Text; more?: ReactNode } = {}) => {
    const props = { className: rows > 2 ? 'input text' : 'input', value: design.texts[name], maxLength: TEXTS[name], placeholder: placeholder && t(placeholder), autoComplete: 'off', 'aria-invalid': long.includes(name) }
    const write = (text: string) => onChange({ texts: { ...design.texts, [name]: text } })
    return (
      <Field label={t(label)} help={long.includes(name) && <span className="too-long" role="status">{t(TOO_LONG)}</span>}>
        {(id) => <>{rows ? <textarea id={id} rows={rows} {...props} onChange={(e) => write(e.target.value)} /> : <input id={id} {...props} onChange={(e) => write(e.target.value)} />}{more}</>}
      </Field>
    )
  }
  if (design.template === 'live') return <>{field('title', 'Title', { rows: 2, placeholder: 'What happens today' })}{field('game', 'Game or topic')}{field('channel', 'Channel', { placeholder: 'twitch.tv/yourname' })}</>
  if (design.template === 'news') return <>{field('headline', 'Headline', { rows: 2 })}{field('text', 'Text', { rows: 4 })}{field('small', 'Small line at the end', { placeholder: 'A date, a place or “Link in bio”' })}</>
  if (design.template === 'caption') {
    return (
      <>
        {field('caption', 'Text', { rows: 3 })}
        <div className="field"><span className="label">{t('Place of the text')}</span><div><Segmented<Place> label={t('Place of the text')} value={design.place} options={keysOf(PLACES).map(([place, name]) => [place, t(name)])} onChange={(place) => onChange({ place })} /></div></div>
      </>
    )
  }
  const thisWeek = monday(dayKey(new Date(), tz))
  const week = (start: string) => onChange({ week: start, texts: { ...design.texts, line: weekText(start) } })
  const change = (index: number, part: Partial<Row>) => onChange({ rows: design.rows.map((row, i) => (i === index ? { ...row, ...part } : row)) })
  const cell = (index: number, name: keyof Row, label: string, placeholder = '') => (
    <input className="input" aria-label={label} value={design.rows[index][name]} maxLength={CELLS[name]} placeholder={placeholder} autoComplete="off" aria-invalid={long.includes(`row${index}`)} onChange={(e) => change(index, { [name]: e.target.value })} />
  )
  return (
    <>
      {field('heading', 'Heading')}
      {field('line', 'Line below it', {
        more: <div className="row wrap"><button type="button" className="btn small" onClick={() => week(thisWeek)}>{t('This week')}</button><button type="button" className="btn small" onClick={() => week(addDays(thisWeek, 7))}>{t('Next week')}</button></div>,
      })}
      <div className="week-rows" role="group" aria-label={t('Days')}>
        <div className="week-row" aria-hidden><span className="label">{t('Day')}</span><span className="label">{t('Time')}</span><span className="label">{t('What you play')}</span></div>
        {design.rows.map((_, index) => (
          <div className="week-row" key={index}>
            {cell(index, 'day', t('Day in row {number}', { number: index + 1 }))}
            {cell(index, 'time', t('Time in row {number}', { number: index + 1 }))}
            {cell(index, 'what', t('What you play in row {number}', { number: index + 1 }), design.daysOff ? '–' : '')}
            {long.includes(`row${index}`) && <span className="help too-long" role="status">{t(TOO_LONG)}</span>}
          </div>
        ))}
      </div>
      <Switch label={t('Show days without a stream')} help={t('They get a “–”. Switched off, they are left out.')} checked={design.daysOff} onChange={(daysOff) => onChange({ daysOff })} />
    </>
  )
}

function Chooser({ onChoose, onClose }: { onChoose: (id: number) => void; onClose: () => void }) {
  const store = useStore()
  const pictures = store.media.filter((item) => item.kind === 'image')
  return (
    <Sheet title={t('Choose a picture')} wide={860} onClose={onClose}>
      <Dropzone />
      {pictures.length > 0 && <div className="tiles">{pictures.map((item) => <Tile key={item.id} item={item} onClick={() => onChoose(item.id)} />)}</div>}
      <OlderFiles />
    </Sheet>
  )
}
