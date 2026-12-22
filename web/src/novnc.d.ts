declare module '@novnc/novnc' {
  export default class RFB extends EventTarget {
    constructor(target: HTMLElement, url: string, options?: { shared?: boolean; wsProtocols?: string[] })
    scaleViewport: boolean
    focusOnClick: boolean
    background: string
    qualityLevel: number
    disconnect(): void
    focus(): void
    clipboardPasteFrom(text: string): void
    sendKey(keysym: number, code: string | null, down?: boolean): void
  }
}
