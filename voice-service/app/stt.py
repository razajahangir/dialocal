"""Speech-to-text with Faster-Whisper. Loaded once at startup and shared by all calls.

A caller turn is at most 30 s, i.e. one Whisper window. faster-whisper's `transcribe()` runs the
encoder twice when it detects the language (once to detect, once to decode), so instead we run it
once and use its output for both. That saves ~0.9 s per turn on a laptop CPU.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import numpy as np
from faster_whisper import WhisperModel
from faster_whisper.audio import pad_or_trim
from faster_whisper.tokenizer import Tokenizer

from .config import Settings

log = logging.getLogger("voice.stt")

MAX_SECONDS = 30  # one Whisper window


@dataclass(frozen=True)
class Transcript:
    text: str  # empty if Whisper judged the turn to be non-speech
    language: str  # language the turn was transcribed in
    detected: str  # what Whisper detected, e.g. "es:0.86"; "off" if detection is disabled
    stt_ms: int


class Transcriber:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        t0 = time.perf_counter()
        kwargs = dict(device=settings.stt_device, compute_type=settings.stt_compute_type,
                      cpu_threads=settings.stt_cpu_threads, download_root=settings.stt_model_dir)
        try:
            self.model = WhisperModel(settings.stt_model, local_files_only=True, **kwargs)
        except Exception:
            if not settings.stt_allow_download:
                raise RuntimeError(f"Whisper model '{settings.stt_model}' not in {settings.stt_model_dir} "
                                   "and STT_ALLOW_DOWNLOAD=false") from None
            log.info("downloading whisper model '%s' (once)", settings.stt_model)
            self.model = WhisperModel(settings.stt_model, **kwargs)
        if not self.model.model.is_multilingual:
            raise RuntimeError(f"Whisper model '{settings.stt_model}' is English-only; use a multilingual model")
        self._tokenizers: dict[str, Tokenizer] = {}
        self.transcribe(np.zeros(16_000, dtype=np.float32))  # warm-up, so the first caller isn't slower
        log.info("whisper ready model=%s device=%s compute=%s threads=%d load_ms=%.0f",
                 settings.stt_model, settings.stt_device, settings.stt_compute_type,
                 settings.stt_cpu_threads, (time.perf_counter() - t0) * 1000)

    def _tokenizer(self, language: str) -> Tokenizer:
        """One cached tokenizer per language."""
        if language not in self._tokenizers:
            self._tokenizers[language] = Tokenizer(self.model.hf_tokenizer, True, task="transcribe", language=language)
        return self._tokenizers[language]

    def _choose_language(self, encoder_output) -> tuple[str, str]:
        """Returns (language to transcribe in, detection summary for the log)."""
        s = self.s
        if not s.stt_detect_language:
            return s.stt_language, "off"
        best_token, prob = self.model.model.detect_language(encoder_output)[0][0]  # ("<|es|>", 0.93)
        detected = best_token[2:-2]
        summary = f"{detected}:{prob:.2f}"
        if detected == s.stt_language or (detected in s.stt_allowed_language_set and prob >= s.stt_language_min_prob):
            return detected, summary
        return s.stt_language, summary + "(fallback)"

    def transcribe(self, audio: np.ndarray) -> Transcript:
        """Blocking: run it in a worker thread. `audio` is 16 kHz mono float32."""
        t0 = time.perf_counter()
        fe = self.model.feature_extractor
        features = pad_or_trim(fe(audio[: MAX_SECONDS * fe.sampling_rate])[..., : fe.nb_max_frames])
        encoder_output = self.model.encode(features)  # the one encoder pass

        language, detected = self._choose_language(encoder_output)
        tok = self._tokenizer(language)
        result = self.model.model.generate(
            encoder_output,
            [[*tok.sot_sequence, tok.no_timestamps]],
            beam_size=self.s.stt_beam_size,
            max_length=448,
            suppress_blank=True,
            suppress_tokens=[-1],  # Whisper's default non-speech tokens
            return_scores=True,
            return_no_speech_prob=True,
        )[0]
        text = tok.decode([t for t in result.sequences_ids[0] if t < tok.eot]).strip()
        # Whisper's own "this was not speech" rule: high no-speech probability AND low confidence.
        if result.no_speech_prob > self.s.stt_no_speech_threshold and result.scores[0] < -1.0:
            text = ""
        return Transcript(text, language, detected, round((time.perf_counter() - t0) * 1000))
