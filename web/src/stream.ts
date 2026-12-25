import { useCallback, useEffect, useState } from 'react'
import { get } from './api'
import { useStore } from './store'
import type { LiveState } from './types'

/** What Castwerk knows about the stream, kept up to date. */
export function useLive(): [LiveState | undefined, (live: LiveState) => void, () => void] {
  const { onEvent } = useStore()
  const [live, setLive] = useState<LiveState>()
  const load = useCallback(() => void get<LiveState>('/live').then(setLive, () => {}), [])
  useEffect(load, [load])
  useEffect(() => onEvent((event) => { if (event.kind === 'live' || event.kind === 'posts') load() }), [onEvent, load])
  return [live, setLive, load]
}

/** The text as the public would read it, with an example for what only the stream will tell. */
export const example = (text: string, live?: LiveState) => text.replace(/\{(title|game|channel|link)\}/g, (hole, name: string) => live?.sample[name] ?? hole)
