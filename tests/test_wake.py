"""The wake word must get exactly the same audio, and give exactly the same scores, as
legacy/das.py (the first prototype).

tests/data/hey_jarvis_tts.wav is "Hey Jarvis" from the Windows voice Zira (16 kHz mono int16).
"""

import threading
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from backend import config, voice_loop
from backend.audio import player as player_module
from backend.audio import record, wake
from backend.turn import TurnResult

CLIP = Path(__file__).parent / "data" / "hey_jarvis_tts.wav"


@pytest.fixture
def model(monkeypatch):
    try:
        m = wake.load_wake_model()
    except Exception as e:     # no internet on first run, for example
        pytest.skip(f"wake model not available: {e}")
    # openWakeWord's reset() fills its buffer from unseeded np.random. Seed it, so both
    # paths start from the same state and the scores can be compared exactly.
    real_reset = m.reset

    def seeded_reset():
        np.random.seed(0)
        real_reset()
    monkeypatch.setattr(m, "reset", seeded_reset)
    return m


def make_audio():
    clip, rate = sf.read(CLIP, dtype="int16")
    assert rate == config.SAMPLE_RATE and clip.ndim == 1
    noise = np.random.default_rng(0).normal(0, 30, config.SAMPLE_RATE * 2).astype(np.int16)
    audio = np.concatenate([noise, clip, noise])
    return np.concatenate([audio, np.zeros((-len(audio)) % config.FRAME, np.int16)])


def das_py_scores(model, audio):
    """Exactly what legacy/das.py does: reset, then predict on each 1280-sample int16 frame."""
    model.reset()
    return [max(model.predict(audio[i:i + config.FRAME]).values())
            for i in range(0, len(audio), config.FRAME)]


class FeedAfterFlush(record.Microphone):
    """The real Microphone queue, fed through its real sounddevice callback as soon as
    wait_for_wake_word has flushed it. Frames go in as (1280, 1) int16, the shape
    sounddevice gives for mono."""

    def __init__(self, audio):
        super().__init__()
        self.audio = audio

    def flush(self):
        super().flush()
        for i in range(0, len(self.audio), config.FRAME):
            frame = self.audio[i:i + config.FRAME].reshape(-1, 1)
            self._on_audio(frame, config.FRAME, None, None)


def test_backend_wake_path_gives_the_same_scores_as_das_py(model, monkeypatch):
    audio = make_audio()
    expected = das_py_scores(model, audio)
    assert max(expected) >= config.WAKE_THRESHOLD         # the clip really is a wake word

    seen = []
    real_predict = model.predict

    def spy(frame):
        assert frame.dtype == np.int16 and frame.shape == (config.FRAME,)
        scores = real_predict(frame)
        seen.append(max(scores.values()))
        return scores
    monkeypatch.setattr(model, "predict", spy)

    wake.wait_for_wake_word(model, FeedAfterFlush(audio))

    # Same frames, same order, nothing dropped or repeated, no extra reset in between:
    # every score up to the wake must match legacy/das.py to the last digit.
    assert seen == expected[:len(seen)]
    assert seen[-1] >= config.WAKE_THRESHOLD


def test_wake_debug_prints_one_peak_per_second(capsys):
    debug = wake.WakeDebug()
    for score in [0.05] * 12 + [0.3, 0.7] + [0.0] * 10:
        debug.add(score)
    out = capsys.readouterr().out.strip().splitlines()
    assert out == [f"[DAS] wake peak 0.700 (threshold {config.WAKE_THRESHOLD})"]   # quiet second printed nothing


# ---------- the fix: no speaker stream while waiting for the wake word ----------
class FakeOutputStream:
    opened = 0

    def __init__(self, **kwargs):
        FakeOutputStream.opened += 1

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


def test_speaker_is_closed_whenever_dass_waits_for_the_wake_word(monkeypatch):
    monkeypatch.setattr(player_module.sd, "OutputStream", FakeOutputStream)
    assistant = voice_loop.Assistant()
    assistant.mic = record.Microphone()
    assistant.player = player_module.Player()
    assistant.agent = assistant.wake = assistant.vad = None
    assistant.conversation_on = False      # every round starts at the wake word
    open_while_waiting = []

    def fake_wait(model, mic, interrupt=None):
        open_while_waiting.append(assistant.player.is_open())
        return 5.0

    class FakeTurn:
        def __init__(self, *args, **kwargs):
            self.ctx = type("Ctx", (), {"private": False})()

        def run(self, user_text=None, fixed_reply=None):
            assert assistant.player.is_open()      # open while DAS speaks
            return TurnResult(False, "Hi.", None)

    monkeypatch.setattr(voice_loop, "wait_for_wake_word", fake_wait)
    monkeypatch.setattr(voice_loop, "record_command", lambda mic, vad, preroll=None: (np.zeros(1), 1.2))
    monkeypatch.setattr(voice_loop, "speech_to_text", lambda audio: ("hello", "en-IN"))
    monkeypatch.setattr(voice_loop, "Turn", FakeTurn)
    monkeypatch.setattr(voice_loop, "WAKING_SECONDS", 0)
    monkeypatch.setattr(voice_loop.TurnTimer, "finish", lambda self: None)

    for _ in range(3):
        assistant.one_round(False, None)
    assert open_while_waiting == [False, False, False]
    assert not assistant.player.is_open()
    assert FakeOutputStream.opened == 3
