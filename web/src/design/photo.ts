import { fileAddress } from '../installation'
import { t } from '../language'
import { draw } from './draw'
import { SIZES, wordsOf, type Design } from './model'
import { loadFonts } from './type'

/** A picture from the library, not larger than the largest format needs, so that it can be drawn again for every letter that is typed. */
export async function loadPhoto(id: number): Promise<HTMLCanvasElement> {
  const image = new Image()
  image.src = fileAddress(id, 'file')
  await new Promise((resolve, reject) => { image.onload = resolve; image.onerror = reject })
  const [width, height] = [image.naturalWidth, image.naturalHeight]
  const scale = Math.min(1, 1920 / Math.min(width, height), 5000 / Math.max(width, height))
  const canvas = Object.assign(document.createElement('canvas'), { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) })
  const ctx = canvas.getContext('2d')!
  ctx.imageSmoothingQuality = 'high'
  ctx.drawImage(image, 0, 0, canvas.width, canvas.height)
  return canvas
}

/** The finished picture: PNG keeps letters and flat colours sharp, a photo would become far too large with it. */
export async function finish(design: Design, photo: HTMLCanvasElement | null, name: string): Promise<File> {
  await loadFonts(wordsOf(design))
  const size = SIZES[design.format]
  const canvas = Object.assign(document.createElement('canvas'), size)
  draw(canvas.getContext('2d')!, design, size, photo)
  const type = photo ? 'image/jpeg' : 'image/png'
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, type, 0.95))
  if (!blob) throw new Error(t('This browser could not make the picture. Close other tabs and try again.'))
  return new File([blob], name, { type })
}
