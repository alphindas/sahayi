# 60-second demo

## Before recording
- Restart Sahayi, so the side panel holds no earlier conversation. Close mail, WhatsApp and browser tabs.
- Do not ask for mail, calendar, notes, memories, contacts, jobs or the morning briefing: they would
  put private text on screen. Turn off Windows notifications.
- Say "good morning" once before recording, so the automatic briefing does not start.
- Frame only the Sahayi window (and the app it opens). Check the recording for names and paths.

## Script
| Time | You say or do | What shows |
|---|---|---|
| 0-6 s | Title card: "Sahayi: a Malayalam + English voice agent for Windows" | Orb sleeping |
| 6-16 s | "Hey Jarvis" ... "ഇന്ന് എറണാകുളത്തെ weather എങ്ങനെയുണ്ട്" | Wake burst, listening ripples, Malayalam captions, spoken answer |
| 16-24 s | "10 second timer വെക്കൂ" | Tool stream; the timer rings later in the video |
| 24-32 s | "Open Calculator", then "What is 18 percent of 250?" | Calculator opens; sum answered |
| 32-46 s | "Ask Claude Code to add a comment to the DAS readme" ... "No" | Approval card with folder and limits; nothing runs |
| 46-52 s | Open the side panel | Tool calls and latency per stage |
| 52-60 s | End card with the numbers below | |

## End card
- Right tool: **99 %** of 102 commands (101/102, n=1 run; repeated runs pending)
- Malayalam + English speech: 4.9 % character errors on held-out sentences (normalized; 37.5 % raw), 10 sentences, one speaker
- First sound: **5.4 s** median, 9.7 s p95 (219 turns since 2 Dec)
- **1,472 Python + 52 UI tests** pass (29 Python tests skipped)
- "Nothing is sent or changed outside the PC without a yes"
