// node --test tests/        (npm test)
import test from 'node:test'
import assert from 'node:assert/strict'
import {
  BACKOFF_MS,
  MAX_QUICK_CRASHES,
  HEALTHY_AFTER_MS,
  backoffMs,
  decideAfterExit,
  pushTail,
  reasonFromTail
} from '../src/main/restart-policy.js'

test('back-off grows 2, 4, 8, 16, then stays at 30 seconds', () => {
  assert.deepEqual([1, 2, 3, 4, 5, 6, 9].map(backoffMs), [2000, 4000, 8000, 16000, 30000, 30000, 30000])
  assert.equal(backoffMs(0), 2000) // never below the first step
})

test('in the first minute there are only a few tries', () => {
  let elapsed = 0
  let tries = 0
  for (let crash = 1; crash <= MAX_QUICK_CRASHES; crash++) {
    elapsed += backoffMs(crash)
    if (elapsed <= 60000) tries++
  }
  assert.ok(tries <= 5, `${tries} restarts in the first minute`)
})

test('a crash restarts the backend with a growing pause', () => {
  let crashes = 0
  const delays = []
  for (let i = 0; i < 5; i++) {
    const d = decideAfterExit({ code: 1, ranMs: 3000, crashesBefore: crashes })
    assert.equal(d.action, 'restart')
    crashes = d.crashesInARow
    delays.push(d.delayMs)
  }
  assert.deepEqual(delays, BACKOFF_MS)
  assert.match(decideAfterExit({ code: 1, ranMs: 3000, crashesBefore: 0 }).message, /Restarting in 2 s/)
})

test('after too many quick crashes it gives up and waits for "Restart Sahayi"', () => {
  const d = decideAfterExit({ code: 1, ranMs: 1000, crashesBefore: MAX_QUICK_CRASHES })
  assert.equal(d.action, 'give-up')
  assert.match(d.message, /Restart Sahayi/)
  assert.equal(d.delayMs, undefined)
})

test('a backend that ran for a minute was healthy: old crashes are forgotten', () => {
  const d = decideAfterExit({ code: 1, ranMs: HEALTHY_AFTER_MS, crashesBefore: 7 })
  assert.equal(d.action, 'restart')
  assert.equal(d.crashesInARow, 1)
})

test('exit code 3 means another Sahayi is running: use it, do not restart', () => {
  const d = decideAfterExit({ code: 3, ranMs: 500, crashesBefore: 2 })
  assert.equal(d.action, 'use-existing')
  assert.equal(d.crashesInARow, 0)
})

test('exit code 4 shows the reason and does not restart', () => {
  const tail = [
    '[DAS] Starting (process 1).',
    '[DAS] Cannot start: the file D:\\das\\.env does not exist (copy .env.example to .env); GROQ_API_KEY is missing in .env.'
  ]
  const d = decideAfterExit({ code: 4, ranMs: 400, crashesBefore: 0, tail })
  assert.equal(d.action, 'wait-for-config')
  assert.match(d.message, /^Sahayi can't start: the file D:\\das\\\.env does not exist/)
  assert.match(d.message, /GROQ_API_KEY is missing in \.env\.$/)
})

test('exit code 4 without a reason still says something useful', () => {
  const d = decideAfterExit({ code: 4, ranMs: 400, crashesBefore: 0, tail: [] })
  assert.match(d.message, /backend\.log/)
})

test('reasonFromTail finds the newest reason', () => {
  assert.equal(reasonFromTail(['x', '[DAS] Cannot start: old.', '[DAS] Cannot start: new.']), "Sahayi can't start: new.")
  assert.equal(reasonFromTail(['nothing here']), null)
})

test('the tail keeps only the last lines, cut short', () => {
  const tail = []
  for (let i = 0; i < 50; i++) pushTail(tail, `line ${i}\n`)
  assert.equal(tail.length, 30)
  assert.equal(tail.at(-1), 'line 49')
  pushTail(tail, 'x'.repeat(1000))
  assert.equal(tail.at(-1).length, 300)
  pushTail(tail, '\n  \n') // blank lines are ignored
  assert.equal(tail.at(-1).length, 300)
})
