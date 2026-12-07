// Starts the Python backend as a hidden child process and keeps it alive.
// No Electron code in this file, so it can be tested with a fake "python" (ui/tests).
//
//   D:\das\.venv\Scripts\python.exe -m backend.main      (no console window)
//
// Life line: we keep the child's stdin open and never write to it. The backend watches it
// (DAS_PARENT_PIPE=1). If this app quits or crashes, Windows closes the pipe and the backend
// shuts itself down, so a DAS can never be left running with nobody to stop it.
//
// Status messages (onStatus):
//   { state, message }  state is one of
//     'starting'  the process was started, models are loading
//     'running'   the backend printed its "Ready" line
//     'waiting'   it crashed; it will be restarted after a pause (message says when)
//     'failed'    it crashed too many times in a row: waits for restart()
//     'config'    cannot start (missing .env / key / Python): restarting would not help
//     'external'  another DAS already owns the port: we use that one
//     'stopped'   we stopped it (quit or restart)

import { spawn } from 'node:child_process'
import { appendFileSync, existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { decideAfterExit, pushTail } from './restart-policy.js'

const STOP_WAIT_MS = 5000 // ask nicely, then force
const KILL_WAIT_MS = 2000
const SUPERVISOR_LOG_MAX = 100 * 1024

export class BackendProcess {
  constructor({
    projectDir,
    pythonPath,
    onStatus = () => {},
    spawnFn = spawn,
    now = Date.now,
    setTimer = setTimeout,
    clearTimer = clearTimeout,
    env = {}
  }) {
    this.projectDir = resolve(projectDir) // absolute: never depend on the working directory
    this.pythonPath = resolve(pythonPath ?? join(this.projectDir, '.venv', 'Scripts', 'python.exe'))
    this.onStatus = onStatus
    this.spawnFn = spawnFn
    this.now = now
    this.setTimer = setTimer
    this.clearTimer = clearTimer
    this.extraEnv = env

    this.child = null
    this.state = 'stopped'
    this.message = ''
    this.tail = []
    this.startedAt = 0
    this.crashesInARow = 0
    this.restartTimer = null
    this.stopping = false
    this.exitWaiters = []
    this.logPath = join(this.projectDir, 'logs', 'supervisor.log')
  }

  // ---------- public ----------
  start() {
    if (this.child) return
    this.stopping = false
    clearTimeoutSafe(this, 'restartTimer')

    if (!existsSync(this.pythonPath)) {
      this.setStatus('config', `Sahayi can't start: Python was not found at ${this.pythonPath}. ` +
        'Create the environment first (python -m venv .venv, then pip install -r requirements.txt).')
      return
    }

    this.tail = []
    this.startedAt = this.now()
    this.log(`starting (attempt after ${this.crashesInARow} crash(es) in a row)`)
    this.setStatus('starting', 'Sahayi is starting…')

    let child
    try {
      child = this.spawnFn(this.pythonPath, ['-m', 'backend.main'], {
        cwd: this.projectDir,
        windowsHide: true, // no console window, ever
        stdio: ['pipe', 'pipe', 'pipe'],
        env: {
          ...process.env,
          ...this.extraEnv,
          DAS_DEV: '0', // production: no dev-server origin, no test tools
          DAS_LOG_TO_FILE: '1', // the backend writes logs/backend.log by itself
          DAS_PARENT_PIPE: '1', // stdin is the life line, see above
          PYTHONUTF8: '1',
          PYTHONUNBUFFERED: '1'
        }
      })
    } catch (error) {
      this.setStatus('config', `Sahayi can't start: ${error.message}`)
      return
    }
    this.child = child

    // Read everything the child prints, or its pipe would fill up and block it. Only the last
    // lines are kept (to explain a crash). The backend's own log file holds the full story.
    const onOutput = (chunk) => {
      pushTail(this.tail, chunk.toString('utf8'))
      if (this.state === 'starting' && /\[DAS\] Ready/.test(chunk.toString('utf8'))) {
        this.setStatus('running', '')
      }
    }
    child.stdout?.on('data', onOutput)
    child.stderr?.on('data', onOutput)
    child.stdin?.on('error', () => {}) // the child may already be gone: not an error for us

    child.on('error', (error) => {
      // The program could not even be started (for example it was deleted).
      if (this.child !== child) return
      this.child = null
      this.log(`could not start: ${error.message}`)
      this.setStatus('config', `Sahayi can't start: ${error.message}`)
      this.releaseWaiters()
    })

    // "close" comes after the last output was read (so the tail has the reason). If something the
    // backend started keeps the pipes open, "exit" still ends things after a short wait.
    child.on('close', (code, signal) => this.onExit(child, code, signal))
    child.on('exit', (code, signal) => {
      this.setTimer(() => this.onExit(child, code, signal), 400)
    })
  }

  // Ask the backend to stop (close its life line), force it after a few seconds.
  // Resolves when it is gone.
  stop() {
    this.stopping = true
    clearTimeoutSafe(this, 'restartTimer')
    const child = this.child
    if (!child) {
      if (this.state !== 'stopped') this.setStatus('stopped', '')
      return Promise.resolve()
    }
    return new Promise((resolve) => {
      this.exitWaiters.push(resolve)
      try {
        child.stdin?.end() // graceful: the backend sees end-of-input and shuts down cleanly
      } catch {
        // already closed
      }
      this.setTimer(() => {
        if (this.child === child) {
          this.log('did not stop in time: forcing')
          this.forceKill(child)
        }
      }, STOP_WAIT_MS)
    })
  }

  async restart() {
    await this.stop()
    this.crashesInARow = 0
    this.start()
  }

  // After the PC wakes up: if we had given up, try again from scratch.
  retryIfGaveUp() {
    if (this.state === 'failed' || this.state === 'waiting') {
      this.crashesInARow = 0
      this.start()
    }
  }

  // ---------- inside ----------
  onExit(child, code, signal) {
    if (this.child !== child) return
    this.child = null
    this.log(`exited (code ${code}, signal ${signal})`)

    if (this.stopping) {
      this.setStatus('stopped', '')
      this.releaseWaiters()
      return
    }

    const ranMs = this.now() - this.startedAt
    const decision = decideAfterExit({
      code, ranMs, crashesBefore: this.crashesInARow, tail: this.tail
    })
    this.crashesInARow = decision.crashesInARow
    if (decision.action !== 'use-existing') this.logTail()

    if (decision.action === 'restart') {
      this.setStatus('waiting', decision.message)
      this.restartTimer = this.setTimer(() => {
        this.restartTimer = null
        this.start()
      }, decision.delayMs)
    } else if (decision.action === 'give-up') {
      this.setStatus('failed', decision.message)
    } else if (decision.action === 'use-existing') {
      this.setStatus('external', decision.message)
    } else {
      this.setStatus('config', decision.message)
    }
    this.releaseWaiters()
  }

  forceKill(child) {
    // taskkill /T also ends anything the backend started (for example its microphone helper).
    try {
      const killer = this.spawnFn('taskkill', ['/pid', String(child.pid), '/T', '/F'], {
        windowsHide: true,
        stdio: 'ignore'
      })
      killer.on('error', () => child.kill())
    } catch {
      child.kill()
    }
    this.setTimer(() => {
      if (this.child === child) {
        this.child = null
        this.setStatus('stopped', '')
        this.releaseWaiters()
      }
    }, KILL_WAIT_MS)
  }

  releaseWaiters() {
    const waiters = this.exitWaiters
    this.exitWaiters = []
    for (const done of waiters) done()
  }

  setStatus(state, message) {
    this.state = state
    this.message = message
    this.onStatus({ state, message })
  }

  // ---------- supervisor log (logs/supervisor.log): when it started and stopped, never mail text ----------
  log(text) {
    try {
      mkdirSync(join(this.projectDir, 'logs'), { recursive: true })
      if (existsSync(this.logPath) && statSync(this.logPath).size > SUPERVISOR_LOG_MAX) {
        const keep = readFileSync(this.logPath, 'utf8').slice(-SUPERVISOR_LOG_MAX / 2)
        writeFileSync(this.logPath, keep)
      }
      appendFileSync(this.logPath, `${new Date().toISOString()} ${text}\n`)
    } catch {
      // a full disk must not stop DAS
    }
  }

  // After a crash: the last lines it printed (they may include an error before its own log started).
  logTail() {
    for (const line of this.tail.slice(-12)) this.log(`  | ${line}`)
  }
}

function clearTimeoutSafe(owner, key) {
  if (owner[key]) {
    owner.clearTimer(owner[key])
    owner[key] = null
  }
}
