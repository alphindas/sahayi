// When the Python backend stops, what should the app do? Pure functions, no Electron:
// easy to test (ui/tests/restart-policy.test.mjs) and easy to read.
//
// Exit codes come from backend/main.py:
//   3 = the port is taken: another DAS is already running, so use that one
//   4 = cannot start (.env or an API key is missing): restarting would not help

export const EXIT_PORT_IN_USE = 3
export const EXIT_CONFIG = 4

// Wait before restart number 1, 2, 3...: 2, 4, 8, 16, then 30 seconds. In the first minute that
// is at most four or five tries, then one every 30 seconds.
export const BACKOFF_MS = [2000, 4000, 8000, 16000, 30000]
export const MAX_QUICK_CRASHES = 8 // in a row. After that: stop and wait for "Restart Sahayi".
export const HEALTHY_AFTER_MS = 60000 // a backend that ran this long was healthy: forget old crashes

export function backoffMs(crashesInARow) {
  const index = Math.min(Math.max(crashesInARow, 1), BACKOFF_MS.length) - 1
  return BACKOFF_MS[index]
}

// What to do after the backend process ended on its own (not because we stopped it).
//   code, signal: how it ended
//   ranMs: how long it had been running
//   crashesBefore: crashes in a row before this one
//   tail: the last lines it printed (to find the reason)
// Returns { action, crashesInARow, message, delayMs }
//   action: 'wait-for-config' | 'use-existing' | 'restart' | 'give-up'
export function decideAfterExit({ code, ranMs, crashesBefore, tail = [] }) {
  if (code === EXIT_PORT_IN_USE) {
    return {
      action: 'use-existing',
      crashesInARow: 0,
      message: 'Another Sahayi is already running. This window is using that one.'
    }
  }
  if (code === EXIT_CONFIG) {
    return {
      action: 'wait-for-config',
      crashesInARow: 0,
      message: reasonFromTail(tail) || "Sahayi can't start: a setting is missing. See logs\\backend.log."
    }
  }

  const crashesInARow = (ranMs >= HEALTHY_AFTER_MS ? 0 : crashesBefore) + 1
  if (crashesInARow > MAX_QUICK_CRASHES) {
    return {
      action: 'give-up',
      crashesInARow,
      message: 'Sahayi keeps stopping. Choose "Restart Sahayi" in the tray menu. Details: logs\\backend.log.'
    }
  }
  const delayMs = backoffMs(crashesInARow)
  return {
    action: 'restart',
    crashesInARow,
    delayMs,
    message: `Sahayi stopped. Restarting in ${Math.round(delayMs / 1000)} s…`
  }
}

// backend/main.py prints "[DAS] Cannot start: <reason>." Show the reason, nothing else.
export function reasonFromTail(tail) {
  for (let i = tail.length - 1; i >= 0; i--) {
    const found = /Cannot start:\s*(.+)$/.exec(tail[i])
    if (found) return `Sahayi can't start: ${found[1].replace(/\.$/, '')}.`
  }
  return null
}

// Keep the last few lines of output (to explain a crash). Lines are cut short.
export function pushTail(tail, text, maxLines = 30, maxLength = 300) {
  for (const line of String(text).split(/\r?\n/)) {
    if (line.trim()) tail.push(line.slice(0, maxLength))
  }
  while (tail.length > maxLines) tail.shift()
}
