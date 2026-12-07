// The backend supervisor, with a fake "python" (no real process, no real timers).
import test from 'node:test'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { mkdtempSync, writeFileSync, existsSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { BackendProcess } from '../src/main/backend.js'

class FakeChild extends EventEmitter {
  constructor(pid) {
    super()
    this.pid = pid
    this.stdout = new EventEmitter()
    this.stderr = new EventEmitter()
    this.stdin = new EventEmitter()
    this.stdinEnded = false
    this.stdin.end = () => {
      this.stdinEnded = true
    }
    this.killed = false
  }
  kill() {
    this.killed = true
  }
  // Like Windows: the process ends, its output is finished, then "close" fires.
  die(code, output = '') {
    if (output) this.stdout.emit('data', Buffer.from(output))
    this.emit('exit', code, null)
    this.emit('close', code, null)
  }
}

function setup() {
  const dir = mkdtempSync(join(tmpdir(), 'das-test-'))
  const pythonPath = join(dir, 'python.exe')
  writeFileSync(pythonPath, '')
  const children = []
  const spawned = [] // every spawn call: { command, args, options }
  const timers = []
  const statuses = []
  let clock = 1_000_000

  const spawnFn = (command, args, options) => {
    spawned.push({ command, args, options })
    const child = new FakeChild(100 + spawned.length)
    if (command !== 'taskkill') children.push(child)
    else setImmediate(() => child.emit('exit', 0))
    return child
  }
  const backend = new BackendProcess({
    projectDir: dir,
    pythonPath,
    spawnFn,
    now: () => clock,
    setTimer: (fn, ms) => {
      timers.push({ fn, ms, live: true })
      return timers.length - 1
    },
    clearTimer: (id) => {
      if (timers[id]) timers[id].live = false
    },
    onStatus: (s) => statuses.push(s)
  })
  return {
    dir, backend, children, spawned, statuses, timers,
    advance: (ms) => { clock += ms },
    // run the oldest live timer that is not an internal 400 ms "exit" helper
    fireTimer: (ms) => {
      const t = timers.find((x) => x.live && x.ms === ms)
      assert.ok(t, `no live timer of ${ms} ms`)
      t.live = false
      t.fn()
    },
    lastState: () => statuses.at(-1)?.state
  }
}

test('starts python -m backend.main hidden, in production mode, with a life line', () => {
  const t = setup()
  t.backend.start()
  const [{ command, args, options }] = t.spawned
  assert.equal(command, join(t.dir, 'python.exe'))
  assert.deepEqual(args, ['-m', 'backend.main'])
  assert.equal(options.windowsHide, true) // no console window
  assert.equal(options.cwd, t.dir)
  assert.deepEqual(options.stdio, ['pipe', 'pipe', 'pipe']) // stdin is the life line
  assert.equal(options.env.DAS_DEV, '0')
  assert.equal(options.env.DAS_LOG_TO_FILE, '1')
  assert.equal(options.env.DAS_PARENT_PIPE, '1')
  assert.equal(options.env.PYTHONUTF8, '1')
  assert.equal(t.lastState(), 'starting')
})

test('DAS_DEV from the environment cannot switch dev mode on', () => {
  process.env.DAS_DEV = '1'
  try {
    const t = setup()
    t.backend.start()
    assert.equal(t.spawned[0].options.env.DAS_DEV, '0')
  } finally {
    delete process.env.DAS_DEV
  }
})

test('missing Python is a clear message, not a crash loop', () => {
  const t = setup()
  t.backend.pythonPath = join(t.dir, 'nope', 'python.exe')
  t.backend.start()
  assert.equal(t.spawned.length, 0)
  assert.equal(t.lastState(), 'config')
  assert.match(t.statuses.at(-1).message, /Python was not found/)
})

test('the Ready line means running', () => {
  const t = setup()
  t.backend.start()
  t.children[0].stdout.emit('data', Buffer.from('[DAS] UI server on ws://127.0.0.1:8765/ws\n'))
  assert.equal(t.lastState(), 'starting')
  t.children[0].stdout.emit('data', Buffer.from('[DAS] Ready (barge-in: wake). Press Ctrl+C to quit.\n'))
  assert.equal(t.lastState(), 'running')
})

test('a crash restarts after a growing pause and shows the error', () => {
  const t = setup()
  t.backend.start()
  t.children[0].die(1, 'Traceback...\n')
  assert.equal(t.lastState(), 'waiting')
  assert.match(t.statuses.at(-1).message, /Restarting in 2 s/)
  t.fireTimer(2000)
  assert.equal(t.spawned.length, 2) // started again
  t.children[1].die(1)
  assert.match(t.statuses.at(-1).message, /Restarting in 4 s/)
  t.fireTimer(4000)
  assert.equal(t.spawned.length, 3)
})

test('after 8 quick crashes it gives up; Restart Sahayi starts fresh', async () => {
  const t = setup()
  t.backend.start()
  for (let i = 0; i < 8; i++) {
    t.children.at(-1).die(1)
    assert.equal(t.lastState(), 'waiting', `crash ${i + 1}`)
    t.fireTimer(t.statuses.at(-1).message.includes('30 s') ? 30000 : [2000, 4000, 8000, 16000][i])
  }
  t.children.at(-1).die(1)
  assert.equal(t.lastState(), 'failed')
  assert.match(t.statuses.at(-1).message, /Restart Sahayi/)
  const before = t.spawned.length
  await t.backend.restart()
  assert.equal(t.spawned.length, before + 1)
  assert.equal(t.backend.crashesInARow, 0)
})

test('a long healthy run forgets earlier crashes', () => {
  const t = setup()
  t.backend.start()
  t.children[0].die(1)
  t.fireTimer(2000)
  t.advance(120_000) // ran for two minutes
  t.children[1].die(1)
  assert.match(t.statuses.at(-1).message, /Restarting in 2 s/)
})

test('missing .env (exit 4): shows the reason and does NOT restart', () => {
  const t = setup()
  t.backend.start()
  t.children[0].die(4, '[DAS] Cannot start: GROQ_API_KEY is missing in .env.\n')
  assert.equal(t.lastState(), 'config')
  assert.equal(t.statuses.at(-1).message, "Sahayi can't start: GROQ_API_KEY is missing in .env.")
  assert.equal(t.timers.filter((x) => x.live && x.ms >= 2000).length, 0) // no restart scheduled
})

test('port taken (exit 3): another Sahayi is running, use it, no restart', () => {
  const t = setup()
  t.backend.start()
  t.children[0].die(3, '[DAS] Cannot start: Port 8765 is already in use.\n')
  assert.equal(t.lastState(), 'external')
  assert.equal(t.spawned.length, 1)
})

test('stop() closes the life line and resolves when the backend is gone', async () => {
  const t = setup()
  t.backend.start()
  const stopped = t.backend.stop()
  assert.equal(t.children[0].stdinEnded, true) // graceful request
  t.children[0].die(0)
  await stopped
  assert.equal(t.lastState(), 'stopped')
  assert.equal(t.spawned.length, 1) // a stop is not a crash: no restart
})

test('stop() forces the backend if it ignores the request', async () => {
  const t = setup()
  t.backend.start()
  const stopped = t.backend.stop()
  t.fireTimer(5000) // the 5 s grace period is over
  const killer = t.spawned.find((s) => s.command === 'taskkill')
  assert.ok(killer, 'taskkill was started')
  assert.deepEqual(killer.args, ['/pid', String(t.children[0].pid), '/T', '/F'])
  assert.equal(killer.options.windowsHide, true)
  t.children[0].die(1) // now it is gone
  await stopped
  assert.equal(t.lastState(), 'stopped')
})

test('quitting while a restart is pending cancels the restart', async () => {
  const t = setup()
  t.backend.start()
  t.children[0].die(1)
  assert.equal(t.lastState(), 'waiting')
  await t.backend.stop()
  assert.equal(t.timers.find((x) => x.ms === 2000).live, false)
  assert.equal(t.lastState(), 'stopped')
})

test('after the PC wakes up, a backend that gave up is started again', () => {
  const t = setup()
  t.backend.start()
  t.backend.state = 'failed' // as if it had given up
  t.children[0].die(1) // the process is gone
  t.backend.state = 'failed'
  const before = t.spawned.length
  t.backend.retryIfGaveUp()
  assert.equal(t.spawned.length, before + 1)
  // ...but a running backend is left alone:
  t.children.at(-1).stdout.emit('data', Buffer.from('[DAS] Ready (barge-in: wake).\n'))
  t.backend.retryIfGaveUp()
  assert.equal(t.spawned.length, before + 1)
})

test('the supervisor log records starts, exits and the last output lines of a crash', () => {
  const t = setup()
  t.backend.start()
  t.children[0].die(1, 'Traceback (most recent call last)\n')
  const log = readFileSync(join(t.dir, 'logs', 'supervisor.log'), 'utf8')
  assert.match(log, /starting/)
  assert.match(log, /exited \(code 1/)
  assert.match(log, /Traceback/) // the tail helps to find out why it crashed
  assert.ok(existsSync(join(t.dir, 'logs')))
})

test('supervisor paths are absolute even if given relative ones', async () => {
  const { isAbsolute } = await import('node:path')
  const b = new BackendProcess({ projectDir: 'some/relative/dir' })
  assert.ok(isAbsolute(b.projectDir))
  assert.ok(isAbsolute(b.pythonPath))
  assert.ok(isAbsolute(b.logPath))
})
