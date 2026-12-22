const ADDRESS = /^([\p{L}\d]([\p{L}\d-]*[\p{L}\d])?\.)+\p{L}[\p{L}\d-]*[\p{L}\d](:\d+)?([/?#]\S*)?$/u

/** Whether the text shows this link already. “twitch.tv/me/clip/1” does not show “twitch.tv/me”. The server decides the same way. */
export function holdsLink(text: string, link: string): boolean {
  const address = link.replace(/\/+$/, '').replace(/[.*+?^${}()|[\]\\/]/g, '\\$&')
  return new RegExp(`${address}/?(?![/?#&%=_~+@:.-]*[A-Za-z0-9])`).test(text)
}

/** Most people write "twitch.tv/me". Everything that does not look like an address stays as it is. */
export function withScheme(text: string): string {
  const link = text.trim()
  return ADDRESS.test(link) ? `https://${link}` : link
}
