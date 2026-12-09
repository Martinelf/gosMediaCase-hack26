export async function api<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch('/api' + url, { ...init, headers: { ...(init?.body && !(init.body instanceof FormData) ? {'Content-Type': 'application/json'} : {}), ...init?.headers } })
  if (!res.ok) {
    let message = `Ошибка сервера (${res.status})`
    try { const body = await res.json(); message = typeof body.detail === 'string' ? body.detail : 'Проверьте заполнение полей: ' + (body.detail ?? []).map((e: {loc: string[]; msg: string}) => `${e.loc.slice(1).join('.')}: ${e.msg}`).join('; ') } catch { /* use HTTP status */ }
    throw new Error(message)
  }
  return res.status === 204 ? undefined as T : res.json()
}
export const post = <T>(url: string, body?: unknown) => api<T>(url, { method: 'POST', ...(body !== undefined ? {body: JSON.stringify(body)} : {}) })
export const upload = (id: string, kind: string, file: File) => { const data = new FormData(); data.append('kind', kind); data.append('file', file); return api(`/reports/${id}/files`, {method: 'POST', body: data}) }
