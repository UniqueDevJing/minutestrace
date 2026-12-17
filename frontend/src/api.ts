import { translate } from './design/i18n'

export const API_BASE = '/minutestrace/api'

/**
 * The browser session.
 *
 * The **credential is not here any more**.  It lives in an httpOnly
 * cookie that the server sets, so no script can read it and no script
 * can steal it: `localStorage` is readable by every script on the
 * origin, and a token that sits there survives the tab, survives XSS
 * and survives a shared computer.
 *
 * What is left here is the *profile* -- a display name and a role.
 * That is not a credential: it grants nothing, and the server decides
 * every permission on its own.  It is kept so that the shell can render
 * the user without a round trip on every page load.
 */
export const session = {
  get user(): any { try { return JSON.parse(localStorage.getItem('mt_user') || 'null') } catch { return null } },
  set user(value: any) { value ? localStorage.setItem('mt_user', JSON.stringify(value)) : localStorage.removeItem('mt_user') },
  get loggedIn(): boolean { return !!this.user },
  clear() { localStorage.removeItem('mt_user') },
}

/**
 * Exchange the refresh cookie for a new access token.
 *
 * The refresh token is single use and the rotation is invisible to the
 * caller: the server puts the new pair into the cookies again.
 */
export async function refreshSession(): Promise<boolean> {
  try {
    const response = await fetch(`${API_BASE}/auth/refresh`, { method: 'POST', credentials: 'include' })
    return response.ok
  } catch {
    return false
  }
}

/**
 * Ask the server who we are.
 *
 * Used by the route guard when the profile is missing but a cookie may
 * still be alive -- the credential is in the cookie, not in storage.
 */
export async function fetchProfile(): Promise<any | null> {
  try {
    const response = await fetch(`${API_BASE}/auth/me`, { credentials: 'include' })
    if (!response.ok) return null
    return await response.json()
  } catch {
    return null
  }
}

export async function api<T = any>(path: string, options: RequestInit = {}, retried = false): Promise<T> {
  const headers = new Headers(options.headers)
  if (!(options.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  const response = await fetch(`${API_BASE}${path}`, { ...options, headers, credentials: 'include' })
  if (response.status === 401 && !retried) {
    /* The access token expired but the session did not: the refresh
       cookie can still renew it, so try once before giving up. */
    if (await refreshSession()) return api<T>(path, options, true)
  }
  if (response.status === 401) {
    session.clear()
    if (!location.pathname.endsWith('/login')) location.href = '/minutestrace/login'
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => ({ detail: translate('请求失败') }))
    throw new Error(payload.detail || translate('请求失败（{p0}）', { p0: response.status }))
  }
  return response.json()
}

/** The logout endpoint: it revokes the session on the server. */
export async function logout(): Promise<void> {
  try {
    await fetch(`${API_BASE}/auth/logout`, { method: 'POST', credentials: 'include' })
  } catch {
    /* The cookie is cleared by the server; a failed request must not
       keep the user stuck on the page. */
  }
  session.clear()
}

export async function downloadExport(meetingId: number, format: 'docx' | 'pdf' | 'md') {
  const response = await fetch(`${API_BASE}/meetings/${meetingId}/export?format=${format}`, { credentials: 'include' })
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || translate('导出失败'))
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = translate('会议纪要.{p0}', { p0: format })
  anchor.click()
  URL.revokeObjectURL(url)
}

export async function downloadActionItems(meetingId: number, format: 'csv' | 'md' | 'json' = 'csv') {
  const response = await fetch(`${API_BASE}/action-items/export?format=${format}&meeting_id=${meetingId}`, { credentials: 'include' })
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || translate('行动项导出失败'))
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = translate('行动项导出.{p0}', { p0: format })
  anchor.click()
  URL.revokeObjectURL(url)
}
