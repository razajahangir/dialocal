"""Audio conversions between AudioSocket's 8 kHz 16-bit PCM and the models' float audio. Memory only."""

from __future__ import annotations

import numpy as np
import soxr

from .audiosocket import SAMPLE_RATE_HZ

MODEL_RATE_HZ = 16_000  # what Silero VAD and Whisper expect


def pcm16_to_float(pcm: bytes) -> np.ndarray:
    """Little-endian 16-bit PCM -> float32 in [-1, 1)."""
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def float_to_pcm16(audio: np.ndarray) -> bytes:
    """Float audio -> little-endian 16-bit PCM, clipped to the valid range."""
    return (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


class Upsampler:
    """Streaming 8 kHz -> 16 kHz resampler. One per call: it keeps filter state between frames.

    "MQ" delays audio by ~26 ms against ~66 ms for "HQ"; that delay is added to every VAD
    decision (end of turn, barge-in), and phone audio has nothing above 4 kHz for HQ to preserve.
    """

    def __init__(self) -> None:
        self._rs = soxr.ResampleStream(SAMPLE_RATE_HZ, MODEL_RATE_HZ, 1, dtype="float32", quality="MQ")

    def process(self, pcm: bytes) -> np.ndarray:
        return self._rs.resample_chunk(pcm16_to_float(pcm))
