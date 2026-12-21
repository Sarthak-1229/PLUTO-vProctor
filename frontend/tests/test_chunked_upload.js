import assert from 'node:assert/strict'
import test from 'node:test'
import { splitIntoParts, uploadRecordingChunked } from '../src/utils/chunkedUpload.js'

test('splitIntoParts splits blob into exact ordered parts and rejects empty', () => {
  const blob = new Blob([new Uint8Array(12)], { type: 'video/webm' })
  const parts = splitIntoParts(blob, 5)
  assert.equal(parts.length, 3)
  assert.deepEqual(parts.map((p) => p.size), [5, 5, 2])
  assert.deepEqual(parts.map((p) => p.index), [0, 1, 2])
  assert.throws(() => splitIntoParts(new Blob([]), 5), /empty/i)
})

test('uploadRecordingChunked retries transient 503 with backoff and finalizes', async () => {
  const calls = []
  const sleeps = []
  const progress = []
  let part1Attempts = 0

  const fakeFetch = async (url, options) => {
    calls.push({ url, method: options.method })
    if (url.endsWith('/parts/1') && part1Attempts === 0) {
      part1Attempts += 1
      return { ok: false, status: 503, json: async () => ({ detail: 'busy' }) }
    }
    return { ok: true, status: 200, json: async () => ({ status: 'success', total_parts: 2 }) }
  }

  const blob = new Blob([new Uint8Array(10)], { type: 'video/webm' })
  const res = await uploadRecordingChunked({
    sessionId: 'sess_123',
    blob,
    partSizeBytes: 5,
    fetchFn: fakeFetch,
    sleepFn: async (ms) => { sleeps.push(ms) },
    onProgress: (p) => progress.push(p.pct),
  })

  assert.equal(res.status, 'success')
  assert.equal(sleeps.length, 1)
  assert.equal(progress[progress.length - 1], 100)
  assert.equal(calls.filter((c) => c.url.endsWith('/finalize')).length, 1)
})

test('uploadRecordingChunked fails fast on 400 and never calls finalize', async () => {
  const calls = []
  const fakeFetch = async (url) => {
    calls.push(url)
    return { ok: false, status: 400, json: async () => ({ detail: 'invalid media header' }) }
  }

  const blob = new Blob([new Uint8Array(8)], { type: 'video/webm' })
  await assert.rejects(
    () => uploadRecordingChunked({
      sessionId: 'sess_bad',
      blob,
      partSizeBytes: 5,
      fetchFn: fakeFetch,
      sleepFn: async () => {},
    }),
    /invalid media header/i
  )
  assert.equal(calls.length, 1)
  assert.equal(calls.some((u) => u.endsWith('/finalize')), false)
})

test('uploadRecordingChunked aborts on timeout', async () => {
  const fakeFetch = (_url, options) => new Promise((_resolve, reject) => {
    options.signal.addEventListener('abort', () => reject(new Error('Aborted due to timeout')))
  })

  const blob = new Blob([new Uint8Array(4)], { type: 'video/webm' })
  await assert.rejects(
    () => uploadRecordingChunked({
      sessionId: 'sess_to',
      blob,
      partSizeBytes: 5,
      timeoutMs: 30,
      maxRetries: 0,
      fetchFn: fakeFetch,
      sleepFn: async () => {},
    }),
    /timeout/i
  )
})
