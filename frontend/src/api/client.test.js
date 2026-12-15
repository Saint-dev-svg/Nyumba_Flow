import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  apiRequest,
  clearAccessToken,
  storeAccessToken,
  storeRefreshToken,
} from './client.js'

function jsonResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(body),
    json: async () => body,
  }
}

describe('api client refresh', () => {
  beforeEach(() => {
    window.sessionStorage.clear()
    storeAccessToken('old-access')
    storeRefreshToken('refresh-1')
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    clearAccessToken()
  })

  it('shares one refresh across concurrent 401s (single-flight)', async () => {
    let refreshCalls = 0
    let getAccessToken = () => window.sessionStorage.getItem('nyumbaflow.access_token')
    vi.stubGlobal('fetch', vi.fn(async (path, options = {}) => {
      if (path === '/api/auth/refresh') {
        refreshCalls += 1
        await new Promise((resolve) => setTimeout(resolve, 20))
        return jsonResponse(200, { access_token: 'new-access', refresh_token: 'refresh-2' })
      }
      const auth = options.headers?.get ? (options.headers.get('Authorization') || '') : (options.headers?.Authorization || '')
      if (String(auth).includes('old-access')) return jsonResponse(401, { error: 'expired' })
      return jsonResponse(200, { ok: true })
    }))

    const results = await Promise.all([
      apiRequest('/api/data', { authenticated: true }),
      apiRequest('/api/data', { authenticated: true }),
      apiRequest('/api/data', { authenticated: true }),
    ])
    expect(results.every((r) => r.ok)).toBe(true)
    expect(refreshCalls).toBe(1)
    expect(getAccessToken()).toBe('new-access')
  })

  it('aborts a hung request after the timeout', async () => {
    vi.useFakeTimers()
    try {
      vi.stubGlobal('fetch', vi.fn((path, options = {}) => new Promise((_, reject) => {
        options.signal?.addEventListener('abort', () => reject(new Error('AbortError')))
      })))
      const pending = apiRequest('/api/slow', { authenticated: true })
      const assertion = expect(pending)
        .rejects.toMatchObject({ message: expect.stringContaining('Unable to reach') })
      await vi.advanceTimersByTimeAsync(30001)
      await assertion
    } finally {
      vi.useRealTimers()
    }
  })
})
