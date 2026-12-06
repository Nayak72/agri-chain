import { createContext, useContext, useState, useCallback, useEffect, useRef } from 'react'
import { authApi } from '../api/auth.api'
import { apiClient, authClient, tokenStore } from '../api/client'
import { ROLES, normalizeRole } from '../constants/roles'
import { useQueryClient } from '@tanstack/react-query'

const AuthContext = createContext(null)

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
  useEffect(() => {
    const id = attempt.current
    let mounted = true
    async function restore() {
      try {
        const { data } = await authClient.get('/auth/session', { withCredentials: true })
        if (mounted && id === attempt.current && data.access_token) {
          tokenStore.set(data.access_token)
          const me = await authApi.me()
          if (mounted && id === attempt.current) setUser(me.data)
        }
      } finally {
        if (mounted) setLoading(false)
      }
    }
    restore().catch(() => {})
    return () => { mounted = false }
  }, [])
  const [error, setError] = useState(null)
  const login = useCallback(async (email, password) => {
    const id = ++attempt.current
    setError(null)
    try {
      const res = await authApi.login(email, password)
      if (id !== attempt.current) return { success: false }
      tokenStore.set(res.data.access_token)
      await updateCookie(() => id === attempt.current && apiClient.post('/auth/session', null, { withCredentials: true }))
      const meRes = await authApi.me()
      if (id !== attempt.current) return { success: false }
      await queryClient.cancelQueries()
      if (id !== attempt.current) return { success: false }
      queryClient.clear()
      setUser(meRes.data)
      return { success: true, user: meRes.data }
    } catch (err) {
      if (id !== attempt.current) return { success: false }
      tokenStore.clear()
      const message =
        err.response?.data?.detail ||
        err.response?.data?.message ||
        'Invalid credentials. Please try again.'
      setError(message)
      return { success: false, error: message }
    }
  }, [queryClient, updateCookie])

  const register = useCallback(async (registrationData) => {
    const id = ++attempt.current
    setError(null)
    try {
      const res = await authApi.register(registrationData)
      // If auto-approved (FARMER / BUYER), tokens are returned
      if (id !== attempt.current) return { success: false }
      if (res.data.access_token) {
        tokenStore.set(res.data.access_token)
        await updateCookie(() => id === attempt.current && apiClient.post('/auth/session', null, { withCredentials: true }))
        const meRes = await authApi.me()
        if (id !== attempt.current) return { success: false }
        await queryClient.cancelQueries()
        if (id !== attempt.current) return { success: false }
        queryClient.clear()
        setUser(meRes.data)
        return { success: true, status: 'APPROVED', user: meRes.data }
      }
      // If pending approval (TRANSPORTER / WAREHOUSE_MANAGER / DRIVER)
      return { success: true, status: res.data.status || 'PENDING_APPROVAL', user: res.data.user }
    } catch (err) {
      if (id !== attempt.current) return { success: false }
      tokenStore.clear()
      const message =
        err.response?.data?.detail ||
        err.response?.data?.message ||
        'Registration failed. Please check your information.'
      setError(message)
      return { success: false, error: message }
    }
  }, [queryClient, updateCookie])

  const logout = useCallback(async () => {
    ++attempt.current
    const pending = updateCookie(() => authClient.delete('/auth/session', { withCredentials: true }))
    void queryClient.cancelQueries()
    tokenStore.clear()
    queryClient.clear()
    setUser(null)
    await pending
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
        login,
        register,
        logout,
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
