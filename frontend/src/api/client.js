import axios from 'axios'

const baseURL = import.meta.env.VITE_API_BASE_URL || '/api/v1'
const headers = { 'Content-Type': 'application/json' }
export const authClient = axios.create({ baseURL, timeout: 60_000, headers, withCredentials: true })
export const sessionClient = axios.create({
  baseURL, timeout: 60_000, withCredentials: true,
  headers: { ...headers, 'X-AgriChain-Session': '1' },
})
export const apiClient = axios.create({ baseURL, timeout: 45_000, headers, authGeneration: 0 })
export const healthClient = axios.create({ withCredentials: false, timeout: 5000 })

let accessToken = null
let generation = 0
let requests = new AbortController()
let onAuthInvalidated = null
let ensureAccess = null

function replaceSession(token) {
  // Axios copies defaults synchronously, before its asynchronous interceptor chain.
  apiClient.defaults.authGeneration = ++generation
  requests.abort()
  requests = new AbortController()
  accessToken = token
}

export const tokenStore = {
  generation: () => generation,
  get: () => accessToken,
  set: replaceSession,
  renew: token => { accessToken = token },
  clear: () => replaceSession(null),
}

export function setAuthInvalidatedHandler(fn) { onAuthInvalidated = fn }
export function setRenewalHandler(fn) { ensureAccess = fn }

function checkGeneration(config) {
  if (config.authGeneration !== generation) throw new axios.CanceledError('Session changed')
}

apiClient.interceptors.request.use(config => {
  config.authGeneration ??= generation
  checkGeneration(config)
  function attach(ready) {
    checkGeneration(config)
    if (!ready) throw new axios.CanceledError('Session verification required')
    if (accessToken) config.headers.Authorization = `Bearer ${accessToken}`
    if (config.signal && typeof AbortSignal.any === 'function') {
      config.signal = AbortSignal.any([config.signal, requests.signal])
    } else config.signal ??= requests.signal
    return config
  }
  return ensureAccess ? Promise.resolve(ensureAccess(false)).then(attach) : attach(true)
})

apiClient.interceptors.response.use(response => {
  checkGeneration(response.config)
  if (response.config.url === '/auth/change-password' && response.data?.sessions_revoked) {
    tokenStore.clear()
    onAuthInvalidated?.('Password changed. Please sign in again.')
  }
  return response
}, async error => {
  const { config, response } = error
  if (!config || config.authGeneration !== generation) throw error
  const code = response?.data?.error?.code
  if (response?.status === 401 && code === 'ACCESS_TOKEN_EXPIRED' && !config._retry && ensureAccess) {
    // Only this code guarantees rejection in the auth dependency before any write.
    config._retry = true
    if (config.headers.Authorization === `Bearer ${accessToken}` && !await ensureAccess(true)) throw error
    checkGeneration(config)
    return apiClient.request(config)
  }
  const invalid = response?.status === 401 && code !== 'INCORRECT_PASSWORD'
  const suspended = response?.status === 403 && ['ACCOUNT_DISABLED', 'ACCOUNT_PENDING_APPROVAL'].includes(code)
  if ((invalid || suspended) && config.headers.Authorization === `Bearer ${accessToken}`) {
    tokenStore.clear()
    onAuthInvalidated?.(response?.data?.error?.message)
  }
  throw error
})

export default apiClient
