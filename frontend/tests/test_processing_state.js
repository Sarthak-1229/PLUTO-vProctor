import assert from 'node:assert/strict'
import test from 'node:test'
import { classifyAnalysisStatus, nextPollDelayMs, POLL_INITIAL_MS, POLL_MAX_MS } from '../src/utils/processingState.js'

test('nextPollDelayMs backs off from 1.5s and caps at 5s', () => {
  assert.equal(nextPollDelayMs(0), POLL_INITIAL_MS)
  assert.ok(nextPollDelayMs(1) > POLL_INITIAL_MS)
  assert.equal(nextPollDelayMs(20), POLL_MAX_MS)
})

test('classifyAnalysisStatus maps delayed, failed, completed, and running accurately', () => {
  const waitingCap = classifyAnalysisStatus({ state: 'waiting_for_capacity', status: 'WAITING_FOR_CAPACITY', message: 'waiting for scoring capacity' })
  assert.equal(waitingCap.viewState, 'waiting_for_capacity')
  assert.equal(waitingCap.terminal, false)
  assert.match(waitingCap.message, /waiting for scoring capacity/i)

  const delayed = classifyAnalysisStatus({ state: 'delayed', status: 'DELAYED', message: 'queued, waiting for the processing service' })
  assert.equal(delayed.viewState, 'delayed')
  assert.equal(delayed.terminal, false)
  assert.match(delayed.message, /waiting for the processing service/i)

  const failed = classifyAnalysisStatus({ state: 'failed', status: 'FAILED', error: 'Worker crashed' })
  assert.equal(failed.viewState, 'failed')
  assert.equal(failed.terminal, true)
  assert.equal(failed.message, 'Worker crashed')

  const completed = classifyAnalysisStatus({ state: 'completed', status: 'COMPLETED', video_pct: 100, audio_pct: 100 })
  assert.equal(completed.viewState, 'completed')
  assert.equal(completed.terminal, true)

  const running = classifyAnalysisStatus({ state: 'running', status: 'RUNNING', video_pct: 40, audio_pct: 20, stage: 'Decoding' })
  assert.equal(running.viewState, 'running')
  assert.equal(running.terminal, false)
})
