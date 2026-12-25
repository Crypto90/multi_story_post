import { LOOK } from './looks'
import { SIZES, type Design, type Part } from './model'
import { Stage } from './stage'

/** Draws the preview and the finished picture. Returns the texts that are too long and end with “…”. */
export function draw(ctx: CanvasRenderingContext2D, design: Design, size: { width: number; height: number }, photo: HTMLCanvasElement | null = null): Set<Part> {
  const { width, height } = SIZES[design.format]
  const look = LOOK[design.look]
  const stage = new Stage(ctx, design, width, height, photo)
  stage.ground = look.ground(design.color, !!photo)
  ctx.save()
  ctx.scale(size.width / width, size.height / height)
  stage.background(() => look[design.template](stage))
  ctx.restore()
  return stage.tooLong
}
