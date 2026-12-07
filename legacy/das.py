# First single-file prototype, kept for history. Not used by Sahayi.
"""
DAS - Phase 1: wake word -> listen -> understand -> reply out loud.
English + Malayalam. Runs on Windows.

Flow:
  1. Listen quietly for the wake word (openWakeWord, runs on CPU).
  2. Record what you say until you stop talking.
  3. Speech -> text with Sarvam (auto-detects English / Malayalam / mixed).
  4. Text -> reply with an LLM on Groq (remembers the conversation).
  5. Reply -> voice with Sarvam, in the same language you spoke.
"""

import base64
import io
import os
import time

import numpy as np
import requests
import sounddevice as sd
import soundfile as sf
from dotenv import load_dotenv
from groq import Groq
from openwakeword.model import Model
from openwakeword.utils import download_models

load_dotenv()

# ---------- settings ----------
SAMPLE_RATE = 16000          # openWakeWord and Sarvam both like 16 kHz
FRAME = 1280                 # 80 ms chunks, what openWakeWord expects
WAKE_MODEL = os.getenv("DAS_WAKE_MODEL", "hey_jarvis")   # swap to your hey_das.onnx later
WAKE_THRESHOLD = float(os.getenv("DAS_WAKE_THRESHOLD", "0.5"))
SILENCE_LEVEL = int(os.getenv("DAS_SILENCE_LEVEL", "500"))  # raise if your room is noisy
SILENCE_SECONDS = 1.2        # stop recording after this much quiet
MAX_COMMAND_SECONDS = 12
LLM_MODEL = os.getenv("DAS_LLM_MODEL", "openai/gpt-oss-120b")
TTS_SPEAKER = os.getenv("DAS_TTS_SPEAKER", "shubh")

SARVAM_KEY = os.environ["SARVAM_API_KEY"]
groq = Groq(api_key=os.environ["GROQ_API_KEY"])

SYSTEM_PROMPT = (
    "You are Sahayi, the personal voice assistant of Alphin Das, an AI engineer in Kerala. "
    "You speak out loud, so reply in 1-3 short spoken sentences. No markdown, no lists, no emojis. "
    "Always reply in the same language the user spoke: if they spoke Malayalam, reply in "
    "Malayalam script; if English, reply in English; if mixed, reply in simple Malayalam."
)
history = [{"role": "system", "content": SYSTEM_PROMPT}]


# ---------- 1. wake word ----------
def load_wake_model():
    if WAKE_MODEL.endswith(".onnx"):
        return Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")
    download_models([WAKE_MODEL])
    return Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")


def wait_for_wake_word(model):
    print("\n[DAS] Sleeping... say the wake word.")
    model.reset()
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16") as stream:
        while True:
            frame, _ = stream.read(FRAME)
            scores = model.predict(frame.flatten())
            if max(scores.values()) >= WAKE_THRESHOLD:
                print("[DAS] Awake!")
                return


# ---------- 2. record until you stop talking ----------
def record_command():
    print("[DAS] Listening...")
    chunks, quiet_time, heard_voice = [], 0.0, False
    start = time.time()
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16") as stream:
        while time.time() - start < MAX_COMMAND_SECONDS:
            frame, _ = stream.read(FRAME)
            chunks.append(frame.copy())
            loudness = np.abs(frame).mean()
            if loudness > SILENCE_LEVEL:
                heard_voice, quiet_time = True, 0.0
            else:
                quiet_time += FRAME / SAMPLE_RATE
            if heard_voice and quiet_time >= SILENCE_SECONDS:
                break
    if not heard_voice:
        return None
    return np.concatenate(chunks)


# ---------- 3. speech -> text (Sarvam) ----------
def speech_to_text(audio):
    buf = io.BytesIO()
    sf.write(buf, audio, SAMPLE_RATE, format="WAV", subtype="PCM_16")
    buf.seek(0)
    r = requests.post(
        "https://api.sarvam.ai/speech-to-text",
        headers={"api-subscription-key": SARVAM_KEY},
        files={"file": ("command.wav", buf, "audio/wav")},
        data={"model": "saaras:v4", "language_code": "unknown"},
        timeout=30,
    )
    r.raise_for_status()
    body = r.json()
    return body.get("transcript", "").strip(), body.get("language_code") or "en-IN"


# ---------- 4. think (Groq LLM) ----------
def think(user_text):
    history.append({"role": "user", "content": user_text})
    resp = groq.chat.completions.create(
        model=LLM_MODEL,
        messages=[history[0]] + history[1:][-20:],  # system prompt + last 20 turns
        max_tokens=1024,
        temperature=0.6,
        reasoning_effort="low",
    )
    reply = (resp.choices[0].message.content or "").strip()
    history.append({"role": "assistant", "content": reply})
    return reply


# ---------- 5. text -> voice (Sarvam) ----------
def speak(text, language_code):
    lang = language_code if language_code in ("ml-IN", "en-IN") else "en-IN"
    r = requests.post(
        "https://api.sarvam.ai/text-to-speech",
        headers={"api-subscription-key": SARVAM_KEY, "Content-Type": "application/json"},
        json={
            "text": text[:2500],
            "language_code": lang,
            "model": "bulbul:v3",
            "speaker": TTS_SPEAKER,
            "speech_sample_rate": 22050,
        },
        timeout=30,
    )
    r.raise_for_status()
    for clip in r.json()["audios"]:
        data, rate = sf.read(io.BytesIO(base64.b64decode(clip)))
        sd.play(data, rate)
        sd.wait()


# ---------- main loop ----------
def main():
    wake = load_wake_model()
    print("[DAS] Ready. Press Ctrl+C to quit.")
    while True:
        try:
            wait_for_wake_word(wake)
            audio = record_command()
            if audio is None:
                print("[DAS] Didn't hear anything.")
                continue
            t0 = time.time()
            text, lang = speech_to_text(audio)
            if not text:
                continue
            print(f"[You ({lang})] {text}")
            reply = think(text)
            print(f"[DAS] {reply}   ({time.time() - t0:.1f}s to think)")
            speak(reply, lang)
        except KeyboardInterrupt:
            print("\n[DAS] Bye!")
            break
        except Exception as e:  # keep DAS alive if one request fails
            print(f"[DAS] Error: {e}")


if __name__ == "__main__":
    main()
