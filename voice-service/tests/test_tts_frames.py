import asyncio

import numpy as np

from app.audiosocket import FRAME_BYTES, HEADER, Kind
from app.session import AudioOut, CallStats
from app.tts import to_slin_frames
from conftest import FakeWriter


def sine(sr: int, seconds: float, hz: float = 440.0) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / sr
    return (0.5 * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_frames_are_8k_slin_20ms():
    for sr in (24_000, 22_050, 16_000, 8_000):
        frames = to_slin_frames(sine(sr, 1.03), sr)
        assert all(len(f) == FRAME_BYTES for f in frames)
        assert len(frames) == 52  # 1.03 s at 8 kHz = 8240 samples -> 51.5 frames -> padded to 52
        pcm = np.frombuffer(b"".join(frames), dtype="<i2").astype(np.float32)
        spectrum = np.abs(np.fft.rfft(pcm[:8000]))
        assert abs(np.argmax(spectrum) - 440) <= 2  # pitch preserved after resampling
        assert 0.4 < np.abs(pcm).max() / 32767 < 0.6  # level preserved
        assert pcm[0] == 0  # fade-in: no click


def test_empty_audio_gives_no_frames():
    assert to_slin_frames(np.zeros(0, np.float32), 24_000) == []


def test_audio_out_paces_frames_in_real_time():
    async def go():
        writer, stats, started = FakeWriter(), CallStats(), []
        out = AudioOut(writer, stats)
        frames = [bytes([i]) * FRAME_BYTES for i in range(25)]  # 0.5 s
        t0 = asyncio.get_running_loop().time()
        out.play(frames, on_first_frame=started.append)
        while stats.frames_out < 25:
            await asyncio.sleep(0.01)
        await out.close()
        return writer, started, t0

    writer, started, _ = asyncio.run(go())
    sent = [t for t, _ in writer.frames]
    assert len(started) == 1 and abs(started[0] - sent[0]) < 0.01
    span = sent[-1] - sent[0]
    assert 0.40 < span < 0.52  # 24 intervals of 20 ms, minus the 60 ms lead
    for (_, raw), i in zip(writer.frames, range(25), strict=True):
        kind, length = HEADER.unpack(raw[:3])
        assert kind == Kind.AUDIO_SLIN and length == FRAME_BYTES and raw[3] == i
