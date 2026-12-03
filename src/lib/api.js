export class ApiError extends Error {
  constructor(message, status, body) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }
}

export class AuthError extends ApiError {
  constructor(message = 'Sign in to continue.', status = 401, body = null) {
    super(message, status, body)
    this.name = 'AuthError'
  }
}

const unauthorizedListeners = new Set()

/** Subscribe to 401 responses so the app can show the login screen once. */
export function onUnauthorized(listener) {
  unauthorizedListeners.add(listener)
  return () => unauthorizedListeners.delete(listener)
}

function notifyUnauthorized() {
  unauthorizedListeners.forEach((listener) => {
    try { listener() } catch { /* listeners must not break the request */ }
  })
}

/** A terminal session event from SSE uses the same path as a protected-route 401. */
export function notifySessionExpired() {
  notifyUnauthorized()
}

async function request(url, options = {}) {
  const headers = { Accept: 'application/json', ...(options.headers || {}) }
  if (options.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json'
  const response = await fetch(url, { credentials: 'same-origin', ...options, headers })
  const contentType = response.headers.get('content-type') || ''
  const body = contentType.includes('application/json')
    ? await response.json().catch(() => null)
    : null
  if (response.status === 401) {
    // A failed login is not a session expiry: keep cached readings and let the
    // login screen show the inline error.
    // A wrong password or throttled login is not a session expiry: keep cached
    // readings and show the inline error instead of triggering a global 401.
    if (!(
      url.startsWith('/api/auth/login')
      && ['invalid_credentials', 'rate_limited'].includes(body?.error)
    )) notifyUnauthorized()
    throw new AuthError(body?.message || 'Sign in to continue.', response.status, body)
  }
  if (!response.ok) {
    throw new ApiError(
      body?.message || `${url} → ${response.status}`,
      response.status,
      body,
    )
  }
  return body
}

export const getLatest = (signal) => request('/api/latest', { signal })
export const getHistory = (hours) => request(`/api/history?hours=${hours}`)
// 168 hours of one-minute readings is 10,080 rows; request a small margin so
// the cached 7-day heat map is not truncated at the newest end.
export const getHistoryFull = () => request('/api/history?hours=168&limit=10100')
export const getOutdoor = (hours = 168) => request(`/api/outdoor?hours=${hours}`)
export const getInsights = () => request('/api/insights')
export const getForecast = (signal) => request('/api/forecast', { signal })
export const getHypothesis = (hours = 48) => request(`/api/hypothesis?hours=${hours}`)
export const getGeocode = (q) => request(`/api/geocode?q=${encodeURIComponent(q)}`)

export function saveLocation(name, latitude, longitude) {
  return request('/api/location', {
    method: 'POST',
    body: JSON.stringify({ name, latitude, longitude }),
  })
}

export const getAuthStatus = () => request('/api/auth/status')

export function login(username, password) {
  return request('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  })
}

export function logout() {
  return request('/api/auth/logout', { method: 'POST' })
}
