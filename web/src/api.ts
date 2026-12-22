import type { Media } from './types'

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message)
  }
}

let onSignedOut = () => {}
export const whenSignedOut = (handler: () => void) => {
  onSignedOut = handler
}
export const signedOut = () => onSignedOut()

function explain(body: unknown, status: number): string {
  const detail = (body as { detail?: unknown } | null)?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map((d) => `${(d.loc ?? []).slice(1).join(' › ')}: ${d.msg}`).join('\n')
  return `The server answered with ${status}`
}

export async function api<T>(method: string, path: string, body?: unknown, headers?: Record<string, string>): Promise<T> {
  let reply: Response
  try {
    reply = await fetch(`/api${path}`, {
      method,
      headers: { 'X-Castwerk': '1', ...(body === undefined ? {} : { 'Content-Type': 'application/json' }), ...headers },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new ApiError('Castwerk cannot be reached. Is the container running?', 0)
  }
  const data = await reply.json().catch(() => null)
  if (reply.status === 401 && path !== '/login') onSignedOut()
  if (!reply.ok) throw new ApiError(explain(data, reply.status), reply.status)
  return data as T
}

export const get = <T>(path: string) => api<T>('GET', path)
export const post = <T>(path: string, body?: unknown, headers?: Record<string, string>) => api<T>('POST', path, body, headers)
export const put = <T>(path: string, body: unknown) => api<T>('PUT', path, body)
export const patch = <T>(path: string, body: unknown) => api<T>('PATCH', path, body)
export const del = <T>(path: string) => api<T>('DELETE', path)

/** Upload with progress, which fetch cannot report. */
export function upload(file: File, progress: (share: number) => void, stop: AbortSignal): Promise<Media> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    request.open('POST', `/api/media?name=${encodeURIComponent(file.name)}`)
    request.setRequestHeader('X-Castwerk', '1')
    request.setRequestHeader('Content-Type', 'application/octet-stream')
    request.upload.onprogress = (event) => event.lengthComputable && progress(event.loaded / event.total)
    request.onerror = () => reject(new ApiError(`${file.name}: the upload was interrupted`, 0))
    request.onabort = () => reject(new ApiError(`${file.name}: the upload was stopped`, 0))
    stop.addEventListener('abort', () => request.abort())
    request.onload = () => {
      let data: unknown = null
      try {
        data = JSON.parse(request.responseText)
      } catch {
        /* explained below */
      }
      if (request.status === 401) onSignedOut()
      if (request.status >= 200 && request.status < 300) resolve(data as Media)
      else reject(new ApiError(explain(data, request.status), request.status))
    }
    request.send(file)
  })
}
