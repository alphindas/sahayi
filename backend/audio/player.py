"""Play speech clips through one always-open output stream.

Clips wait in a queue. stop() empties the queue, so the next 20 ms block is silence:
that is how barge-in stops DAS almost instantly.
"""

import threading
import time
from collections import deque

import numpy as np
import sounddevice as sd

OUTPUT_RATE = 22050
BLOCK = 441            # 20 ms at 22050 Hz


def resample(data, from_rate, to_rate):
    """Plain linear resampling. Only used if Sarvam ever returns another rate."""
    if from_rate == to_rate or len(data) == 0:
        return data
    new_length = max(1, int(len(data) * to_rate / from_rate))
    positions = np.linspace(0, len(data) - 1, new_length)
    return np.interp(positions, np.arange(len(data)), data).astype(np.float32)


def trim_trailing_silence(clips, keep_seconds=0.04, threshold=0.01):
    """Sarvam adds about 150-180 ms of silence after every sentence. For a question that
    waits for an answer, that silence is time the user may already be answering in, so cut
    it (keeping a short natural tail). clips: list of (samples, rate). Returns a new list."""
    if not clips:
        return clips
    data, rate = clips[-1]
    data = np.asarray(data, dtype=np.float32)
    loud = np.nonzero(np.abs(data if data.ndim == 1 else data.mean(axis=1)) > threshold)[0]
    if len(loud):
        end = min(len(data), int(loud[-1]) + 1 + int(keep_seconds * rate))
        data = data[:end]
    return clips[:-1] + [(data, rate)]


class Player:
    def __init__(self):
        self._lock = threading.Lock()
        self._clips = deque()          # (text, float32 samples)
        self._current = None           # samples being played
        self._position = 0
        self._stream = None
        self.started_texts = []        # sentences whose first sample reached the speaker
        self.first_audio_at = None     # time.perf_counter() of the first sound this turn
        self.level = 0.0               # loudness 0..1 of the last block, for the UI

    def is_open(self):
        return self._stream is not None

    def output_latency(self):
        """Seconds between handing a block to the device and hearing it."""
        try:
            return float(self._stream.latency) if self._stream is not None else 0.05
        except Exception:
            return 0.05

    def start(self):
        """Open the speaker. It is opened only for a reply and closed before DAS listens
        for the wake word, like legacy/das.py. (This was tested as a cause of missed wakes and
        ruled out; it is kept because nothing should play while DAS listens.)"""
        if self._stream is not None:
            return
        self._stream = sd.OutputStream(
            samplerate=OUTPUT_RATE,
            channels=1,
            dtype="float32",
            blocksize=BLOCK,
            latency="low",
            callback=self._on_audio,
        )
        self._stream.start()

    def close(self):
        if self._stream is not None:
            stream, self._stream = self._stream, None
            stream.stop()     # lets the last 20-40 ms already in the device finish
            stream.close()
            self.level = 0.0

    def new_turn(self):
        """Forget the last turn's bookkeeping."""
        with self._lock:
            self._clips.clear()
            self._current = None
            self.started_texts = []
            self.first_audio_at = None

    def add(self, text, clips):
        """Queue one sentence. clips is a list of (samples, sample_rate)."""
        parts = []
        for data, rate in clips:
            data = np.asarray(data, dtype=np.float32)
            if data.ndim > 1:
                data = data.mean(axis=1)
            parts.append(resample(data, rate, OUTPUT_RATE))
        if not parts:
            return
        with self._lock:
            self._clips.append((text, np.concatenate(parts)))

    def stop(self):
        """Silence from the next block on (at most ~20 ms)."""
        with self._lock:
            self._clips.clear()
            self._current = None

    def is_idle(self):
        with self._lock:
            return self._current is None and not self._clips

    def spoken_texts(self):
        with self._lock:
            return list(self.started_texts)

    def _on_audio(self, outdata, frames, time_info, status):
        """Runs on sounddevice's thread every 20 ms, so it must be quick."""
        out = outdata[:, 0]
        out[:] = 0.0
        filled = 0
        with self._lock:
            while filled < frames:
                if self._current is None:
                    if not self._clips:
                        break
                    text, self._current = self._clips.popleft()
                    self._position = 0
                    self.started_texts.append(text)
                    if self.first_audio_at is None:
                        self.first_audio_at = time.perf_counter()
                take = min(frames - filled, len(self._current) - self._position)
                out[filled:filled + take] = self._current[self._position:self._position + take]
                filled += take
                self._position += take
                if self._position >= len(self._current):
                    self._current = None
        if filled:
            rms = float(np.sqrt(np.mean(out[:filled] ** 2)))
            self.level = min(1.0, rms * 4)
        else:
            self.level = 0.0
