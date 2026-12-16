"""Shared test helpers: audio generators and fakes for the VAD, Whisper, the LLM server and TTS."""

import asyncio
import json
import re
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import numpy as np
import pytest

from app.audiosocket import FRAME_BYTES
from app.config import Settings
from app.llm import LLMClient
from app.session import CallManager
from app.stt import Transcript

FIXTURES = Path(__file__).parent / "fixtures"


# ---------- audio (8 kHz 16-bit PCM bytes) ----------

def load_wav_8k(name: str) -> bytes:
    with wave.open(str(FIXTURES / name)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (8000, 1, 2)
        return w.readframes(w.getnframes())


def silence(ms: int) -> bytes:
    return bytes(16 * ms)  # 8 kHz * 2 bytes = 16 bytes per ms


def noise(ms: int, level: float = 0.003, seed: int = 0) -> bytes:
    rng = np.random.default_rng(seed)
    return (rng.normal(0, level, 8 * ms) * 32767).astype("<i2").tobytes()


def tone(ms: int, hz: int = 880, level: float = 0.3) -> bytes:
    t = np.arange(8 * ms) / 8000
    return (level * np.sin(2 * np.pi * hz * t) * 32767).astype("<i2").tobytes()


def to_frames(pcm: bytes) -> list[bytes]:
    """Split into 20 ms AudioSocket frames, padding the last one with silence."""
    pcm += b"\x00" * (-len(pcm) % FRAME_BYTES)
    return [pcm[i : i + FRAME_BYTES] for i in range(0, len(pcm), FRAME_BYTES)]


# ---------- fakes ----------

class FakeWriter:
    """Stands in for the AudioSocket StreamWriter: records each frame and when it was sent."""

    def __init__(self) -> None:
        self.frames: list[tuple[float, bytes]] = []

    def write(self, data: bytes) -> None:
        self.frames.append((time.monotonic(), data))

    async def drain(self) -> None:
        pass

    def is_closing(self) -> bool:
        return False


class EnergyVad:
    """Deterministic VAD: a loud 32 ms window is speech (probability 1), anything else silence."""

    def __init__(self) -> None:
        self.buf = np.zeros(0, np.float32)

    def new_stream(self) -> "EnergyVad":
        return EnergyVad()

    def process(self, audio: np.ndarray) -> list[tuple[np.ndarray, float]]:
        self.buf = np.concatenate([self.buf, audio])
        out = []
        while len(self.buf) >= 512:
            w, self.buf = self.buf[:512], self.buf[512:]
            out.append((w, 1.0 if np.abs(w).mean() > 0.02 else 0.0))
        return out


class FakeSTT:
    """Returns the scripted texts in order and records each turn's length."""

    def __init__(self, texts: list[str], delay: float = 0.0) -> None:
        self.texts = list(texts)
        self.delay = delay
        self.audio_ms: list[int] = []

    def transcribe(self, audio: np.ndarray) -> Transcript:
        time.sleep(self.delay)
        self.audio_ms.append(len(audio) * 1000 // 16_000)
        return Transcript(self.texts.pop(0) if self.texts else "and another thing", "en", "off", 1)


class FakeTTS:
    """40 ms of a 300 Hz tone per character, so playback length is predictable."""

    sample_rate = 24_000

    def __init__(self) -> None:
        self.calls: list[tuple[float, str, str]] = []  # (time, text, language)

    def synthesize(self, text: str, language: str) -> np.ndarray:
        self.calls.append((time.monotonic(), text, language))
        n = int(0.04 * len(text) * self.sample_rate)
        return (0.3 * np.sin(np.arange(n) * 2 * np.pi * 300 / self.sample_rate)).astype(np.float32)


def sse_chunk(choice: dict) -> bytes:
    return f"data: {json.dumps({'choices': [choice]})}\n\n".encode()


SSE_END = sse_chunk({"delta": {}, "finish_reason": "stop"}) + b"data: [DONE]\n\n"


class ScriptedLLM:
    """OpenAI-style streaming server: request i gets replies[i] word by word (the last reply repeats)."""

    def __init__(self, replies: list[str], first_delay: list[float] | None = None, word_delay: float = 0.01) -> None:
        self.replies = replies
        self.first_delay = first_delay or []
        self.word_delay = word_delay
        self.requests: list[list[dict]] = []  # the messages of each request
        self.aborted = 0  # streams closed before the end

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":  # /health
            return httpx.Response(200)
        i = len(self.requests)
        self.requests.append(json.loads(request.content)["messages"])
        text = self.replies[min(i, len(self.replies) - 1)]
        delay = self.first_delay[i] if i < len(self.first_delay) else 0.0

        async def body():
            finished = False
            try:
                await asyncio.sleep(delay)
                for word in re.findall(r"\S+\s*", text):
                    await asyncio.sleep(self.word_delay)
                    yield sse_chunk({"delta": {"content": word}})
                finished = True  # the reader may stop at [DONE] and close us at this yield
                yield SSE_END
            finally:
                if not finished:
                    self.aborted += 1

        return httpx.Response(200, content=body(), headers={"content-type": "text/event-stream"})

    def client(self, settings: Settings) -> LLMClient:
        return LLMClient(settings, httpx.AsyncClient(base_url="http://llm/v1",
                                                     transport=httpx.MockTransport(self.handler)))


def fake_manager(settings: Settings, llm: LLMClient, vad=None, stt=None, tts=None) -> CallManager:
    return CallManager(settings, vad or EnergyVad(), stt or FakeSTT([]), ThreadPoolExecutor(1),
                       llm, tts or FakeTTS(), ThreadPoolExecutor(1))


@pytest.fixture(scope="session")
def vad_model():
    from app.vad import SileroVad

    return SileroVad()
