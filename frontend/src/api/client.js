import axios from 'axios'

// In production (via Nginx/Vercel), API_BASE is relative: /api/v1
// In development (via Vite proxy), it's also /api/v1 (proxied to localhost:8000)
const API_BASE = import.meta.env.VITE_API_BASE_URL || '/api/v1'

// In-memory access token store (never in localStorage for security)
let _accessToken = null
let generation = 0

export const tokenStore = {
  generation: () => generation,
  get: () => _accessToken,
  set: (token) => { _accessToken = token; generation += 1 },
  clear: () => { _accessToken = null; generation += 1 },
}

// Dedicated client for unauthenticated auth endpoints (allows cold-start wake-up).
export const authClient = axios.create({
  baseURL: API_BASE,
  timeout: 60_000,
  headers: {
    'Content-Type': 'application/json',
  },
})

// Main Axios instance for authenticated API requests with finite timeout.
export const apiClient = axios.create({
  baseURL: API_BASE,
  timeout: 45_000,
  headers: {
    'Content-Type': 'application/json',
  },
})

// Request interceptor: attach Bearer token
apiClient.interceptors.request.use(
  (config) => {
    config.authGeneration = generation
    const token = tokenStore.get()
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    return config
  },
  (error) => Promise.reject(error)
)

let onAuthInvalidated = null
export function setAuthInvalidatedHandler(fn) {
  onAuthInvalidated = fn
}

const PUBLIC_PATHS = new Set(['/', '/login', '/register', '/pending-approval'])

apiClient.interceptors.response.use(
  (response) => {
    if (response.config.authGeneration !== generation) throw new axios.CanceledError('Session changed')
    return response
  },
  (error) => {
    const status = error.response?.status
    const code = error.response?.data?.error?.code
    const isAuthFailure =
      status === 401 ||
      (status === 403 && (code === 'ACCOUNT_DISABLED' || code === 'ACCOUNT_PENDING_APPROVAL'))
    if (isAuthFailure && error.config?.authGeneration === generation) {
      tokenStore.clear()
      if (typeof onAuthInvalidated === 'function') {
        onAuthInvalidated(code || 'UNAUTHORIZED')
      }
      if (typeof window !== 'undefined' && !PUBLIC_PATHS.has(window.location.pathname)) {
        window.location.href = '/login'
      }
    }
    return Promise.reject(error)
  }
)

// Separate client for health checks (no auth needed)
export const healthClient = axios.create({
  withCredentials: false,
  timeout: 5000,
})

export default apiClient
