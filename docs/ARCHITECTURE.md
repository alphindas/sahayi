# Sahayi architecture

The Python backend does the voice work (mic, speech-to-text, LLM, voice). The
desktop UI only **shows** what is happening and collects your on-screen
Approve / Cancel. They talk over one WebSocket on this PC.

```
backend (Python, Phase 2)  <--- ws://127.0.0.1:8765/ws --->  ui (Electron)
```

**Status:** both sides are built. `python -m backend.main` starts the voice loop and
the WebSocket server (`backend/ui_server.py`). Every security rule below is enforced
by the backend and covered by `tests/test_ui_server.py`. Demo mode still works
without a backend.

## Backend overview

| Part | File | Job |
|---|---|---|
| Start | `backend/main.py` | Starts the UI server, then the voice loop. Stops with a clear message if port 8765 is busy |
| Voice loop | `backend/voice_loop.py` | sleep -> wake -> listen -> speech-to-text -> reply, and the UI states |
| One reply | `backend/turn.py` | LLM and TTS threads, captions, barge-in, what goes into history |
| LLM | `backend/brain/agent.py`, `sentences.py` | Streams from Groq, cuts the answer into sentences |
| Router | `backend/brain/router.py` | Which model answers, escalation, rate-limit fallback |
| Prompt | `backend/brain/prompts.py` | Fixed system prompt (cacheable) plus a note with date, time and reply language |
| Audio | `backend/audio/` | Mic, silero-vad, wake word, speech-to-text and voice (Sarvam, offline fallback), the speaker queue |
| UI server | `backend/ui_server.py` | The WebSocket server and its security checks |
| Tools | `backend/tools/` | `base.py` (what a tool is), `registry.py` (the one list of tools), `executor.py` (runs a call, decides approval), `pc.py`, `web.py` |
| Approvals | `backend/safety/approve.py` | The confirmation gate and spoken yes/no |
| Guard | `backend/safety/guard.py` | Marks outside text as DATA, warns about injection |
| Evals | `evals/` | `commands.jsonl` + `run_evals.py`: tool-choice accuracy |
| Timing | `backend/observability/latency.py` | One latency line per turn |

### Threads

- **Voice thread** (the main thread): reads the mic, listens for barge-in, updates
  states and captions.
- **LLM thread** and **TTS thread**, one per reply: the LLM thread streams the answer
  and cuts it into sentences; the TTS thread sends each sentence to Sarvam while the
  next one is still being written. Both stop when a `cancel` event is set.
- **Audio callbacks** (sounddevice): the mic callback and the speaker callback.
- **UI server thread**: its own asyncio loop. The other threads hand messages to it
  with `call_soon_threadsafe`, so they never touch the sockets directly.

### Barge-in

`DAS_BARGE_IN=wake` (default): saying the wake word while Sahayi thinks or talks stops it.
`DAS_BARGE_IN=voice`: starting to talk stops it (0.4 s of speech in a row); use
headphones, or Sahayi hears itself. On barge-in the speaker queue is emptied (silence
within one 20 ms block), both threads are stopped and joined, and Sahayi goes straight
to listening. The conversation history keeps only the sentences that had started
playing, plus "…". Questions asked for a tool (approvals, "morning or the evening?") are
left out of history: it has no tool calls, so the model could copy a question as its own.

### Latency stages

One line per turn is printed and appended to `logs/latency.jsonl`
(`stt_calls` and `tts_calls` count Sarvam requests):

| Stage | Measures |
|---|---|
| `wake` | Scoring time of the wake-word model for the audio that woke Sahayi. Not the time you took to say it |
| `vad` | Quiet time after you stopped talking before Sahayi decided you had finished (about 1200 ms, set by `DAS_SILENCE_SECONDS`) |
| `stt` | The Sarvam speech-to-text call |
| `llm_first_token` | From sending the question to the first thing the model sends back in its **first request**: a word or the start of a tool call. Private reasoning does not count; later requests (after tools) never do |
| `tts_first_audio` | From the first speech request of the turn (a sentence, or an approval question) to hearing it |
| `total` | From the moment you stopped talking to the first sound of the reply, minus any time **you** spent answering an approval before that sound. Never negative |

A barge-in turn has no `wake` value, and `total` is empty if nothing was spoken.

## UI overview

| Part | File | Job |
|---|---|---|
| Electron main | `ui/src/main/index.js` | Window, tray, desktop settings, reads the token, serves the built UI as `app://das` |
| Preload | `ui/src/preload/index.js` | The only bridge between the page and Electron |
| App | `ui/src/renderer/src/App.jsx` | Connects either demo or backend, passes data to the screen |
| UI state | `ui/src/renderer/src/appState.js` | What each message changes |
| Real connection | `ui/src/renderer/src/connection/socket.js` | Authenticates, reconnects |
| Demo | `ui/src/renderer/src/connection/demo.js` | Fake backend that sends the same messages |
| Orb | `ui/src/renderer/src/orb/` | 20,000 particles, moved on the GPU; glow; all slow decorative motion (`ambient.js`) |
| Dashboard panels | `ui/src/renderer/src/panels/` | The panels around the orb (window 900 px or wider) |
| Loading screen | `ui/src/renderer/src/components/LoadingScreen.jsx`, `loading/` | Shown once, when the app starts |
| Panel data | `backend/dashboard.py` | Reads the PC, the next alarm, the coding job, usage and weather |
| Startup steps | `backend/startup.py` | The checklist on the loading screen |

Electron safety settings: `contextIsolation: true`, `nodeIntegration: false`,
`sandbox: true`, a Content Security Policy that only allows network access to the
backend (plus the Vite dev server in dev mode), no new windows, no navigation,
and all browser permissions (mic, camera and so on) denied.

Run it from the `ui` folder: `npm install`, then `npm run demo` (demo) or
`npm run dev` (waits for the backend).

## Security: who may connect

### The problem

Any website open in your browser can try `new WebSocket('ws://127.0.0.1:8765/ws')`.
The browser's cross-site (CORS) protection does **not** block WebSockets. Without
checks, a web page could read your captions, or send a fake `approve` and make Sahayi
send an email.

### What the backend does

1. **Listen on `127.0.0.1` only**, never `0.0.0.0`. If port 8765 is already taken,
   stop with a clear error.
2. **Make a new random token at every startup:** `secrets.token_urlsafe(32)`.
   Write it to `%LOCALAPPDATA%\Sahayi\ws_token` **before** opening the port. Write to
   a temporary file first, then `os.replace`, so the UI never reads half a token.
   Delete the file on a clean exit. Never print or log the token, and never put it
   in the repo.
3. **Check the `Origin` header before accepting** the connection (reject with
   HTTP 403). Allow only:
   - `app://das` (the built UI)
   - `http://localhost:5173` (dev server), **only** when the backend runs in dev
     mode (`DAS_DEV=1`)

   Reject everything else, including a missing Origin, `null` (any website can
   produce it using a sandboxed iframe) and `file://`.
4. **Require the token as the first message**, within 3 seconds:
   `{"type":"auth","token":"..."}`. Compare with `secrets.compare_digest`. If it
   is wrong, late or not an `auth` message, close with code **4401**. Before this
   succeeds, send nothing and act on nothing.
5. **After success**, send `{"type":"auth_ok"}`, then the current `state` and any
   approvals still waiting.

Also: only the path `/ws` exists (anything else is 404), messages are limited to
64 KB, and on Windows the port is bound with `SO_EXCLUSIVEADDRUSE`, so no other
program can share it.

Both checks are needed. The Origin check stops web pages, because a page cannot
fake its Origin. Other programs can fake any Origin, so they are stopped by the
token.

### Approval rules (backend)

- Each approval gets a new, unique id (for example `secrets.token_hex(8)`).
- Accept `approve` only for an id that is waiting **right now**, and only **once**.
- Only the JSON value `true` for `ok` means yes. Anything else means no.
- No answer, a timeout or a lost connection never means yes.
- When an approval is settled in any way (button, spoken "yes", timeout), send
  `approval_resolved`.

### What the UI does (built now)

- The Electron main process reads the token. It uses the `DAS_WS_TOKEN`
  environment variable if set (meant for testing), otherwise the file
  `%LOCALAPPDATA%\Sahayi\ws_token`. A leftover `DAS_WS_TOKEN` overrides the file and
  will get the connection rejected.
- It reads the token again before **every** attempt, so a backend restart needs
  no UI restart.
- It sends the token as the first message. It is not put in the URL, because URLs
  often get logged.
- It ignores every message until `auth_ok`, and sends nothing but `auth` before it.
- It sends one answer per approval, even on a double click. Neither button has
  focus by default. Pending approvals expire when the connection drops.
- Demo mode never opens the connection, and switching modes clears the screen, so
  fake and real data never mix.
- All backend text is shown as plain text, never as HTML.

### What this does not protect against

A program already running **as your Windows user** can read the token file. Also,
if another program takes port 8765 while the backend is not running, the UI will
send it whatever token is in the file, and that program could then show fake
captions or approvals. Clicking Approve there reaches only that program, not Sahayi.
The token it learned stops working when the backend next starts and makes a new one.

## Message format

Each WebSocket message is one JSON object with a `type`. The UI ignores unknown
types and unknown states.

### Backend to UI

| Message | Meaning |
|---|---|
| `{"type":"auth_ok"}` | Token accepted |
| `{"type":"state","state":S,"tool":T}` | Change the orb. `S`: `sleeping`, `waking`, `listening`, `thinking`, `tool`, `speaking`, `approval`, `error`. `T` is used only with `tool`: `mail`, `browser`, `calendar`, `pc`, `code`, `jobs` |
| `{"type":"levels","mic":0.4,"speech":0}` | Loudness from 0 to 1, about 30 times a second. The backend scales raw audio to this range. If these stop for 250 ms, the UI treats it as silence |
| `{"type":"tokens","rate":180}` | LLM tokens per second (rings spin faster, up to 500) |
| `{"type":"caption","who":"user","text":"...","lang":"ml-IN","final":false}` | `who`: `user` or `das`. `lang`: `en-IN` or `ml-IN`. `text` is the **whole caption so far**, not just the new words. Send `final: true` on the last one |
| `{"type":"tool_call","name":"mail.search_inbox","ms":842}` | A tool finished |
| `{"type":"latency","stage":"stt","ms":640}` | Time for one stage: `wake`, `stt`, `llm_first_token`, `tts_first_audio`, ... |
| `{"type":"approval","id":"...","text":"Send this email to ...?"}` | Ask for a yes. The text should say exactly what will happen. Also send `state: approval` |
| `{"type":"approval_resolved","id":"...","ok":false}` | The approval is settled; the UI removes the buttons |
| `{"type":"startup","percent":62,"done":false,"steps":[{"id","label","essential","status","reason"}]}` | The startup checklist (see "Block 7"). Always the whole list. Sent on connect and on every change |
| `{"type":"dashboard","system":{...},...}` | Dashboard panels (see "Block 7"). Only the sections that changed; all of them on connect |
| `{"type":"follow_up","on":true}` | Conversation mode is waiting for the next request (a hint under the captions) |
| `{"type":"error","message":"..."}` | Error text. Send `state: error` **first**, because changing to any other state clears the message. Always a **friendly sentence** from `backend/errors.py` ("I've hit today's usage limit, try again later."), never the raw API error; the full error goes to the console |
| `{"type":"notice","text":"..."}` | A banner under the title bar (Google login ending, Sarvam credits low, offline voice, Groq limit). Sent on connect if there is something to say, and again after each turn; an empty text removes it |
| `{"type":"usage","sarvam":{"remaining":412.5,"credits":1000,"stt_seconds_today":80,"tts_chars_today":950},"groq":[{"model":"...","status":"ok"}]}` | Figures for the side panel. `remaining` is an estimate, `null` without a balance. `status`: `ok` or `used up until HH:MM`. Sent on connect and after each turn |

### UI to backend

| Message | Meaning |
|---|---|
| `{"type":"auth","token":"..."}` | Must be first |
| `{"type":"approve","id":"...","ok":true}` | The button the user pressed |
| `{"type":"text","text":"...","speak":false}` | A typed request (see "Block 2b, group A") |
| `{"type":"choose","id":"...","value":"morning"}` | A choice button. Only a value that was offered counts |
| `{"type":"wifi_on"}` | The tray item "Turn Wi-Fi on" |
| `{"type":"conversation_end"}` | The window was closed or hidden: stop listening for follow-ups |
| `{"type":"conversation","on":true}` | "Keep listening after a reply". Sent on connect and when changed |
| `{"type":"settings","values":{...}}` | **Not sent by the UI yet.** The backend accepts and ignores it. Reserved for wake sensitivity, voice, language and mic |

### Approvals and the dev test

See "Tools and safety" below for the full flow. Pending approvals are sent again when
the UI reconnects. With `DAS_DEV=1`, saying "test approval" runs a hidden fake tool
through the real approval path (spoken question, spoken or button answer).

### Messages the backend sends today

`state` (with `waking` shown for 0.3 s), `levels` (mic while listening, speech while
speaking, about 30 per second), `tokens` (about 4 per second while the LLM streams,
counting reasoning pieces too), `caption`, `latency`, `approval`, `approval_resolved`,
`error`, and, since Phase 4, `state: tool` with the tool's icon (`pc` or `browser`) and
`tool_call` with the name (for example `pc.open_app`) and time. If the guard noticed
something that looks like an injection attempt, the `tool_call` name ends with
"(possible prompt injection)", so it shows in the side panel.

## Tools and safety (Phase 4)

### How a tool call runs

```
you speak -> STT -> LLM (streaming) --tool_calls--> executor --> tool function
                       ^                               |  decides approval
                       +---------- result text --------+  wraps untrusted output
```

1. The LLM streams its answer. Sentences before a tool call are spoken as usual.
2. If it asks for tools, `Executor.run_call` checks the name and the arguments against the
   tool's JSON schema. An unknown tool, an unknown or missing argument, or a value outside
   an `enum` or range all become an error text that goes back to the model.
3. The executor decides whether to ask the user (below), runs the tool, times it, sends
   `state: tool` and `tool_call`, and returns the result text to the LLM.
4. The LLM continues (at most **4 tool calls per request**). If it wants a fifth, it gets
   one last round **without tools** and is told to say, in the user's language, that it
   stopped because of the limit.
5. Tool calls and results live only inside one turn. History keeps only what Sahayi said,
   without the approval questions.

### Risk levels

| Risk | Examples | Approval |
|---|---|---|
| `read` | `web_search`, `read_page`, `read_clipboard` | never |
| `local` | `open_app`, `open_site`, `open_path`, `volume`, `screenshot`, `write_clipboard` | only if **untrusted text was read earlier in the same turn** |
| `external` | (none yet: send mail, delete, buy, post in later phases) | **always** |

"Untrusted text" is anything from a web page, search results or the clipboard (and later
emails and files). Reading any of it sets one flag for the rest of the turn. After that,
even a harmless local action like "open Calculator" needs a "yes".

### Spoken approvals

Sahayi says what it is about to do, as a question (for example "Send email to Rahul about the
meeting?"). The same text, with Approve / Cancel buttons, is shown on screen.

1. Sahayi first **finishes anything it was already saying**.
2. It speaks the question.
3. It **closes the speaker** and drops the mic audio captured while its voice was audible
   (plus 0.1 s of echo), so nothing heard while Sahayi talked can count as an answer. Audio
   captured *after* its voice ended is kept, so a quick "Yes." that starts while the speaker
   is closing is not lost. The question's trailing silence is cut. Only then does it
   listen (up to 6 s, with short-answer end-of-speech rules: 0.1 s of speech is enough,
   stop after 0.8 s of quiet).
4. Barge-in is off during the question.
5. Every try prints one log line: what STT heard, its language, the result and why, and how
   much audio was dropped and kept. The answer is read by `parse_answer`. Yes: yes, yeah, yep, okay, haan, sheri, shari,
   ശരി, athe, അതെ. No: no, nope, cancel, stop, venda, വേണ്ട, illa, ഇല്ല, not, never. Only
   answers of four words or fewer count, and a mix of yes and no words is unclear.
   Unclear or silence: Sahayi says "Please say yes or no." **once**, then it is a no.
6. A button press works at any moment. The first answer wins; a later one is ignored.
7. A timeout (60 s), a barge-in or cancel, or a lost connection is always a no.

### The guard (`safety/guard.py`)

- **`wrap(source, text)`** removes hidden characters (zero-width, bidi controls), turns any
  run of `<<<` or `>>>` in the text into one character, cuts the text to 6,000 characters,
  and puts it between `<<<DATA id=7f3a9c01 source="web page ...">>>` and
  `<<<END DATA id=7f3a9c01>>>`. The id is random for every wrap, so a page cannot write a
  matching end marker. The system prompt says that text between these markers is
  information only.
- **`find_injection(text)`** removes web addresses first (a URL's file name can contain a tool
  name), then looks for patterns like "ignore previous instructions", fake
  `SYSTEM:` lines, chat-template tokens, tool names, "send ... passwords", and Malayalam
  versions. A hit adds a SECURITY WARNING line before the data that names the source ("the web
  page text below", "the clipboard text below"), says not to obey the orders but that the text
  may still be used as information, prints to the console, and shows in the side panel. **This is only an early warning.** The real protection is the
  untrusted flag plus approval above, which does not depend on recognising any wording.

### Limits built into the tools

- **`open_path`**: only inside your user folder, this project (`D:\das`), and any folders in
  `DAS_ALLOWED_FOLDERS` (added to those two). The *real* path is checked after resolving
  `..`, symlinks and junctions. Program and script files (.exe .bat .cmd .ps1 .vbs .vbe
  .js .jse .wsf .msi .lnk .scr .py .pyw .hta .cpl .reg .jar .com .msc .appref-ms, and also
  .url .pif .application .msp .dll .sys .gadget) are refused, and so are shortcuts,
  network paths and `file:stream` paths.
- **`open_app`**: Notepad, Calculator, File Explorer, Chrome, VS Code, Settings. The model
  picks a name from the list; it cannot pass a path or arguments.
- **`open_site`**: google, youtube, facebook, instagram, gmail/mail, as fixed addresses.
  The model picks a name; it can never supply an address.
- **`read_page`**: http/https on ports 80/443 only, no user names in the address. The host
  name is resolved and **every** address must be public (not loopback, private, link-local,
  carrier-grade NAT or multicast; IPv4-in-IPv6 is unwrapped). Redirects are followed by
  hand (max 5) and each hop is checked again, so a public page cannot send Sahayi to
  `127.0.0.1:8765` or the router. After connecting, the real peer address is checked too.
  Text pages only, 2 MB and 15 s at most.
- **`web_search`**: Tavily (free tier, key `TAVILY_API_KEY` in `.env`). Titles, snippets
  and URLs are untrusted and wrapped like page text.

### Latency additions

New stage `tools` (total time in tools) and count `tool_calls`. Time the user spends
answering an approval (from the end of Sahayi's question until the answer) is not counted in
`tools`, is subtracted from `total` only where it falls before the first sound, and is
logged as `approval_wait` in `logs/latency.jsonl`.

### Evals

`python -m evals.run_evals` sends each command in `evals/commands.jsonl` (24: English and
Malayalam, 4 that should use no tool) to the real model with the real prompt and tool
list, 3 times, and reports the mean accuracy with min and max. Tools are never run. These
are **text-level** evals: speech recognition accuracy is measured in Phase 9.

## Email and calendar (Phase 5)

```
voice -> LLM -> list_emails / read_email / list_events   (read, untrusted, private)
             -> send_email / create_event                (external: always asks)
                  1. prepare(args)  works out the REAL recipient / times, or raises ToolError
                  2. question (short, spoken) + details (full text, on the card) from those args
                  3. approval gate
                  4. func(**same args) -> Google API
```

- **Login:** `python -m backend.tools.google_auth` once. Client id: `secrets/google_client.json`.
  Refresh token: Windows Credential Manager (`DAS` / `google`). Access tokens: memory only.
  A missing, expired or revoked login is a ToolError that tells the user how to log in. The app
  is in Google's "Testing" mode, so the login lasts 7 days and must be repeated weekly. The login
  date is stored with the token; from day 6 Sahayi prints a warning at startup and sends a `notice`
  to the UI (`google_auth.login_notice`).
- **Approval message** has an optional `details` field (`{"type":"approval","id","text","details"}`).
  The UI shows it as plain text in a scrollable box; lines starting with the warning sign are red.
  The spoken question never reads the whole mail.
- **Private turns:** a tool with `private=True` sets `ctx.private`. The voice loop then prints
  "(reply hidden)" instead of the transcript. Latency rows never contain text.
- **Web tools after mail:** tools with `sends_out=True` (`web_search`, `read_page`) ask once
  `ctx.private` is set, so mail text cannot be leaked through a query or URL without a "yes".
- Files: `backend/tools/mail_calendar.py`, `backend/tools/google_auth.py`,
  `tests/test_mail_calendar.py` (fake Google, no network).


## Running at login (hidden backend, tray, self-healing)

```
Windows login
   |  Run key "com.das.assistant":  electron.exe "D:\das\ui" --hidden
   v
Electron main (ui/src/main/index.js)                 tray: Show/Hide, Backend status, Restart Sahayi,
   |  starts, watches, stops                          Demo, Always on top, Pop up on wake,
   v                                                  Start with Windows, Open log folder, Quit
BackendProcess (ui/src/main/backend.js)
   |  spawn  D:\das\.venv\Scripts\python.exe -m backend.main
   |         windowsHide, DAS_DEV=0, DAS_LOG_TO_FILE=1, DAS_PARENT_PIPE=1, stdin = life line
   v
Python backend (backend/main.py)  --WebSocket 127.0.0.1:8765-->  the window (hidden until clicked)
```

**Only in production:** the backend is started only when the app is built and run without `--demo`
and `--no-backend` (so not under `npm run dev`).

### Life line
Electron keeps the backend's stdin open and never writes to it. `backend/main.py`
(`watch_parent_pipe`, when `DAS_PARENT_PIPE=1`) reads it with a raw `os.read`. When it ends (Quit, or
Electron died), the backend stops like Ctrl+C, and leaves anyway after 8 s if cleanup hangs. A raw
read is required: a thread blocked in `sys.stdin.buffer.read()` crashes Python at exit.

### Exit codes (`backend/main.py`, read by `restart-policy.js`)
| Code | Meaning | Electron does |
|---|---|---|
| 0 | stopped normally | nothing |
| 3 | port 8765 taken: another Sahayi runs | state `external`: use that one, no restart |
| 4 | cannot start: `.env` / key missing (message `[DAS] Cannot start: ...`) | state `config`: tray balloon with the reason, no restart |
| other | crash | state `waiting`: restart after 2, 4, 8, 16, 30 s; after 8 quick crashes state `failed` |

### Status the UI gets (`backend:status`)
`starting`, `running` (the "[DAS] Ready" line was seen), `waiting`, `failed`, `config`, `external`,
`stopped`. The window shows the **error orb** with the message for `waiting`, `failed` and `config`
while there is no connection. When the backend is back, its own states take over.

### Logs (`logs/`, gitignored)
- `backend.log`: all backend output, with timestamps. 256 KB, 2 backups. Same privacy rules as the console.
- `supervisor.log`: Electron's notes (start, exit code, last lines of a crash). Cut at 100 KB.

### The microphone heals itself (`Microphone` in `backend/audio/record.py`)
While Sahayi waits for the wake word (`enter_idle`/`leave_idle` in `wait_for_wake_word`; no speaker is
open then):
1. no audio for 2 s: reopen once, quietly; only a second failure is a `MicError` (error orb);
2. 10 s or more between reads: the PC slept, reopen;
3. a thread asks `devices.default_input_name()` (a fresh helper process, no console window) every
   15 s; a different answer than last time means the default microphone changed: reopen.

Reopening calls `devices.refresh_portaudio()` first, because PortAudio otherwise keeps the old device
list. Repeated identical messages are printed at most once a minute. After a `MicError` the voice
loop reopens the same way. At start-up, if the mic cannot be opened (audio not ready after login),
the backend retries every 3 s.

### Windows resume
`powerMonitor` `resume` tells the page to reconnect at once (`reconnect()` in `socket.js`) and gives a
backend that had given up a fresh start.

### Commands
```
cd D:\das\ui
npm run build              build the UI (and main process) into ui\out
npm run autostart:on       start Sahayi (hidden, in the tray) when you log in to Windows
npm run autostart:status   say whether it is on, and what Windows will run
npm run autostart:off      turn it off again
npm run launch             start Sahayi now, like at login, without logging out (quit the old one first)
npm test                   the JavaScript tests (supervisor, restart policy)
```
Also: tray menu or Settings, "Start with Windows". Or Task Manager, Startup apps. Or by hand:
`Remove-ItemProperty -Path HKCU:\Software\Microsoft\Windows\CurrentVersion\Run -Name com.das.assistant`


## Block 1: router, tokens, offline voice

### One request
```
your words -> router.pick_route -> small | big
   messages = fixed system prompt + short history + date/time note + your words
   tools    = basic bundle (small) | full bundle (big)
   model    = first in the chain that has not used up its day
        small: gpt-oss-20b  -> gpt-oss-120b -> qwen3.8-27b
        big:   gpt-oss-120b -> gpt-oss-20b  -> qwen3.8-27b
small route only: hold the first reply -> router.check_first_reply
   bad (3+ tools, unknown / big-only tool, bad arguments, empty, garbled) -> big route
```
History is at most 12 messages; when full it is cut to 6 in one go, so its beginning (which
Groq's cache reuses) does not move every turn. Each request logs a `prefix` id (system prompt and
tools) and its cached tokens. Words said before a quick tool (pc, reminders, notes, system) are
dropped on the small route, so there is one confirmation.
Escalation happens only before a tool has run. Rate limits: a **daily** 429 marks the model in
`data/groq_limits.json` until Groq's retry-after; a short per-minute one is waited out, a longer
one moves on. When no model is left Sahayi says it has hit today's limit and the banner shows when
it resets.

### Logs
Each turn prints `[DAS] model: ... (route)`. The latency line and `logs/latency.jsonl` also carry
`route`, `route_reason`, `model`, `models`, `escalated`, `prompt_tokens`, `cached_tokens`,
`completion_tokens`, `stt_engine`, `tts_engine`.

### Offline voice (`backend/audio/failover.py`)
```
speech-to-text: Sarvam saaras  --fails-->  faster-whisper small (English only, CPU)
voice:          Sarvam bulbul  --fails-->  Piper: ljspeech (English) | IMaSC (Malayalam script)
```

Each offline recognition logs one line of numbers (length, loudness, language, no_speech, logprob;
never the words). `DAS_STT_DEBUG=1` keeps refused recordings in `logs/offline_stt/`.

**Who a new email goes to** is decided in code (`mail_calendar.resolve_recipient`): "me" becomes
the Gmail profile address, a name becomes the `email` saved in `secrets/contacts.json`, and an
address written by the model is refused.

**Reply language:** the per-turn note names it from the script of the user's words.

**Spoken times:** the same note gives the current time in its spoken 12-hour form. ISO times are
used only in tool arguments.

**Refused tool call:** if Groq rejects a tool call and no tool has run in this turn, the agent asks
once more; after a tool has run it never does.
Set up once: `python -m backend.audio.local_models` (into `backend/models/`, gitignored). A
network, server, key or rate error keeps Sahayi offline for 5 minutes; out of credits for 1 hour.
Offline speech that is not clearly understood is refused, never guessed; a spoken yes/no must be
clearly English. Without the models, Sarvam errors are shown as before.

### Usage (`backend/observability/usage.py`)
Audio seconds and characters per day in `data/usage.json`; the estimate uses `DAS_SARVAM_CREDITS`
and `DAS_SARVAM_CREDITS_DATE`.

Evals (`python -m evals.run_evals`) now go through the router and count escalations.


## Block 2: everyday basics

### Reminders, timers, alarms
```
tools/reminders.py --saves--> data/everyday.db <--looks once a second-- scheduler.py
                                                      | due: queue it, set due_event
voice_loop: waiting for the wake word -- due_event --> ring.py (sound + wake word + buttons)
   wake word -> alarm / timer: listen for "stop" / "snooze N" only (no LLM)
                unclear -> "Stop or snooze?" once -> still unclear -> snooze 10 minutes
                reminder: a normal request
   button    -> stop / snooze
   no answer -> missed (alarm 5 min, timer 2 min)
missed -> said once before the next request is answered, and shown as a notification
```
Status of an item: `pending -> ringing -> done`, or `missed -> told`; also `cancelled`.

### Messages added to the UI protocol
| Message | Meaning |
|---|---|
| `{"type":"alert","id","kind","text"}` | Something is ringing (`reminder`, `timer`, `alarm`) |
| `{"type":"alert_end","id"}` | It stopped; remove the buttons |
| `{"type":"missed","items":[{"id","text"}]}` | Missed and not yet told. Sent on connect and on change |
| `{"type":"alert_action","id","action"}` | UI to backend: `stop` or `snooze` |

### Other tools
| File | Tools |
|---|---|
| `tools/notes.py` | `add_note`, `list_notes`, `complete_todo`, `delete_note` (private; delete asks) |
| `tools/weather.py` | `weather`: Open-Meteo, cached 15 min; offline uses an answer under 3 h old, with its time |
| `tools/system.py` | `close_app` (polite `WM_CLOSE` only), `system_info` |
| `tools/pc.py` | `volume` also sets an exact percent (`audio/system_volume.py`, pycaw) |

`Tool.must_ask(args)` makes a call ask for a yes; `Tool.wants_lang` passes the spoken language.

## Block 2b, group A: typing, sums, reading mail aloud

### Typed requests
UI to backend: `{"type":"text","text":"...","speak":false}` (1 to 2,000 characters; `speak` must be
`true` to be spoken). The voice loop stops waiting for the wake word, shows the user caption and
runs a normal `Turn`. With `speak` false the turn is **silent**: sentences go straight to the
captions, no speech or speaker is used, and approvals are answered with the buttons only.

A short question in a silent turn ("morning or evening?") is an `approval` message with
`choices: [{"value","label"}]`; the card shows those buttons and Cancel. It ends with
`approval_resolved` (with `choice` if one was pressed). A yes/no answer, Cancel or 60 s without
an answer picks nothing, so nothing is set.
The language is Malayalam if the text has Malayalam letters, else English.

The global hotkey (`ui/src/main/hotkey.js`, default Ctrl+Alt+Space) shows the window and puts the
cursor in the text box; Esc hides Sahayi.

### Sums and conversions (`tools/calc.py`)
`calculate` walks an `ast` tree with an allow-list (never `eval`). `convert` uses fixed unit tables,
and for money open.er-api.com, cached in `data/fx_rates.json`.

### Reading mail aloud
`read_email` with `mode: "aloud"` (`Tool.wants_ctx`): `tools/mail_speech.py` cleans the mail and cuts
it into parts of about 1,500 characters, and `Turn.read_aloud` queues each part like any reply (the
wake word interrupts), then asks "continue?" with `listen_short` (no wake word). The model only
hears "Read aloud". The text is kept out of the history, the final caption, the console and the log.
`safety/otp.py`: mail that looks like it carries a security code is not read aloud, and its subject
and text never reach the model.

### Which voice
Each sentence is spoken with the voice for its own script. A sentence mostly in another script
(Hindi, Arabic...) is shown, not spoken.

## Block 2b, group B: settings, files, screen

- `tools/windows_settings.py`: `windows_setting`, `power`. "wifi on" is caught in
  `voice_loop.respond` before any model call.
- `tools/find_file.py`: a level-by-level `os.scandir` walk with a time and entry limit; hidden,
  system, linked and code folders are skipped. `recall()` lets `open_path` take a found name.
- `tools/screen.py`: pick the front window (not Sahayi's) -> blocklist -> UI Automation text ->
  OCR of that window if there is little -> security-code check.

## Block 2c: conversation mode and media

**Conversation mode.** `voice_loop.one_round` is still one request and one reply. After a request
that started with the wake word, `Assistant.conversation` is set and the next round runs
`follow_up()` instead of waiting for the wake word:

1. `why_stop_listening()`: closed, setting off, alarm due, typed request, media started, error.
2. Drop what the mic heard while Sahayi was audible (`TurnResult.sound_ended_at` + 0.1 s).
3. `audio/record.wait_for_speech`: nothing is recorded; half a second is kept. Speech must last
   0.2 s and be 3x louder than the room (`Microphone.room_level()`, measured while waiting for
   the wake word). While another program plays sound (`audio/other_audio.py`), only the wake
   word counts.
4. Record, speech-to-text, then `conversation.is_end` / `why_ignore` in code, then `respond()`.

**Media** (`tools/media.py`): `play_youtube` (Data API search, watch address built from the video
id) and `media` (Windows media controls, media keys as the fallback). A video or "play" sets
`ToolContext.end_conversation`.

## Block 3: memory and morning briefing

**Memory** (`backend/memory/`, `tools/memory_tools.py`): `store.py` keeps the text and, in a
sqlite-vec table, its search vector; `embed.py` runs multilingual-e5-small (loaded in the
background; without it search is by plain words); `sensitive.py` refuses secrets. The agent asks
`store.relevant(question)` once per turn and `build_time_note` puts the facts after the history.
Tools: `remember` (only if your words ask), `recall`, `forget` (asks).

**Briefing** (`backend/briefing/`): `daily.py` gathers in threads and words it in code;
`voice_loop.give_briefing` speaks it ("good morning", or after the first wake of the morning). The
`briefing` tool speaks it through the turn and tells the model only that it was given.
`github.py` / `github_login.py`: the token in Windows Credential Manager.

| Message | Direction | Meaning |
|---|---|---|
| `{"type":"memory","count":3}` | backend -> UI | How many memories (Settings) |
| `{"type":"memory_forget_all","confirmed":true}` | UI -> backend | "Forget everything", confirmed on screen |

## Job agent (`backend/jobs/`, voice tools in `backend/tools/jobs.py`)

```
sources.py -> filters.py -> score.py (local e5) -> tracker.py (data/jobs.db, jobs/tracker.csv)
"prepare job N" -> yes/no -> tailor.py (one Groq call) -> rules.py -> pdf.py -> jobs/<company>/
```

`resume.py` / `import_resume.py` handle `secrets/resume.json`. Nothing is sent or applied.
Without voice: `python -m backend.jobs.find`.

## Claude Code by voice (`backend/coding/`, voice tools in `backend/tools/code.py`)

```
"ask Claude Code to ..." -> tool (your words must name Claude) -> command.py: allow-listed git repo,
level, flags checked -> yes/no (edit, run) -> job.py: claude -p in the background
-> idle? -> Sahayi speaks the summary; answer and changed files in the side panel and data/code/
```

- `command.py` holds the safety rules (tools per level, deny list, environment).
- `job.py` holds the one running job: timeout, cancel, git status before and after, and a Windows
  job object so no process is left behind.
- Nothing is committed: check the changes with `git diff`.

## Proof: traces and measurements

- `backend/observability/trace.py`: called by `TurnTimer.finish()`; one trace per turn to Langfuse
  when keys are set; allow-list of fields.
- `evals/latency_report.py` (from `logs/latency.jsonl`), `evals/wer/` (speech error rate),
  `evals/run_evals.py` (tool choice).

## Block 7: dashboard and loading screen

### `dashboard` message
`backend/dashboard.py` sends it. Nothing is read while no UI is connected. A value that cannot be
read is `null` and the screen shows a dash. Counts and times only: no mail subjects, calendar
titles, reminder texts, network names, project names or tool arguments.

| Section | Contents | Read |
|---|---|---|
| `system` | CPU, RAM, battery, bytes/s up and down, Wi-Fi connected and on, Bluetooth on | 2 s awake, 5 s asleep (radios 60 s) |
| `next` | Kind and time of the next reminder or alarm | 5 s |
| `coding` | Claude Code job: idle, running (seconds) or last outcome | when it changes |
| `brain` | Model, route, cache hit, tokens of the last 24 h and the limit, "used up until", Sarvam estimate, last turn as listen / think / speak | after each turn |
| `chips` | Offline voice, conversation mode, number of memories, jobs found and applied | 2 s |
| `weather` | Place, temperature, condition, high, rain, when read | 15 min |

### `startup` message
Steps: `core`, `network`, `wake`, `speech`, `memory`, `google`, `groq`, `tools`. Status: `pending`,
`running`, `ok`, `warn`, `failed`. Essential: `core`, `wake`, `speech`, `tools`. `done` means every
essential step is ok and no other step is still waiting or running. The network, Google and Groq
checks run on their own threads; the Groq one only opens a TLS connection (no API request).
If the backend cannot start at all, the loading screen uses the app's own `backend:status`.

### UI-only things
- The `alarm` orb state is not sent by the backend: the UI shows it while an `alert` is ringing,
  unless the state is `error` or `approval`.
- Groq usage is counted in `data/groq_usage.json` (`backend/brain/groq_usage.py`), shared with
  `evals/run_evals.py` through a lock file.
- Nothing is drawn while the window is hidden or minimized.
