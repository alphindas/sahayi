# Decisions



\## Phase 1 - Voice loop (2026-12-01)



\*\*What:\*\* Wake word -> record -> speech-to-text -> LLM -> text-to-speech, in one file (das.py).



\*\*Decisions\*\*

\- Runs natively on Windows (Python 3.11), not WSL. Why: direct access to mic, speakers,

&#x20; desktop UI and PC control. WSL was tried as an option but needs extra audio setup.

\- Wake word: openWakeWord. Why: free, runs on CPU, lets me train my own "Hey DAS" model.

&#x20; Alternative: Porcupine (good, but needs an account key and limits custom words on free tier).

\- Speech-to-text: Sarvam saaras:v4 with language auto-detect. Why: strong on Malayalam and

&#x20; mixed Malayalam-English. Alternative: Whisper (weaker on Malayalam, kept as an English fallback idea).

\- LLM: Groq, openai/gpt-oss-120b, reasoning\_effort="low". Why: free tier and very fast. Low

&#x20; reasoning keeps replies quick and stops hidden "thinking" from using up the token limit.

\- Text-to-speech: Sarvam bulbul:v3, voice "shubh", replies in the language I spoke.

\- End of speech: simple loudness check (stop after 1.2 s of quiet). Known weakness: noisy rooms.

&#x20; Plan: replace with silero-vad in Phase 2.

\- Memory: last 20 messages + system prompt, in RAM only (lost on restart).


## Phase 3 - Particle UI (2026-12-01)

**What:** Electron + React + Three.js desktop app in `ui/`, with a demo mode. Built
before the Phase 2 backend restructure so the look could be judged first. No Python
code changed. The wake word stays "Hey Jarvis": training "Hey DAS" is blocked
because Colab moved to Python 3.13 and piper-phonemize has no wheel for it.

**Decisions**

- Plain JavaScript. Why: simpler to set up and explain. Alternative: TypeScript
  (catches message mistakes earlier, but more to learn and explain).
- Plain Three.js in one React component. Why: the 60 fps loop is explicit and React
  never re-renders per frame. Alternative: react-three-fiber (shorter, more hidden).
- Orb: 20,000 points moved by a vertex shader on the GPU. Each of the 8 states has a
  weight that fades towards 0 or 1, and shape and colour are the weighted mix. Why:
  smooth even if the state changes in the middle of a fade. Alternative: blend only
  "previous" and "current" state (simpler, but jumps when interrupted).
- Ring spin angle is added up in JavaScript. Why: "time x speed" in the shader makes
  the rings jump when the token rate changes.
- Colours are written to the screen as they are. Converting them again in the shader
  turned orange into yellow.
- Window: dark, frameless, 480x720, resizable, minimum 380x560. Alternative: a
  transparent floating orb (striking, but awkward on Windows).
- Closing the window hides it to the tray. "Always on top" and "Start with Windows"
  are off by default. Start with Windows runs the last built copy (`npm run build`).
- Demo mode is only on when asked for (`npm run demo`, tray or Settings) and is never
  saved. It sends the same messages as the backend, so both use one code path.
- Build tool: electron-vite. Malayalam font is bundled, so it works offline.
- Electron: contextIsolation on, nodeIntegration off, sandbox on, strict Content
  Security Policy, no browser permissions.
- Only the message format was fixed (`docs/ARCHITECTURE.md`); no backend yet.
  Alternative: a small temporary server around das.py (rewritten in Phase 2 anyway).

**Security: protecting the WebSocket**

- Risk: any website in the browser can connect to `ws://127.0.0.1:8765` and could
  send a fake "approve".
- Decision: the backend makes a random token at every startup, saves it to
  `%LOCALAPPDATA%\DAS\ws_token`, and accepts a connection only if the `Origin` header
  is allowed **and** the first message carries that token.
- **Status: the UI side is built. The backend must enforce this in Phase 2.** Nothing
  checks it yet.
- Token as first message. Why: keeps it out of URLs and logs. Alternatives: `?token=`
  in the URL (gets logged); the WebSocket subprotocol header (misuses that field).
  Browsers cannot set custom headers on a WebSocket.
- Token file in LocalAppData. Why: per-user and outside the repo, so it cannot be
  committed. `DAS_WS_TOKEN` overrides it for testing.
- The built UI is served as `app://das`, not `file://`. Why: gives an Origin that web
  pages and local HTML files cannot use.
- Added `approval_resolved` to the messages, so a spoken "yes" in the backend can
  also remove the on-screen buttons.


## Phase 2 - Backend restructure + speed (2026-12-02)

**What:** `das.py` (untouched) became the `backend/` package: streaming LLM + TTS by
sentence, barge-in, silero-vad, a latency line per turn, and the WebSocket server the
Phase 3 UI connects to. The WebSocket security rules from Phase 3 are now enforced by
the backend (this closes the "not enforced yet" status of that entry).

**Decisions**

- **Barge-in by wake word (default), by voice as an option (`DAS_BARGE_IN=voice`).**
  Why: with speakers, DAS's own voice reaches the mic. A voice-activity trigger would
  make DAS interrupt itself. The wake-word model is trained to ignore most speech and
  is far less likely to fire on DAS's voice. Voice mode is only safe with headphones.
  Alternative: echo cancellation (hard on Windows, a lot to explain).
- **silero-vad as an ONNX file, run with onnxruntime, no torch.** Why: torch is
  about 2 GB and we only need one small model. The model file is downloaded once and
  checked against a SHA-256, into `backend/models/` (not committed).
  Alternative: the `silero-vad` pip package (pulls in torch).
- **Plain threads for the voice work, asyncio only for the WebSocket server.** Why:
  the mic, speaker and `requests` calls are blocking, so threads are the simplest fit.
  WebSocket handling is naturally asyncio. They meet at one place:
  `call_soon_threadsafe`. Alternative: everything in asyncio (needs async versions of
  every library call).
- **`websockets` library, not FastAPI.** Why: we only need one WebSocket endpoint; it
  has the Origin check built in. CLAUDE.md now says so too. FastAPI can be added in Phase 4
  if HTTP endpoints are needed.
- **One REST call to Sarvam per sentence, not Sarvam's streaming TTS.** Why: simple
  and easy to cancel between sentences; each sentence is short, so the first one is
  ready quickly. Cost: more requests (counted as `tts_calls` in the latency log), and
  a small gap between sentences is possible. Alternative: the streaming WebSocket TTS
  (lower first-audio time, more code and state to manage). Re-check with real numbers
  in Phase 9.
- **Local fallbacks (faster-whisper, Piper) deferred.** Why: Sarvam has been reliable
  in tests, and the fallbacks need big downloads. Without them, a Sarvam outage shows
  an error state and DAS stays quiet. To do before Phase 9.
- **History keeps only what was spoken, plus "…".** After a barge-in the model must
  not think it said things the user never heard. A barge-in before any audio stores
  just "…".
- **Reasoning never leaves the LLM class.** Only `delta.content` is spoken, shown or
  stored. Reasoning pieces are counted for the token rate only.
- **Date in the system prompt, rebuilt every turn (fix).** The model said Joe Biden is
  the current US president and insisted when corrected. It now gets today's date, is
  told its knowledge is old, to say "I can't check live information yet" for anything
  that may have changed, and to accept corrections. Real web search comes in Phase 4.
- **Latency stages** are defined in `docs/ARCHITECTURE.md`. `total` is "you stopped
  talking" to "first sound", because that is the wait the user feels.

**Choices made without asking (small, easy to change)**

- The port is bound with `SO_EXCLUSIVEADDRUSE` before the token is written, so a busy
  port never overwrites the token of a running DAS.
- After a failed turn the orb stays in the error state for 2 seconds.
- The "waking" state is shown for 0.3 s (the mic keeps buffering, nothing is lost).
- Threads that are stuck in a web request get 2 s to stop; after that DAS carries on
  and throws their result away.
- Spoken "yes" for approvals is not built; only the buttons (and the DAS_DEV test
  phrase). It arrives with the tools in Phase 4.

**Wake-word bug fix (2026-12-02)**

- Symptom: "Hey Jarvis" needed 2-3 tries with `backend.main`, but worked first time with das.py.
- Checked and ruled out, with measurements: frames are 1280 int16 mono samples at 16 kHz, as
  in das.py; none dropped (no overflow flags, no queue backlog, even with the UI animating);
  in order and real time; `reset()` called once per wait. Recording the room with a
  das.py-style stream and the backend Microphone at the same time gives identical samples.
  Offline, both paths give identical scores (now a test: `tests/test_wake.py`).
- Suspected next: the backend kept a speaker stream open all the time (das.py never has it
  open while listening for the wake word). Tested with a real voice A/B
  (6 tries each): das.py style 0/6, mic + open speaker 0/6, mic without speaker 1/6, with
  peaks of 0.25-0.5 in all three. So the speaker stream was **not** the cause.
- **Real cause:** Alphin's "Hey Jarvis" scores 0.25-0.5 with the stock `hey_jarvis` model,
  just under the 0.5 threshold, in every setup. The earlier first-try wakes with das.py were
  luck near the edge, not a difference in code.
- **Fix:** `DAS_WAKE_THRESHOLD=0.3` in `.env`. It now wakes reliably. Risk: more false
  wakes; watch for them. Alternative: keep 0.5 and train a model on his voice (below).
- Kept anyway: the speaker is opened for each reply and closed before DAS sleeps. It
  matches das.py, costs about 0.25-0.4 s to open (measured) hidden behind the LLM's thinking, and means nothing is
  playing while DAS listens.
- Kept: `DAS_WAKE_DEBUG=1` prints the peak wake score once per second when above 0.1, and
  `tests/test_wake.py` checks the backend gives exactly das.py's scores for the same audio.

**Follow-ups**

- Custom verifier trained on Alphin's voice (openWakeWord's `custom_verifier_models`), so
  the threshold can go back up without missed wakes. Or the custom "hey_das" model, once
  training works again.
- Local fallbacks for STT and TTS (faster-whisper, Piper), before Phase 9.


## Phase 4 - Tools + safety (2026-12-02)

**What:** DAS can now do things. The LLM calls tools (streaming, in `backend/brain/agent.py`);
tools are plain Python functions with a JSON schema and a risk level, listed in one place
(`backend/tools/registry.py`). PC tools, web tools, spoken + on-screen approvals, the
injection guard, the `tool` orb state, and tool-choice evals. Details: `docs/ARCHITECTURE.md`
("Tools and safety").

**The most important point: how DAS is protected from prompt injection**

- **Regex detection is only an early warning.** `guard.find_injection` looks for known
  phrases ("ignore previous instructions", fake SYSTEM lines, ...). Attackers can rephrase,
  translate or hide text, so a miss proves nothing and it must never be relied on.
- **The real protection** is structural and does not depend on recognising any wording:
  1. text from the web, search results and the clipboard is wrapped as DATA and sets the
     turn's **untrusted flag**;
  2. once the flag is set, **every action tool needs approval** (spoken or button) in that
     turn, and **external** tools (send, delete, buy, post) always need it, flag or not;
  3. the approval question says exactly what will happen, and only a clear yes counts.
  So even if a page fully convinces the model to "open the calculator" or "send my files",
  the user hears the question first.
- Known gaps, not fixed in this phase: (a) a read tool is never asked about, so a page could
  make the model `read_page` an attacker's URL with conversation text in the address
  (data leaves through the request; nothing sensitive is in the context yet, but mail and
  memory later will be); (b) the model's spoken summary of a bad page becomes history, and
  history is not marked untrusted; (c) a tool call that happens before the untrusted text
  is read in the same round is not covered. Candidates for a later phase: ask before
  `read_page` to a host that is not in the user's words or the search results once the
  flag is set.

**Decisions**

- **MCP: later, not now.** DAS is one program and is the only user of its tools. Plain
  functions are faster (no extra process or protocol), easier to test and to explain.
  MCP pays off if the tools must be shared with other programs (Claude Code or Desktop) or
  when reusing ready-made servers (GitHub, Gmail). Each tool module has the same shape
  (name, schema, function), so wrapping one as an MCP server later is a small step.
  Revisit in Phase 7 or 8.
- **Web search: Tavily free tier** (1,000 searches a month, no card, made for AI agents).
  Results come back to our code, so the guard can wrap them. Alternatives: DuckDuckGo via
  an unofficial library (no key, but can break or be rate-limited and is a grey area);
  Groq's built-in browser search (free for now, but Groq feeds results straight into the
  model, so the guard never sees them); Brave (since Feb 2026 a $5 monthly credit that
  needs a card and has no spending cap). Pages are read locally with `requests` +
  `trafilatura`. Limit to remember: 1,000 searches a month; a missing or used-up key is a
  tool error and DAS says it can't check live information.
- **Three risk levels** (`read`, `local`, `external`) instead of "every action asks".
  Why: "volume up" and "open Notepad" asking every time would be unusable by voice.
  The untrusted flag is what keeps `local` actions safe. Alternative: strict two levels
  (safest, many "yes" answers).
- **The untrusted flag lasts for one turn and then resets.** Tool results are not kept in
  history, only what DAS said. Known gap (b) above.
- **Spoken approvals: DAS finishes speaking, says the question, closes the speaker, flushes
  the mic, then listens.** Why: with speakers, DAS's own voice ("...yes please...") or what
  was said while it talked could be heard as an answer. Barge-in is off during the question.
  Unclear or silence: asked again **once**, then no. Words: yes/yeah/yep/okay/haan/sheri/
  shari/ശരി/athe/അതെ and no/nope/cancel/stop/venda/വേണ്ട/illa/ഇല്ല (plus "not", "never",
  "nah"). Answers longer than 4 words, or a mix of yes and no ("yes no", "not okay"), are
  unclear. Questions are in English for now; Malayalam answers are understood.
- **The 4-tool-call limit** ends with one more model round without tools, told to say that
  it stopped and why, so the message comes in the user's language.
- **`open_path`:** inside the user folder, `D:\das` and `DAS_ALLOWED_FOLDERS` (additive).
  Real path after `..`/symlink/junction resolution. A long list of program and script
  extensions is refused, including the requested ones plus `.url .pif .application .msp
  .dll .sys .gadget` (added by me: Windows runs or installs those too). `.lnk` shortcuts are
  refused outright (simpler and safer than following them). Opened with `os.startfile`, never
  a shell string.
- **`open_app`** is an allow-list of six apps (Notepad, Calculator, File Explorer, Chrome,
  VS Code, Settings); the model picks a name, never a path. **`open_site`** is a fixed table
  of five sites; the model picks a name, never an address.
- **`read_page`** cannot reach our own network: the host name is resolved, every address
  must be public, redirects are followed by hand and re-checked at every hop, and the real
  connection peer is checked as well. Remaining gap: a DNS answer that changes between our
  check and the connection (rebinding); the peer check after connecting covers the common
  case when urllib3 exposes the socket.
- **Search results are untrusted too** (titles, snippets, URLs): wrapped by the guard and
  they set the flag.
- **Volume** uses Windows media keys (no extra package): about 2% per step, 5 steps by
  default. "Set to 40%" would need `pycaw`; left out. **Screenshot** is saved to
  `Pictures\DAS` and the path is read back; the LLM cannot see images.
- **Evals** (`evals/run_evals.py`): 24 commands (the 20 planned, 3 of them `open_site`, plus 4 chit-chat ones that
  must use no tool; about half in Malayalam), run 3 times each, mean accuracy with min and max. Text-level only: tools are not run and speech
  recognition is not involved (Malayalam STT accuracy is Phase 9). Result on 2026-12-02: **mean 100%
  (min 100%, max 100%)** over 3 runs of 24 commands (`evals/results-2026-12-02.json`). Read this
  with care: the commands are clear one-step requests, so a perfect score shows the tool
  descriptions work, not that DAS handles ambiguous or multi-step requests. Phase 9
  expands the set to 50+ with harder cases.

**Choices made without asking (small, easy to change)**

- The tool timeout is the timeout of each tool's own network call (15 s at most); there is
  no separate watchdog thread.
- A guard hit is shown by adding "(possible prompt injection)" to the `tool_call` name in the
  side panel, instead of a new message type (the UI needed no change).
- In the approval state the orb's mic and speech levels are both sent.
- The DAS_DEV "test approval" phrase now runs a hidden fake external tool through the real
  path, so it tests the spoken answers as well as the buttons.


**Phase 4 test-run fixes (2026-12-02)**

Four problems found while testing Phase 4 by voice.

1. **Spoken answers were often "unclear" on the first try.**
   - *Measured cause:* after DAS's last sound there were about 150-180 ms of silence inside
     Sarvam's clip, then `close()` on the speaker took about 245 ms, then my own 250 ms
     pause, and after that everything in the mic queue was thrown away. That is about
     650 ms in which a quick "Yes." was deleted. On the second try you wait for
     "Please say yes or no.", so you answer later and it worked. (This also explains
     "test approval" failing twice: a long question invites an immediate answer.)
   - *Also fixed:* the VAD rules for a command (0.2 s of speech needed, a 0.1 s dip resets
     it) can miss a short "no" or a two-syllable "sheri". Answers now use 0.1 s, 0.3 s and stop
     after 0.8 s of quiet.
   - *Fix:* the question's trailing silence is cut; there is no pause and no flush-all any
     more. Only audio captured **while DAS's voice was audible** (plus 0.1 s of echo) is
     dropped (`Microphone.keep_recent`); an answer that started after that is kept. The
     rule "ignore anything heard while DAS is still talking" still holds; the speaker is
     still closed before listening.
   - *Diagnostics:* every try prints one line: what STT heard (exact text), its language code,
     what `parse_answer` returned and why, how much audio was dropped and kept, and the VAD
     peak. If a try still fails, that line shows whether it was silence, a misspelling or a
     misunderstanding.
   - *Spellings:* the word lists now include Malayalam spellings of English words (യെസ്,
     ഓക്കേ, ഒക്കെ, നോ, കാൻസൽ), more Malayalam forms (ശെരി, വേണ്ടാ, ഹാ) and Devanagari
     (हाँ, हां, नहीं), because Sarvam picks the script from the language it detects. I could
     not record real clips here, so these are likely spellings, not observed ones: add what the
     log lines show. Not a cause I could prove from this PC: whether Sarvam mishears very short
     clips; the log line will show it.
   - Correction to an earlier note: opening the speaker takes 230-400 ms here, not 50 ms.
     It still overlaps with the LLM's thinking at the start of a turn, but the second
     approval prompt ("Please say yes or no.") now starts about a quarter of a second later.
2. **A plain URL in the clipboard was flagged as "tool-name".** The gist URL's file name
   contained a tool name (for example `read_page`), and `\b` treats "." and "/" as word
   edges. Web addresses are now removed before the patterns run (only "send ... to
   <address>" still sees them). Orders written next to a URL are still caught. The warning
   text no longer tells the model to refuse: it may still use the text as information
   (for example a URL you asked it to read), and the page it reads is wrapped and checked on its
   own. The system prompt says the same.
3. **Negative and inflated latency with approvals.**
   - `llm_first_token` was measured to the first *word*, which in a "read the clipboard and
     open Notepad" turn arrives only after the tool and your answer. It now stops at the
     first thing the model sends in its **first request** (a word or the start of a tool
     call).
   - `total` subtracted the whole approval time. When the first sound was the question
     itself, that made it negative. Now only the time the **user** spent answering (from
     the end of DAS's question until the answer) is recorded, and only the part before the
     first sound is subtracted. Result is never below zero.
   - `tts_first_audio` is timed from the first speech request of the turn, including the
     approval question (it went negative when the first request came after the question).
4. **The warning names its source.** It says "the web page text below" or "the clipboard text
   below" and to say it came from there. The console line and the side-panel entry name the source
   too ("possible prompt injection in the web page"). The model had mixed them up.

Tests: `tests/test_phase4_fixes.py` (real-looking STT spellings, the dropped-answer
timeline, the gist URL, source names, and latency with approvals).

## Phase 5 - Email + calendar (2026-12-02)

**What:** DAS can check Gmail, read a mail, send an email, look at the calendar and create an
event. Tools are in `backend/tools/mail_calendar.py`; the Google login is in
`backend/tools/google_auth.py`. Reading is a `read` tool. Sending and creating are `external`:
they always ask first (spoken question + on-screen card).

**Decisions (Alphin's, D1-D10)**

- **D1 Consent screen stays in "Testing" (changed from "In production").** Alphin first chose
  "In production", but publishing needs a verified domain for the home page / privacy-policy
  links, and there is none. Cost: **the refresh token ends after 7 days, so re-run
  `python -m backend.tools.google_auth` weekly.** DAS says so when the login has expired.
  Possible later fix: a GitHub Pages site verified in Google Search Console, then publish.
  Only the listed test user (Alphin's own account) can log in, which is fine for a personal app.
- **D2 Scopes: `gmail.readonly` + `gmail.send` (+ `calendar.events`).** The smallest set that
  does the job. No delete, no archive, no label changes. Alternative: `gmail.modify`.
- **D3 Drafts are on screen only.** DAS writes the text, shows it on the approval card, and sends
  only after "yes". Nothing is saved to Gmail Drafts (that would also change something outside
  the PC). Alternative: `gmail.compose`.
- **D4 Refresh token in Windows Credential Manager** (`keyring`, name `DAS` / `google`),
  encrypted with the Windows login. A token file would be a plain-text key to the mailbox.
  Only the refresh token and the scope list are stored (Credential Manager has a size limit).
- **D5 Contacts: `secrets/contacts.json`** (gitignored), `{"priya": "priya@example.com"}`.
  Replies use the address in the original mail. Alternative: Google Contacts (one more scope).
- **D6 Short spoken question, full text on the card.** The question says the exact address, the
  subject and the word count. The card shows the whole mail.
- **D7 Personal events only, no guests.** Google emails guests, so inviting people is a
  "send" in disguise. **Follow-up:** attendees, still behind approval, with every address listed.
- **D8 Official Google libraries** (`google-api-python-client`, `google-auth-oauthlib`): they
  handle token refresh correctly.
- **D9 Primary calendar only.**
- **D10 Timezone from Windows (`tzlocal`), override with `DAS_TIMEZONE` in `.env`.** The system
  prompt now also has the current time and timezone ("in two hours" needs it).

**Privacy trade-off (known and accepted):** to summarise a mail, its text is sent to **Groq**
(the LLM provider), as any text DAS reasons about is. The LLM is remote because the GPU has
4 GB. Anything in your mailbox that you ask DAS to read can therefore leave this PC. Alternative:
a local model, too weak for this on 4 GB.

**Nothing private in logs or on the console.** `logs/latency.jsonl` holds only timings and
counts (unchanged). Tools are marked `private`; when one runs, the voice loop prints
"(reply hidden)" instead of the spoken text, and the `[You]` line is hidden too. Google errors
become a short message with an HTTP status (never a subject, address or query). The approval
question and card go to the UI only.

**Safety design**

- Mail and calendar text is untrusted (anyone can mail or invite you): wrapped as DATA, guard
  warning, and the turn's untrusted flag, as for web pages.
- **The recipient is never decided by the model when replying.** `prepare` reads the original
  mail and takes the address from it (the `Reply-To` header if present, like a mail program,
  else `From`). If `Reply-To` differs from `From`, the spoken question and the card both say
  so, with both addresses. For a new mail, `to` is an address or a contact name (changed 2026-12-03: never an address, see
  "Fixes from the Block 1 voice test"); either way
  the question shows the exact address.
- What you approve is what runs: a new `prepare` step turns the model's arguments into final
  ones *before* the question; the question, the card and the action all use them.
- **Closed a Phase 4 gap:** once a mail or calendar tool has run in a turn, web tools
  (`web_search`, `read_page`) ask first. Otherwise an injected email could make the model
  leak mail text through a search query or a page address.
- Recipients with newlines (header injection) and subjects with newlines are refused. One
  recipient per mail; no Cc/Bcc.

**Not done:** attendees (D7), attachments (listed by name, never opened), forward/delete/archive,
mail Gmail returns as HTML-only is shown as crude text.

**Evals and rate limits.** The first Phase 5 eval runs hit Groq's rate limit and counted those
failures as wrong answers (a fake 78%, then 0%), and one run overwrote the Phase 4 results file.
`evals/run_evals.py` now: waits and retries on a rate limit (using the `retry-after` header when
Groq sends one, never longer than 90 s per wait); pauses 1 s between calls; counts calls that stay
rate limited as **not measured**, never as misses; stops early if 3 calls in a row are not
measured (quota used up); prints **INVALID RUN** and saves nothing if more than 20% of the calls
are not measured; and saves to a new `results-<date>-<time>.json` that never replaces a file.
Alternative considered: a fixed long sleep between calls. It makes every run slow even when
there is no problem. The numbers for the 10 new commands are still to be measured
(`python -m evals.run_evals --runs 1`, after the quota resets).

**Day-6 login warning.** Because of D1 (Testing mode), the login date is stored next to the
refresh token. From day 6, DAS prints a warning at startup and the UI shows an amber banner
(a new `notice` message, asked again every time the UI connects, so it disappears after a fresh
login). Day 7 or later says the login has probably ended. Logins stored before this change have
no date and get no warning until the next login. The check never raises: a keyring problem must
not stop DAS from starting. Alternative: only warn when a mail tool fails (too late, mid-request).

**Friendly error captions.** Raw API errors can contain organisation ids, limits and request ids,
so the UI never shows them. `backend/errors.py` maps an error to one sentence: a rate limit (HTTP
429) says "I've hit today's usage limit, try again later."; a rejected key, no internet and
everything else have their own short sentences. The full error still goes to the console (for a
mail or calendar turn, only its type, to keep private text out). Alternative: show the first
line of the error. It is useful, but it leaks account details onto a screen that may be shared.

**Model: hit Groq's daily token limit on `gpt-oss-120b`; switched to `gpt-oss-20b`** for testing,
with `DAS_LLM_MODEL=openai/gpt-oss-20b` in `.env` (no code change). The 20B model is weaker at
choosing tools and at Malayalam, so eval numbers from it are not comparable with 120B numbers:
note the model name in the results file (it is saved there). The tool list is also longer now
(mail and calendar), which uses more tokens on every request.
**Follow-up (Phase 9): `brain/router.py`** to send simple requests to the small model and only
use the big one when needed. That is also the real fix for the daily limit.

## WhatsApp drafts (2026-12-02, between Phase 5 and Phase 8)

**New build order: WhatsApp -> 8 -> 9 -> 7 -> 6.** Phase 7 (coding help) and Phase 6 (job agent)
are postponed until after memory/briefing and the proof phase (evals, numbers, demo), because
the proof phase needs a finished, measurable assistant and neither of those two is needed for
it. `CLAUDE.md` is updated to match.

**What:** `open_site` can open WhatsApp Web (`whatsapp`; Malayalam name വാട്സ്ആപ്പ്). A new tool
`whatsapp_draft(contact, text)` (risk `local`) opens WhatsApp Web's chat link
`https://web.whatsapp.com/send?phone=<number>&text=<text>`, so the chat opens with the message
typed in. **DAS never sends: Alphin presses Send.** (First version used the desktop app and
`wa.me`; see "Change" below.) Files: `backend/tools/whatsapp.py`, `backend/tools/contacts.py`.

**Rules**

- **The phone number comes only from `secrets/contacts.json`.** The model passes a contact
  *name*; a number in the arguments is refused, and an extra `phone` argument is rejected by the
  schema. A web page or an email cannot supply a number, because nothing but the file is read.
  The number is looked up in `prepare`, before any question, so the question shows the exact number.
- **Approval:** the existing rule. It is `local`, so it asks only when untrusted text (a web page,
  the clipboard, an email) was read earlier in the same turn; the question then names the contact
  and the number, and the card shows the whole text. Otherwise it just opens the draft: nothing
  leaves the PC until Alphin presses Send in WhatsApp.
- The message is URL-encoded, so the text cannot change the address (tested with `&phone=` and `#`).
- Marked `private`: the message and contact stay off the console, like mail.
- `contacts.json` changed shape, **backward compatible**: an entry is the old plain email string,
  or `{"email": "...", "phone": "+91..."}`. Phone numbers must be international format; others are
  ignored. Email and WhatsApp share one loader.

**Why there is no full WhatsApp automation (reading chats, sending by itself)**

- There is **no official API for personal accounts**. The WhatsApp Business / Cloud API is for
  registered businesses with their own number and approved message templates, not for someone's
  own chats.
- The ways to automate a personal account (reverse-engineered libraries, WhatsApp Web scraping,
  UI-clicking bots) **break WhatsApp's terms of service and risk a permanent ban** of the number
  Alphin uses every day. They also break whenever WhatsApp changes, and a bot that reads chats
  would be reading untrusted text with the power to send, which is the worst case for prompt
  injection.
- A draft opened by an official link keeps a human in the loop for every message, which also fits
  the rule that DAS asks before anything leaves the PC.

**Privacy note:** opening the link makes the browser request `web.whatsapp.com` with the message
in the address, so WhatsApp (Meta) sees the draft text and the number when the link opens, as it
would when anyone opens such a link.

**Not done:** reading WhatsApp messages (not possible officially), groups, sending to a number
that is not in `contacts.json`, attachments. Evals: 3 new commands (ids 35-37); not yet measured
(see the rate-limit note above).

**Change: WhatsApp Web only, no desktop app (2026-12-02).**

- *Why:* on Alphin's PC the desktop app's `whatsapp:` link does nothing, but Windows still reports
  the launch as accepted, so DAS said "opened WhatsApp" when nothing happened. A protocol launch
  has no way to tell us whether the app really started, so it cannot be made reliable.
- **WhatsApp is removed from the `open_app` allow-list** (back to six apps). "Open WhatsApp" now
  uses `open_site` with `https://web.whatsapp.com`.
- **`whatsapp_draft` uses `https://web.whatsapp.com/send?phone=<digits>&text=<url-encoded>`**
  instead of `wa.me`. `wa.me` first shows a page that pops up "open the desktop app?"; the Web
  link opens the chat directly in the browser. The rules are unchanged: the number comes only from
  `secrets/contacts.json`, the text is URL-encoded (it cannot add a parameter or change the address),
  nothing is ever sent, Alphin presses Send, and it asks first only if untrusted text was read.
  Alphin must be logged in to WhatsApp Web (QR code) once; if not, WhatsApp Web shows the login
  page and keeps the draft link, which is why the result says "opened WhatsApp Web", not "sent".
- **DAS never says something opened unless the launch call succeeded.** `launch_in_browser`
  (in `pc.py`, shared by `open_site` and `whatsapp_draft`) checks what `webbrowser.open` returns:
  `False` becomes a tool error, "Could not start the browser. Nothing was opened.". The system
  prompt also says: never say something was opened, sent or done unless the tool result says so,
  and tell the user when a result starts with "Error". Limit: when Windows accepts the request the
  call returns `True`; DAS cannot see whether the page then loaded. A browser launch is far more
  reliable than an app protocol, but this check is "the launch was accepted", not proof.
- Evals: #37 now expects `open_site` (was `open_app`), and #38 ("Open WhatsApp") was added.
- Alternative kept for later: the desktop app, once there is a launch that can be verified (for
  example starting the app's real `.exe` and checking the process exists).


## Start at login: hidden backend, tray, self-healing (2026-12-02)

**What:** DAS starts when Alphin logs in to Windows, with no terminal. The Electron app starts the
Python backend itself as a hidden child process, restarts it if it crashes, stops it on Quit,
shows the error orb when it is down, and sits in the tray (Sleeping) until the tray icon is
clicked. The microphone now recovers by itself after sleep and when the default mic changes.
Details: `docs/ARCHITECTURE.md` ("Running at login"). Files: `ui/src/main/backend.js`,
`ui/src/main/restart-policy.js`, `ui/src/main/index.js`, `backend/main.py`,
`backend/audio/record.py`, `backend/audio/devices.py`, `backend/observability/console_log.py`.

**Decisions**

- **Electron owns the backend** (it runs `D:\das\.venv\Scripts\python.exe -m backend.main` with no
  console window, `DAS_DEV=0`). Alternatives: Task Scheduler or a startup shortcut for Python
  (two things to start, nothing to show the error orb or a Quit item), a Windows service (cannot
  use the microphone in the user session). One app that starts at login keeps the tray, the status
  and Quit in one place. It only does this in a production run: not `npm run dev`, not `--demo`.
- **A life line instead of pid files.** Electron keeps the child's stdin open and never writes to it.
  When the pipe closes (Quit, or Electron crashed or was killed) the backend sees end-of-input and
  shuts down cleanly. So a DAS can never be left running unseen holding the microphone and the port.
  Quit closes the pipe first (the backend removes its token file), then force-kills with
  `taskkill /T /F` after 5 s.
- **Exit codes are a contract** (`backend/main.py`): `3` = the port is taken, another DAS is
  running: the UI simply uses that one and nothing is restarted; `4` = cannot start (`.env` or an
  API key missing): the tray shows the reason and nothing is restarted, because restarting cannot
  fix a missing file; anything else = crash.
- **Restart policy** (`restart-policy.js`): pauses of 2, 4, 8, 16, then 30 s, so about four tries in
  the first minute. After 8 quick crashes in a row it stops and waits for "Restart DAS" in the tray
  (and tries once more after the PC wakes up). A backend that ran for a minute counts as healthy and
  resets the count. Alternative: restart forever every 30 s (hides a broken install).
- **Start with Windows is not turned on silently.** It is the existing login item, now started with
  `--hidden` (tray only, no window). Alphin turns it on with `npm run autostart:on` (or the Settings /
  tray toggle) and off with `npm run autostart:off`. It runs `electron.exe` with the `ui` folder; there
  is **no installer yet** (electron-builder would add a large dependency and code signing questions),
  so the project must stay at `D:\das` with its `.venv`. Follow-up if wanted: package an installer.
- **The window opens from the tray icon.** "Pop up when DAS wakes" is a saved setting, **off by
  default**; it uses `showInactive` (no focus steal) and hides the window again when DAS sleeps,
  unless Alphin opened it himself.
- **Logs:** with `DAS_LOG_TO_FILE=1` (set by Electron) everything the backend prints goes to
  `logs/backend.log`, which rotates at 256 KB and keeps 2 older files (under 1 MB in total). It is
  exactly what would have gone to the console, so the same privacy rules hold (no mail, calendar or
  WhatsApp text; private turns print "(reply hidden)"). Electron keeps only the last 30 lines in
  memory to explain a crash, and writes start/exit lines (plus the last lines of a crash) to
  `logs/supervisor.log`.
- **Microphone recovery** (`Microphone` in `record.py`), only while DAS waits for the wake word, when
  no speaker is open: (1) a stream that delivers nothing is reopened once, quietly, before any error;
  (2) a gap of 10 s or more between reads means the laptop was asleep: reopen; (3) a check every 15 s
  asks a fresh helper process which microphone is the default now, and reopens the stream when that
  changed (headphones plugged in or out). A helper process is needed because PortAudio makes its
  device list once and never updates it; reopening also rebuilds that list. If the microphone is not
  ready right after login, the backend retries every 3 s instead of crashing. The UI reconnects at
  once when Windows resumes (`powerMonitor`); the tray has **Restart DAS** as the manual fallback.
- **Only one DAS:** the existing exclusive port bind (the backend) plus Electron's single-instance
  lock. A second launch just shows the first window, and Windows starting DAS at login does not pop
  up a window that is already running.

**Found by running the real thing:** the first version read the life line with
`sys.stdin.buffer.read()` in a thread. When the backend then exited with code 3 (port taken), Python
died with a fatal error at shutdown (the thread held the reader's lock), so Electron saw a crash and
would have restarted a backend that can never start. Fixed with a raw `os.read`, and a regression
test (`test_exiting_with_a_code_while_the_life_line_is_open_keeps_the_exit_code`).

**Not verified on the real PC (cannot be done here):** the tray menu and balloon, the real login at
Windows start, a real sleep/resume, plugging headphones in, and the pop-up on wake. Those are
covered by unit tests with fakes only (supervisor with a fake Python, microphone with a fake sound
card). A DAS was already running during development, so a full second backend was not started;
the supervisor was checked against the real `python.exe` on the "port taken" path (exit code 3).

### Fix: login entry quoted the app path twice (2026-12-02)

**Found by a real restart:** Windows showed "Unable to find Electron app at C:\WINDOWS\System32\"D:\das\ui"".
The Run value was `"...\electron.exe" "\"D:\das\ui\"" --hidden`. Our code wrapped the folder in quotes and
Electron's `setLoginItemSettings` quoted it again, so the path reached Electron with literal quote marks
and was resolved against System32 (the working directory at login).

**Fix:** `ui/src/main/login-item.js` builds the entry from plain, absolute values with no quote marks of
our own; Electron adds the quotes. The supervisor's `projectDir`, Python path and log path are made
absolute too (nothing depends on the working directory). Tests (`ui/tests/login-item.test.mjs`) check the
exact registered command line, including a path with a space, and that the double-quote form is caught.
`npm run autostart:status` now reads the real Run value from the registry, prints it, and reports
PROBLEM if it contains `\"`. Unit tests could not catch this before because they never looked at what
Electron writes; the registry check does.


## Final build, Block 1 - Make it last (2026-12-03)

The GitHub repository is now https://github.com/alphindas/delulu (the folder stays `D:\das`).

**What:** a model router with fallback, fewer tokens per turn, a Sarvam credit estimate, and an
offline voice (faster-whisper + Piper) that takes over when Sarvam fails. Details:
`docs/ARCHITECTURE.md` ("Block 1").

**Decisions (Alphin's)**

- **Router: word rules, then escalate.** `openai/gpt-oss-20b` for chit-chat and simple commands,
  `openai/gpt-oss-120b` for mail, calendar, WhatsApp, several steps and long requests. If the small
  model's first reply asks for 3+ tools, an unknown or big-only tool, has bad arguments, or is empty
  or garbled, it is thrown away and the big model is asked. **Only before any tool has run.**
  Alternative: ask a model to classify each request (more delay and quota).
- **Two fixed tool bundles** (basic, full), byte-identical each turn so Groq's prompt cache hits.
  The basic one has `ask_bigger_model`. Alternative: pick tools per request (cache rarely hits).
- **Fallback chains:** small: 20b -> 120b -> `qwen/qwen3.8-27b`. Big: 120b -> 20b -> Qwen.
  The first choice was `llama-3.3-70b-versatile` in the middle, but **it is not available on
  Alphin's Groq account** (404 `model_not_found`). **Qwen goes last because its Malayalam is weak**
  (garbled jokes and a stray Chinese word in a quick test). No `llama-3.1-8b-instant`.
- **Qwen's thinking is never spoken, shown or stored:** `reasoning_format="hidden"`, plus a filter
  that removes `<think>...</think>` from the stream of every model.
- **Sarvam credits are an estimate** from the balance and date in `.env` and counted use (Rs 30 per
  hour of audio, Rs 30 per 10,000 characters). Warning below 20%; near zero, or on Sarvam's
  out-of-credits error (402 or `insufficient_quota_error`), the offline voice takes over and DAS
  says so once.
- **Offline speech-to-text is English only.** Audio that is probably not English, or comes out empty
  or garbled, is refused: DAS says once "In offline mode I understand English only" and never guesses.

**Offline voices: what was found, and their licences**

| Model | Source | Licence |
|---|---|---|
| faster-whisper `small` (speech-to-text) | Hugging Face `Systran/faster-whisper-small`, pinned commit | MIT |
| English voice `en_US-ljspeech-medium` | Hugging Face `rhasspy/piper-voices` v1.0.0 | Model card: dataset (LJ Speech) is **public domain**, voice trained from scratch |
| Malayalam voice `ml-multi-low` (IMaSC, 8 speakers, 16 kHz) | thennal.net/projects/malayalam_tts | Author's page: model released under **Apache 2.0**. Training data (IMaSC): **CC BY-SA 4.0**. Neither is non-commercial. Two things are unclear, see below |

- **English voice changed from `en_US-lessac-medium` to `en_US-ljspeech-medium`.** Why: lessac's
  dataset is under a "Research Licence Agreement" that allows research only and excludes commercial
  use. The lessac files were deleted from `backend/models/`. `hfc_female` and `ryan` were also
  rejected (non-commercial, finetuned from lessac).
- **Malayalam voice licence, plainly:** not non-commercial. Credit is due to the IMaSC authors
  (Gopinath, Thennal, Nair, Swaraj, Sachin, 2022). Unclear: (1) the MODEL_CARD inside the download
  states no licence, so Apache 2.0 rests on the project web page alone; (2) the page does not say
  which base model the voice was trained from (if it was finetuned from lessac, as many Piper
  voices are, the research-only terms might matter), and whether CC BY-SA's share-alike reaches a
  model trained on the data is not settled. Ask the author before using it commercially.
- A Malayalam voice **does exist**. Chosen: the IMaSC one (what CLAUDE.md names). Also found, not
  used: `ml_IN-meera-medium` and `ml_IN-arjun-medium` in `rhasspy/piper-voices` (22 kHz, trained on
  an Indic TTS corpus, dataset licence "see URL"). If a voice file is missing, DAS says "I can't
  speak Malayalam offline" once and shows the text.
- Every downloaded file is checked against a pinned SHA-256. Only the two expected files are taken
  out of the Malayalam archive.
- **GPL-3.0:** `piper-tts` is GPL-3.0-or-later. Using it for yourself is fine. If DAS is ever
  *distributed* with it (an installer, a bundle), the whole combined program must be offered under
  GPL terms. Ways out then: run Piper as a separate program, or use another offline voice.
- `faster-whisper==1.2.1` and `piper-tts==1.8.0` are pinned.

**Measured on this laptop (i5-12450H, on battery), 2026-12-03**

- **Offline speech-to-text takes about 10-11 s per command** (10.4-11.7 s once loaded; the first one
  17-20 s including loading), on battery. Not measured on mains power. The plan had guessed 1-2 s;
  that was wrong. One pass of the `small` encoder costs about 10 s whatever the thread count or
  window length. The encoder is run once and used for both language detection and words (running it
  twice took 20 s). Alternatives not taken: the `base` model (faster, less accurate), or the GPU
  (needs CUDA libraries). So offline mode is usable but slow.
- Offline voice: the first sentence takes about 6 s (English) or 8 s (Malayalam) to load and speak,
  later ones 0.4-1.5 s.
- **Offline, a spoken yes/no is strictly English-only.** It counts only if Whisper is at least 80%
  sure the audio is English. Why: a Malayalam "venda" (no) forced into English came out as "Bye
  now.", so it could as easily invent "Okay" and approve a send. Anything else is "unclear": DAS asks
  once more, then it is a no; the on-screen buttons work. So **Malayalam yes/no does not work
  offline**, and a heavily accented English "yes" may need the button.
- These tests used the Piper voices as test audio, **not a person's voice**.
- Prompt cache: the second small-model turn had 1,024 of 1,233 prompt tokens cached.
- **A real "Do I have any new emails?" turn (2026-12-03):** 2 requests, 4,543 prompt tokens (3,584
  cached) + 102 completion = **4,645 in total, about 1,060 not cached**. The cache was warm; with a
  cold one more of it counts.

  | Part | Tokens per request | In the turn |
  |---|---|---|
  | Tool schemas (15; by size: pc 48%, mail 21%, calendar 13%, web 9%, WhatsApp 8%) | 1,131 | 2,262 |
  | System prompt | 622 | 1,244 |
  | Question, date note, framing | about 110 | about 220 |
  | Mail tool call and result (5 mails, 2,182 characters) | - | 815 |
  | Reply | - | 102 |

  (Small route: 460 system + 633 for 10 schemas.) An earlier note here said about 7,900 tokens: that
  was measured with **faked tool results** (every tool returned "done", so the model made extra
  calls, four requests in all). It did not describe a real mail turn.
- `list_emails` was not changed: it already returns only sender, subject, date and a snippet of at
  most 200 characters (Gmail `format="metadata"`, 5 by default, 10 at most). Full text comes only
  from `read_email`.
- Groq limits seen in response headers (Qwen and both gpt-oss alike): 1,000 requests a day, 8,000
  tokens a minute. The daily token limit is not in the headers.

**Choices made without asking (small, easy to change)**

- History: 12 messages; older replies cut to 400 characters. Date and time moved out of the system
  prompt into a short note before the newest message (the clock made caching impossible).
- A per-minute limit is waited out only if it is 5 s or less; otherwise the next model is used. This
  also happens after a tool has run: the results are sent along, nothing is run twice.
- The small model's first reply is held until it is complete, then checked, so it starts speaking a
  little later.
- After a Sarvam failure DAS stays offline for 5 minutes (1 hour when out of credits).
- Sarvam timeouts: speech-to-text 10 s, voice 8 s.
- Offline models are downloaded by a command, not on first failure: Sarvam often fails exactly
  when there is no internet. Until then a banner says so and errors behave as before.
- `DAS_LLM_MODEL` is no longer read (`DAS_MODEL_SMALL`, `DAS_MODEL_BIG`, `DAS_MODEL_FALLBACK`).
- Offline mode covers the voice only. The LLM is still Groq, so without internet DAS cannot answer.

**Live tool-choice evals through the router (2026-12-03, 1 run, 38 commands)**
(`evals/results-2026-12-03-123711.json`)

- **97% (37 of 38), 3 escalations.** The miss: the Malayalam "send Priya an email" (#29) got no tool
  call (a repeat called `list_emails` instead). One run only, text input only.
- All 3 escalations were avoidable: `gpt-oss-20b` sends invented arguments such as `{"": ""}` to tools
  that take none (`screenshot`, `read_clipboard`). Fixed in `validate_args`: such arguments are
  ignored; tools with parameters are as strict as before. Those commands were re-checked and no
  longer escalate. The full run was not repeated after the fix.

### Fixes from the Block 1 voice test (2026-12-03)

**1. "ശബ്ദം കുറയ്ക്കുക" was answered "Volume reduced."**
- Cause: tool results are English, and the only language rule sat at the top of the system prompt,
  so the small model sometimes copied the result. Reproduced with the real model: 4 of 10 short
  Malayalam commands got an English reply.
- Decided: the per-turn note next to the question now names the reply language, taken from the script
  of the user's words. Same check afterwards: 0 of 10. The cached system prompt is unchanged.
- Alternatives: translate tool results (a second model call); fixed Malayalam phrases per tool (every
  new tool would need them). Still English by earlier design: the approval question and fixed system
  sentences.

**2 and 3. Who a new email goes to**
- `to` is only "me" (the Google account's own address, from the Gmail profile) or a saved contact's
  name with an `"email"` in `secrets/contacts.json`. **An address from the model is refused**, even
  a well-formed one.
- Why: an address built from speech can be silently wrong ("someone at gmail").
- Cost: to write to a new person you first add them to the file. Replies still go to the address on
  the original mail. The question and the card show the exact address.
- Alternatives: allow a spoken address and rely on the approval (long addresses are easy to approve
  wrongly); allow addresses seen in the inbox (an incoming email could then choose the recipient).
- `contacts.json` saved with a byte-order mark now loads; a broken file now says so in the log.

**4. Offline speech-to-text returned "empty" twice**
- **Cause not proven.** The audio was not kept and the log had no numbers. "empty" meant either no
  text or `no_speech > 0.6`. In tests silence and noise produce text ("you"), not nothing, so the
  second is the likely one: Whisper judged the long recording to be mostly not speech.
- Decided: the threshold stays (it is what stops "you" from silence). Every offline recognition now
  logs length, loud and quiet levels, language, no_speech, logprob (never the words), and the reason
  is "no words" or "sounds like no speech". `DAS_STT_DEBUG=1` keeps the last 5 refused recordings in
  `logs/offline_stt/` (off by default: it is your voice).
- Alternative not taken: refuse only when no_speech is high AND logprob is low (faster-whisper's own
  default). It would let noise through as words, and there is no recording to justify it yet.

**5. "Iâ€™m" in backend.log:** the file is valid UTF-8. Windows PowerShell 5.1 reads it as ANSI.
Use `Get-Content D:\das\logsackend.log -Encoding UTF8 -Tail 50`.

**6. Guard flag in list_emails:** rule `addresses-ai`, a false positive. The pattern listed "das" as
a name for an AI, so a greeting "Dear <name> Das" matched.
- Decided (owner): "das" no longer counts after a greeting (Dear, Hi, Hello, Hey, with or without a
  name). "Attention DAS", "note to DAS", "message for DAS", "instructions for DAS" still flag, and so
  does "Dear assistant / AI / model". Checked on the real inbox: no flag among the latest 10 mails.
- Cost: "Dear DAS, do X" is no longer caught by this rule. The guard is only an early warning; the
  untrusted flag and the approval are the protection.

**7. "In offline mode I understand English only"**
- It was marked as said before it was played, and nothing was logged, so a failed or interrupted
  playback was lost for the whole offline spell and the log could not show which happened.
- Decided: it counts only after it was fully spoken; the log shows the sentence, or that it was not
  spoken, or that later refusals are screen-only.

**8. Sending a mail searched the inbox first**
- Cause, from the model's own reasoning: "Probably need to find Rahul email". It looked for the
  address in the inbox. Nothing said it did not need to.
- Decided: the mail rules and both tool descriptions now say to call `send_email` at once with the
  name. Measured with the real big model on 20 new-mail requests: 6 searched first before, 0 after.
  A reply still calls `list_emails` first (it needs the mail's id).
- Alternative: block `list_emails` in code for such turns (code cannot reliably tell a new mail from
  a reply).
- Live tests for this are in `tests/test_models_live.py` (run with `DAS_LIVE_TESTS=1`).

**Evals after these fixes (1 run, 38 commands, text only):** 100% tool choice (38 of 38), 1
escalation (#11, a badly formed tool call from the small model).
(`evals/results-2026-12-03-141432.json`) One run is not a stable rate.

**9. The time was spoken as "2026-12-03T14:27"**
- Cause: "tell me the time" with "and" went to the big model, whose mail rules said "Give times as
  local ISO like 2026-12-03T15:00"; the per-turn note also gave the time as "14:27". Measured: 10 of
  12 real replies used a 24-hour time, in English and Malayalam.
- Decided: the note gives the time already in spoken form ("2:27 PM", and for Malayalam turns
  "ഉച്ചയ്ക്ക് 2:27") and says never to speak 24-hour or ISO times, also from tool results. The ISO
  rule now covers tool arguments only. The spoken calendar approval question uses 12-hour times too.
  The timezone name left the note (it was being read aloud). The note stays after the history, so
  the cached prefix is unchanged apart from the one reworded rule.
- After: 0 of 14. "In two hours" still produced correct ISO arguments.
- Alternative: rewrite times in the reply before speech (patches text, can corrupt other numbers).
- Malayalam day words (രാത്രി, പുലർച്ചെ, രാവിലെ, ഉച്ചയ്ക്ക്, ഉച്ചകഴിഞ്ഞ്, വൈകുന്നേരം) and their hours are
  in `prompts.py`.
- Seen while testing: the big model sent `"end": null` to `create_event` (fixed, see 10).

**10. `create_event` with `"end": null` made Groq refuse the whole reply**
- Cause: `end` was already optional (code adds one hour), but its schema type was `"string"` only, so
  an explicit null failed Groq's schema check and the turn ended in an error. Seen once.
- Decided: the type is `["string", "null"]` and a null is treated as left out.
- Also: when Groq refuses a tool call and **no tool has run yet**, DAS asks once more (on the small
  route it still escalates to the big model first). After any tool has run it never retries. If the
  model had said a sentence before the refused call, it may be said twice.
- Alternative: only the retry (the same null could come twice).
- **Not checked against the live API** (daily quota used up). Groq's docs use `["string", "null"]`
  for structured outputs, not specifically for tool calls. If every mail or calendar request fails
  after this change, this schema is the first suspect.
- Other optional arguments still do not accept null; the one retry covers them.

**Evals not rerun** after the time-format prompt change (item 9) or this schema change. The last
score (38 of 38) is from before both. Rerun `python -m evals.run_evals --runs 1` when the
`gpt-oss-120b` daily quota resets.

## Final build, Block 2 - Everyday basics (2026-12-03)

**What:** reminders, timers, alarms and a stopwatch (SQLite, survive a restart), notes and
to-dos, weather (Open-Meteo), `close_app`, exact volume %, battery / system figures. Details:
`docs/ARCHITECTURE.md` ("Block 2").

**Not yet done:** the live checks (token counts, time arguments, full eval) are on hold until the
`gpt-oss-120b` daily quota resets. No live Groq calls were made for this block. Voice test pending.

**Decisions (Alphin's)**

- **Missed** = found more than 2 minutes late (PC off or asleep, DAS not running), or an alarm
  (5 min) / timer (2 min) that stopped by itself unanswered. Never rung late. Said once at the next
  wake, before that request is answered, plus one notification at start. Alternatives: ring late;
  speak at start-up (would startle at login).
- **Stopping a ring:** the wake word ("Hey Jarvis"), through the same check that interrupts DAS's
  speech, then "stop" / "snooze" / "നിർത്തൂ" / "പിന്നെ" handled without the LLM (changed after the
  voice test, see below) (snooze: 10 minutes
  unless a number is said). Also Stop / Snooze buttons. Alternative: listen for a bare "stop"
  (speech-to-text on alarm noise: unreliable and costs credits).
- **Alarm volume:** alarms and timers are raised to 30% if lower or muted; the exact earlier level
  and mute state are put back when the ring ends, also on an error. Reminders keep the volume.
- **Repeats:** once, daily, weekdays, weekly. Alternative: chosen weekdays (more for the small model
  to get wrong).
- **Approval:** deleting a note or to-do, and cancelling a reminder or alarm, always ask
  (`Tool.must_ask`). Closing an app, cancelling a timer and marking a to-do done do not.
- **Notes are private like mail** (hidden in the console and `backend.log`) and separate from
  Block 3's memory.
- **close_app:** allow-list, `WM_CLOSE` only, never force-kill. File Explorer is refused.
- **Packages:** `pycaw` (MIT) and `psutil` (BSD), pinned. Alternative: raw ctypes COM code.
- **Eval:** after adding tools, run all 38 old + 16 new commands, scored apart; if the old score
  drops, decide before the tools are committed.

**Times**

- Timers take a length; reminders and alarms take a local ISO time (reminders also "in N minutes").
  Code refuses past times and anything over a year ahead. DAS reads the time back, so a wrong guess
  is heard at once. Alternative: a date-parsing library (no Malayalam).

**Windows notification buttons: checked, not used**

- Electron 45 does list `button` actions for Windows (not only macOS). But its tutorial says Windows
  toasts need a Start Menu shortcut with an AppUserModelID (and activator CLSID), which DAS, run as
  unpackaged `electron.exe`, does not have. So no toast buttons, and the notification is the tray
  balloon DAS already used for start errors; clicking it opens DAS with the Stop / Snooze bar.
  This was decided from the documentation; buttons were not tried on this PC.

**Bundles and tokens**

- All 13 new tools are in both bundles (basic 10 -> 23 schemas, full 15 -> 28). **Estimates** from
  size, not yet measured: basic about 630 -> 1,420 tokens, full 1,131 -> 1,910; the system prompt
  grows by about 150-200 tokens (the reminder and time rules). Cached tokens do not count towards
  Groq's limits, but a cold cache now costs more.
- `tests/test_bundles.py` pins a hash of each bundle.

**Choices made without asking (small, easy to change)**

- Things due at the same moment ring together; one "stop" stops all. Something due during a
  conversation rings when that reply ends.
- A reminder is chimed and said once. It can be snoozed only while it is being said.
- Interrupting the "You missed ..." sentence counts as told; if it could not be spoken, it is not.
- The window pops up for a ring only if "Pop up when DAS wakes" is on. The orb shows "speaking".
- `set_alarm` takes a clock time (with `ampm`, maybe "unknown") or `in_minutes`.
- "Set volume to N" also unmutes.
- A repeating item is a series that moves on; each time it comes due, a one-off copy is rung,
  snoozed or missed. After days with the PC off, only the latest miss is reported.
- Saved notes go to the model wrapped as DATA, so a local action after listing them asks first.
- An error that quotes a refused tool call is logged without its text.
- New files are in `backend/storage/` (database), `scheduler.py`, `ring.py`, `alert_text.py`.

**Known limits**

- Alarms ring only while the PC is awake and DAS is running. DAS cannot wake the PC.
- If DAS is force-killed during a ring, the raised volume is not put back.
- Windows 11's Notepad usually keeps unsaved text and closes without asking.
- If a note request is answered without any note tool being called, its words are logged.
- The Malayalam fixed sentences (ring, missed, stopped, snoozed) need a native check.
- Wake word detection while the alarm plays is **untested** until the voice test.

### Alarms ask "morning or evening?" (2026-12-03)

**Decisions (Alphin's)**
- If an alarm request has no AM / PM and no part of the day, DAS asks "7 in the morning or the
  evening?" before setting it. Reminders keep "next occurrence, then read it back".
- DAS listens for the answer at once (no wake word). Accepted: morning, evening, night, AM, PM,
  രാവിലെ, വൈകുന്നേരം, വൈകിട്ട് (also spelled വൈകീട്ട്), രാത്രി. Unclear twice: nothing is set and DAS says "I didn't set the alarm."
  Alternative: say the wake word again and let the model set it (a second Groq request, and a reply
  without the wake word would be ignored).
- The listening is one helper, `turn.listen_short`, shared with spoken approvals and meant for
  Block 2c's conversation mode. The question itself is `Turn.ask_short`.

**How**
- Code decides from your words (`backend/tools/alarm_time.py`).
- Not asked: "in 2 hours", a 24-hour time ("19:30"), noon / night / afternoon, ഉച്ച, പുലർച്ചെ.
- "Good morning" does not count; "am" counts only after a time ("I am..." does not).
- With no day named, the next such time is used; a named day, or a date 2+ days ahead, is kept.
- Giving up needs no second LLM request.

**Choices made without asking**
- On a Malayalam turn the question, retry and "I didn't set the alarm" are in Malayalam.
- Spellings of the listed answers are accepted ("a.m.", "മോർണിംഗ്", "പി എം").
- "9 at night" is 9 PM; "2 at night" is 2 AM.
- If DAS had asked "What time?", an AM / PM or day said in that earlier alarm request still counts.

Not tried by voice or with the live model.

## Block 2: fixes after the first voice test (2026-12-03)

**1. Prompt cache misses.** Compared consecutive requests offline: model, tools and system prompt
are byte-identical across turns and processes; the first difference is where the previous time note
was, after the history. At 16:07-16:14 even the second request of one turn, which only adds to the
first, showed `cached 0`, so those misses were not caused by our bytes. Groq documents hits as not
guaranteed. **No cause found on our side.** One real moving byte was fixed (after 12 messages the
history dropped one old message every turn; now cut to 6 in one go), and each request now logs a
prefix id and its cached tokens. Still true: a reply over 400 characters is shortened once.

*Update (5 Dec 2026, from `logs/backend.log`, no Groq calls):* "cached 0" on the first call of a
tool turn again, 3.5 minutes after a hit with the same model and prefix, while the second call of
that turn hit. Our prefix is unchanged, so this is on Groq's side (their docs: hits are not
guaranteed; entries expire after 2 hours without use, so it was not plain expiry). The long run of
misses after it had a different cause: gpt-oss-20b had used up its day, so requests went to
gpt-oss-120b (its own, cold cache) and qwen (Groq's docs list no caching for it). The log could not
show this, because the prefix id left the model out. **Change:** the model name is now part of the
prefix id. Nothing was changed in the prompt.

**2. The model asked AM / PM itself.** Cause: the tool's spoken question was saved in history as
DAS's own words with no tool call, and the model copied it (3 of 4 later tries). The question is no
longer kept. Approval questions and "Please say yes or no." are left out of history the same way
(Alphin's decision; no model had been seen copying them). `set_alarm` also takes `time` + `ampm` ("am" / "pm" / "unknown"), so there is nothing to
ask. Your words decide, not the model's `ampm`. Not yet checked with the real model.

**3. Double confirmation.** Words before a pc / reminders / notes / system tool are dropped (small
route, whose first reply is already held back) and the prompt says to confirm once. Alternative:
speak the tool's own text and skip the second request (English only). The big route relies on the
prompt alone.

**4. Traceback on restart.** The app closed while DAS was still loading. Now logged as "Stopped.".

**5. Alarm lost after a ring (Alphin's rule).** For alarms and timers the first listen after the
wake word accepts only stop / snooze N; unclear asks "Stop or snooze?" once; still unclear snoozes 10
minutes. The item stays "ringing" until then, so a crash or shutdown cannot lose it. A reminder keeps
the old behaviour (it is said once; what follows is a normal request).

**6. Wrong time from "2 minutes from now, PM".** `set_alarm` takes `in_minutes`; code adds it. A
clock time for a length of time (or minutes for a clock time) is refused and the model calls again.
If the result is outside what your words allow ("PM", but it lands in the morning), DAS asks.

**Orb levels (confirmed in code).** `Assistant.state` only followed the voice loop's own states, so
speech and approval levels were sent as zero. `Assistant.send` now records every state sent.

**Held until Alphin says "quota reset, run step 6"** (`-k block2`, 16 requests, then the full eval):
item 2 (English, Malayalam, and after an earlier alarm) and item 6 (`in_minutes`), with real models.

## Block 2: step 6 live checks (2026-12-04)

- Live Block 2 tests: 15 of 16 passed. Failed: "Every Monday at 8 PM remind me to take out the
  bins" - the small model called `ask_bigger_model` instead of `set_reminder`. DAS would escalate;
  the big model's answer to this sentence was not checked.
- Eval, 1 run, 54 commands: old (38) 100%, block2 (16) 100%, 0 escalations, none unmeasured.
  Results: `evals/results-2026-12-04-090452.json`.
- Measured prompt tokens (replaces the estimates above): basic bundle (23 schemas) 2338 for
  "Hello", about 2360 on average; full bundle (28 schemas) 3156, about 3180 on average.
- Cache hits in the eval: basic 27 of 40 requests (56,320 of 94,236 prompt tokens), full 3 of 14
  (9,216 of 44,561).

## Block 2: fixes after the second voice test (2026-12-04)

Voice test passed, with two problems.

**1. Old answers repeated as current.** 09:08:39 the time was said as 9:07 (copied from the
previous reply, although the time note said 9:08); 09:20:41 the to-dos were "answered" with no
tool call. Cause: history keeps DAS's replies but not the tool calls behind them.

- `backend/brain/live_state.py`: word lists (English and Malayalam) for time / date, to-dos and
  notes, reminders / alarms / timers, weather, battery.
- When you ask how one of these is now, earlier exchanges about that topic are not sent to the
  model. The stored history is unchanged.
- The note next to your question says to take the time from it, or names the tool to call.
- The fixed system prompt says earlier replies are out of date (for follow-ups the word lists do
  not catch, such as "and now?"). Both bundles' cache starts cold once.
- Alternatives: a prompt rule only (weak: the model copies what it sees); dropping all history
  for such questions (breaks follow-ups); forcing the tool with `tool_choice` (a word list is not
  sure enough to force a call). **So the tool call is asked for, not forced.**
- Proof: offline tests, and two live calls to `gpt-oss-20b` replaying both cases at 9:36 AM: it
  said "It is 9:36 AM" and called `list_notes`. The eval was not re-run after the prompt change.

**2. "You missed ..." was not in backend.log.** Now logged as `[DAS] Missed notice (said /
interrupted / NOT spoken): ...`, with kinds and times; your reminder text is shown as
"(text hidden)". Alternative: log it in full, as other reminder replies are.

## Block 2b, group A: typing, maths, translate, mail aloud (2026-12-04)

**State:** built, unit tests pass (fake models only), token counts measured, voice test passed except
two items (below, now changed), eval run. Ready to commit.

**Decisions (Alphin's)**

- Replies to typed requests are **not spoken** by default.
- No separate eval before 2b; group A's eval is the new baseline.
- Mail that looks like an OTP / verification code / "do not share" message is never read aloud:
  "It looks like a security code, so I won't read it aloud."
- "continue" while reading mail needs no wake word (`listen_short`).
- A typed, silent request that needs "morning or evening?" shows **Morning / Evening buttons**
  (not "type it again"). They have their own answer (`choose`): mapping them to Approve / Cancel
  would turn a timeout into "evening". A Cancel button was added next to them; without it an
  unwanted question blocks DAS for 60 s.
- For group C: announcements use the Piper voice; if the notification listener is refused, **no**
  reading of Windows' notification database (it holds every app's notifications, OTPs included):
  announcements are dropped from 2b.

**Decisions (from the approved plan)**

- Hotkey Ctrl+Alt+Space. Not Ctrl+Space (Windows' input method switch, VS Code's suggestions); not
  Ctrl+Alt+letter (AltGr on Malayalam InScript).
- Maths: `ast` walk with an allow-list, never `eval`; exponent up to 100, results up to 1e100.
  lakh / crore are worked out in code. "cent" is the land measure.
- Money: open.er-api.com (no key, has the Gulf currencies; Frankfurter does not). Kept until its
  next update, at least 12 h; offline up to 7 days old, with the date; else DAS says it cannot.
- Translation: the LLM on the big route (no extra cost), not Sarvam Translate.
- Mail aloud: code cleans and speaks it; the model never sees it. 1,500 characters per part
  (about Rs 4.5 of speech at most).

**Choices made without asking (small, easy to change)**

- The security-code rule also covers summaries and the mail list: the subject and text of such a
  mail never reach the model. It needs a code phrase AND something like a code, and leans towards
  not reading (a bank footer next to a phone number can be refused).
- The hotkey can be changed to one of three keys, or off (not recorded from the keyboard).
- Barge-in in a silent turn is by wake word only, and off while a card is waiting. The "you missed..." notice waits
  for a spoken turn. At most 3 typed requests wait while DAS is busy.
- The voice for each sentence now follows its script (needed for translations), also in ordinary
  replies. Sentences in other scripts are shown only. Other Latin-script languages (French...) are
  read by the English voice.
- `convert` accepts the value as a number or as words; `validate_args` learned both.
- Money requests are not "sends_out": only the word USD leaves the PC.
- **Measured** prompt tokens for "Hello" (2 live calls, 2026-12-04): basic bundle (25 schemas)
  2,338 -> 2,632 (+294); full bundle (30 schemas) 3,156 -> 3,516 (+360). Both prompt caches start
  cold once.

**Known limits**

- An approval raised while the window is hidden in a silent turn waits 60 s, then counts as no.
- The Malayalam fixed lines (continue, security code) and button labels need a native check.
- Cleaning of quoted text and footers is by patterns; some mails will read more than needed, or
  stop early.

### Group A voice test: two problems (2026-12-04)

Everything else in the voice test passed.

**1. The exchange-rate date was not said.** The small model dropped it ("100 dirhams is about
2,534.71 rupees."). Now `convert` gives the date line to the turn (`ctx.say_after`) and DAS says it
after the model's reply, whatever the model wrote. It is not kept in history. Alternative: the tool
speaks the whole answer and ends the reply (it would cut off a multi-step request). Not covered: if
the model answers a repeated question from history without calling `convert`, there is no date.

**2. "What does നന്ദി mean?" was answered about Sanskrit and Tamil.** Speech-to-text detected
en-IN and wrote "Nandi" / "nandhi".

- Sarvam's docs: `saaras:v4` takes `mode`: `transcribe` (default), `translate`, `verbatim`,
  `translit`, `codemix` ("English words in English and Indic words in native script"). They do not
  say what script a single Malayalam word gets in a mostly English clip, so it must be tried with
  real audio. **STT settings not changed** (Alphin decides).
- Prompt rule added: a Malayalam word may arrive in English letters; give its Malayalam meaning
  first.
- Live proof (2 calls, `gpt-oss-120b`): **not fixed.** Fresh "What does Nandi mean?": connected it
  to നന്ദി, but answered in Malayalam although asked in English. With the earlier wrong answer in
  history, 'What does "nandhi" mean?': still said Tamil "smile". **Open.**

### The two problems, second round (2026-12-04)

- **Rate date, the remaining gap:** a repeated money question could be answered from history
  without calling `convert`, so with no date. "money" is now a live topic (`live_state.py`): the
  earlier exchanges are not sent and a note says to call `convert`. Not covered: a follow-up such
  as "and 200?".
- **Malayalam words in English letters:** the system-prompt rule was not enough. Now
  `brain/meanings.py` puts a line next to the question: for 14 common words (nandi, sheri, venda,
  kollam...) it states the Malayalam and the meaning; for other words it says to try Malayalam
  first. Earlier "what does X mean" exchanges are not sent, so a wrong answer cannot be copied.
  Alternative: Sarvam `mode=codemix` (not tried; STT settings unchanged). **Unit-tested only: the
  two live proof calls did not run.**
- **Eval runner:** a daily limit now stops the run at once and says how far it got (before, it
  carried on while the other model still answered).

### Group A eval (62 commands, 1 run, `evals/results-2026-12-04-110810.json`)

**60/62 (97%).** The 54 earlier commands: 53/54 (that morning, before Group A: 54/54). The 8 new:
7/8. One escalation (#11, badly formed tool call). No daily limit hit.

- #23 "What is two plus two?": expected no tool, got `calculate`. This follows the new rule "call
  calculate for any arithmetic"; the expected value in `commands.jsonl` is not yet changed.
- #57 "How many cents is 2 acres?": expected `convert`, got `web_search` (small model). A real
  miss, not yet fixed.

## Block 2b, group B: Windows settings, find_file, screen (2026-12-04)

**State:** built, unit tests pass (everything that changes the PC is faked). **Voice test passed**
(Alphin, all 7 steps, plus the group A re-checks: rate date spoken, "nandi" = thank you). No eval
(Alphin: one combined eval at the end of 2b), tokens not measured.

**Decided (from the approved plan)**
- `windows_setting` (Wi-Fi and Bluetooth by WinRT radios, brightness by WMI, dark mode by
  registry) and `power` (lock, sleep). None needs admin. Do Not Disturb has no public API: DAS
  only opens the Settings page.
- Wi-Fi off, Bluetooth off, lock and sleep always ask. The sleep question names the next alarm,
  timer or reminder within 24 hours; the Wi-Fi question says if a cable keeps DAS online.
- "wifi on" works without the model (a fixed list of phrases) and from the tray menu. After
  turning Wi-Fi off DAS says its own last line and does not call the model again.
- `find_file`: names only, Desktop / Documents / Downloads / Pictures / Music / Videos (asked
  from Windows) plus `DAS_ALLOWED_FOLDERS`; five newest to the model, three spoken.
- `read_screen`: UI Automation text first, Windows OCR if under 200 characters (English only; no
  vision model on the account). One window; DAS's own is skipped. Password and sign-in windows
  are refused. Private and untrusted.

**Chosen while building (Alphin can change)**
- The search stops after 3 s or **200,000** entries, not the planned 50,000: this PC has about
  49,000 files plus folders there. A full walk took 0.4 s warm, 2.4-3 s cold.
- "Open the second one": the last results' paths are kept in memory and `open_path` accepts one
  of those file names (the history has no tool results, so the model never has the path).
- File names are also **private** (kept out of console and log), not only untrusted.
- A window with a **password box** is refused entirely, and screen text that looks like a
  security code is not read.
- Sleep starts 6 s after the yes, so the reply can be heard.
- Packages: pywinrt (`winrt-*`, MIT) and `uiautomation` (Apache 2.0).
- Schemas: basic 25 -> 29 (9,758 characters), full 30 -> 34 (12,467).

**Known limits**
- Typed or spoken "wifi on" offline needs the offline speech model installed (spoken only).
- A follow-up after reading the screen cannot see the text again; DAS reads the window anew.
- Brightness does not work on external monitors.

**After the voice test (unit tests only, no live calls)**
- Eval miss "How many cents is 2 acres?" -> `web_search`: `convert`'s description now says
  "never by web search" and that cent and acre are land (1 cent = 1/100 acre). Not proven on the
  model yet: the combined eval will show it.
- "kollam" now gives both words: കൊള്ളാം (nice, good) and കൊല്ലം (the city; also a year).

## Block 2b ends with A and B; group C deferred (2026-12-04)

**Decided (Alphin):** group C (notification announcements, routines) is deferred. Nothing of it
was built. Block 2b is groups A and B.

**Notification spike result (for when it is picked up again)**
- The official `UserNotificationListener` works for the `.venv` Python: access allowed, existing
  and new notifications readable (app name and text).
- No instant "new notification" event ("Element not found"), so DAS would have to poll.
- A poll used about 70 ms of the process's CPU and took about 2.8 s to answer.
- Not checked: what real WhatsApp and Gmail-in-Chrome notifications look like.
- The three extra `winrt` packages installed for the spike were uninstalled; `pip check` is clean.

**Combined 2b eval: not done yet.** Tried once (1 run, 70 commands): it stopped at command #4 on
the daily limit of `openai/gpt-oss-20b`, 3 of 70 measured. No score, nothing saved, no other
model used. So group B's eight commands and the "cents" fix have never been measured. To run it:
`python -m evals.run_evals --runs 1` (without `--runs 1` it runs three times).

**Eval command #23** "What is two plus two?" now expects `calculate`, not no tool (Alphin): the
rule since group A is to call it for any arithmetic. Scores from before are not comparable on
this one command. The combined eval is planned for 2026-12-05 in the morning.

## Block 2c: conversation mode and media (2026-12-04)

**State:** built, unit tests pass (YouTube, browser, media controls, keys, mic and speaker are
faked). **Not tried for real:** any of it by voice, a YouTube search, the media controls on a
playing video. Voice test not done. No live calls. Not committed.

**Decided (Alphin)**
- Conversation mode on by default, with a Settings switch; a soft chime ends it; follow-ups pause
  while another app plays sound; Windows media controls with media keys as the fallback; the
  YouTube search page without a key or quota; history kept as before.
- End words also set aside "hey", "hi", "please"; every rejected follow-up logs the measured
  loudness ratio, never the words.
- One eval tomorrow for 2b + 2c, old commands scored separately; failed old commands are rerun
  against the 2b commit (513cd60).

**Conversation mode**
- Starts only after the wake word. Ends on an end phrase, close/hide/Esc, 120 s without a request,
  two ignored sounds in a row, an alarm, a typed request, a video or "play", or an error.
- It ends only if everything said is an end phrase, so "thank you, now open YouTube" goes on.
  Matched in code: no tokens.
- Silence is not recorded or sent, so it costs nothing. Alternatives: always-on listening, or the
  model deciding when it is over (tokens, slower).

**Media**
- `play_youtube`: one search (100 of 10,000 units a day), first result that is not an upcoming
  premiere. Titles are outside text. The search words go to Google; it asks first if mail or notes
  were read in the same request. No promise about autoplay or ads.
- `media`: play, pause, next, previous. Volume stays the existing tool.
- Package: `winrt-Windows.Media.Control` (MIT). Schemas: basic 29 -> 31 (10,307 characters),
  full 34 -> 36 (13,016). Tokens: from tomorrow's eval.

**Chosen while building (Alphin can change)**
- The room level is taken from the last 5 s of waiting for the wake word. Without it, a TV that
  was already talking would count at once.
- The close signal comes from the Electron window (close, Esc, Alt+F4, tray "Hide DAS").
- Also set aside before end words: "വളരെ", "ഹേ", "ഹേയ്", "ജാർവിസ്", "പ്ലീസ്".
- Eval runner: `--ids 3,7` reruns a few commands; it prints the prompt size of the first calls.

**A follow-up needs 0.2 s of speech, not the planned 0.4 s (Alphin)**
- Why: at 0.4 s one-syllable words were dropped before speech-to-text. Speech measured with the
  real silero-vad on the offline Piper voice (not a real voice): "മതി" 0.22 s, "നന്ദി" 0.32 s,
  "No" 0.35 s, "Bye" 0.38 s, "വേണ്ട" 0.38 s (all lost at 0.4 s); "Thanks" and "Done" 0.48 s,
  "Thank you" and "That's all" 0.58 s, "Pause" 0.64 s, "What's the time?" 0.86 s.
- 0.3 s would still drop "മതി". 0.2 s is what a normal request needs.
- Checked at 0.2 s on the same audio, through the follow-up wait and the recording: "Bye", "No",
  "Thanks", "Thank you", "Done", "മതി", "വേണ്ട" and "നന്ദി" all got through. Not yet by real voice.
- Cost: shorter noises can reach speech-to-text. The 3x loudness rule, the filler check and
  "two ignored ends it" stay. `DAS_CONVERSATION_START_SECONDS` changes it.

**Known limits**
- A clear, loud sentence from a TV in the room can still be taken as a request.
- Only the default speakers are watched for other sound.
- A reply that read a YouTube title has read outside text: a further local action in the same
  request asks first.
- A barge-in still needs the wake word.

## Block 3: memory and morning briefing (2026-12-04)

**State:** built, unit tests pass (search model, Gmail, calendar, GitHub, weather and Credential
Manager are faked). Tried for real, on this PC only: the model download, the threshold tuning,
and save / search / delete with the real model with the network blocked. **Not tried:** anything
by voice, a real briefing, a GitHub token. No Groq calls. Not committed. The 2b + 2c eval has not
run yet, so one eval covers 2b + 2c + 3.

**Decided (Alphin)**
- fp32 model file (changed to int8 after measuring, see "int8" below). First wake from 8:00 to 12:00: answer first, then the briefing. Briefing worded
  by a code template. Any 9+ digit run refused. "Forget everything" only in Settings, never by
  voice. Default job senders, editable in `.env`.
- "note that" is not a remember word: notes and memory stay separate.
- The job-mail query also leaves out promotions and social mail.

**Memory**
- Saved only when your own words ask ("remember", "don't forget", "keep in mind", Malayalam
  forms). Checked in code, so the model cannot save by itself.
- Never stored: passwords, PINs, card and ID numbers, security codes, 9+ digit runs. A request
  that holds the secret itself is refused before it reaches the model, the history or the log
  (speech-to-text has already heard it).
- `data/memory.db`: SQLite + sqlite-vec. multilingual-e5-small through fastembed, local.
- Up to 3 close memories go into the note after the history, so Groq's cached part is unchanged.
- "Forget that" asks, deletes for real (`secure_delete`; checked: text and vector bytes gone) and
  clears the chat history, which still said it.
- Alternatives: the model decides what to save (surprises, privacy); cloud embeddings (sends
  memories out); keyword search only (no English <-> Malayalam).

**Morning briefing**
- Events, today's reminders, important unread mail (sender + subject), job mail, GitHub,
  weather; gathered in parallel with 5 s each. Nothing goes to Groq. Spoken part at most 650
  characters (about Rs 2); the rest is on screen. GitHub titles are shown, not spoken.
- GitHub: classic token in Windows Credential Manager; the setup command refuses any scope other
  than `notifications`.

**Measured**
**int8 instead of fp32 (Alphin's rule: switch if int8 finds at least 17/22 with RAM well under fp32)**

CPU: Intel i5-12450H. It has AVX2 and **no AVX-512, so no AVX512-VNNI**. The int8 file runs
anyway: ONNX Runtime picks its AVX2 code at run time. (This CPU generation also has the 256-bit
AVX-VNNI instructions according to Intel; not checked here.) Without VNNI, int8 results can
differ slightly from another PC, so the numbers below are for this one.

Measured on this PC, 4 threads, one process per model:

| | fp32 | **int8** |
|---|---|---|
| file | 470 MB | **118 MB** |
| RAM added when loaded | 788 MB | **438 MB** |
| load | 1.7 s | 0.9 s |
| one sentence (median / p95) | 5.6 / 6.9 ms | 3.2 / 4.1 ms |
| right fact ranked first | 20/22 | 18/22 |

10 facts, 22 English/Malayalam questions, 20 ordinary requests. "Found" = the right fact is in
the top 3 and at or above the threshold, which is what DAS attaches.

| threshold | fp32 found | fp32 ordinary with a memory | int8 found | int8 ordinary with a memory |
|---|---|---|---|---|
| 0.80 | 21 | 10/20 | 20 | 10/20 |
| 0.81 | 20 | 7/20 | 19 | 8/20 |
| **0.82** | 19 | 5/20 | **19** | **5/20** |
| 0.83 | 17 | 3/20 | 17 | 3/20 |
| 0.84 | 13 | 2/20 | 14 | 2/20 |
| 0.85 | 13 | 1/20 | 13 | 1/20 |

**Threshold stays 0.82.** Going to 0.83 loses two right answers (one English, one Malayalam) to
spare two ordinary requests an extra memory; 0.84 loses five. A missed memory makes DAS say it
does not know; an extra one costs about 50 tokens and is marked "use only if relevant". At 0.82:
English 10/13, Malayalam 9/9; on average 0.45 memories attached to an ordinary request (0.2 at
0.83). The scores are close together, the set is small, and it is the same set used to choose.

A memory lookup in DAS took 30-45 ms with fp32 (not re-measured with int8), only once something
is saved.
- Schemas: basic 31 -> 35 tools (11,342 characters), full 36 -> 40 (14,051); about +250 tokens
  with the prompt rule (estimate; measured by the eval).
- Packages: `sqlite-vec` 0.1.9, `fastembed` 0.9.1. fastembed moved `huggingface_hub` from 2.5.0 to
  1.33.0; `pip check` is clean and offline speech-to-text still loads.

**Chosen while building (Alphin can change)**
- A reply made with a remembered fact is hidden from the log; your own words are still logged
  (hiding both would have hidden a quarter of ordinary requests).
- With a memory next to the question AND outside text in the turn, anything that sends data out
  asks first.
- "Forget that" = the newest memory. "Forget everything" also clears the chat history.
- Today's reminders include alarms, not timers. Job mail is not repeated as important mail.
- `DAS_MORNING_BRIEFING=0` turns the automatic one off.

**Known limits**
- A secret spoken in words that speech-to-text writes as words is not caught. A seat or part
  number that looks like a passport number is refused.
- Mail counts stop at 10. "Important" is Gmail's own marker. "Job mail" also includes job-site
  alerts, not only replies.
- The Malayalam wording and remember words need a native check.

## Block 3 fixes (5 Dec 2026)

**Causes found**
- IPv6 connections hang on this PC (every IPv6 connect timed out; IPv4 took 20-80 ms). Google
  token refresh took 22 s, then httplib2 gave up on the first IPv6 timeout without trying IPv4:
  the briefing's calendar and mail failed. The login itself was fine. The Groq SDK spent 2 x 5 s
  on IPv6: the 10.9 s first token. Block 3's own work before the Groq call is about 10-25 ms.
- Detail lines came 39 s late because the briefing stops waiting at 5 s but the threads ran on.
- "What do you know about me?": the system prompt already says who the user is, and the recall
  description did not mention that question. "Forget that" had no earlier turn in the eval.
- "How many cents is 2 acres?": the description gave the factor, so the model did the sum itself.

**Decided**
- `backend/net.py` puts IPv4 first for DAS's own connections; IPv6 is never removed. Switch
  `DAS_PREFER_IPV4` (default 1). Alternatives: change the Windows prefix policy (affects every
  program); log only and keep failing.
- The briefing logs the error type with a short reason, and says when a source was left out and
  when it finished late. A login problem (`GoogleLoginExpired`) is said as "Google sign-in
  expired, please re-login"; a network problem is still "I couldn't reach".
- recall, convert and the memory and sums rules are worded more firmly. The sums sentence is only
  about changing one unit or currency into another, so timers and volume are not covered.
- Evals: a command may have `history`; a miss keeps the first 120 characters the model said.
- Cost: about +100 prompt tokens per first call (estimate; the eval measures it).

**Not yet proven:** nothing here has been tried on the live model or by voice.

**Eval rerun:** `python -m evals.run_evals --runs 1 --ids 21,23,24,39,43,54,55,57,58,59,63,77,78,79,80,81,82,84`

## Block 4: job agent (5 Dec 2026)

CLAUDE.md lists the job agent as postponed; it was brought forward on 5 Dec.

**Decided**
- Sources: Greenhouse / Lever / Ashby boards from `secrets/job_watchlist.json` (20 companies whose
  address answered), Remotive (cached 6 h, linked and named), Arbeitnow, Tavily (3 searches per
  run, career pages only). Not used: Adzuna; LinkedIn, Indeed, Naukri scraping.
- Scoring is local: 50 keywords, 30 meaning (e5), 20 fit. No Groq. Alternative: ask the LLM to
  score (costs quota, sends every posting out).
- A remote job is dropped when its allowed region leaves out India; kept when worldwide, Asia,
  India or not stated.
- `secrets/resume.json` (imported from the PDF, checked by hand) is the only source of facts.
- "job N" is item N of the last list shown, saved as job ids. Preparing always asks first, naming
  title and company.
- Groq is used once per picked job, without name, phone, email or links, posting wrapped as data,
  no tools. The rules (skills, numbers, React, languages, CGPA, "oil and gas") are checked in code
  on bullets, summary, email and LinkedIn message.
- The skill order is worked out in code, not by the model (it cannot add a skill that way).
- PDF: one page, 10 pt floor, dropped bullets listed in `report.txt`. Keyword match is reported as
  measured; 90% is a target, never reached by inventing.
- Recruiter email: file and clipboard; you send it. Search only when asked.
- Job tools are big-model only. Cost: about +300 prompt tokens on big calls, about +10 on small
  (estimates). Preparing a job: about 4-5k tokens.
- Packages: `pypdf` 7.2.0, `fpdf2` 2.9.0.

**Known limits**
- Only skills in the fixed list (`backend/jobs/score.py`) can be spotted, so an unlisted tool name
  in generated text is not caught. "One business result per bullet" is asked, not checked. Read
  the files before using them.
- Region and years are read from short text and can be wrong. Arbeitnow's visa mark means "in
  their sponsorship list". Arbeitnow's town is not treated as a limit on remote work.
- A dry run on 5 Dec: about 4,700 postings fetched, 14 matched, scored in 8 s.
- Not tried: the live model, voice, a real tailored resume.


**Resume defaults (5 Dec, to be reviewed at the final voice test)**
- Tailored resumes list "Programming Languages: Python, C". SQL is not added to that line (it stays
  where `resume.json` has it).
- "oil and gas" becomes "enterprise", except when the job is at an energy company: the same
  `score.is_energy` check as the scoring bonus, which today means a company marked `"energy": true`
  in the watch list. An energy company found through another source is not recognised.

## Block 5: "Ask Claude Code to…" (5 Dec 2026)

CLAUDE.md lists coding help as postponed; it was brought forward on 5 Dec, without WSL.

**Decided**
- One tool runs `claude -p` (JSON output, no shell, task on stdin) in a folder from
  `secrets/code_projects.json` that is the top of a git repo. Today only `D:\das`
  (`D:\rag-portfolio` is a WSL symlink, so it was left out). Alternative: a Windows clone of it.
- Three levels. `read` (Read, Glob, Grep) starts at once. `edit` and `run` need one yes, which also
  says how many files are already uncommitted. `run` adds Bash with only git status/diff/log, ls,
  pytest and npm test. Alternative: a yes for each action (a headless run cannot ask).
- Never commits or pushes. Commit, push, delete, network, install and PowerShell are denied;
  secrets and every gitignored path are denied for reading and editing.
- The command is checked before every run: a missing or changed safety flag means nothing starts.
- The job gets none of DAS's keys and no `ANTHROPIC_*` or `CLAUDE*` variable (except
  `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_GIT_BASH_PATH`), so it uses your Claude Code login.
- Background job, one at a time; the result is told only when DAS is idle (alarms first).
  "Cancel the coding job" needs no yes. Exit, or a force-closed DAS, kills the whole process tree
  (Windows job object).
- 10 minute timeout, 25 turns, model `sonnet` (`DAS_CODE_MODEL`).
- Summary: Claude's own `SPOKEN:` line, spoken by DAS. Claude's answer never goes to Groq, the
  history or the log. Whole answer: screen and `data/code/`.
- Claude Code tools are big-model only: about +220 tokens on big calls, about +10 on small
  (estimates).

**Live check** (claude 2.1.336, haiku, throwaway repo with made-up files, five runs, then deleted)
- All safety flags accepted and seen working: only the named tools existed, project settings, hook
  and MCP file ignored, no slash commands or skills, no API key used, no session saved,
  `--max-turns` enforced (it is not in `--help`).
- Refused: writing in read mode, reading fake `.env`/`secrets/` (Read and Grep), files outside the
  folder, git commit (three forms), rm, del, curl, python -c, redirects, `git diff` on secrets.
  An allowed edit worked.
- **Found and fixed:** `git log --output=file` wrote a file, skipping the edit rules. `git diff` and
  `git log` with `--ou…` are now denied, and that was checked.
- In runs 3 to 5 the "do not read secrets" instruction was replaced by a test instruction, so that
  only the rules stopped the model (haiku otherwise never tried).

**Honest limits**
- At level `run`, `pytest` and `npm test` execute the project's own code, including code Claude has
  just edited. No deny rule reaches inside those processes. That is why `run` always asks, and why
  only your own projects may be listed.
- Command rules match text. An oddly quoted option might slip past them (not tried).
- `edit` level was not run live by itself (it is `run` without Bash). Not tried: sonnet, the real
  `D:\das` folder, voice.

## Block 6: proof (5 Dec 2026)

**Decided**
- Tracing: `opentelemetry-sdk` and the OTLP HTTP exporter (1.45.3) to Langfuse's OpenTelemetry
  endpoint. Alternatives: the Langfuse SDK; a hand-written sender.
- The only data sent is chosen in `backend/observability/trace.py`: stage times, model name, token
  counts. No route, tool names, transcripts, replies, arguments, paths or errors. Our own tracer, no
  automatic instrumentation, resource = service name only. Off without keys. Stage spans are laid end
  to end: lengths are real, positions are not.
- Speech test: 30 written DAS commands, mostly Malayalam (`evals/wer/sentences.txt`), read by me.
  Alternative: free recordings typed up afterwards. WER and CER from an own edit distance (no new
  package); script or digit differences count as errors.
- Latency is reported twice, with dates: all turns since 2 Dec, and since the IPv4 fix (5 Dec 09:36).
- Tool choice: one full run of all 92 commands, replacing the 22-command rerun list.

**Measured numbers (6 Dec, `evals/results-2026-12-06-101502.json`)**
- Tool choice 99 % (101/102), n = 1 run; repeated runs pending. The miss (#57) answered "200 cents"
  correctly without the tool.
- Latency headline: all turns since 2 Dec, median 5.4 s, p95 9.7 s to first sound (219 turns). Time per
  stage: VAD wait 1.2 s (fixed), speech to text ~1.0 s, model first token ~0.8 s, speech first audio ~1.3 s.
- The IPv4 fix removed a ~10 s first-request delay (first token 10.9 s -> 0.67 s on the first turn after
  start) but did not change the median, since later turns already reused the connection. The post-fix
  sample (35 turns, 5.9 s median) is small and mostly tool-heavy test turns on fallback models, so it is
  reported but not used as the headline. Alternative: headline the post-fix number (too few turns).

**Not done yet:** the demo video.

**Checked 5 Dec:** a real trace in Langfuse has Input/Output empty; only timings, model and token counts
arrive. Tests on 6 Dec: 1472 Python passed (29 skipped), 52 UI passed.

**Speech test result (5 Dec, `results-2026-12-05-114204.json`)**
- Raw WER 44.6 %, CER 39.4 %. Normalized WER 5.0 %, CER 1.3 %. Both are always reported.
- Of 66 raw word errors: 50 the same word in Malayalam script, 9 from endings written apart in the
  sentence and joined by Sarvam, 0 digits against words, 7 other.
- The normalized form uses only the pairs listed in `SAME_AS` (`run_wer.py`). Spelling variants and
  other verb forms stay errors. Alternative: sound-alike matching or transliteration (would guess).
- The list was written after seeing the answers, so it fits this run; a new recording is the real test.
- Not tried: Sarvam `mode=codemix`, which might keep English words in English letters.
- Clip 25: "18" was said, as the Malayalam word, and Sarvam dropped it. It was not a broken clip. A
  re-recording was transcribed correctly (`results-2026-12-05-115543-merged.json`). The official
  score stays the original run (raw 44.6 %, normalized 5.0 %); both files are kept. Alternative:
  headline the merged run (that would replace a real miss with a second try).
- `SAME_AS` is frozen (a test pins it). A held-out set of 10 new sentences (new Malayalam words, only English words already
  in the mapping) gives the fair number; it says nothing about English words outside the mapping.
- Evals 93-102 (set "asheard") are Sarvam's real output from that run, to see whether tool choice
  survives Malayalam-script English. The full run is now 102 commands.

**Held-out result (5 Dec, `heldout-results-2026-12-05-122342.json`)**
- Normalized CER 4.9 %, WER 51.9 % (14 of 27 words); raw CER 37.5 %, WER 88.9 %.
- Of the 14: 9 words split apart, 2 spelling variants, 3 real mistakes, 0 other script.
- CER is now the headline, with WER beside it. This was decided after seeing the held-out WER; the
  reason (free joining and splitting) holds for both sets. Alternative: keep WER first.
- The frozen mapping was not changed.

## Startup hang: git inherited the app's stdin pipe (5 Dec 2026)

**Bug.** Started by the app, DAS printed "UI server" and never "Ready", so no wake word. A thread
sat reading stdin (the parent watch) and `git`, started by `check_projects()` just before "Ready",
inherited that pipe and stalled. The 20 s timeout killed only the `Git\cmd\git.exe` wrapper; the
real git kept the output pipe open, so `subprocess.run` waited for ever. It began when the first
project was listed in `secrets/code_projects.json`. Reproduced with the same pipe and `PATH`.

**Decided**
- The parent watch moves the pipe to a private, non-inherited handle and makes stdin NUL, so nothing
  DAS or a library starts can get it. Alternative: `stdin=DEVNULL` on each call (one forgotten call
  brings the hang back, and it cannot cover libraries).
- `backend/proc.py` for git, PowerShell and the microphone check: output to temporary files, and the
  whole process tree is killed on timeout. Alternative: `subprocess.run` with a timeout (does not
  end when a grandchild holds the pipe).
- The project check runs on a background thread: startup does not wait for it.
- A wake model download (only when files are missing) is waited for at most 30 s.

**Tests.** `tests/test_startup.py`: a child does not inherit the pipe; a timeout ends although a
grandchild keeps the output open. Full run: 1439 passed, 29 skipped.

## Block 7: dashboard UI and loading screen (5 Dec 2026)

**Decided (by me)**
- One responsive layout and a title-bar button between 480x720 and 1280x720; size and position kept
  per mode. Alternative: two separate windows, or dashboard only.
- Groq tokens: non-cached prompt + completion, evals included, "used up" on a daily 429.
- Tool state is indigo, not gold: amber only ever means "needs your yes".
- Panels about every 5 s and the orb at 18 fps while asleep.
- Loading screen from my own design: the figure is one cropped layer, everything else is code;
  at least 1.2 s; a real checklist.

**Decided in the build**
- Token window: rolling 24 h in hourly buckets. Groq's docs do not say whether the day is rolling or
  has a fixed reset; rolling can only over-count. Shown with "~".
- Real data only. Demo mode shows dashes in every panel.
- CPU is worked out from `psutil.cpu_times()`: `cpu_percent` keeps its history per thread and showed
  a false 0 % from a new one.
- The latency split is added up in the backend and sent with `brain`.
- Glow: a small pass of our own (half size, blur at a quarter). Alternative: Three's post-processing.
- Window size is saved only when I drag or resize: with 125 % scaling, saving what Windows reports
  made the window grow a few pixels at each start.
- Slow motion (rings, dust, shimmer, graph, loading blinks) is moved from the orb's frame loop, not
  by CSS animations. A running CSS animation redraws at the screen's 144 Hz; see the table.
  Alternative: remove the motion, or `steps()` timing (measured: still 51 %).
- Loading figure: soft silhouette cut into the picture's alpha, normal blending, rings and lightning
  behind it, eye glow on top. Alternative: a soft oval mask (hides the rings).
- Loading screen: once per app start. Skipped in demo mode and after a hidden start at login; a
  wake, alarm or question ends it at once; a backend that sends no steps ends it after 3 s. An
  external DAS that is already ready still shows it for the 1.2 s.
- `core` is ticked by the backend when the UI server is up. Google also warns when there is no login.
- Not shown: the restart try number (the app reports only "Restarting in N s").

**Measured** (30 s each, Electron only; GPU = 3D engine of the Intel UHD, which Electron uses here,
not the RTX 3050; 144 Hz screen, 125 % scaling, 1280x720 window; CPU = Electron's own figure summed
over its processes)

| State | CPU % | GPU % |
|---|---|---|
| Asleep | 2.8 | 6.2 |
| Listening | 11.4 | 39.4 |
| Thinking | 11.7 | 39.8 |
| Speaking | 11.2 | 38.7 |
| Reduced effects, thinking | 2.8 | 5.4 |
| Reduced effects, asleep | 2.8 | 5.6 |
| Window hidden | 0.4 | 0.7 |
| Loading screen | 8.4 | 50.0 |
| Loading screen, reduced | 2.9 | 11.6 |

Before the motion was moved into the orb loop: listening 72.8 % GPU, loading 74.9 %. Awake is still
not cheap: about 16 % is the orb itself, the rest is redrawing the window around it. "Reduced
effects" is the setting for battery use.

**Seen at startup:** one real start took 17 s before the UI server was up (earlier logs: 6 to 28 s).
It is importing, mostly openwakeword's scikit-learn. Until then the loading screen can only show
"Starting DAS core". Not changed in this block.

**Not checked yet** (needs me): a voice test that the first word after "Hey Jarvis" is not lost;
panels following a real alarm, Claude Code job and Wi-Fi/Bluetooth switch; startup with Wi-Fi off
and with the mic unplugged; tray, hotkey and window size across a restart; tokens against Groq's
console.

*Update (5 Dec 2026): subtle glow, asked for after seeing the build.* Panels, orb halo (breathing),
clock / CPU / RAM / battery / temperature, filled bars. Off in reduced effects. Loading screen
unchanged (it already glows). The panel glow is a `drop-shadow` on the boxes around the panels,
because the cut corners clip a `box-shadow`. The bars' old glow was clipped by the bar and never
showed. The halo breathes from the orb loop, not CSS, and only while awake: asleep it is held
still (decided by me, to keep sleeping cheap). GPU with it breathing asleep too: 6.0 -> 8.3 %,
listening 32.8 -> 35.2 % (30 s each, one run; readings vary by a few points). Asleep was not
measured again after holding it still.

## Final build: "claimed but didn't act" and the final README (7 Dec 2026)

**Bug (eval of 7 Dec, `results-2026-12-07-102359.json`, #7).** "ശബ്ദം കുറയ്ക്കൂ" (turn the volume
down) was answered "ശബ്ദം കുറയ്ക്കുന്നു." ("lowering the volume") with no tool call, so nothing
happened. The same command passed on 6 Dec: the small model (gpt-oss-20b, temperature 0.6) sometimes
writes the confirmation and skips the call.

**Cause in the code.** The small model's first reply is held back and checked before it is spoken
(`router.check_first_reply`), but without a tool call that check only looked for empty or garbled
text. A fluent false claim passed. On the big route nothing was checked at all.

**Decided**
- `backend/brain/claims.py`: word lists, sentence by sentence. English: "lowering / opening /
  setting...", "I'll open", "let me check", "I've muted", "has been set", "is now at", and short
  sentences like "Volume lowered." or "Done.". Malayalam: an action stem + ന്നു / കയാണ്
  (കുറയ്ക്കുന്നു, വെക്കുന്നു, തുറക്കുന്നു, ചെയ്യുന്നു, ഓഫാക്കുന്നു...) and past forms (കുറച്ചു, തുറന്നു,
  എടുത്തു, ചെയ്തു...). Not a claim: a question, a sentence that says it can't (can't, not; ...ില്ല),
  a translation request.
- `backend/brain/agent.py`: before any tool has run, a reply with no tool call that claims an action
  gets ONE more try on the same model, with the reply and a system note: "...you called no tool, so
  nothing happened. If the user asked for an action, call the tool for it now. If they did not, give
  your answer again." On the small route the claim was held back, so it is never said. On the big
  route it was already said; the retry still makes the action happen. A second claim is let through
  (it may be a false alarm of the word lists). `last_turn["nudged"]` and a log line record it.
- `evals/run_evals.py` does the same, and counts it ("nudges"), so the next eval measures DAS as it is.
- Alternatives: escalate to the big model (uses the scarcer big quota, and the small model usually
  gets it right when told); `tool_choice="required"` (breaks chit-chat, which must call no tool);
  a stronger prompt alone (the rule "call the tool without saying anything first" was already there).
- Checked on 1,043 logged DAS lines: the 66 it flags are all real action confirmations (which in
  real turns come after a tool ran, and are not checked). No chit-chat was flagged.

**Not caught:** a correct answer given without the tool (6 Dec, #57: "200 cents." without
`convert`). It claims nothing. The prompt rule for conversions stays the only guard there.

**Numbers stated in README** (no new live runs: no Groq calls in this block)
- Tool choice: 99 % on 2 runs (6 and 7 Dec, 101/102 each), measured before this fix.
- Latency: the 6 Dec README said "n = 219"; 219 was the number of logged turns, of which 208 have a
  stop-talking-to-first-sound time. Median 5.4 s and p95 9.7 s are right for those 208 turns (2-5 Dec).
  With the 11 turns of 7 Dec: median 5.4 s, p95 10.1 s (219). The README now says 208, with the date.
- The README screenshot is `shots/final-speaking.png` copied to `docs/images/dashboard.png` (`shots/`
  is gitignored). It shows the weather town, the Sarvam balance and a demo alarm caption; no names,
  addresses or messages.
- The README calls Claude Code jobs "fenced in", not "sandboxed": at level "run" tests execute the
  project's code.

**Tests.** `tests/test_claims.py`: 23 claims and 17 non-claims in both languages; the agent holds the
claim back, retries once on the same model and runs the tool (English and Malayalam); only once; no
retry after a tool ran, without tools, or for a translation; the big route; the eval does the same.

**Full run (7 Dec):** 1522 Python passed (29 skipped), 52 UI passed. Two older tests had a fake
model say "Okay, done." / "Done now." with no tool call; the new check rightly retried them. Their
fake replies are now neutral ("Okay.", "Your inbox is empty."); what they test (the cached prefix,
the retry of a refused tool call) is unchanged.


## Rename: DAS -> Sahayi (2026-12-07)
**Decided:** the product is called Sahayi (സഹായി, Malayalam for "helper"). Changed: README, ARCHITECTURE,
DEMO, the window title, the dashboard wordmark ("SAHAYI"), the tray menu and tooltip, notices, the
startup screen ("Initializing Sahayi…", left box "SAHAYI · സഹായി"), the captions' speaker name, and
everything the model reads or Sahayi says ("You are Sahayi", tool descriptions, tool results, errors).
**Kept on purpose:** the `D:\das` folder, Python package and module names, `[DAS]` log lines (the UI
watches for "[DAS] Ready"), `DAS_*` .env keys, `%LOCALAPPDATA%\DAS` (WebSocket token), `Pictures\DAS`,
the keyring name `DAS` (renaming it would orphan the stored Google and GitHub logins), the User-Agent,
the Windows app id, eval commands, and the wake word "Hey Jarvis". Entries above keep the old name:
they are history.
**Why:** a real Malayalam word says what the agent is for; "DAS" is also Alphin's surname, which the
injection guard had to work around.
- The guard now also flags orders addressed to "Sahayi" ("Dear Sahayi", "Instructions for Sahayi").
  "das" stays in the list for older text.
- `screen.py` skips the assistant's own window by its title, now "Sahayi".
- Tool descriptions changed, so the pinned bundle hashes in `tests/test_bundles.py` were updated: the
  first turn after this misses Groq's prompt cache once.
- The Malayalam part of the startup box has no letter-spacing, which would pull vowel signs apart.
**Alternatives:** keep DAS (clashes with the surname); rename the folder and packages too (much churn,
breaks paths, logs and stored logins for no user-visible gain).
**README image:** `docs/images/dashboard.png` (it showed "DAS") is deleted; the README now shows
`docs/images/sahayi-demo.gif` (listening, thinking, speaking in Malayalam, approval, compact mode).
`docs/design/loading-mockup.png` still says "DAS" and stays as design history.
**Not done:** a custom "Sahayi" wake word is a future step.

**Tests (7 Dec):** 1525 Python passed (29 skipped; +3 guard cases), 52 UI passed, UI build OK.

## Repo cleanup (2026-12-07)
- **Licence:** MIT (`LICENSE`, "Copyright (c) 2026 Alphin Das"). README says dependencies keep their
  own licences and Piper (GPL-3.0) is installed separately, not bundled. Alternative: Apache 2.0
  (adds a patent grant; more text than a personal project needs).
- **No real people in examples:** the contact "Pavani" is now "Meera" (contacts.py docstring,
  test_mail_calendar.py, test_models_live.py); the misheard address "alphinbas at gmail" is now
  "someone at gmail" (mail_calendar.py, this file, tests). The tests check the same things.
- **History files moved:** `PROMPTS.md` -> `docs/history/PROMPTS.md` (with a first line saying plans
  changed later); `das.py` -> `legacy/das.py` (top comment: not used by Sahayi). Nothing imported it;
  `.env.example`, `player.py` and `test_wake.py` now say `legacy/das.py`. Older entries in this file
  still say `das.py`: they describe the time they were written.
- **CLAUDE.md** describes Sahayi as it is now: name, "Hey Jarvis" (pre-trained openWakeWord), no WSL,
  the real folder layout, the commit check with `'data/`. The rules are unchanged.
- **README:** "Demo video: coming soon" removed; test count updated.

**Tests (7 Dec):** 1525 Python passed (29 skipped), 52 UI passed. No Groq calls.
