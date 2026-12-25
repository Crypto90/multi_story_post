import { design } from './design'
import { frame } from './frame'
import { pages } from './pages'
import { tools } from './tools'

/** English text of the interface: German text. "Text" in language.ts is the type of the English ones. */
export const de = { ...pages, ...frame, ...tools, ...design } as const
