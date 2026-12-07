import { test } from 'node:test'
import assert from 'node:assert/strict'
import { balloonForAlert, balloonForMissed } from '../src/main/notices.js'

test('a ringing alarm makes a notification', () => {
  assert.deepEqual(balloonForAlert({ kind: 'alarm', text: 'Alarm 7:00 AM' }), {
    title: 'Sahayi: Alarm',
    content: 'Alarm 7:00 AM'
  })
  assert.equal(balloonForAlert({ kind: 'other', text: 'x' }), null)
  assert.equal(balloonForAlert(null), null)
})

test('missed items are shown once, even after a reconnect', () => {
  const seen = new Set()
  const items = [{ id: 1, text: 'Reminder 9:00 AM: call Amma' }]
  assert.equal(balloonForMissed(items, seen).content, 'Reminder 9:00 AM: call Amma')
  assert.equal(balloonForMissed(items, seen), null)
  assert.equal(balloonForMissed([], seen), null)
  const later = [...items, { id: 2, text: 'Alarm 10:00 AM' }]
  assert.match(balloonForMissed(later, seen).content, /call Amma\nAlarm/)
  assert.ok(balloonForMissed([{ id: 1, text: 'Reminder 9:10 AM: call Amma' }], seen))
})
