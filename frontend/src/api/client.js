const TOKEN_STORAGE_KEY = 'nyumbaflow.access_token'
const REFRESH_TOKEN_STORAGE_KEY = 'nyumbaflow.refresh_token'
export const SESSION_EXPIRED_EVENT = 'nyumbaflow:session-expired'

export function getAccessToken() {
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY)
  } catch {
    return null
  }
}

export function storeAccessToken(token) {
  try {
    window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token)
  } catch {
    throw new Error('Your browser could not save this session. Enable session storage and try again.')
  }
}

export function getRefreshToken() {
  try {
    return window.sessionStorage.getItem(REFRESH_TOKEN_STORAGE_KEY)
  } catch {
    return null
  }
}

export function storeRefreshToken(token) {
  try {
    if (token) window.sessionStorage.setItem(REFRESH_TOKEN_STORAGE_KEY, token)
    else window.sessionStorage.removeItem(REFRESH_TOKEN_STORAGE_KEY)
  } catch {
    // Clearing/saving is best-effort when browser storage is unavailable.
  }
}

export function clearAccessToken() {
  try {
    window.sessionStorage.removeItem(TOKEN_STORAGE_KEY)
    window.sessionStorage.removeItem(REFRESH_TOKEN_STORAGE_KEY)
  } catch {
    // Clearing is best-effort when browser storage is unavailable.
  }
}

const REQUEST_TIMEOUT_MS = 30000

async function fetchWithTimeout(path, options, timeoutMs = REQUEST_TIMEOUT_MS) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    return await fetch(path, { ...options, signal: controller.signal })
  } finally {
    clearTimeout(timer)
  }
}

let refreshPromise = null

function tryRefresh() {
  // Single-flight: concurrent 401s share one rotation request instead
  // of racing refresh-token rotation against itself.
  if (!refreshPromise) {
    refreshPromise = doRefresh().finally(() => { refreshPromise = null })
  }
  return refreshPromise
}

async function doRefresh() {
  const refreshToken = getRefreshToken()
  if (!refreshToken) return false
  try {
    const response = await fetchWithTimeout('/api/auth/refresh', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${refreshToken}`,
      },
    }, 15000)
    if (!response.ok) return false
    const result = await response.json()
    if (!result?.access_token) return false
    storeAccessToken(result.access_token)
    if (result.refresh_token) storeRefreshToken(result.refresh_token)
    return true
  } catch {
    return false
  }
}

export class ApiError extends Error {
  constructor(message, status, body = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }
}

async function readResponse(response) {
  const text = await response.text()
  if (!text) return null

  try {
    return JSON.parse(text)
  } catch {
    return text
  }
}

export async function apiRequest(path, {
  method = 'GET',
  body,
  authenticated = false,
  headers = {},
} = {}) {
  const requestHeaders = new Headers(headers)
  if (body !== undefined) requestHeaders.set('Content-Type', 'application/json')

  if (authenticated) {
    const token = getAccessToken()
    if (token) requestHeaders.set('Authorization', `Bearer ${token}`)
  }

  const doFetch = () => fetchWithTimeout(path, {
    method,
    headers: requestHeaders,
    body: body === undefined ? undefined : JSON.stringify(body),
  })

  let response
  try {
    response = await doFetch()
  } catch {
    throw new ApiError('Unable to reach NyumbaFlow. Check your connection and try again.')
  }

  // Access token expired: rotate once via refresh token and retry.
  if (response.status === 401 && authenticated && !path.startsWith('/api/auth/')) {
    if (await tryRefresh()) {
      const token = getAccessToken()
      if (token) requestHeaders.set('Authorization', `Bearer ${token}`)
      try {
        response = await doFetch()
      } catch {
        throw new ApiError('Unable to reach NyumbaFlow. Check your connection and try again.')
      }
    }
  }

  const result = await readResponse(response)
  if (response.status === 401 && authenticated) {
    clearAccessToken()
    window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT))
  }
  if (!response.ok) {
    const message = result && typeof result === 'object'
      ? result.error || result.message
      : null
    throw new ApiError(
      typeof message === 'string' ? message : `Request failed (${response.status}).`,
      response.status,
      result,
    )
  }

  return result
}
