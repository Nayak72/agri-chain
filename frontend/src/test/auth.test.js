import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { authClient, apiClient, tokenStore } from '../api/client.js'
import { createAuthLifecycle, SESSION_ID_KEY } from '../context/authLifecycle'
import { authApi } from '../api/auth.api'

describe('Protected API authentication', () => {
  beforeEach(() => {
    tokenStore.clear()
    window.history.pushState({}, '', '/login')
  })

  it('uses a separate unauthenticated client', () => {
    expect(authClient).not.toBe(apiClient)
    expect(authClient.interceptors.request.handlers.length).toBe(0)
  })

  it('attaches the in-memory access token', () => {
    tokenStore.set('access-token')
    const handler = apiClient.interceptors.request.handlers[0].fulfilled
    expect(handler({ headers: {} }).headers.Authorization).toBe('Bearer access-token')
  })

  it('clears the token on an unclassified 401 without replaying', async () => {
    tokenStore.set('expired-token')
    const error = { response: { status: 401 }, config: apiClient.interceptors.request.handlers[0].fulfilled({ url: '/orders', headers: {} }) }
    await expect(apiClient.interceptors.response.handlers[0].rejected(error)).rejects.toBe(error)
    expect(tokenStore.get()).toBeNull()
    expect(error.config._retry).toBeUndefined()
  })

  it('ignores a late 401 from a previous login', async () => {
    tokenStore.set('old')
    const config = apiClient.interceptors.request.handlers[0].fulfilled({ headers: {} })
    tokenStore.set('new')
    const error = { config, response: { status: 401 } }
    await expect(apiClient.interceptors.response.handlers[0].rejected(error)).rejects.toBe(error)
    expect(tokenStore.get()).toBe('new')
  })

  it('keeps the token on a non-authentication error', async () => {
    tokenStore.set('access-token')
    const error = { response: { status: 403 }, config: apiClient.interceptors.request.handlers[0].fulfilled({ url: '/orders', headers: {} }) }
    await expect(apiClient.interceptors.response.handlers[0].rejected(error)).rejects.toBe(error)
    expect(tokenStore.get()).toBe('access-token')
  })
})

describe('Tab session lifecycle', () => {
  const sid = 'a'.repeat(64)
  const other = 'b'.repeat(64)
  const session = (id = sid, token = 'initial') => ({ data: {
    session_id: id, access_token: token, user: { id, role: 'BUYER' },
    expires_in: 60, session_expires_in: 120, renew_before_seconds: 10, activity_interval_seconds: 5,
  } })
  let lifecycle, unmount, state

  beforeEach(() => {
    sessionStorage.clear()
    lifecycle = createAuthLifecycle(next => { state = next })
    unmount = lifecycle.mount()
  })

  afterEach(() => {
    unmount()
    vi.restoreAllMocks()
    vi.useRealTimers()
    sessionStorage.clear()
  })

  it('coalesces simultaneous expired requests and retries each rejected write once', async () => {
    vi.spyOn(authApi, 'login').mockResolvedValue(session())
    const refresh = vi.spyOn(authApi, 'renew').mockResolvedValue(session(sid, 'renewed'))
    await lifecycle.login('buyer', 'test')
    const generation = tokenStore.generation()
    const adapter = vi.fn(async config => {
      if (config.headers.Authorization === 'Bearer initial') {
        throw { config, response: { status: 401, data: { error: { code: 'ACCESS_TOKEN_EXPIRED' } } } }
      }
      expect(config.headers.Authorization).toBe('Bearer renewed')
      return { config, data: 'ok' }
    })
    await Promise.all([1, 2, 3].map(n => apiClient.post('/orders', { n }, { adapter })))
    expect(refresh).toHaveBeenCalledTimes(1)
    expect(adapter).toHaveBeenCalledTimes(6)
    expect(tokenStore.generation()).toBe(generation)
    expect(sessionStorage.getItem(SESSION_ID_KEY)).toBe(sid)
    expect(sessionStorage.length).toBe(1)
  })

  it('never retries a timed out order', async () => {
    vi.spyOn(authApi, 'login').mockResolvedValue(session())
    await lifecycle.login('buyer', 'test')
    const adapter = vi.fn(async config => { throw { config, code: 'ECONNABORTED' } })
    await expect(apiClient.post('/orders', {}, { adapter })).rejects.toMatchObject({ code: 'ECONNABORTED' })
    expect(adapter).toHaveBeenCalledTimes(1)
    expect(tokenStore.get()).toBe('initial')
  })

  it('restores once across strict remounts, keeps the selector on 503 and retries the same session', async () => {
    vi.useFakeTimers()
    unmount()
    sessionStorage.setItem(SESSION_ID_KEY, sid)
    const restore = vi.spyOn(authApi, 'renew').mockRejectedValueOnce({ response: { status: 503 } }).mockResolvedValue(session())
    lifecycle.mount()()
    unmount = lifecycle.mount()
    await vi.advanceTimersByTimeAsync(0)
    expect(restore).toHaveBeenCalledTimes(1)
    expect(state.status).toBe('RECOVERING')
    expect(sessionStorage.getItem(SESSION_ID_KEY)).toBe(sid)
    await vi.advanceTimersByTimeAsync(1000)
    expect(restore).toHaveBeenLastCalledWith(sid, false, expect.anything())
    expect(state.user.id).toBe(sid)
  })

  it('discards a late restore after login, and a late renewal after logout', async () => {
    vi.useFakeTimers()
    unmount()
    sessionStorage.setItem(SESSION_ID_KEY, sid)
    let finish
    vi.spyOn(authApi, 'renew').mockImplementation(() => new Promise(resolve => { finish = resolve }))
    unmount = lifecycle.mount()
    await vi.advanceTimersByTimeAsync(0)
    vi.spyOn(authApi, 'login').mockResolvedValue(session(other, 'replacement'))
    await lifecycle.login('new', 'test')
    finish(session())
    await vi.advanceTimersByTimeAsync(0)
    expect(tokenStore.get()).toBe('replacement')
    expect(state.user.id).toBe(other)
    await vi.advanceTimersByTimeAsync(50000)
    expect(state.status).toBe('RENEWING')
    vi.spyOn(authApi, 'logout').mockResolvedValue({})
    await lifecycle.logout()
    finish(session(other))
    await vi.advanceTimersByTimeAsync(0)
    expect(state.user).toBeNull()
    expect(sessionStorage.getItem(SESSION_ID_KEY)).toBeNull()
    expect(tokenStore.get()).toBeNull()
  })

  it('limits offline cleanup to the original session after a different login', async () => {
    vi.spyOn(authApi, 'login').mockResolvedValueOnce(session()).mockResolvedValueOnce(session(other))
    const revoke = vi.spyOn(authApi, 'logout').mockRejectedValueOnce(new Error('offline')).mockResolvedValue({})
    await lifecycle.login('first', 'test')
    await lifecycle.logout()
    await lifecycle.login('second', 'test')
    window.dispatchEvent(new Event('online'))
    expect(revoke).toHaveBeenLastCalledWith(sid, undefined)
    expect(sessionStorage.getItem(SESSION_ID_KEY)).toBe(other)
  })
  it('accepts only the latest login when responses arrive out of order', async () => {
    let finish
    vi.spyOn(authApi, 'login').mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
      .mockResolvedValueOnce(session(other, 'second'))
    const first = lifecycle.login('first', 'test')
    await lifecycle.login('second', 'test')
    finish(session())
    await first
    expect(state.user.id).toBe(other)
    expect(tokenStore.get()).toBe('second')
    expect(sessionStorage.getItem(SESSION_ID_KEY)).toBe(other)
  })

  it('cannot restore a frozen document after local logout in another history entry', async () => {
    vi.spyOn(authApi, 'login').mockResolvedValue(session())
    const renew = vi.spyOn(authApi, 'renew')
    await lifecycle.login('buyer', 'test')
    window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }))
    expect(tokenStore.get()).toBeNull()
    sessionStorage.removeItem(SESSION_ID_KEY)
    window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))
    expect(renew).not.toHaveBeenCalled()
    expect(state.user).toBeNull()
    expect(state.status).toBe('UNAUTHENTICATED')
  })
})
