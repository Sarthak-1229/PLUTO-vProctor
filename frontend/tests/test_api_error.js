import test from 'node:test'
import assert from 'node:assert/strict'
import { extractApiErrorMessage, isDailyCapError } from '../src/utils/apiError.js'

test('extractApiErrorMessage formats 429 daily_interview_limit_reached clearly', () => {
  const payload = {
    detail: 'You have reached your daily limit of 10 interviews. Your quota resets at 12:00 AM IST.',
    error: {
      code: 'daily_interview_limit_reached',
      message: 'You have reached your daily limit of 10 interviews. Your quota resets at 12:00 AM IST.',
    },
  }
  assert.equal(isDailyCapError(429, payload), true)
  assert.equal(isDailyCapError(400, payload), false)
  const msg = extractApiErrorMessage(429, payload)
  assert.match(msg, /daily limit of 10 interviews/i)
  assert.match(msg, /12:00 AM IST/i)
})

test('extractApiErrorMessage uses fallback when 429 daily cap has empty message', () => {
  const msg = extractApiErrorMessage(429, { error: { code: 'daily_interview_limit_reached' } })
  assert.match(msg, /12:00 AM IST/i)
})

test('extractApiErrorMessage prefers error.message over detail and falls back cleanly', () => {
  assert.equal(extractApiErrorMessage(500, { detail: 'Plain', error: { message: 'Structured' } }), 'Structured')
  assert.equal(extractApiErrorMessage(400, { detail: 'Bad file' }), 'Bad file')
  assert.equal(extractApiErrorMessage(502, null, 'Fallback'), 'Fallback')
})
