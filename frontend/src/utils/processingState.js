/**
 * Pure processing job state classifier & polling backoff helpers (P3 / FE-1 / D4).
 */

export const POLL_INITIAL_MS = 1500
export const POLL_MAX_MS = 5000
export const POLL_MAX_CONSECUTIVE_ERRORS = 6

export function nextPollDelayMs(attempt) {
  const safe = Math.max(0, Number(attempt) || 0)
  return Math.min(POLL_MAX_MS, Math.round(POLL_INITIAL_MS * (1.35 ** safe)))
}

export function classifyAnalysisStatus(payload) {
  if (!payload || typeof payload !== 'object') {
    return { viewState: 'running', terminal: false, message: 'Analyzing multimodal video & audio telemetry...' }
  }
  const state = String(payload.state || payload.status || '').trim().toLowerCase()
  const vPct = payload.video_pct !== undefined ? payload.video_pct : Math.round((payload.video_progress || 0) * 100)
  const aPct = payload.audio_pct !== undefined ? payload.audio_pct : Math.round((payload.audio_progress || 0) * 100)

  if (state === 'completed' || (vPct >= 100 && aPct >= 100 && state !== 'failed')) {
    return { viewState: 'completed', terminal: true, message: payload.message || payload.stage || 'Analysis Completed' }
  }
  if (state === 'failed') {
    return {
      viewState: 'failed',
      terminal: true,
      message: payload.error || payload.message || payload.stage || 'Analysis failed. Please retry.',
    }
  }
  if (state === 'stale') {
    return {
      viewState: 'stale',
      terminal: true,
      message: payload.message || 'Analysis stalled. Please retry.',
    }
  }
  if (state === 'waiting_for_capacity') {
    return {
      viewState: 'waiting_for_capacity',
      terminal: false,
      message: payload.message || 'waiting for scoring capacity',
    }
  }
  if (state === 'delayed') {
    return {
      viewState: 'delayed',
      terminal: false,
      message: payload.message || 'queued, waiting for the processing service',
    }
  }
  return {
    viewState: 'running',
    terminal: false,
    message: payload.message || payload.stage || 'Analyzing multimodal video & audio telemetry...',
  }
}
