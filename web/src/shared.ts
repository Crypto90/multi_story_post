import { useSyncExternalStore } from 'react'

/** A value outside of the components, for what has to outlive a page or is shared by all of them. */
export function shared<T>(value: T) {
  const watchers = new Set<() => void>()
  const watch = (changed: () => void) => {
    watchers.add(changed)
    return () => void watchers.delete(changed)
  }
  return {
    watch,
    get: () => value,
    set: (next: T) => {
      value = next
      ;[...watchers].forEach((changed) => changed())
    },
    /** `pick` has to return a plain value or a part that stays the same object until it changes. */
    use: <P>(pick: (value: T) => P) => useSyncExternalStore(watch, () => pick(value)),
  }
}
