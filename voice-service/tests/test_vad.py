import numpy as np
import pytest

from app.audio import Upsampler
from app.vad import WINDOW_MS, WINDOW_SAMPLES, TurnDetector, TurnEnded
from conftest import load_wav_8k, noise, silence, to_frames, tone

W = np.zeros(WINDOW_SAMPLES, dtype=np.float32)


def run_probs(det: TurnDetector, probs: list[float]):
    events = []
    for i, p in enumerate(probs):
        for e in det.push(W, p, now=i * WINDOW_MS / 1000):
            events.append((i, e))
    return events


# ---------- turn detector logic (no model) ----------

def test_turn_start_and_end_after_silence():
    det = TurnDetector(threshold=0.5, min_speech_ms=250, end_silence_ms=400, preroll_ms=0, end_pad_ms=0)
    probs = [0.0] * 10 + [0.9] * 30 + [0.05] * 20
    events = run_probs(det, probs)
    kinds = [type(e).__name__ for _, e in events]
    assert kinds == ["SpeechStarted", "TurnEnded"]
    start_i, end_i = events[0][0], events[1][0]
    assert start_i == 10 + 8 - 1  # 250 ms = 8 windows of speech
    assert end_i == 40 + 13 - 1  # 400 ms = 13 windows of silence
    turn: TurnEnded = events[1][1]
    assert turn.reason == "silence"
    assert len(turn.audio) == 30 * WINDOW_SAMPLES  # exactly the speech, no preroll/pad
    assert turn.speech_end_time == pytest.approx(39 * WINDOW_MS / 1000)


def test_short_pause_does_not_end_turn():
    det = TurnDetector(end_silence_ms=400, preroll_ms=0)
    probs = [0.9] * 20 + [0.05] * 8 + [0.9] * 20 + [0.05] * 20  # 256 ms pause inside the turn
    turns = [e for _, e in run_probs(det, probs) if isinstance(e, TurnEnded)]
    assert len(turns) == 1


def test_short_blip_is_not_speech():
    det = TurnDetector(min_speech_ms=250)
    assert run_probs(det, [0.0] * 5 + [0.9] * 4 + [0.0] * 30) == []


def test_hysteresis_keeps_speech_going():
    det = TurnDetector(threshold=0.5, end_silence_ms=400)
    probs = [0.9] * 10 + [0.4] * 40 + [0.0] * 20  # 0.4 >= 0.35 (threshold - 0.15) still counts as speech
    events = run_probs(det, probs)
    assert [i for i, e in events if isinstance(e, TurnEnded)] == [50 + 13 - 1]


def test_preroll_and_end_pad_included():
    det = TurnDetector(min_speech_ms=64, preroll_ms=96, end_pad_ms=64, end_silence_ms=400)
    events = run_probs(det, [0.0] * 10 + [0.9] * 10 + [0.0] * 20)
    turn = events[-1][1]
    assert len(turn.audio) == (3 + 10 + 2) * WINDOW_SAMPLES


def test_max_turn_length_forces_end():
    det = TurnDetector(max_turn_s=2.0)
    events = run_probs(det, [0.9] * 100)
    turns = [e for _, e in events if isinstance(e, TurnEnded)]
    assert turns and turns[0].reason == "max_length"


def test_flush_mid_speech():
    det = TurnDetector()
    run_probs(det, [0.9] * 20)
    turn = det.flush()
    assert turn is not None and turn.reason == "flush"
    assert det.flush() is None


# ---------- real Silero model on phone-format (8 kHz) audio ----------

def detect_turns(vad_model, pcm_8k: bytes, **kw) -> list[TurnEnded]:
    up, stream, det = Upsampler(), vad_model.new_stream(), TurnDetector(**kw)
    turns = []
    for i, frame in enumerate(to_frames(pcm_8k)):
        for window, prob in stream.process(up.process(frame)):
            turns += [e for e in det.push(window, prob, now=i * 0.02) if isinstance(e, TurnEnded)]
    return turns


def test_upsampler_doubles_rate():
    up = Upsampler()
    out = sum(len(up.process(f)) for f in to_frames(silence(1000)))
    assert 15_500 <= out <= 16_000  # the resampler holds back ~26 ms of filter delay


def test_silero_two_english_turns(vad_model):
    a, b = load_wav_8k("en_hours_8k.wav"), load_wav_8k("en_customer_8k.wav")
    # 700 ms: espeak pauses ~500 ms at "." inside clip a, which a 400 ms setting splits into two turns.
    turns = detect_turns(vad_model, silence(800) + a + silence(1500) + b + silence(1000), end_silence_ms=700)
    assert [t.reason for t in turns] == ["silence", "silence"]
    # each turn ~ its sentence: clip length (incl. espeak's edge silence, ~0.3 s each side for the
    # English voice) +/- pre-roll/pad
    for turn, clip in zip(turns, (a, b), strict=True):
        assert abs(turn.audio_ms - len(clip) / 16) < 700, (turn.audio_ms, len(clip) / 16)


def test_silero_default_silence_splits_at_sentence_pause(vad_model):
    a = load_wav_8k("en_hours_8k.wav")  # "Hello, good morning. | I would like to know your opening hours ..."
    turns = detect_turns(vad_model, silence(800) + a + silence(1000), end_silence_ms=400)
    assert len(turns) == 2 and turns[0].audio_ms < turns[1].audio_ms


def test_silero_ignores_silence_noise_and_tone(vad_model):
    pcm = silence(1000) + noise(3000) + tone(150) + silence(500)
    assert detect_turns(vad_model, pcm) == []
