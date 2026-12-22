import { createContext, useContext, useState, useMemo, useEffect, useCallback } from 'react'
import { createAuthLifecycle, AUTH_STATUS } from './authLifecycle'
import { ROLES, normalizeRole } from '../constants/roles'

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
  const [state, setState] = useState({ user: null, status: AUTH_STATUS.INITIALIZING })
  const lifecycle = useMemo(() => createAuthLifecycle(setState), [])
  useEffect(() => lifecycle.mount(), [lifecycle])
  const { user, status } = state
  const loading = status === AUTH_STATUS.INITIALIZING
  const recovering = status === AUTH_STATUS.RECOVERING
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
        ...state,
        loading,
        login: lifecycle.login,
        register: lifecycle.register,
        logout: lifecycle.logout,
        logoutEverywhere: lifecycle.logoutEverywhere,
        switchAccount: lifecycle.switchAccount,
        hasRole,
        can,
        isAdmin,
        devAccounts: DEV_ACCOUNTS,
        isAuthenticated: !!user,
      }}
    >
      {recovering ? (
        <div className="glass-shell min-h-screen flex items-center justify-center">
          <section role="alert" className="glass-panel-strong p-8 rounded-2xl text-center text-ink-primary">
            <h2 className="font-serif text-xl">Reconnecting to AgriChain</h2>
            <p className="my-4">{state.error}</p>
            <button className="bg-forest text-white px-4 py-2 rounded-xl" onClick={lifecycle.retry}>Retry now</button>
            <button className="ml-4 text-forest" onClick={lifecycle.logout}>Sign out</button>
          </section>
        </div>
      ) : children}
    </AuthContext.Provider>
  )
}

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}

export default AuthContext
