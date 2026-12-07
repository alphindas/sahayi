// What the loading screen says. Pure functions, no React (tested in ui/tests/loading.test.mjs).

// The same steps as backend/startup.py. Used until the backend has told us its own list.
export const STEP_LABELS = [
  ['core', 'Starting Sahayi core'],
  ['network', 'Network'],
  ['wake', 'Wake word model'],
  ['speech', 'Speech (mic, speaker, VAD)'],
  ['memory', 'Memory model'],
  ['google', 'Google login'],
  ['groq', 'Groq reachable'],
  ['tools', 'Tools ready']
]

export const MIN_SHOW_MILLISECONDS = 1200 // so the screen never just flashes by

const STATUSES = ['pending', 'running', 'ok', 'warn', 'failed']
const AWAKE = ['waking', 'listening', 'thinking', 'tool', 'speaking', 'approval']
const DOWN = ['waiting', 'failed', 'config'] // from the Electron side (main/backend.js)

// The "startup" message from the backend, checked. null if it is not usable.
export function cleanStartup(message) {
  if (!Array.isArray(message?.steps)) return null
  const steps = message.steps.slice(0, 12).map((step) => ({
    id: String(step?.id),
    label: String(step?.label ?? '').slice(0, 60),
    essential: step?.essential === true,
    status: STATUSES.includes(step?.status) ? step.status : 'pending',
    reason: typeof step?.reason === 'string' ? step.reason.slice(0, 120) : ''
  }))
  const percent = Math.max(0, Math.min(100, Math.round(Number(message.percent) || 0)))
  return { steps, percent, done: message.done === true }
}

// startup: the cleaned message or null. backend: { state, message } from the main process.
// status: our connection ('online', 'offline', ...).
export function loadingView(startup, backend, status) {
  const down = status !== 'online' && DOWN.includes(backend.state)
  let steps =
    startup?.steps ??
    STEP_LABELS.map(([id, label]) => ({
      id,
      label,
      status: id === 'core' ? 'running' : 'pending',
      reason: ''
    }))

  // The backend is gone and no step of its own explains it: the core step failed.
  if (down && !steps.some((step) => step.status === 'failed')) {
    steps = steps.map((step) => (step.id === 'core' ? { ...step, status: 'failed', reason: '' } : step))
  }

  let title = 'Initializing Sahayi…'
  let subtitle = 'Please wait while Sahayi gets ready'
  if (down) {
    title = backend.state === 'waiting' ? 'Sahayi stopped' : 'Sahayi could not start'
    subtitle = backend.message
  } else if (startup?.done) {
    title = 'Sahayi is ready'
    subtitle = ''
  } else {
    // Something DAS cannot do without went wrong (the mic, most likely): say what.
    const broken = steps.find((step) => step.essential && step.status === 'failed')
    if (broken?.reason) subtitle = broken.reason
  }
  return { steps, title, subtitle, percent: startup?.percent ?? 0, problem: down }
}

// Time to fade out? A wake, a ringing alarm or a question never waits behind this screen.
export function mayLeave({ done, minTimeOver, orbState, ringing, waiting }) {
  if (AWAKE.includes(orbState) || ringing || waiting > 0) return true
  return done && minTimeOver
}
