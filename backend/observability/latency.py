"""Time every stage of one turn, print one line, and append it to logs/latency.jsonl.

Stages (all in milliseconds):
  wake             how long the wake-word model took to score the audio that woke DAS
  vad              how long DAS waited after you stopped talking, before it decided you
                   had finished (this is the silence rule, about 1200 ms)
  stt              the Sarvam speech-to-text call
  llm_first_token  from sending the question to the FIRST thing the model sends back in
                   its first request: a word of the answer or the start of a tool call.
                   (Its private reasoning does not count, and later requests, made after
                   tools ran, are never included.)
  tools            total time spent running tools (waiting for your approval is NOT included)
  tts_first_audio  from asking Sarvam for the first sentence to hearing it
  total            from the moment you stopped talking to the first sound of the reply,
                   minus any time the USER spent answering an approval before that sound
  approval_wait    (log only) total time the user took to answer approvals: from DAS
                   finishing its question until the answer

Also in the log (when known): route, route_reason, model, models, escalated, nudged, prompt_tokens,
cached_tokens, completion_tokens, stt_engine, tts_engine.

Counts: stt_calls and tts_calls are how many Sarvam requests the turn used; tool_calls
is how many tools ran.
"""

import json
import threading
import time
from datetime import datetime

from backend import config
from backend.observability import trace

STAGES = ["wake", "vad", "stt", "llm_first_token", "tools", "tts_first_audio", "total"]


class TurnTimer:
    def __init__(self, log_path=None):
        self.log_path = log_path or config.LATENCY_LOG
        self.values = {}                    # stage -> milliseconds
        self.counts = {"stt_calls": 0, "tts_calls": 0, "tool_calls": 0}
        self.extra = {}                     # for example {"interrupted": True}
        self.waits = []                     # (start, end) perf_counter times the USER kept DAS waiting
        self._started = {}
        self._lock = threading.Lock()       # the LLM and TTS threads write here too

    def set(self, stage, ms):
        with self._lock:
            self.values[stage] = round(ms)

    def add(self, stage, ms):
        """Add to a stage that can happen several times (for example tools)."""
        with self._lock:
            self.values[stage] = round(self.values.get(stage, 0) + ms)

    def add_wait(self, start, end):
        """The user was answering (an approval). That time is not DAS being slow."""
        with self._lock:
            self.waits.append((start, end))
            self.values["approval_wait"] = round(sum(e - s for s, e in self.waits) * 1000)

    def waited_between(self, start, end):
        """Milliseconds of user waiting that fall between two perf_counter() times."""
        with self._lock:
            overlap = sum(max(0.0, min(e, end) - max(s, start)) for s, e in self.waits)
        return overlap * 1000

    def start(self, stage):
        with self._lock:
            self._started[stage] = time.perf_counter()

    def start_once(self, stage):
        """Start a stage only if it was not started (or finished) before. For "the first
        time DAS asks for speech this turn", whichever line that is."""
        with self._lock:
            if stage not in self._started and stage not in self.values:
                self._started[stage] = time.perf_counter()

    def stop(self, stage, at=None):
        """Stop a stage that was started (at = a perf_counter() time, default now).
        Only the first stop counts."""
        with self._lock:
            began = self._started.pop(stage, None)
            if began is not None and stage not in self.values:
                ended = time.perf_counter() if at is None else at
                self.values[stage] = max(0, round((ended - began) * 1000))

    def count(self, name):
        with self._lock:
            self.counts[name] += 1

    def line(self):
        parts = []
        for stage in STAGES:
            value = self.values.get(stage)
            parts.append(f"{stage} {value} ms" if value is not None else f"{stage} -")
        parts.append(f"stt_calls {self.counts['stt_calls']}")
        parts.append(f"tts_calls {self.counts['tts_calls']}")
        parts.append(f"tool_calls {self.counts['tool_calls']}")
        extra = self.extra
        if extra.get("model"):
            parts.append(f"model {'+'.join(extra.get('models') or [extra['model']])}")
            parts.append(f"tokens: prompt {extra.get('prompt_tokens', 0)} (cached "
                         f"{extra.get('cached_tokens', 0)}), completion {extra.get('completion_tokens', 0)}")
        offline = [extra[key] for key in ("stt_engine", "tts_engine") if extra.get(key) not in (None, "sarvam")]
        if offline:
            parts.append("offline " + "+".join(offline))
        return "[DAS] latency: " + " | ".join(parts)

    def record(self):
        row = {"time": datetime.now().isoformat(timespec="seconds")}
        for stage in STAGES:
            row[stage] = self.values.get(stage)
        row["approval_wait"] = self.values.get("approval_wait")
        row.update(self.counts)
        row.update(self.extra)
        return row

    def finish(self):
        """Print the line and append one JSON row. Never raises: a full disk
        must not break a voice turn."""
        print(self.line())
        trace.send_turn(self.record())     # timings and token counts only; off without keys
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(self.record()) + "\n")
        except OSError as e:
            print(f"[DAS] Could not write the latency log: {e}")
