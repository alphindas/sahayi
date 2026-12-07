Build history: the prompts used phase by phase. Some plans changed later; see DECISIONS.md.

# Prompts to paste into Claude Code (one phase at a time)

Start every session in the das folder so Claude Code reads CLAUDE.md.

## Phase 2 — Backend + speed
Read CLAUDE.md and das.py. Phase 2: restructure das.py into the backend/ layout in
CLAUDE.md, keeping it working at every step. Add: sentence-by-sentence streaming
(LLM streams, each finished sentence is sent to TTS while the next is generated),
barge-in (if I start speaking while DAS talks, it stops and listens), silero-vad for
end-of-speech, latency logging per stage (wake, STT, first token, first audio).
First explain your plan simply and list the decisions I need to make. Don't code yet.

## Phase 3 — Particle UI
Read CLAUDE.md, section "Particle UI — design spec". Build the Electron + React +
Three.js app in ui/. The backend sends state + mic level + speech level over a
WebSocket from backend/main.py. Make the orb a GPU particle system (~20k particles,
custom shaders, 60 fps) with smooth transitions between every state in the table.
Add live captions with Noto Sans Malayalam, a hidden side panel, and a tray icon.
Start with a demo mode that cycles through all states without the backend so I can
judge the look first. Explain the plan first.

## Phase 4 — Tools + MCP + safety
Add tool calling to brain/agent.py. Build tools/pc.py and tools/web.py as MCP servers.
Build safety/approve.py (spoken "yes"/"haan"/"sheri" or UI button) and safety/guard.py.
Add 20 test commands to evals/commands.jsonl and a run_evals.py that reports tool-choice
accuracy. Explain the plan first.

## Phase 5 — Email + calendar
Google OAuth on Windows, Gmail read/summarize/draft/send (send needs approval), Calendar
read/create (create needs approval). Add 10 eval commands.

## Phase 6 — Job agent
Tools to search recent jobs, score them against my resume, tailor the resume (follow my
resume rules), and draft recruiter messages. Never apply or send without approval.

## Phase 7 — Coding help
Run commands in WSL through wsl.exe (allow-list of safe commands, others need approval)
and drive the Claude Code CLI by voice. Read results back in short spoken summaries.

## Phase 8 — Memory + daily briefing
SQLite + vector search memory of my projects and preferences (I can say "forget that").
8 AM briefing: new emails, calendar, job replies, GitHub notifications. Proactive notices
in the UI.

## Phase 9 — Proof
Expand evals to 50+ commands, measure Malayalam STT accuracy on 30 recorded clips,
latency p50/p95 per stage, Langfuse traces. Write README with real numbers, an
architecture diagram and the decisions log. Help me script a 60-second demo video.
