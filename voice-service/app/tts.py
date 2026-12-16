"""Text-to-speech with Kokoro-82M (Apache-2.0, ONNX on CPU), and conversion to AudioSocket frames.

Model files download once into the models volume and then load from disk. Audio stays in memory.
"""

from __future__ import annotations

import logging
import os
import time
import urllib.request
from typing import Protocol

import numpy as np
import soxr

from .audio import float_to_pcm16
from .audiosocket import FRAME_BYTES, SAMPLE_RATE_HZ
from .config import Settings

log = logging.getLogger("voice.tts")

MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
VOICES_FILE = "voices-v1.0.bin"
# Kokoro voice name prefix -> espeak language used by its phonemizer.
LANG_BY_PREFIX = {"a": "en-us", "b": "en-gb", "e": "es", "f": "fr-fr", "i": "it", "p": "pt-br"}


class TTSEngine(Protocol):
    """What the call pipeline needs from a TTS engine (tests use a fake)."""

    sample_rate: int

    def synthesize(self, text: str, language: str) -> np.ndarray:
        """Blocking. Returns mono float32 audio at `sample_rate`."""


def _download(url: str, dest: str, allow: bool) -> None:
    """Fetch a model file once; the .part rename means a broken download is never used."""
    if os.path.exists(dest):
        return
    if not allow:
        raise RuntimeError(f"TTS model file {dest} missing and TTS_ALLOW_DOWNLOAD=false")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    log.info("downloading %s (once)", os.path.basename(dest))
    urllib.request.urlretrieve(url, dest + ".part")
    os.replace(dest + ".part", dest)


class KokoroTTS:
    sample_rate = 24_000

    def __init__(self, s: Settings) -> None:
        import onnxruntime as ort
        from kokoro_onnx import Kokoro

        t0 = time.perf_counter()
        model_dir = os.path.join(s.tts_model_dir, "kokoro")
        model, voices = os.path.join(model_dir, s.tts_kokoro_model_file), os.path.join(model_dir, VOICES_FILE)
        _download(MODEL_URL + s.tts_kokoro_model_file, model, s.tts_allow_download)
        _download(MODEL_URL + VOICES_FILE, voices, s.tts_allow_download)

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = s.tts_cpu_threads
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        self.kokoro = Kokoro.from_session(ort.InferenceSession(model, opts, providers=["CPUExecutionProvider"]), voices)
        self.voices = {"en": s.tts_voice_en}
        missing = set(self.voices.values()) - set(self.kokoro.get_voices())
        if missing:
            raise RuntimeError(f"Kokoro voices not found: {', '.join(sorted(missing))}")
        self.speed = s.tts_speed

        self.synthesize("Hello.", "en")  # warm-up, so the first caller isn't slower
        log.info("kokoro ready voice=en:%s threads=%d load_ms=%.0f",
                 s.tts_voice_en, s.tts_cpu_threads, (time.perf_counter() - t0) * 1000)

    def synthesize(self, text: str, language: str) -> np.ndarray:
        """Blocking: run it in a worker thread. Unknown languages use the English voice."""
        voice = self.voices.get(language, self.voices["en"])
        audio, _ = self.kokoro.create(text, voice=voice, speed=self.speed, lang=LANG_BY_PREFIX[voice[0]])
        return np.asarray(audio, dtype=np.float32)


def to_slin_frames(audio: np.ndarray, sample_rate: int, gain: float = 1.0) -> list[bytes]:
    """TTS audio -> 8 kHz 16-bit slin in 20 ms (320-byte) frames, ready to send to Asterisk.

    A 5 ms fade in and out avoids clicks between sentences; the last frame is padded with silence.
    """
    if len(audio) == 0:
        return []
    x = audio.astype(np.float32)  # a copy: the fade below edits it in place
    if sample_rate != SAMPLE_RATE_HZ:
        x = soxr.resample(x, sample_rate, SAMPLE_RATE_HZ, quality="HQ")
    if gain != 1.0:
        x *= gain
    fade = min(len(x) // 2, SAMPLE_RATE_HZ * 5 // 1000)
    if fade:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        x[:fade] *= ramp
        x[-fade:] *= ramp[::-1]
    pcm = float_to_pcm16(x)
    pcm += b"\x00" * (-len(pcm) % FRAME_BYTES)
    return [pcm[i : i + FRAME_BYTES] for i in range(0, len(pcm), FRAME_BYTES)]
