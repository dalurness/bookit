"""Stage 10: text to speech.

Two backends behind one interface:
- "http": any OpenAI-compatible /v1/audio/speech server, such as Kokoro-FastAPI
  on the homelab or llama-swap in front of it.
- "local": Kokoro-82M through kokoro-onnx on this machine's CPU (or GPU), for
  development. Install with the local-tts extra.
"""

from __future__ import annotations

import io
import time
import urllib.request
import wave
from pathlib import Path
from typing import Protocol

import httpx
import numpy as np

SAMPLE_RATE = 24000  # Kokoro's native rate
KOKORO_FILES = {
    "kokoro-v1.0.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}


class Voice(Protocol):
    def speak(self, text: str) -> np.ndarray: ...


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)


class LocalKokoro:
    def __init__(self, voice: str, speed: float = 1.0, lang: str = "en-us", cache: Path | None = None):
        from kokoro_onnx import Kokoro  # optional dependency

        cache = cache or Path.home() / ".cache" / "bookit" / "kokoro"
        cache.mkdir(parents=True, exist_ok=True)
        for name, url in KOKORO_FILES.items():
            if not (cache / name).exists():
                print(f"downloading {name} ...")
                urllib.request.urlretrieve(url, cache / f"{name}.part")
                (cache / f"{name}.part").rename(cache / name)
        self.engine = Kokoro(str(cache / "kokoro-v1.0.onnx"), str(cache / "voices-v1.0.bin"))
        self.voice, self.speed, self.lang = voice, speed, lang

    def speak(self, text: str) -> np.ndarray:
        audio, sr = self.engine.create(text, voice=self.voice, speed=self.speed, lang=self.lang)
        if sr != SAMPLE_RATE:
            raise RuntimeError(f"unexpected sample rate {sr}")
        return audio.astype(np.float32)


class HttpSpeech:
    def __init__(self, base_url: str, voice: str, speed: float = 1.0, model: str = "kokoro"):
        self.url = base_url.rstrip("/") + "/v1/audio/speech"
        self.voice, self.speed, self.model = voice, speed, model
        self.client = httpx.Client(timeout=600)

    def speak(self, text: str, attempts: int = 6) -> np.ndarray:
        body = {"model": self.model, "input": text, "voice": self.voice, "speed": self.speed, "response_format": "wav"}
        for attempt in range(attempts):
            try:
                r = self.client.post(self.url, json=body)
                if r.status_code < 500 or attempt == attempts - 1:
                    break
            except httpx.TransportError:
                # The speech server may still be starting (loading its model).
                if attempt == attempts - 1:
                    raise
            time.sleep(min(30, 2 ** attempt))
        r.raise_for_status()
        return read_wav(r.content)


def read_wav(data: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(data)) as w:
        if w.getsampwidth() != 2:
            raise RuntimeError("expected 16-bit WAV from the speech server")
        frames = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if w.getnchannels() > 1:
            frames = frames.reshape(-1, w.getnchannels()).mean(axis=1).astype(np.int16)
        rate = w.getframerate()
    audio = frames.astype(np.float32) / 32768.0
    if rate != SAMPLE_RATE:
        # Linear resample; good enough for speech, and avoids another dependency.
        n = int(len(audio) * SAMPLE_RATE / rate)
        audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)
    return audio


def write_wav(path: Path, audio: np.ndarray) -> None:
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
