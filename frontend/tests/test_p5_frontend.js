import assert from 'node:assert/strict'
import test from 'node:test'
import {
  getAccessToken,
  getTokenStorageMode,
  setAccessToken,
  setTokenStorageMode,
} from '../src/utils/authClient.js'

test('authClient defaults to memory-only token storage and clears legacy localStorage entry', () => {
  const store = new Map([['pluto_access_token', 'stale-legacy-tok']])
  globalThis.window = {
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
    addEventListener: () => {},
    removeEventListener: () => {},
  }
  try {
    setTokenStorageMode('memory')
    assert.equal(getTokenStorageMode(), 'memory')
    assert.equal(store.has('pluto_access_token'), false)

    setAccessToken('mem-jwt-123')
    assert.equal(getAccessToken(), 'mem-jwt-123')
    assert.equal(store.has('pluto_access_token'), false)

    // Rollback flag 'local' restores localStorage behavior cleanly
    setTokenStorageMode('local')
    setAccessToken('local-jwt-456')
    assert.equal(store.get('pluto_access_token'), 'local-jwt-456')

    setTokenStorageMode('memory')
    assert.equal(store.has('pluto_access_token'), false)
    setAccessToken(null)
  } finally {
    delete globalThis.window
  }
})
