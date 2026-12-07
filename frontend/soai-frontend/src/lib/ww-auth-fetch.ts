// Retry only a rejected authentication request, never an ambiguous write failure.
export async function wwAuthFetch(path: string, init: RequestInit, refresh: () => Promise<boolean>) {
  const send = () => {
    let token = ''
    try { token = JSON.parse(localStorage.getItem('auth_session') || '{}').access_token || '' } catch {}
    const headers = new Headers(init.headers)
    headers.set('Authorization', `Bearer ${token}`)
    return fetch(path, { ...init, headers })
  }
  const response = await send()
  if (response.status === 401 && await refresh()) return send()
  return response
}
