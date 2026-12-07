import { createContext, useContext, useState, useCallback, useEffect, useRef } from 'react'
import { authApi } from '../api/auth.api'
import { apiClient, authClient, setAuthInvalidatedHandler, tokenStore } from '../api/client'
import { ROLES, normalizeRole } from '../constants/roles'
import { getApiError } from '../utils/apiError'
import { useQueryClient } from '@tanstack/react-query'

const AuthContext = createContext(null)
const LOGOUT_PENDING_KEY = 'agrichain_logout_pending'

function getSessionFlag(key) {
  try {
    return typeof sessionStorage !== 'undefined' ? sessionStorage.getItem(key) : null
  } catch {
    return null
  }
}

function setSessionFlag(key, value) {
  try {
    if (typeof sessionStorage === 'undefined') return
    if (value === null) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, value)
  } catch {
    // Ignore storage access errors in restricted browsers
  }
}

// Development-only account email presets (NO passwords stored in frontend code)
const DEV_ACCOUNTS = import.meta.env.DEV
  ? [
      { label: 'Admin', email: 'admin@agrichain.com', role: ROLES.ADMIN },
      { label: 'Farmer', email: 'farmer1@agrichain.com', role: ROLES.FARMER },
      { label: 'Warehouse Mgr', email: 'warehouse1@agrichain.com', role: ROLES.WAREHOUSE_MANAGER },
      { label: 'Transporter', email: 'transporter1@agrichain.com', role: ROLES.TRANSPORTER },
      { label: 'Driver', email: 'driver1@agrichain.com', role: ROLES.DRIVER },
      { label: 'Buyer', email: 'buyer1@agrichain.com', role: ROLES.BUYER },
    ]
  : []

export function AuthProvider({ children }) {
  const attempt = useRef(0)
  const cookieQueue = useRef(Promise.resolve())
  const updateCookie = useCallback(fn => {
    const pending = cookieQueue.current.then(fn)
    cookieQueue.current = pending.catch(() => {})
    return pending
  }, [])
  const queryClient = useQueryClient()
  const [user, setUser] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [logoutWarning, setLogoutWarning] = useState('')

  useEffect(() => {
    setAuthInvalidatedHandler(() => {
      ++attempt.current
      void queryClient.cancelQueries()
      queryClient.clear()
      setUser(null)
    })
    return () => setAuthInvalidatedHandler(null)
  }, [queryClient])

  useEffect(() => {
    const id = attempt.current
    let mounted = true
    async function restore() {
      try {
        if (getSessionFlag(LOGOUT_PENDING_KEY) === '1') {
          try {
            await updateCookie(() => authClient.delete('/auth/session', { withCredentials: true }))
            setSessionFlag(LOGOUT_PENDING_KEY, null)
          } catch {
            if (mounted && id === attempt.current) {
              tokenStore.clear()
              setUser(null)
            }
            return
          }
        }
        const { data } = await authClient.get('/auth/session', { withCredentials: true })
        if (mounted && id === attempt.current && data?.access_token) {
          tokenStore.set(data.access_token)
          try {
            const me = await authApi.me()
            if (mounted && id === attempt.current) setUser(me.data)
          } catch (meErr) {
            if (mounted && id === attempt.current) {
              tokenStore.clear()
              setUser(null)
              const errInfo = getApiError(meErr)
              if (errInfo.code === 'ACCOUNT_DISABLED' || errInfo.code === 'ACCOUNT_PENDING_APPROVAL') {
                setError(errInfo.message)
                await authClient.delete('/auth/session', { withCredentials: true }).catch(() => {})
              }
            }
          }
        }
      } catch (restoreErr) {
        if (mounted && id === attempt.current) {
          tokenStore.clear()
          setUser(null)
          const errInfo = getApiError(restoreErr)
          if (errInfo.code === 'ACCOUNT_DISABLED' || errInfo.code === 'ACCOUNT_PENDING_APPROVAL') {
            setError(errInfo.message)
          }
        }
      } finally {
        if (mounted) setLoading(false)
      }
    }
    restore()
    return () => { mounted = false }
  }, [updateCookie])

  const login = useCallback(async (email, password) => {
    const id = ++attempt.current
    setError(null)
    setLogoutWarning('')
    try {
      const res = await authApi.login(email, password)
      if (id !== attempt.current) return { success: false }
      tokenStore.set(res.data.access_token)
      try {
        await updateCookie(() => id === attempt.current && apiClient.post('/auth/session', null, { withCredentials: true }))
      } catch (cookieErr) {
        if (cookieErr?.response?.status === 401 || cookieErr?.response?.status === 403) throw cookieErr
      }
      const meRes = await authApi.me()
      if (id !== attempt.current) return { success: false }
      setSessionFlag(LOGOUT_PENDING_KEY, null)
      await queryClient.cancelQueries()
      if (id !== attempt.current) return { success: false }
      queryClient.clear()
      setUser(meRes.data)
      return { success: true, user: meRes.data }
    } catch (err) {
      if (id !== attempt.current) return { success: false }
      tokenStore.clear()
      void updateCookie(() => authClient.delete('/auth/session', { withCredentials: true }).catch(() => {}))
      const message = getApiError(err, 'Invalid credentials. Please try again.').message
      setError(message)
      return { success: false, error: message }
    }
  }, [queryClient, updateCookie])

  const register = useCallback(async (registrationData) => {
    const id = ++attempt.current
    setError(null)
    setLogoutWarning('')
    try {
      const res = await authApi.register(registrationData)
      if (id !== attempt.current) return { success: false }
      if (res.data.access_token) {
        tokenStore.set(res.data.access_token)
        try {
          await updateCookie(() => id === attempt.current && apiClient.post('/auth/session', null, { withCredentials: true }))
        } catch (cookieErr) {
          if (cookieErr?.response?.status === 401 || cookieErr?.response?.status === 403) throw cookieErr
        }
        const meRes = await authApi.me()
        if (id !== attempt.current) return { success: false }
        setSessionFlag(LOGOUT_PENDING_KEY, null)
        await queryClient.cancelQueries()
        if (id !== attempt.current) return { success: false }
        queryClient.clear()
        setUser(meRes.data)
        return { success: true, status: 'APPROVED', user: meRes.data }
      }
      return { success: true, status: res.data.status || 'PENDING_APPROVAL', user: res.data.user }
    } catch (err) {
      if (id !== attempt.current) return { success: false }
      tokenStore.clear()
      void updateCookie(() => authClient.delete('/auth/session', { withCredentials: true }).catch(() => {}))
      const message = getApiError(err, 'Registration failed. Please check your information.').message
      setError(message)
      return { success: false, error: message }
    }
  }, [queryClient, updateCookie])

  const logout = useCallback(async () => {
    const capturedToken = tokenStore.get()
    ++attempt.current
    setError(null)
    setLogoutWarning('')
    tokenStore.clear()
    setSessionFlag(LOGOUT_PENDING_KEY, '1')
    await queryClient.cancelQueries()
    queryClient.clear()
    setUser(null)
    try {
      await updateCookie(() =>
        authClient.delete('/auth/session', {
          withCredentials: true,
          headers: capturedToken ? { Authorization: `Bearer ${capturedToken}` } : {},
        })
      )
      setSessionFlag(LOGOUT_PENDING_KEY, null)
      return { success: true }
    } catch {
      const warning = 'Signed out locally, but server session cleanup failed. Retry logout or close your browser on a shared device.'
      setLogoutWarning(warning)
      return { success: false, warning }
    }
  }, [queryClient, updateCookie])

  const logoutEverywhere = useCallback(async () => {
    ++attempt.current
    setError(null)
    setLogoutWarning('')
    try {
      await updateCookie(() => authApi.logoutEverywhere())
      setSessionFlag(LOGOUT_PENDING_KEY, null)
    } catch (err) {
      setSessionFlag(LOGOUT_PENDING_KEY, '1')
      const warning = getApiError(err, 'Failed to revoke all sessions cleanly.').message
      setLogoutWarning(warning)
    } finally {
      tokenStore.clear()
      await queryClient.cancelQueries()
      queryClient.clear()
      setUser(null)
    }
  }, [queryClient, updateCookie])

  const hasRole = useCallback(
    (...roles) => {
      if (!user?.role) return false
      const currentRole = normalizeRole(user.role)
      const targetRoles = roles.map(r => normalizeRole(r))
      return targetRoles.includes(currentRole)
    },
    [user]
  )

  const isAdmin = normalizeRole(user?.role) === ROLES.ADMIN
  const can = useCallback((permission) => Array.isArray(user?.permissions) && user.permissions.includes(permission), [user])

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        error,
        logoutWarning,
        login,
        register,
        logout,
        logoutEverywhere,
        hasRole,
        can,
        isAdmin,
        devAccounts: DEV_ACCOUNTS,
        isAuthenticated: !!user,
      }}
    >
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}

export default AuthContext
