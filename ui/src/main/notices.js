// What the Windows notification says for reminders and alarms.
//
// The notification has NO buttons: Windows only runs toast buttons for an app with a Start
// Menu shortcut (AppUserModelID), which DAS, run through electron.exe, does not have.
// Clicking it opens DAS, where the Stop and Snooze buttons are.

const MAX_TEXT = 240
const TITLES = { alarm: 'Alarm', timer: 'Timer', reminder: 'Reminder' }

export function balloonForAlert(alert) {
  if (!alert || typeof alert.text !== 'string' || !(alert.kind in TITLES)) return null
  return {
    title: `Sahayi: ${TITLES[alert.kind]}`,
    content: alert.text.slice(0, MAX_TEXT) || TITLES[alert.kind]
  }
}

// One notification for what was missed. `seen` remembers what was already shown, because
// the backend repeats the list every time the window reconnects. (The text holds the time,
// so a snoozed item that is missed again is shown again.)
export function balloonForMissed(items, seen) {
  if (!Array.isArray(items)) return null
  const valid = items.filter((item) => item && typeof item.text === 'string')
  const fresh = valid.filter((item) => !seen.has(`${item.id} ${item.text}`))
  if (fresh.length === 0) return null
  fresh.forEach((item) => seen.add(`${item.id} ${item.text}`))
  return {
    title: 'Sahayi: you missed',
    content: valid.map((item) => item.text).join('\n').slice(0, MAX_TEXT)
  }
}
