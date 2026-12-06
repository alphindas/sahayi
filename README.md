# DAS - Personal Voice AI Agent
Wake word -> listen (English + Malayalam) -> think -> act -> speak.

Repository: https://github.com/alphindas/delulu

DAS is a voice assistant for one Windows PC. It wakes on a wake word, understands English,
Malayalam and the two mixed, uses tools to do real work, and answers aloud. A desktop app with a
particle orb shows what it is doing.

- Design: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Why it is built this way: [docs/DECISIONS.md](docs/DECISIONS.md)
- 60-second demo script: [docs/DEMO.md](docs/DEMO.md)

## What it does
Timers, alarms, reminders, notes and to-dos; apps, volume, brightness, Wi-Fi, screenshots, finding
files; web search, weather, sums and conversions; Gmail and Google Calendar; WhatsApp drafts; media
and YouTube; long-term memory and a morning briefing; job search with a tailored resume; and
"ask Claude Code to..." in your own projects.

## Numbers

### Malayalam speech to text
| Test set (recorded 5 Dec 2026) | **CER normalized** | CER raw | WER normalized | WER raw |
|---|---:|---:|---:|---:|
| 30 sentences, 148 words (mapping **fitted on these**) | **1.3 %** | 39.4 % | 5.0 % | 44.6 % |
| Held-out: 10 new sentences, 27 words | **4.9 %** | 37.5 % | 51.9 % | 88.9 % |

- **Why characters lead:** Malayalam words join and split freely ("ഓണാക്കണം" / "ഓൺ ആക്കണം"). WER counts
  one such split as two errors, so it is unstable, especially on 27 words. CER here ignores spaces.
- **Raw** counts an English word written in Malayalam letters ("alarm" / "അലാറം") as wrong.
  **Normalized** accepts the pairs listed in `evals/wer/run_wer.py`. The list was written from the
  first set and then frozen; the held-out sentences use the same English words with new Malayalam
  words, so they say nothing about English words outside the list.
- One speaker, one microphone, Sarvam saaras:v4. Result files are in `evals/wer/`.

### Tool choice and speed
| What | Result | How it was measured |
|---|---|---|
| Right tool chosen | **99 %** (101 of 102 commands), 6 Dec 2026. n = 1; repeated runs pending | `evals/run_evals.py`, one run, text only (10 are real speech-to-text output); tools not run |
| Stop talking -> first sound, **all turns since 2 Dec 2026** (headline) | median **5.4 s**, p95 **9.7 s**, n = 219 | `evals/latency_report.py` |
| The same, since the IPv4 fix (5 Dec 2026) | median 5.9 s, n = 35 (small, see below) | `evals/latency_report.py` |

The one miss (#57) answered "200 cents" correctly without calling the tool.

**Where the time goes (median per stage):**

| Stage | Time |
|---|---|
| Waiting for silence (VAD, fixed) | 1.2 s |
| Speech to text | about 1.0 s |
| Model, first token | about 0.8 s |
| Text to speech, first audio | about 1.3 s |

**About the IPv4 fix.** On this PC, IPv6 connections used to hang; DAS has tried IPv4 first since 5 Dec 2026.
It removed a delay of about 10 s on the first request after start (first token 10.9 s -> 0.67 s on the first
turn). It did not change the median, because later turns already reused the open connection. The
35-turn sample after the fix is small and mostly tool-heavy test turns on fallback models, so its 5.9 s
median is not a clean comparison with the 219-turn headline.

## Architecture
```mermaid
flowchart LR
  mic[Microphone] --> wake[Wake word<br/>openWakeWord] --> vad[End of speech<br/>silero-vad]
  vad --> stt[Speech to text<br/>Sarvam / faster-whisper]
  stt --> router{Router<br/>word rules}
  router --> llm[LLM on Groq<br/>small or big model]
  llm <--> exec[Tool executor]
  exec --> gate{Needs a yes?}
  gate -->|yes given or not needed| tools[Tools: PC, web, mail, calendar,<br/>notes, memory, jobs, Claude Code]
  tools --> guard[Guard: outside text<br/>is marked as data] --> llm
  llm --> tts[Text to speech<br/>Sarvam / Piper] --> spk[Speaker]
  backend[Python backend] <-->|WebSocket, this PC only| ui[Electron orb UI]
  backend -.->|timings and token counts only| lf[Langfuse, optional]
```

## Safety
- **A yes before anything leaves or changes outside the PC.** Sending mail, deleting, and starting a
  Claude Code job that can write all ask first. Code decides this, not the model. Silence is a no.
- **Outside text is data.** Web pages, mail, files and the clipboard are wrapped with a random
  marker; after reading them, even harmless local actions ask first.
- **No guessed recipients.** Email addresses and phone numbers come only from your contacts file.
  WhatsApp opens a draft and never sends. The job agent never applies.
- **Secrets** stay in `.env` and `secrets/` (both gitignored); the Google login is in Windows
  Credential Manager. The UI connection accepts only this PC, with a token.
- **Claude Code jobs** run only in listed git projects, with only the tools of the chosen level,
  secrets and ignored files denied, and no commit, push, delete, install or network commands.
- **Tracing** sends only stage timings, the model name and token counts
  (`backend/observability/trace.py`, with a test).

## What leaves the PC
Your speech goes to Sarvam. The text of a request goes to Groq, together with what is needed to
answer it (for example a mail you asked about, or matching memories). Searches go to Tavily; mail and
calendar to Google; weather to Open-Meteo. The wake word, end-of-speech detection, memory search and
job scoring run on the PC.

## Honest limits
- Spoken numbers: Sarvam dropped '18' in one clip; a re-recording of the same sentence was correct, so
  numbers are not always reliable.
- One user, one Windows 11 PC. Not packaged for others.
- The model is remote: without internet DAS cannot answer. The offline voice understands English only.
- The wake word is currently "Hey Jarvis"; a custom "Hey DAS" model is not trained.
- Free tiers: Groq has daily and per-minute limits, and DAS then uses a weaker model or stops.
- Tool-choice accuracy is measured on typed text, so speech mistakes are not in it. The speech test
  is 40 sentences by one speaker. Neither is a benchmark.
- The injection warning matches known wording and can be fooled; the approval gate is the real
  protection, and it depends on you reading the question.
- A Claude Code job at level "run" is not a sandbox: tests execute the project's code.
- The Google login is in testing mode and must be repeated about weekly.

## Set up
```
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env                          (then add your keys)
.venv\Scripts\python -m backend.audio.local_models   (offline voice, about 620 MB, once)
.venv\Scripts\python -m backend.main
```

## Measure it yourself
```
.venv\Scripts\python -m pytest
.venv\Scripts\python -m evals.run_evals --runs 1     (uses your Groq quota)
.venv\Scripts\python -m evals.wer.record_clips       (see evals/wer/sentences.txt)
.venv\Scripts\python -m evals.wer.run_wer            (uses Sarvam credits)
.venv\Scripts\python -m evals.latency_report
```

## Data sources
- Weather: [Open-Meteo](https://open-meteo.com)
- Exchange rates: [Rates By Exchange Rate API](https://www.exchangerate-api.com)
