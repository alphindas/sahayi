# Sahayi - Personal Voice AI Agent
Sahayi (സഹായി) is Malayalam for "helper".
A voice assistant for one Windows PC that understands English and Malayalam, does real work with
tools, asks before anything leaves the PC, and answers aloud.

Wake word: 'Hey Jarvis' (a custom 'Sahayi' wake word is a future step).

![Sahayi: listening, thinking, speaking in Malayalam, asking for approval, compact mode](docs/images/sahayi-demo.gif)

- Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Why it is built this way: [docs/DECISIONS.md](docs/DECISIONS.md)
- 60-second demo script: [docs/DEMO.md](docs/DEMO.md)

## What Sahayi does
Say the wake word, then speak in English, Malayalam, or a mix of the two. Sahayi replies in the
language you used.

| Ability | English example | Malayalam example |
|---|---|---|
| Open apps and sites, volume, screenshots | "Turn the volume up" | ക്രോം തുറക്കൂ, ശബ്ദം കുറയ്ക്കൂ |
| Wi-Fi, Bluetooth, brightness, dark mode, lock | "Turn on dark mode" | വൈഫൈ ഓൺ ആക്കൂ |
| Timers, alarms, reminders, notes, to-dos | "Set a timer for ten minutes" | പത്ത് മിനിറ്റ് ടൈമർ വെക്കൂ |
| Web search, weather, sums, unit and money conversion | "How many cents is 2 acres?" | 10 കിലോമീറ്റർ എത്ര മൈൽ ആണ്? |
| Gmail and Google Calendar (asks before sending or adding) | "Do I have any new emails?" | നാളത്തെ എന്റെ ഷെഡ്യൂൾ എന്താണ്? |
| WhatsApp drafts (you tap Send) | "Message Rahul that I'm late" | വാട്സ്ആപ്പ് തുറക്കൂ |
| Music and video on YouTube | "Play a Malayalam song" | യൂട്യൂബിൽ ഒരു മലയാളം പാട്ട് വെക്കൂ |
| Long-term memory, morning briefing | "Remember that my bike is red" | ഇന്നത്തെ എന്റെ ദിവസം എങ്ങനെയാണ്? |
| Job search with a tailored resume (never applies) | "Find AI jobs in Kochi" | എനിക്ക് പറ്റിയ പുതിയ ജോലികൾ കണ്ടുപിടിക്കൂ |
| Coding jobs in your own projects | "Ask Claude Code to run the tests" | |
| Find files, summarize what is on screen | "Find my electricity bill" | എന്റെ ഇലക്ട്രിസിറ്റി ബിൽ ഫയൽ കണ്ടുപിടിക്കൂ |

You can also type to Sahayi, interrupt it while it talks, and keep talking without the wake word
for a follow-up.

## Results
| What | Result | How it was measured |
|---|---|---|
| Right tool chosen | **99 %** (101 of 102 commands) on each of **2 runs** (6 and 7 Dec 2026), measured before the "claimed but didn't act" fix below | `evals/run_evals.py`. Typed text, tools not run. 10 of the 102 are real Sarvam output of Malayalam speech |
| Malayalam speech to text, held-out set | CER **4.9 %** normalized, **37.5 %** raw | 10 new sentences, 27 words, one speaker, Sarvam saaras:v4 (`evals/wer/`) |
| Stop talking -> first sound | median **5.4 s**, p95 **9.7 s** | 208 voice turns with a full timing, 2-5 Dec 2026 (`evals/latency_report.py`) |
| Automated tests | **1,525 Python** (29 skipped) + **52 UI**, all passing on 7 Dec 2026 | `pytest` and `npm test` |

**Tool choice.** The two misses were different: on 6 Dec "How many cents is 2 acres?" was answered
correctly ("200 cents") without the conversion tool; on 7 Dec "ശബ്ദം കുറയ്ക്കൂ" (turn the volume down)
was answered "ശബ്ദം കുറയ്ക്കുന്നു" ("lowering the volume") with no tool call, so nothing happened. The
second one is now caught in code (see Safety design). Its effect is not measured yet.

**Malayalam speech.** Characters (CER) lead because Malayalam words join and split freely
("ഓണാക്കണം" / "ഓൺ ആക്കണം"), and WER counts one split as two errors. **Raw** counts an English word
written in Malayalam letters ("alarm" / "അലാറം") as wrong; **normalized** accepts the pairs in
`evals/wer/run_wer.py`, a list written from a first set of 30 sentences and then frozen. On that first
set CER is 1.3 % normalized and 39.4 % raw, but the list was fitted to it, so the held-out number is the
fair one. Held-out WER: 51.9 % normalized, 88.9 % raw (mostly words split apart).

**Where the time goes** (same 2-5 Dec turns):

| Stage | Median | p95 |
|---|---:|---:|
| Waiting for silence (end of speech, a fixed rule) | 1.2 s | 1.2 s |
| Speech to text (Sarvam) | 1.0 s | 2.3 s |
| Model, first token (Groq) | 0.8 s | 1.5 s |
| Text to speech, first audio (Sarvam) | 1.3 s | 2.5 s |

Each stage is its own median, so they do not add up to the total; the time between stages (for
example the model finishing its first sentence) is not a stage of its own. With the 11 turns of
7 Dec added, the total is median 5.4 s, p95 10.1 s (219 turns).

## Architecture
```mermaid
flowchart LR
  subgraph pc["Python backend, on this PC"]
    wake["Wake word<br/>openWakeWord"] --> vad["End of speech<br/>silero-vad"]
    vad --> stt["Speech to text<br/>Sarvam / faster-whisper"]
    stt --> router{"Router<br/>small or big model"}
    router --> llm["LLM on Groq<br/>gpt-oss-20b / 120b"]
    llm -->|tool call| gate{"Approval gate<br/>needs a yes?"}
    gate -->|"yes, or not needed"| tools["Tools<br/>PC, web, mail, calendar,<br/>notes, memory, jobs, Claude Code"]
    tools --> guard["Injection guard<br/>outside text marked as data"]
    guard -->|tool result| llm
    llm -->|"reply, one sentence at a time"| tts["Text to speech<br/>Sarvam / Piper"]
  end
  mic["Microphone"] --> wake
  tts --> spk["Speaker"]
  pc <-->|"WebSocket, this PC only:<br/>state, captions, Approve / Cancel"| ui["Electron UI<br/>particle orb + dashboard"]
  pc -.->|"timings and token counts only"| lf["Langfuse tracing<br/>optional"]
```

- **Router** (`backend/brain/router.py`): word rules send chit-chat and one simple command to the small
  model, and mail, calendar, messages, several steps and translations to the big one. The small model's
  first reply is held back and checked before anything is said or run; a bad one goes to the big model.
- **Streaming:** each sentence is spoken as soon as it is complete. You can interrupt Sahayi while it talks.
- **Fallbacks:** when a Groq model's daily limit is used up, the next model is tried. When Sarvam fails,
  the offline voice (faster-whisper, Piper) takes over.

## Safety design
- **A yes before anything leaves or changes outside the PC.** Sending mail, adding calendar events,
  deleting something of yours, and starting a Claude Code job that can write files all ask first, on
  screen and aloud. Code decides this, not the model. Silence or a lost connection is a no. WhatsApp only
  opens a draft; the job agent never applies anywhere.
- **Sensitive data is blocked before the LLM.** "Remember my password / PIN / card number..." is
  refused in code before the model or the log sees it. A mail that looks like a security code (OTP) is
  never read aloud and its text never reaches the model.
- **Injection guard.** Web pages, mail, files and the clipboard reach the model wrapped in a random
  marker, as data only. Known injection wording adds a warning. After reading outside text, even harmless
  local actions ask first, and tools that send something out ask first once private text (mail, notes) is
  in the turn.
- **Claimed but didn't act.** A reply that says it is doing something ("Lowering the volume",
  "ശബ്ദം കുറയ്ക്കുന്നു") without a tool call is held back, and the model is asked once more to call the tool
  (`backend/brain/claims.py`, word lists in English and Malayalam).
- **Secrets stay on the PC.** Keys live in `.env`, contacts, resume and the Google client in `secrets/`
  (both gitignored); the Google login is in Windows Credential Manager. Email addresses and phone numbers
  come only from your contacts file, never from speech or the model. The UI connection accepts only this
  PC, with a token. Tracing sends only stage timings, the model name and token counts (a test checks it).
- **Claude Code jobs are fenced in.** They run only in projects you listed, with only the tools of the
  level you chose, with `secrets/`, `.env` and ignored files denied, and no commit, push, delete, install or
  network commands. Their Anthropic API variables are removed, so they use your own Claude Code login.

**What leaves the PC:** your speech goes to Sarvam. The text of a request goes to Groq, with what is
needed to answer it (for example a mail you asked about, or matching memories). Searches go to Tavily,
mail and calendar to Google, weather to Open-Meteo, and only the word "USD" to the exchange-rate service.
The wake word, end-of-speech detection, memory search and job scoring run on the PC.

## Engineering stories
**The 10-second first answer.** After every start, the first answer took about 10 s; later ones were
fast. Measuring each connection showed that every IPv6 connect on this PC timed out, while IPv4 answered
in 20-80 ms. DNS lists IPv6 first for Groq and Google, so the Groq client waited 5 s on each of two IPv6
addresses, and the Google client gave up after the first one and never tried IPv4. The fix wraps
`socket.getaddrinfo` once so IPv4 addresses come first; nothing is removed, so an IPv6-only network still
works (`backend/net.py`). First token on the first turn: 10.9 s -> 0.67 s.

**The startup hang.** Started by the desktop app, Sahayi printed "UI server" and never "Ready". The app keeps
Sahayi's stdin open as a life line, and `git`, run by a project check just before "Ready", inherited that
pipe. The 20 s timeout killed only Git's `git.exe` wrapper; the real git kept the output pipe open, so
Python waited for ever. It began the day the first project was added to the Claude Code list. The fix
moves the pipe to a private handle that no child can inherit and points stdin at NUL; child processes now
write to temporary files and the whole process tree is killed on timeout (`backend/proc.py`). Both are
covered by tests that reproduce the pipe.

**Sarvam dropped a spoken "18".** In the Malayalam speech test, one sentence had "18" said as a
Malayalam word, and the transcript simply left it out. The clip was not broken: a re-recording of the
same sentence was transcribed correctly. The official score keeps the miss instead of the better second
try. Since spoken numbers cannot be fully trusted, every timer, alarm and reminder is confirmed aloud with
the time from the tool result, and an alarm without AM or PM asks "morning or evening?".

## Honest limits
- **Windows only.** Built and tested on one Windows 11 PC for one user; not packaged for others.
- **Alarms and reminders ring only while the PC is awake** and Sahayi is running. One found more than
  2 minutes late is never rung late; Sahayi says "you missed..." the next time you talk to it.
- **The offline voice understands English only**, and takes about 10 s per command on this laptop.
  Without internet the model cannot answer at all, because it runs on Groq.
- **The speech numbers come from one speaker** with one microphone: 40 sentences in all, 27 words in the
  held-out set. They are not a benchmark.
- **Tool choice is n = 2 runs**, on typed text, with tools not run. The "claimed but didn't act" check uses
  word lists, so it can miss new phrasings, and it cannot catch a correct answer given without the tool
  (the 6 Dec miss).
- The injection warning matches known wording and can be fooled; the approval gate is the real
  protection, and it depends on you reading the question.
- A Claude Code job at level "run" is not a sandbox: tests execute the project's code.
- Free tiers: when Groq's daily limits are used up, Sahayi uses a weaker model or stops. The Google login is
  in testing mode and must be repeated about weekly.

## Setup
Needs Windows 11, Python 3.11, Node.js (for the UI), and a microphone.

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env                                (then fill in the keys below)
.venv\Scripts\python -m backend.audio.local_models     (offline voice, about 620 MB, once)
cd ui ; npm install ; npm start                        (the desktop app; it starts the backend)
```
To run without the app: `.venv\Scripts\python -m backend.main` (not both at once: they share port 8765).
`npm run autostart:on` in `ui` starts Sahayi hidden in the tray at Windows login.

**Keys in `.env`** (see `.env.example` for every optional setting):

| Key | Needed for |
|---|---|
| `GROQ_API_KEY` | the LLM (required) |
| `SARVAM_API_KEY` | speech to text and text to speech, including Malayalam (required) |
| `TAVILY_API_KEY` | web search and job search |
| `YOUTUBE_API_KEY` | optional: "play ... on YouTube" picks the video itself |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | optional tracing |

Gmail and Calendar also need `secrets/google_client.json` and one login:
`.venv\Scripts\python -m backend.tools.google_auth`. Contacts go in `secrets/contacts.json`.

**Measure it yourself:**
```
.venv\Scripts\python -m pytest
cd ui ; npm test
.venv\Scripts\python -m evals.run_evals --runs 1     (uses your Groq quota)
.venv\Scripts\python -m evals.wer.run_wer            (uses Sarvam credits)
.venv\Scripts\python -m evals.latency_report
```

## Credits and licences
Sahayi's own code is MIT. Dependencies keep their own licences; Piper (piper-tts) is GPL-3.0 and is installed separately, not bundled.

- **Malayalam offline voice:** Piper voice trained on the IMaSC corpus (Gopinath, Thennal, Nair,
  Swaraj, Sachin, 2022; thennal.net). The model is released under Apache 2.0 on the author's page; the
  IMaSC data is CC BY-SA 4.0. The download itself states no licence, so ask the author before any
  commercial use.
- **Piper** (`piper-tts`) is GPL-3.0-or-later. Fine for personal use; a distributed bundle of Sahayi with
  Piper would have to follow the GPL.
- **English offline voice:** Piper `en_US-ljspeech-medium` (LJ Speech, public domain).
  **Offline speech to text:** faster-whisper `small` (MIT).
- **Exchange rates:** [Rates By Exchange Rate API](https://www.exchangerate-api.com), from the free
  open.er-api.com address.
- **Weather:** [Open-Meteo](https://open-meteo.com).
- Speech: Sarvam (saaras, bulbul). LLM: Groq. Wake word: openWakeWord. End of speech: silero-vad.
