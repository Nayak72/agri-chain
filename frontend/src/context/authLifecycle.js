import { authApi } from '../api/auth.api'
import { tokenStore, setAuthInvalidatedHandler, setRenewalHandler } from '../api/client'
import { getApiError } from '../utils/apiError'

export const SESSION_ID_KEY = 'agrichain.active_session_id'
const PENDING_KEY = 'agrichain.pending_logouts'
const validId = id => typeof id === 'string' && /^[a-f0-9]{64}$/.test(id)
export const AUTH_STATUS = Object.freeze({
  INITIALIZING: 'INITIALIZING',
  AUTHENTICATED: 'AUTHENTICATED',
  UNAUTHENTICATED: 'UNAUTHENTICATED',
  RENEWING: 'RENEWING',
  RECOVERING: 'RECOVERING',
  SESSION_EXPIRED: 'SESSION_EXPIRED',
  LOGGING_OUT: 'LOGGING_OUT',
})

function read(key) {
  try { return sessionStorage.getItem(key) } catch { return null }
}

function write(key, value) {
  try {
    if (value) sessionStorage.setItem(key, value)
    else sessionStorage.removeItem(key)
  } catch { /* A storage-restricted tab can use its in-memory session until reload. */ }
}

function pending() {
  return (read(PENDING_KEY) || '').split(',').filter(validId)
}

function failureMessage(err) {
  const status = err.response?.status
  if (status === 429) return 'Too many attempts. Please wait before trying again.'
  if (status === 502 || status === 503 || status === 504) return 'The server is unavailable. Please retry shortly.'
  if (status >= 500) return 'The server could not complete the request. Please try again.'
  if (err.code === 'ECONNABORTED' || err.code === 'ETIMEDOUT') return 'The request timed out. Please try again.'
  if (!status) return navigator.onLine ? 'Unable to connect to the server.' : 'You are offline. Check your connection.'
  return getApiError(err).message
}

// One controller per mounted provider. A generation spans all renewals of one login.
export function createAuthLifecycle(publish) {
  let attempt = 0
  let sid = null
  let user = null
  let controller = new AbortController()
  let timer, flight
  let retries = 0
  let recovering = false
  let renewAt = 0
  let lastCheck = 0
  let nextActivity = 0
  let activityInterval = 60000
  const cleanups = new Map()

  function show(status, error = null, logoutWarning = '') {
    publish({ status, user, sessionId: sid, error, logoutWarning })
  }

  function reset() {
    ++attempt
    controller.abort()
    controller = new AbortController()
    clearTimeout(timer)
    flight = null
    user = sid = null
    retries = nextActivity = 0
    recovering = false
    tokenStore.clear()
    return attempt
  }

  function detach(reason) {
    reset()
    write(SESSION_ID_KEY, null)
    show(reason ? AUTH_STATUS.SESSION_EXPIRED : AUTH_STATUS.UNAUTHENTICATED, reason)
  }

  function accept(data) {
    if (!validId(data.session_id) || (sid && data.session_id !== sid) ||
        !data.user?.id || (user && data.user.id !== user.id) || !data.access_token ||
        !(data.expires_in > data.renew_before_seconds) || !(data.session_expires_in > 0)) {
      detach('Session verification failed. Please sign in again.')
      return false
    }
    sid = data.session_id
    user = data.user
    write(SESSION_ID_KEY, sid)
    tokenStore.renew(data.access_token)
    retries = 0
    recovering = false
    lastCheck = Date.now()
    activityInterval = data.activity_interval_seconds * 1000
    renewAt = lastCheck + 1000 * Math.min(data.session_expires_in, data.expires_in - data.renew_before_seconds)
    clearTimeout(timer)
    timer = setTimeout(retry, Math.max(0, renewAt - Date.now()))
    show(AUTH_STATUS.AUTHENTICATED)
    return true
  }

  function renew() {
    if (flight) return flight
    if (!sid) return Promise.resolve(false)
    const id = attempt
    clearTimeout(timer)
    if (user && !recovering) show(AUTH_STATUS.RENEWING)
    flight = authApi.renew(sid, !!user, controller.signal).then(({ data }) => {
      return id === attempt && accept(data)
    }).catch(err => {
      if (id !== attempt) return false
      const info = getApiError(err)
      if (err.response?.status === 401 || ['ACCOUNT_DISABLED', 'ACCOUNT_PENDING_APPROVAL'].includes(info.code)) {
        detach(info.message)
      } else {
        recovering = true
        show(AUTH_STATUS.RECOVERING, failureMessage(err))
        const delay = Math.max(Number(info.details?.retry_after_seconds) || 0, Math.min(30, 2 ** retries))
        if (++retries <= 6) timer = setTimeout(retry, delay * 1000)
      }
      return false
    }).finally(() => {
      if (id === attempt) flight = null
    })
    return flight
  }

  function retry() { void renew() }

  async function authenticate(send) {
    const id = reset()
    write(SESSION_ID_KEY, null)
    show(AUTH_STATUS.UNAUTHENTICATED)
    try {
      const { data } = await send(controller.signal)
      if (id !== attempt) return { success: false }
      if (data.status === 'PENDING_APPROVAL') return { success: true, status: data.status, user: data.user }
      return { success: accept(data), status: 'APPROVED', user }
    } catch (err) {
      if (id !== attempt) return { success: false }
      const error = failureMessage(err)
      show(AUTH_STATUS.UNAUTHENTICATED, error)
      return { success: false, error }
    }
  }

  function cleanup(target, token) {
    if (cleanups.has(target)) return cleanups.get(target)
    const task = authApi.logout(target, token).then(() => true).catch(err => {
      // A previously completed DELETE can leave no credential on a subsequent retry.
      return !token && err.response?.data?.error?.code === 'SESSION_INVALID'
    }).then(done => {
      if (done) write(PENDING_KEY, pending().filter(item => item !== target).join(','))
      cleanups.delete(target)
      return done
    })
    cleanups.set(target, task)
    return task
  }

  async function logout() {
    const target = sid
    const token = tokenStore.get()
    if (target) write(PENDING_KEY, [...new Set([...pending(), target])].join(','))
    const id = reset()
    write(SESSION_ID_KEY, null)
    show(AUTH_STATUS.LOGGING_OUT)
    const success = !target || await cleanup(target, token)
    const warning = success ? '' : 'Signed out locally, but server session cleanup failed. Reconnect to retry.'
    if (id === attempt) show(AUTH_STATUS.UNAUTHENTICATED, null, warning)
    return { success, warning }
  }

  async function logoutEverywhere() {
    const id = attempt
    try {
      await authApi.logoutEverywhere()
      if (id === attempt) detach()
    } catch (err) {
      if (id !== attempt) return
      const local = logout()
      const logoutId = attempt
      await local
      if (logoutId === attempt) show(AUTH_STATUS.UNAUTHENTICATED, null,
        'Signed out locally. Could not confirm logout everywhere. ' + failureMessage(err))
    }
  }

  function activity(event) {
    if (!user || recovering || !event.isTrusted || document.hidden || Date.now() < nextActivity) return
    nextActivity = Date.now() + activityInterval
    // Only real input reports activity. Polls, focus and token renewal never do.
    void authApi.activity().catch(() => {})
  }

  function restoreSelected() {
    pending().forEach(target => cleanup(target))
    const selected = read(SESSION_ID_KEY)
    if (!validId(selected) || pending().includes(selected)) return detach()
    sid = selected
    retry()
  }

  function freeze(event) {
    if (!event.persisted) return
    // Discard the frozen document's credentials. History may later return to
    // this document after another login or logout in the same tab.
    reset()
    show(AUTH_STATUS.INITIALIZING)
  }

  function wake(event) {
    if (event.persisted) {
      reset()
      show(AUTH_STATUS.INITIALIZING)
      restoreSelected()
      return
    }
    if (event.type === 'online') pending().forEach(target => cleanup(target))
    if (sid && (!document.hidden || event.type === 'online') &&
        (recovering || Date.now() >= renewAt || Date.now() - lastCheck > 30000)) retry()
  }

  function mount() {
    const id = attempt
    setAuthInvalidatedHandler(message => detach(message || 'Session ended. Please sign in again.'))
    setRenewalHandler(force => {
      if (recovering) return false
      if (force || flight || Date.now() >= renewAt) return renew()
      return !!user
    })
    // Strict Mode cleans up its first effect before this microtask executes.
    queueMicrotask(() => {
      if (id !== attempt) return
      write('agrichain_logout_pending', null)
      restoreSelected()
    })
    document.addEventListener('visibilitychange', wake)
    window.addEventListener('online', wake)
    window.addEventListener('pagehide', freeze)
    window.addEventListener('pageshow', wake)
    const inputs = ['pointerdown', 'keydown', 'wheel', 'touchstart']
    inputs.forEach(name => window.addEventListener(name, activity, { passive: true }))
    return () => {
      reset()
      setAuthInvalidatedHandler(null)
      setRenewalHandler(null)
      document.removeEventListener('visibilitychange', wake)
      window.removeEventListener('online', wake)
      window.removeEventListener('pagehide', freeze)
      window.removeEventListener('pageshow', wake)
      inputs.forEach(name => window.removeEventListener(name, activity))
    }
  }

  return {
    mount, logout, logoutEverywhere, retry, switchAccount: () => detach(),
    login: (email, password) => authenticate(signal => authApi.login(email, password, signal)),
    register: data => authenticate(signal => authApi.register(data, signal)),
  }
}
