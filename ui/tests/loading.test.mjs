import { test } from 'node:test'
import assert from 'node:assert/strict'
import { cleanStartup, loadingView, mayLeave, STEP_LABELS } from '../src/renderer/src/loading/view.js'

const stopped = { state: 'stopped', message: '' }

function startup(statuses = {}, done = false) {
  return cleanStartup({
    percent: 50,
    done,
    steps: STEP_LABELS.map(([id, label]) => ({ id, label, status: statuses[id] ?? 'ok' }))
  })
}

test('before the backend answers, only the core step is running and nothing is ticked', () => {
  const view = loadingView(null, { state: 'starting', message: '' }, 'offline')
  assert.equal(view.percent, 0)
  assert.equal(view.steps.length, 8)
  assert.deepEqual(view.steps.map((s) => s.status), ['running', ...Array(7).fill('pending')])
  assert.equal(view.problem, false)
})

test('a startup message is checked: odd values do not get through', () => {
  const clean = cleanStartup({ percent: 900, steps: [{ id: 'wake', status: 'great', reason: 5 }] })
  assert.equal(clean.percent, 100)
  assert.equal(clean.done, false)
  assert.equal(clean.steps[0].status, 'pending')
  assert.equal(clean.steps[0].reason, '')
  assert.equal(cleanStartup({ percent: 5 }), null)
})

test('a backend that cannot start shows a red core step and the reason', () => {
  const backend = { state: 'config', message: "Sahayi can't start: GROQ_API_KEY is missing in .env." }
  const view = loadingView(null, backend, 'offline')
  assert.equal(view.problem, true)
  assert.equal(view.title, 'Sahayi could not start')
  assert.equal(view.subtitle, backend.message)
  assert.equal(view.steps[0].status, 'failed')
})

test('after an essential step failed, that step stays red while the app restarts', () => {
  const view = loadingView(startup({ wake: 'failed' }), { state: 'waiting', message: 'Restarting in 4 s…' }, 'offline')
  assert.equal(view.title, 'Sahayi stopped')
  assert.equal(view.steps.find((s) => s.id === 'wake').status, 'failed')
  assert.equal(view.steps.find((s) => s.id === 'core').status, 'ok')
})

test('a failed essential step says why under the title', () => {
  const clean = cleanStartup({
    steps: [{ id: 'speech', essential: true, status: 'failed', reason: 'Microphone not ready, retrying…' }]
  })
  const view = loadingView(clean, stopped, 'online')
  assert.equal(view.subtitle, 'Microphone not ready, retrying…')
  assert.equal(view.problem, false)
})

test('the screen leaves when done, but not before its short minimum time', () => {
  const base = { done: true, minTimeOver: false, orbState: 'sleeping', ringing: false, waiting: 0 }
  assert.equal(mayLeave(base), false)
  assert.equal(mayLeave({ ...base, minTimeOver: true }), true)
  assert.equal(mayLeave({ ...base, done: false, minTimeOver: true }), false)
  // the mic not being ready shows the error state: stay, the steps explain it
  assert.equal(mayLeave({ ...base, done: false, orbState: 'error' }), false)
})

test('a wake, an alarm or a question never waits behind the screen', () => {
  const base = { done: false, minTimeOver: false, orbState: 'sleeping', ringing: false, waiting: 0 }
  assert.equal(mayLeave({ ...base, orbState: 'waking' }), true)
  assert.equal(mayLeave({ ...base, ringing: true }), true)
  assert.equal(mayLeave({ ...base, waiting: 1 }), true)
})
