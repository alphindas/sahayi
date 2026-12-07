// Electron main process: the window, the tray icon, desktop settings,
// and the few things the UI is not allowed to do by itself.

import {
  app,
  BrowserWindow,
  Menu,
  Tray,
  globalShortcut,
  ipcMain,
  net,
  powerMonitor,
  protocol,
  screen,
  session,
  shell
} from 'electron'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, isAbsolute, join, relative, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { readBackendToken, tokenFilePath } from './token'
import { createDasIcon } from './icon'
import { BackendProcess } from './backend'
import { loginItemFor } from './login-item'
import { balloonForAlert, balloonForMissed } from './notices'
import { cleanHotkey, registerHotkey, DEFAULT_HOTKEY } from './hotkey'
import { boundsFor, cleanBounds, cleanMode, minimumFor } from './window-state'

// The built UI is served from app://das instead of file://.
// That gives it its own Origin, which the backend can check. A web page cannot
// use this Origin, while "file://" would be shared by any HTML file on the PC.
const APP_ORIGIN = 'app://das'
const RENDERER_DIR = join(__dirname, '../renderer')

// Set by `electron-vite dev`. When it is set, we load from the dev server.
const DEV_URL = app.isPackaged ? undefined : process.env.ELECTRON_RENDERER_URL

let mainWindow = null
let tray = null
let isQuitting = false
let backend = null // the Python backend we start and watch (production only)
let backendStatus = { state: 'stopped', message: '' }
let backendStopped = false // set once the backend has been stopped during quit
let poppedByWake = false // the window was opened by "Hey DAS", so hide it again afterwards
const shownMissed = new Set() // missed reminders already shown in a notification

// Opened by Windows at login: stay in the tray, no window.
const startHidden = process.argv.includes('--hidden')
// Production = a built app, not `npm run dev` and not demo. Only then do we start the backend.
const runBackend = !DEV_URL && !process.argv.includes('--demo') && !process.argv.includes('--no-backend')
// Always absolute: at login the working directory is System32.
const PROJECT_DIR = resolve(process.env.DAS_PROJECT_DIR || resolve(app.getAppPath(), '..'))

// demo is never saved: you must ask for it each time (--demo flag or a toggle).
let demoMode = process.argv.includes('--demo')
let alwaysOnTop = false
let showOnWake = false // pop the window up when DAS wakes (a setting, off by default)
let speakTyped = false // say the replies to typed requests out loud (off by default)
let conversation = true // keep listening after a reply, no wake word needed (on by default)
let hotkey = DEFAULT_HOTKEY // opens DAS with the cursor in the text box
let hotkeyOk = true // false: another program has the key
let reducedEffects = false // fewer particles, no glow or moving decoration
let windowMode = 'dashboard' // or 'compact'
let windowBounds = {} // mode -> the last size and position

// Must run before the app is ready.
protocol.registerSchemesAsPrivileged([
  { scheme: 'app', privileges: { standard: true, secure: true, supportFetchAPI: true } }
])

// ---------- saved settings ----------

function settingsPath() {
  return join(app.getPath('userData'), 'settings.json')
}

function loadSavedSettings() {
  try {
    const saved = JSON.parse(readFileSync(settingsPath(), 'utf8'))
    alwaysOnTop = saved.alwaysOnTop === true
    showOnWake = saved.showOnWake === true
    speakTyped = saved.speakTyped === true
    conversation = saved.conversation !== false
    hotkey = cleanHotkey(saved.hotkey)
    reducedEffects = saved.reducedEffects === true
    windowMode = cleanMode(saved.windowMode)
    windowBounds = cleanBounds(saved.windowBounds)
  } catch {
    // First run, or a damaged file: keep the defaults.
  }
}

function saveSettings() {
  try {
    mkdirSync(app.getPath('userData'), { recursive: true })
    const values = {
      alwaysOnTop,
      showOnWake,
      speakTyped,
      conversation,
      hotkey,
      reducedEffects,
      windowMode,
      windowBounds
    }
    writeFileSync(settingsPath(), JSON.stringify(values, null, 2))
  } catch (error) {
    console.error('Could not save settings:', error.message)
  }
}

// ---------- start with Windows ----------

// What Windows should run at login: electron.exe, this ui folder, and "--hidden" (tray only, no
// window). Plain absolute values, NO quote marks of our own: Electron adds the quotes itself
// (see login-item.js).
function loginItem() {
  return loginItemFor({
    execPath: process.execPath,
    appPath: app.getAppPath(),
    isPackaged: app.isPackaged
  })
}

// At login there is no dev server, so a built copy of the UI must exist.
function autoStartAvailable() {
  return app.isPackaged || existsSync(join(RENDERER_DIR, 'index.html'))
}

function getSettings() {
  return {
    demo: demoMode,
    startedHidden: startHidden, // started by Windows at login: no loading screen later
    alwaysOnTop,
    showOnWake,
    speakTyped,
    conversation,
    hotkey,
    hotkeyOk,
    reducedEffects,
    windowMode,
    autoStart: app.getLoginItemSettings(loginItem()).openAtLogin,
    autoStartAvailable: autoStartAvailable()
  }
}

// One place that changes settings, used by both the tray menu and the UI.
function changeSetting(key, value) {
  const on = value === true

  if (key === 'demo') {
    demoMode = on
  } else if (key === 'alwaysOnTop') {
    alwaysOnTop = on
    mainWindow?.setAlwaysOnTop(on)
    saveSettings()
  } else if (key === 'showOnWake') {
    showOnWake = on
    saveSettings()
  } else if (key === 'speakTyped') {
    speakTyped = on
    saveSettings()
  } else if (key === 'conversation') {
    conversation = on
    saveSettings()
  } else if (key === 'reducedEffects') {
    reducedEffects = on
    saveSettings()
  } else if (key === 'windowMode') {
    switchWindowMode(value)
  } else if (key === 'hotkey') {
    hotkey = cleanHotkey(value)
    applyHotkey()
    saveSettings()
  } else if (key === 'autoStart') {
    if (on && !autoStartAvailable()) return
    app.setLoginItemSettings({ ...loginItem(), openAtLogin: on })
  } else {
    return
  }

  refreshTrayMenu()
  mainWindow?.webContents.send('settings:changed', getSettings())
}

// ---------- global hotkey ----------

function onHotkey() {
  showWindow()
  mainWindow?.webContents.send('input:focus')
}

function applyHotkey() {
  hotkeyOk = registerHotkey(globalShortcut, hotkey, onHotkey)
}

// ---------- window ----------

function workAreas() {
  const main = screen.getPrimaryDisplay()
  const others = screen.getAllDisplays().filter((d) => d.id !== main.id)
  return [main, ...others].map((d) => d.workArea)
}

// Keep the size and position for the current mode. Called only when YOU resize or move
// the window: with Windows display scaling, getBounds can read a few pixels bigger than
// what was set, and saving that on every start would make the window grow day by day.
function rememberBounds() {
  if (!mainWindow || mainWindow.isMinimized() || mainWindow.isMaximized()) return
  windowBounds[windowMode] = mainWindow.getBounds()
  saveSettings()
}

// The title-bar button: 480x720 (compact) <-> 1280x720 (dashboard).
function switchWindowMode(mode) {
  const next = cleanMode(mode)
  if (!mainWindow) return
  // Asked for the mode we are already in (you had dragged it to the other layout's width):
  // go back to that mode's normal size.
  if (next === windowMode) delete windowBounds[next]
  if (mainWindow.isMaximized()) mainWindow.unmaximize()
  windowMode = next
  const bounds = boundsFor(next, windowBounds[next], workAreas())
  // The minimum is lowered first, or Windows refuses the smaller size.
  mainWindow.setMinimumSize(1, 1)
  mainWindow.setBounds(bounds)
  mainWindow.setMinimumSize(...minimumFor(next, screen.getDisplayMatching(bounds).workArea))
  saveSettings()
}

// The page stops drawing while nobody can see it. (With backgroundThrottling off, the
// browser's own "page is hidden" signal never fires.)
function windowIsVisible() {
  return Boolean(mainWindow?.isVisible()) && !mainWindow.isMinimized()
}

function tellVisibility() {
  mainWindow?.webContents.send('window:visible', windowIsVisible())
}

function showWindow() {
  if (!mainWindow) return
  poppedByWake = false // the user asked for it: keep it open
  if (mainWindow.isMinimized()) mainWindow.restore()
  mainWindow.show()
  mainWindow.focus()
}

// You closed or hid DAS: that also ends a conversation (the page tells the backend).
function hideByUser() {
  mainWindow.webContents.send('conversation:end')
  mainWindow.hide()
}

function toggleWindow() {
  if (mainWindow?.isVisible() && !mainWindow.isMinimized()) {
    hideByUser()
  } else {
    showWindow()
  }
}

function createWindow() {
  const bounds = boundsFor(windowMode, windowBounds[windowMode], workAreas())
  const [minWidth, minHeight] = minimumFor(windowMode, screen.getDisplayMatching(bounds).workArea)
  mainWindow = new BrowserWindow({
    ...bounds,
    minWidth,
    minHeight,
    resizable: true,
    frame: false,
    show: false,
    backgroundColor: '#05070d',
    title: 'Sahayi',
    icon: createDasIcon(),
    alwaysOnTop,
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false // keep reconnecting and listening while the window is hidden
    }
  })

  // Started by Windows at login (--hidden): wait in the tray. Click the tray icon to open.
  mainWindow.once('ready-to-show', () => {
    if (!startHidden) mainWindow.show()
  })

  // The close button hides DAS to the tray. "Quit" in the tray really exits.
  mainWindow.on('close', (event) => {
    if (!isQuitting) {
      event.preventDefault()
      hideByUser()
    }
  })

  mainWindow.on('show', refreshTrayMenu)
  mainWindow.on('hide', refreshTrayMenu)
  for (const event of ['show', 'hide', 'minimize', 'restore']) mainWindow.on(event, tellVisibility)
  // "resized" and "moved" are only your own dragging, not our setBounds calls.
  mainWindow.on('resized', rememberBounds)
  mainWindow.on('moved', rememberBounds)
  mainWindow.setBounds(bounds) // set once more: the first size can be rounded up

  // The UI never needs to open new windows or navigate anywhere else.
  mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  mainWindow.webContents.on('will-navigate', (event) => event.preventDefault())

  if (DEV_URL) {
    mainWindow.loadURL(DEV_URL)
  } else {
    mainWindow.loadURL(`${APP_ORIGIN}/index.html`)
  }
}

// ---------- tray ----------

const STATUS_LABELS = {
  starting: 'Starting…',
  running: 'Running',
  waiting: 'Stopped, restarting…',
  failed: 'Stopped (see message)',
  config: "Can't start (see message)",
  external: 'Using the Sahayi that is already running',
  stopped: 'Not running'
}

function refreshTrayMenu() {
  if (!tray) return
  const menu = Menu.buildFromTemplate([
    { label: mainWindow?.isVisible() ? 'Hide Sahayi' : 'Show Sahayi', click: toggleWindow },
    ...(runBackend
      ? [
          { label: `Backend: ${STATUS_LABELS[backendStatus.state] ?? backendStatus.state}`, enabled: false },
          { label: 'Restart Sahayi', click: () => backend?.restart() },
        ]
      : []),
    // Works with no internet: the way back after "turn off Wi-Fi".
    { label: 'Turn Wi-Fi on', click: () => mainWindow?.webContents.send('wifi:on') },
    { type: 'separator' },
    {
      label: 'Demo mode',
      type: 'checkbox',
      checked: demoMode,
      click: (item) => changeSetting('demo', item.checked)
    },
    {
      label: 'Always on top',
      type: 'checkbox',
      checked: alwaysOnTop,
      click: (item) => changeSetting('alwaysOnTop', item.checked)
    },
    {
      label: 'Pop up when Sahayi wakes',
      type: 'checkbox',
      checked: showOnWake,
      click: (item) => changeSetting('showOnWake', item.checked)
    },
    {
      label: 'Start with Windows',
      type: 'checkbox',
      checked: app.getLoginItemSettings(loginItem()).openAtLogin,
      enabled: autoStartAvailable(),
      click: (item) => changeSetting('autoStart', item.checked)
    },
    { label: 'Open log folder', click: () => shell.openPath(join(PROJECT_DIR, 'logs')) },
    { type: 'separator' },
    { label: 'Quit', click: () => app.quit() }
  ])
  tray.setContextMenu(menu)
  const detail = backendStatus.message ? ` - ${backendStatus.message}` : ''
  tray.setToolTip(runBackend ? `Sahayi: ${STATUS_LABELS[backendStatus.state] ?? ''}${detail}`.slice(0, 120) : 'Sahayi')
}

function createTray() {
  tray = new Tray(createDasIcon())
  tray.setToolTip('Sahayi')
  tray.on('click', toggleWindow)
  tray.on('balloon-click', showWindow) // a reminder or alarm notification was clicked
  refreshTrayMenu()
}

// ---------- the Python backend ----------

function onBackendStatus(status) {
  backendStatus = status
  refreshTrayMenu()
  mainWindow?.webContents.send('backend:status', status)
  // Say it clearly when DAS cannot start: a tray balloon (Windows shows it near the clock).
  if (status.state === 'config' || status.state === 'failed') {
    tray?.displayBalloon({ iconType: 'error', title: "Sahayi can't start", content: status.message.slice(0, 250) })
  }
}

function startBackend() {
  if (!runBackend) return
  backend = new BackendProcess({ projectDir: PROJECT_DIR, onStatus: onBackendStatus })
  backend.start()
}

// ---------- serving the built UI ----------

function serveAppFiles() {
  protocol.handle('app', (request) => {
    const url = new URL(request.url)
    if (url.host !== 'das') return new Response('Not found', { status: 404 })

    // Refuse any path that would escape the renderer folder.
    const filePath = join(RENDERER_DIR, decodeURIComponent(url.pathname))
    const inside = relative(RENDERER_DIR, filePath)
    if (!inside || inside.startsWith('..') || isAbsolute(inside)) {
      return new Response('Not found', { status: 404 })
    }
    return net.fetch(pathToFileURL(filePath).toString())
  })
}

// ---------- messages from the UI ----------

// Only answer our own page.
function isFromOurUi(event) {
  const frameUrl = event.senderFrame?.url ?? ''
  const allowed = DEV_URL ? new URL(DEV_URL).origin : APP_ORIGIN
  return frameUrl === allowed || frameUrl.startsWith(`${allowed}/`)
}

function onOrbState(state) {
  if (!mainWindow) return
  if (showOnWake && (state === 'waking' || state === 'listening') && !mainWindow.isVisible()) {
    mainWindow.showInactive() // shows it without taking the keyboard from what you are typing
    poppedByWake = true
  } else if (state === 'sleeping' && poppedByWake) {
    poppedByWake = false
    mainWindow.hide()
  }
}

// A reminder or alarm is ringing: a notification, and the window pops up like on wake.
function onAlert(alert) {
  const balloon = balloonForAlert(alert)
  if (!balloon) return
  tray?.displayBalloon({ iconType: 'info', noSound: true, ...balloon }) // DAS rings by itself
  if (showOnWake && mainWindow && !mainWindow.isVisible()) {
    mainWindow.showInactive()
    poppedByWake = true
  }
}

function onMissed(items) {
  const balloon = balloonForMissed(items, shownMissed)
  if (balloon) tray?.displayBalloon({ iconType: 'info', ...balloon })
}

function registerIpc() {
  ipcMain.on('app:alert', (event, alert) => {
    if (isFromOurUi(event)) onAlert(alert)
  })
  ipcMain.on('app:missed', (event, items) => {
    if (isFromOurUi(event)) onMissed(items)
  })
  ipcMain.on('window:minimize', (event) => {
    if (isFromOurUi(event)) mainWindow?.minimize()
  })
  ipcMain.on('window:close', (event) => {
    if (isFromOurUi(event)) mainWindow?.close()
  })
  // The loading screen's button, when the backend cannot start.
  ipcMain.on('app:open-logs', (event) => {
    if (isFromOurUi(event)) shell.openPath(join(PROJECT_DIR, 'logs'))
  })
  ipcMain.handle('window:is-visible', (event) => (isFromOurUi(event) ? windowIsVisible() : false))
  ipcMain.handle('settings:get', (event) => (isFromOurUi(event) ? getSettings() : null))
  ipcMain.on('settings:set', (event, key, value) => {
    if (isFromOurUi(event)) changeSetting(key, value)
  })
  ipcMain.handle('backend:token', (event) => (isFromOurUi(event) ? readBackendToken() : null))
  ipcMain.handle('backend:status', (event) => (isFromOurUi(event) ? backendStatus : null))
  // The page tells us the orb state (real mode only), so "Hey DAS" can pop the window up.
  ipcMain.on('app:orb-state', (event, state) => {
    if (isFromOurUi(event)) onOrbState(state)
  })
}

// ---------- startup ----------

// "npm run autostart:on|off|status" starts us with --autostart=<mode>: change the Windows
// login item, write what happened to a file the npm script prints, and quit. No window.
function autostartCommand(mode) {
  app.whenReady().then(() => {
    app.setAppUserModelId('com.das.assistant') // the name of the entry Windows keeps
    let result
    if (mode === 'on' && !autoStartAvailable()) {
      result = 'NOT CHANGED: there is no built UI yet. Run "npm run build" first.'
    } else {
      if (mode === 'on' || mode === 'off') {
        app.setLoginItemSettings({ ...loginItem(), openAtLogin: mode === 'on' })
      }
      const item = loginItem()
      const on = app.getLoginItemSettings(item).openAtLogin
      result = `Start with Windows is ${on ? 'ON' : 'OFF'}.` +
        (on ? `
Windows will run: "${item.path}" ${item.args.join(' ')}` : '')
    }
    try {
      const file = join(dirname(tokenFilePath()), 'autostart-result.txt')
      mkdirSync(dirname(file), { recursive: true })
      writeFileSync(file, result)
    } catch {
      // the npm script then says it could not read the result
    }
    app.quit()
  })
}

const autostartArg = process.argv.find((arg) => arg.startsWith('--autostart='))

if (autostartArg) {
  autostartCommand(autostartArg.split('=')[1])
} else if (!app.requestSingleInstanceLock()) {
  // Only one DAS at a time. A second launch just shows the first window.
  app.quit()
} else {
  // Windows starting us at login (--hidden) while DAS is already running must not pop it up.
  app.on('second-instance', (_event, argv) => {
    if (!argv.includes('--hidden')) showWindow()
  })

  app.whenReady().then(() => {
    app.setAppUserModelId('com.das.assistant')

    // The UI needs no camera, mic, location or other permissions.
    // (The Python backend records the mic, not this window.)
    session.defaultSession.setPermissionRequestHandler((_contents, _permission, done) => done(false))
    session.defaultSession.setPermissionCheckHandler(() => false)

    loadSavedSettings()
    serveAppFiles()
    registerIpc()
    createWindow()
    createTray()
    applyHotkey()
    startBackend()

    // After the PC wakes up: the page reconnects at once, and a backend that had given up
    // gets a fresh start. (The microphone heals itself inside the backend.)
    powerMonitor.on('resume', () => {
      mainWindow?.webContents.send('power:resume')
      backend?.retryIfGaveUp()
    })
  })

  app.on('will-quit', () => globalShortcut.unregisterAll())

  // Quit (tray): stop the backend first (it removes its token file), then really exit.
  app.on('before-quit', (event) => {
    isQuitting = true
    if (backend && !backendStopped) {
      event.preventDefault()
      backendStopped = true
      backend.stop().finally(() => app.quit())
    }
  })
}
