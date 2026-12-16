"""Streaming Silero VAD (ONNX, CPU) and the turn detector built on it.

Silero v6 takes 16 kHz audio in 512-sample (32 ms) windows, each preceded by the previous window's
last 64 samples, and carries an LSTM state (h, c) from one window to the next.
"""

from __future__ import annotations

import math
import os
from collections import deque
from dataclasses import dataclass

import numpy as np
import onnxruntime as ort

from .audio import MODEL_RATE_HZ

ort.disable_telemetry_events()  # on-prem: no usage telemetry

WINDOW_SAMPLES = 512
CONTEXT_SAMPLES = 64
WINDOW_MS = WINDOW_SAMPLES * 1000 // MODEL_RATE_HZ  # 32


class SileroVad:
    """The ONNX session, loaded once and shared by all calls. Each call gets its own VadStream."""

    def __init__(self) -> None:
        from faster_whisper.utils import get_assets_path  # faster-whisper bundles the Silero model

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = opts.intra_op_num_threads = 1  # tiny model: threads only add overhead
        opts.log_severity_level = 3
        self.session = ort.InferenceSession(
            os.path.join(get_assets_path(), "silero_vad_v6.onnx"),
            providers=["CPUExecutionProvider"], sess_options=opts,
        )

    def new_stream(self) -> VadStream:
        return VadStream(self.session)


class VadStream:
    """Per-call VAD state. Feed 16 kHz audio of any length; get (window, speech_probability) pairs back."""

    def __init__(self, session: ort.InferenceSession) -> None:
        self._session = session
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        # Context samples followed by audio not yet processed (less than one window).
        self._buf = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)

    def process(self, audio: np.ndarray) -> list[tuple[np.ndarray, float]]:
        buf = np.concatenate([self._buf, audio.astype(np.float32, copy=False)])
        n_windows = (len(buf) - CONTEXT_SAMPLES) // WINDOW_SAMPLES
        out = []
        for i in range(n_windows):
            start = i * WINDOW_SAMPLES
            x = buf[start : start + CONTEXT_SAMPLES + WINDOW_SAMPLES]  # context + window, no copy
            prob, self._h, self._c = self._session.run(None, {"input": x[None, :], "h": self._h, "c": self._c})
            out.append((x[CONTEXT_SAMPLES:], float(prob.reshape(-1)[0])))
        self._buf = buf[n_windows * WINDOW_SAMPLES :]  # last context + leftover samples
        return out


@dataclass(frozen=True)
class SpeechStarted:
    pass


@dataclass(frozen=True)
class TurnEnded:
    audio: np.ndarray  # 16 kHz float32: pre-roll + speech + end pad
    speech_end_time: float  # monotonic time of the last speech window
    reason: str  # "silence" | "max_length" | "flush"

    @property
    def audio_ms(self) -> int:
        return len(self.audio) * 1000 // MODEL_RATE_HZ


class TurnDetector:
    """Turns per-window speech probabilities into speech-start and end-of-turn events.

    - Speech starts after `min_speech_ms` of windows at or above `threshold`. Dips into the
      hysteresis band (threshold - 0.15 .. threshold) don't reset that count; lower values do.
    - During speech, any window at or above threshold - 0.15 counts as speech.
    - The turn ends after `end_silence_ms` of consecutive non-speech, or at `max_turn_s`.
    """

    def __init__(self, threshold: float = 0.5, min_speech_ms: int = 250, end_silence_ms: int = 400,
                 preroll_ms: int = 300, end_pad_ms: int = 150, max_turn_s: float = 30.0) -> None:
        self.threshold = threshold
        self.neg_threshold = max(threshold - 0.15, 0.01)
        self.min_speech_windows = math.ceil(min_speech_ms / WINDOW_MS)
        self.end_silence_windows = math.ceil(end_silence_ms / WINDOW_MS)
        self.end_pad_windows = math.ceil(end_pad_ms / WINDOW_MS)
        self.max_turn_windows = math.ceil(max_turn_s * 1000 / WINDOW_MS)
        self._preroll: deque[np.ndarray] = deque(maxlen=math.ceil(preroll_ms / WINDOW_MS))
        self._reset()

    def _reset(self) -> None:
        self.in_speech = False
        self._candidate: list[np.ndarray] = []  # windows that may become the start of speech
        self._candidate_speech = 0  # how many of them were above threshold
        self._turn: list[np.ndarray] = []
        self._last_speech_len = 0  # len(_turn) at the last speech window
        self._last_speech_time = 0.0
        self._silence = 0

    def push(self, window: np.ndarray, prob: float, now: float) -> list[SpeechStarted | TurnEnded]:
        """Feed one window and its probability; returns the events it caused (usually none)."""
        if not self.in_speech:
            return self._push_idle(window, prob, now)

        self._turn.append(window)
        if prob >= self.neg_threshold:
            self._silence = 0
            self._last_speech_len = len(self._turn)
            self._last_speech_time = now
        else:
            self._silence += 1
            if self._silence >= self.end_silence_windows:
                return [self._end("silence")]
        if len(self._turn) >= self.max_turn_windows:
            return [self._end("max_length")]
        return []

    def _push_idle(self, window: np.ndarray, prob: float, now: float) -> list[SpeechStarted]:
        if prob >= self.threshold or (self._candidate and prob >= self.neg_threshold):
            self._candidate.append(window)
            self._candidate_speech += prob >= self.threshold
            if self._candidate_speech >= self.min_speech_windows:
                self.in_speech = True
                self._turn = [*self._preroll, *self._candidate]
                self._preroll.clear()
                self._candidate, self._candidate_speech = [], 0
                self._last_speech_len, self._last_speech_time, self._silence = len(self._turn), now, 0
                return [SpeechStarted()]
        else:
            # Not speech, or a blip too short to count: it becomes pre-roll.
            self._preroll.extend(self._candidate)
            self._preroll.append(window)
            self._candidate, self._candidate_speech = [], 0
        return []

    def flush(self) -> TurnEnded | None:
        """End an in-progress turn now (e.g. the caller hung up mid-sentence)."""
        return self._end("flush") if self.in_speech else None

    def _end(self, reason: str) -> TurnEnded:
        keep = min(len(self._turn), self._last_speech_len + self.end_pad_windows)
        event = TurnEnded(np.concatenate(self._turn[:keep]), self._last_speech_time, reason)
        self._reset()
        return event
