"""Real Whisper on an English phone-quality clip. Needs the model (docker compose --profile test run --rm voice-tests)."""

import os

import numpy as np
import pytest

from app.audio import Upsampler
from app.config import Settings
from conftest import load_wav_8k, to_frames

SETTINGS = Settings()

pytestmark = pytest.mark.skipif(not os.path.isdir(SETTINGS.stt_model_dir),
                                reason=f"Whisper model dir {SETTINGS.stt_model_dir} not present")


def test_transcribe_english_clip():
    from app.stt import Transcriber

    up = Upsampler()
    audio = np.concatenate([up.process(f) for f in to_frames(load_wav_8k("en_hours_8k.wav"))])
    t = Transcriber(SETTINGS).transcribe(audio)
    assert t.language == "en" and t.detected == "off"  # English only: no language detection
    assert "opening hours" in t.text.lower()
