/**
 * Frontend authentication client, CSRF cookie reader, memory-only token storage (flag-gated),
 * multi-tab BroadcastChannel sync, silent refresh coordination, timeout/retry authFetch,
 * and SPA route guards.
 */

const AUTH_CHANNEL_NAME = 'pluto_auth'
const STORAGE_KEY_TOKEN = 'pluto_access_token'
const STORAGE_KEY_EVENT = 'pluto_auth_event'
const DEFAULT_FETCH_TIMEOUT_MS = 20000
const RETRYABLE_HTTP_STATUS = new Set([502, 503, 504])

let _storageMode = 'memory' // 'memory' | 'local' (server-driven via /api/auth/config AUTH_TOKEN_STORAGE)
let _accessToken = null
let _refreshPromise = null
let _authChannel = null
const _authListeners = new Set()

function _getAuthChannel() {
  if (_authChannel) return _authChannel
  if (typeof BroadcastChannel !== 'undefined') {
    try {
      _authChannel = new BroadcastChannel(AUTH_CHANNEL_NAME)
      _authChannel.onmessage = (event) => {
        if (event?.data?.type) {
          _handleIncomingAuthEvent(event.data)
        }
      }
    } catch {
      _authChannel = null
    }
  }
  return _authChannel
}

function _handleIncomingAuthEvent(payload) {
  if (!payload || typeof payload !== 'object') return
  if (payload.type === 'LOGOUT') {
    _accessToken = null
    _clearLegacyStoredToken()
  }
  for (const listener of _authListeners) {
    try {
      listener(payload)
    } catch {}
  }
}

function _clearLegacyStoredToken() {
  if (typeof window !== 'undefined' && window.localStorage) {
    try {
      window.localStorage.removeItem(STORAGE_KEY_TOKEN)
    } catch {}
  }
}

export function setTokenStorageMode(mode) {
  _storageMode = mode === 'local' ? 'local' : 'memory'
  if (_storageMode === 'memory') {
    _clearLegacyStoredToken()
  }
}

export function getTokenStorageMode() {
  return _storageMode
}

export function broadcastAuthEvent(event) {
  const payload = { ...event, ts: Date.now() }
  const ch = _getAuthChannel()
  if (ch) {
    try {
      ch.postMessage(payload)
    } catch {}
  }
  if (typeof window !== 'undefined' && window.localStorage) {
    try {
      window.localStorage.setItem(STORAGE_KEY_EVENT, JSON.stringify(payload))
    } catch {}
  }
}

export function subscribeAuthEvents(listener) {
  if (typeof listener !== 'function') return () => {}
  _getAuthChannel()
  _authListeners.add(listener)
  const onStorage = (e) => {
    if (e.key === STORAGE_KEY_EVENT && e.newValue) {
      try {
        const parsed = JSON.parse(e.newValue)
        _handleIncomingAuthEvent(parsed)
      } catch {}
    }
  }
  if (typeof window !== 'undefined') {
    window.addEventListener('storage', onStorage)
  }
  return () => {
    _authListeners.delete(listener)
    if (typeof window !== 'undefined') {
      window.removeEventListener('storage', onStorage)
    }
  }
}

export function setAccessToken(token) {
  _accessToken = token || null
  if (_storageMode === 'local') {
    if (typeof window !== 'undefined' && window.localStorage) {
      try {
        if (token) {
          window.localStorage.setItem(STORAGE_KEY_TOKEN, token)
        } else {
          window.localStorage.removeItem(STORAGE_KEY_TOKEN)
        }
      } catch {}
    }
  } else {
    _clearLegacyStoredToken()
  }
}

export function getAccessToken() {
  if (!_accessToken && _storageMode === 'local' && typeof window !== 'undefined' && window.localStorage) {
    try {
      _accessToken = window.localStorage.getItem(STORAGE_KEY_TOKEN) || null
    } catch {}
  }
  return _accessToken
}

export async function ensureAccessToken() {
  const existing = getAccessToken()
  if (existing) return existing
  const refreshed = await refreshAccessToken()
  return refreshed?.access_token || null
}

export function readCookie(name, cookieSource = typeof document !== 'undefined' ? document.cookie : '') {
  if (!cookieSource) return null
  const prefix = `${name}=`
  const parts = cookieSource.split(';')
  for (const part of parts) {
    const trimmed = part.trim()
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length))
    }
  }
  return null
}

async function _doRefreshRequest() {
  try {
    const csrf = readCookie('pluto_csrf_token')
    const headers = {}
    if (csrf) {
      headers['X-CSRF-Token'] = csrf
    }
    const res = await fetch('/api/auth/refresh', {
      method: 'POST',
      credentials: 'include',
      headers,
    })
    if (!res.ok) {
      setAccessToken(null)
      return null
    }
    const data = await res.json()
    setAccessToken(data.access_token || null)
    if (data.access_token) {
      broadcastAuthEvent({ type: 'REFRESH_COMPLETE', user: data.user || null })
    }
    return data
  } catch {
    setAccessToken(null)
    return null
  }
}

export async function refreshAccessToken() {
  if (_refreshPromise) return _refreshPromise

  const runner = async () => {
    // Coordinate across tabs when Web Locks API is available so rotating refresh tokens don't race
    if (typeof navigator !== 'undefined' && navigator.locks && typeof navigator.locks.request === 'function') {
      return navigator.locks.request('pluto_auth_refresh_lock', async () => _doRefreshRequest())
    }
    return _doRefreshRequest()
  }

  _refreshPromise = runner().finally(() => {
    _refreshPromise = null
  })
  return _refreshPromise
}

async function _fetchWithTimeout(url, options, timeoutMs) {
  if (options.signal || !timeoutMs || timeoutMs <= 0) {
    return fetch(url, options)
  }
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(new Error(`Request timed out after ${timeoutMs}ms`)), timeoutMs)
  try {
    return await fetch(url, { ...options, signal: controller.signal })
  } finally {
    clearTimeout(timer)
  }
}

export async function authFetch(url, options = {}) {
  const method = String(options.method || 'GET').toUpperCase()
  const isIdempotent = method === 'GET' || method === 'HEAD'
  const timeoutMs = Number(options.timeoutMs ?? DEFAULT_FETCH_TIMEOUT_MS)
  const maxRetries = isIdempotent ? Math.max(0, Number(options.maxRetries ?? 2)) : 0
  const { timeoutMs: _t, maxRetries: _r, ...fetchOpts } = options

  const doAttempt = async (overrideToken = null) => {
    const headers = new Headers(fetchOpts.headers || {})
    const token = overrideToken || getAccessToken()
    if (token && !headers.has('Authorization')) {
      headers.set('Authorization', `Bearer ${token}`)
    }
    return _fetchWithTimeout(
      url,
      {
        ...fetchOpts,
        headers,
        credentials: 'include',
      },
      timeoutMs,
    )
  }

  let res = null
  let lastErr = null
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    try {
      res = await doAttempt()
      if (isIdempotent && RETRYABLE_HTTP_STATUS.has(res.status) && attempt < maxRetries) {
        await new Promise((r) => setTimeout(r, 400 * (2 ** attempt)))
        continue
      }
      break
    } catch (err) {
      lastErr = err
      if (attempt < maxRetries) {
        await new Promise((r) => setTimeout(r, 400 * (2 ** attempt)))
        continue
      }
      throw err
    }
  }
  if (!res && lastErr) throw lastErr

  if (res.status === 401 && !String(url).startsWith('/api/auth/')) {
    const hadSession = Boolean(getAccessToken() || readCookie('pluto_csrf_token'))
    const refreshed = await refreshAccessToken()
    if (refreshed && refreshed.access_token) {
      res = await doAttempt(refreshed.access_token)
    } else if (hadSession) {
      _handleIncomingAuthEvent({ type: 'SESSION_EXPIRED' })
      broadcastAuthEvent({ type: 'SESSION_EXPIRED' })
    }
  }

  return res
}

/**
 * Pure SPA route guard returning { allowed, redirectTo, view }.
 */
export function resolveRouteAccess({ pathname, authEnabled, user }) {
  const cleanPath =
    (pathname || '/')
      .split('?')[0]
      .split('#')[0]
      .replace(/^\/app(?=\/|$)/, '')
      .replace(/\/index\.html$/, '')
      .replace(/\/+$/, '') || '/'
  const role = user?.role || null
  const isAdmin = role === 'admin' || role === 'super_admin'

  if (cleanPath.startsWith('/dev/record-fixture')) {
    return { allowed: true, redirectTo: null, view: 'record-fixture' }
  }

  if (cleanPath === '/admin/login') {
    if (isAdmin) return { allowed: false, redirectTo: '/admin', view: 'admin' }
    if (user) return { allowed: false, redirectTo: '/', view: 'practice' }
    return { allowed: true, redirectTo: null, view: 'admin-login' }
  }

  if (cleanPath === '/admin' || cleanPath.startsWith('/admin/')) {
    if (!user) return { allowed: false, redirectTo: '/admin/login', view: 'admin-login' }
    if (!isAdmin) return { allowed: false, redirectTo: '/', view: 'practice' }
    return { allowed: true, redirectTo: null, view: 'admin' }
  }

  if (cleanPath === '/login' || cleanPath === '/register' || cleanPath === '/verify-otp' || cleanPath === '/forgot-password' || cleanPath === '/reset-password') {
    if (isAdmin) return { allowed: false, redirectTo: '/admin', view: 'admin' }
    if (user) return { allowed: false, redirectTo: '/', view: 'practice' }
    return { allowed: true, redirectTo: null, view: cleanPath.slice(1) }
  }

  if (cleanPath === '/profile' || cleanPath === '/resumes' || cleanPath === '/recommendations' || cleanPath === '/roadmap') {
    if (!user) return { allowed: false, redirectTo: '/login', view: 'login' }
    return { allowed: true, redirectTo: null, view: cleanPath.slice(1) }
  }

  if (cleanPath === '/rooms/join') {
    if (authEnabled && !user) return { allowed: false, redirectTo: '/login', view: 'login' }
    return { allowed: true, redirectTo: null, view: 'rooms-join' }
  }

  if (cleanPath.startsWith('/rooms/')) {
    if (authEnabled && !user) return { allowed: false, redirectTo: '/login', view: 'login' }
    return { allowed: true, redirectTo: null, view: 'live-room' }
  }

  if (cleanPath === '/report') {
    return { allowed: true, redirectTo: '/', view: 'practice' }
  }

  if (cleanPath.startsWith('/report/')) {
    const sessionId = cleanPath.slice('/report/'.length).trim()
    if (!sessionId) {
      return { allowed: true, redirectTo: '/', view: 'practice' }
    }
    if (authEnabled && !user) {
      return { allowed: false, redirectTo: '/login', view: 'login' }
    }
    return { allowed: true, redirectTo: null, view: 'report', sessionId }
  }

  if (authEnabled && !user) {
    return { allowed: false, redirectTo: '/login', view: 'login' }
  }

  return { allowed: true, redirectTo: null, view: 'practice' }
}
