import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import {
  AuthError,
  getAuthStatus,
  login as loginRequest,
  logout as logoutRequest,
  onUnauthorized,
} from '../lib/api'
import { clearAppCache, readCachedValue, writeCache } from '../lib/cache'
import { reactivateLive } from '../lib/liveActivation'

const AuthContext = createContext(null)
const AUTH_CACHE_KEY = 'auth'

function cachedAuth() {
  const cached = readCachedValue(AUTH_CACHE_KEY)
  if (!cached || typeof cached !== 'object') return null
  const expired = cached.expiresAt && cached.expiresAt * 1000 <= Date.now()
  if (expired) return { ...cached, authenticated: false }
  return cached
}

export function AuthProvider({ children }) {
  const [state, setState] = useState(() => {
    const cached = cachedAuth()
    return {
      // A previously signed-in device can render the cached shell immediately;
      // the session is revalidated in the background.
      loading: !cached?.authenticated,
      authenticated: Boolean(cached?.authenticated),
      authEnabled: cached?.authEnabled !== false,
      user: cached?.user || null,
      expiresAt: cached?.expiresAt || null,
      sessionDays: cached?.sessionDays || null,
    }
  })

  const persist = useCallback((next) => {
    setState(next)
    writeCache(AUTH_CACHE_KEY, next)
  }, [])

  const refresh = useCallback(async (forceSignedOut = false) => {
    try {
      const data = await getAuthStatus()
      // An authoritative "not signed in" (expired or revoked session) must not
      // leave another user's readings behind on a shared device.
      if (!data.authenticated) clearAppCache()
      persist({
        loading: false,
        authenticated: Boolean(data.authenticated),
        authEnabled: Boolean(data.auth_enabled),
        user: data.user || null,
        expiresAt: data.expires_at || null,
        sessionDays: data.session_days || null,
      })
    } catch (error) {
      if (error instanceof AuthError) {
        clearAppCache()
        persist({
          loading: false,
          authenticated: false,
          authEnabled: true,
          user: null,
          expiresAt: null,
          sessionDays: null,
        })
        return
      }
      // A network failure must never sign the user out on an ordinary
      // bootstrap check. When a real 401 triggered this refresh, however, the
      // server already rejected the session: fail closed even if the recheck
      // cannot reach the server.
      if (forceSignedOut) {
        clearAppCache()
        persist({
          loading: false,
          authenticated: false,
          authEnabled: true,
          user: null,
          expiresAt: null,
          sessionDays: null,
        })
        return
      }
      setState((current) => ({ ...current, loading: false }))
    }
  }, [persist])

  useEffect(() => {
    refresh()
    const unsubscribe = onUnauthorized(() => {
      clearAppCache()
      // A 401/SSE expiry is not a fresh status payload. Defer to the same
      // normalization refresh() uses so a bootstrap status result is not
      // overwritten with blank user/session metadata. A 401 is authoritative,
      // so a failed status recheck must still end on the login screen.
      refresh(true)
    })
    const revalidate = () => {
      if (navigator.onLine) refresh()
    }
    window.addEventListener('online', revalidate)
    const onVisible = () => {
      if (document.visibilityState === 'visible') revalidate()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      unsubscribe()
      window.removeEventListener('online', revalidate)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [refresh])

  const login = useCallback(async (username, password) => {
    const data = await loginRequest(username, password)
    // A previous 401 deactivated the live cache; a successful sign-in is a
    // fresh session and must let cache writes resume.
    reactivateLive()
    persist({
      loading: false,
      authenticated: true,
      authEnabled: true,
      user: data.user || username,
      expiresAt: data.expires_at || null,
      sessionDays: data.session_days || null,
    })
    return data
  }, [persist])

  const logout = useCallback(async () => {
    try {
      await logoutRequest()
    } catch (error) {
      // A network failure must not pretend the HttpOnly cookie was revoked.
      if (!(error instanceof AuthError)) throw error
      // 409 is the server's explicit "Basic credentials are cached" signal:
      // signing out cannot revoke them, so tell the user instead of clearing
      // local state and claiming success. A 401 is an ordinary expired/missing
      // session and flows through the shared unauthorized handling.
      if (error.status === 409) {
        throw new AuthError(
          'Saved browser sign-in details may still restore access. Remove this site’s saved password, then sign out again.',
          error.status,
          error.body,
        )
      }
      // 503 (failed revocation persistence) and 403 (rejected origin) mean
      // the cookie is still live. Only an already-absent 401 may be treated as
      // a successful sign-out; everything else must surface to the caller.
      if (error.status !== 401) throw error
    }
    clearAppCache()
    setState({
      loading: false,
      authenticated: false,
      authEnabled: true,
      user: null,
      expiresAt: null,
      sessionDays: null,
    })
  }, [])

  const value = useMemo(
    () => ({ ...state, login, logout, refresh }),
    [state, login, logout, refresh],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth must be used inside AuthProvider')
  return context
}
