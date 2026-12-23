/**
 * Extract a user-readable error message from a PLUTO API error payload.
 * Formats HTTP 429 daily_interview_limit_reached clearly with IST reset info.
 */
export function extractApiErrorMessage(status, payload, fallback = 'Request failed. Please try again.') {
  const code = payload?.error?.code || ''
  const rawMessage = payload?.error?.message || payload?.detail || ''

  if (status === 429 && code === 'daily_interview_limit_reached') {
    return rawMessage || 'You have reached your daily interview limit. Your quota resets at 12:00 AM IST.'
  }

  return (typeof rawMessage === 'string' && rawMessage.trim()) ? rawMessage.trim() : fallback
}

export function isDailyCapError(status, payload) {
  return status === 429 && payload?.error?.code === 'daily_interview_limit_reached'
}
