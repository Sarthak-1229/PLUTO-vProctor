/**
 * Chunked, resumable, timeout-protected recording uploader for PLUTO vProctor (P2 / FE-3).
 *
 * Splits recorded WebM blobs into 5 MB parts, uploads with AbortController timeouts
 * and exponential backoff retries, reports progress, and strictly verifies res.ok
 * before finalizing so analysis is never triggered on a failed upload.
 */

export const DEFAULT_PART_SIZE_BYTES = 5 * 1024 * 1024 // 5 MB
export const DEFAULT_PART_TIMEOUT_MS = 30000           // 30 s per part
export const DEFAULT_MAX_RETRIES = 3

/**
 * Split a Blob (or Uint8Array-like object with .size and .slice) into ordered parts.
 */
export function splitIntoParts(blob, partSizeBytes = DEFAULT_PART_SIZE_BYTES) {
  if (!blob || blob.size <= 0) {
    throw new Error('Cannot upload an empty recording.')
  }
  const parts = []
  let offset = 0
  let index = 0
  while (offset < blob.size) {
    const end = Math.min(offset + partSizeBytes, blob.size)
    parts.push({ index, slice: blob.slice(offset, end), size: end - offset })
    offset = end
    index += 1
  }
  return parts
}

async function fetchWithTimeout(fetchFn, url, options, timeoutMs) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(new Error('Upload request timed out')), timeoutMs)
  try {
    return await fetchFn(url, { ...options, signal: controller.signal })
  } finally {
    clearTimeout(timer)
  }
}

/**
 * Upload a recording blob in chunks with retry/backoff, timeout, progress, and finalize.
 */
export async function uploadRecordingChunked({
  sessionId,
  blob,
  fetchFn,
  partSizeBytes = DEFAULT_PART_SIZE_BYTES,
  timeoutMs = DEFAULT_PART_TIMEOUT_MS,
  maxRetries = DEFAULT_MAX_RETRIES,
  sleepFn = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  onProgress = null,
}) {
  if (!sessionId) throw new Error('Missing sessionId for recording upload.')
  if (typeof fetchFn !== 'function') throw new Error('fetchFn is required.')

  const parts = splitIntoParts(blob, partSizeBytes)
  const totalBytes = blob.size
  let uploadedBytes = 0

  for (const part of parts) {
    let lastError = null
    let succeeded = false

    for (let attempt = 0; attempt <= maxRetries; attempt += 1) {
      try {
        const fd = new FormData()
        fd.append('file', part.slice, `${sessionId}_part_${part.index}.webm`)

        const res = await fetchWithTimeout(
          fetchFn,
          `/api/interview/${sessionId}/recording/parts/${part.index}`,
          { method: 'PUT', body: fd },
          timeoutMs
        )
        if (!res || !res.ok) {
          const status = res ? res.status : 'NO_RESPONSE'
          // Do not retry non-transient 4xx validation/auth errors (except 408/429)
          if (res && res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429) {
            let detail = `Upload part ${part.index} rejected (HTTP ${status}).`
            try {
              const errBody = await res.json()
              if (errBody?.detail) detail = errBody.detail
            } catch {}
            throw Object.assign(new Error(detail), { nonRetryable: true })
          }
          throw new Error(`Upload part ${part.index} failed (HTTP ${status}).`)
        }
        succeeded = true
        break
      } catch (err) {
        lastError = err
        if (err?.nonRetryable || attempt >= maxRetries) break
        const backoffMs = Math.min(8000, 500 * (2 ** attempt))
        await sleepFn(backoffMs)
      }
    }

    if (!succeeded) {
      throw lastError || new Error(`Failed to upload recording part ${part.index}.`)
    }

    uploadedBytes += part.size
    if (typeof onProgress === 'function') {
      const pct = Math.min(95, Math.round((uploadedBytes / totalBytes) * 95))
      onProgress({ uploadedBytes, totalBytes, partIndex: part.index, totalParts: parts.length, pct })
    }
  }

  const finalizeRes = await fetchWithTimeout(
    fetchFn,
    `/api/interview/${sessionId}/recording/finalize`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ total_parts: parts.length }),
    },
    timeoutMs
  )
  if (!finalizeRes || !finalizeRes.ok) {
    let detail = `Recording finalize failed (HTTP ${finalizeRes ? finalizeRes.status : 'NO_RESPONSE'}).`
    try {
      const errBody = await finalizeRes.json()
      if (errBody?.detail) detail = errBody.detail
    } catch {}
    throw new Error(detail)
  }

  const result = await finalizeRes.json()
  if (typeof onProgress === 'function') {
    onProgress({ uploadedBytes: totalBytes, totalBytes, partIndex: parts.length - 1, totalParts: parts.length, pct: 100 })
  }
  return result
}
