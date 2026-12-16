"""Assistant turns from text input: LLM (streamed) -> sentence split -> TTS -> 8 kHz frames.

The fake tests run anywhere. The real ones need the llama.cpp server and Kokoro model files:
    docker compose --profile test run --rm voice-tests
"""

import asyncio
import os
import re
import time

import httpx
import numpy as np
import pytest

from app.audiosocket import FRAME_BYTES
from app.config import Settings
from app.llm import LLMClient
from app.session import AudioOut, CallPipeline, CallStats, TurnTiming
from conftest import FakeTTS, FakeWriter, ScriptedLLM, fake_manager


async def run_turns(settings, llm, tts, user_texts, language):
    """Reply to each text in turn on one call, letting playback finish in between."""
    stats, writer = CallStats(), FakeWriter()
    out = AudioOut(writer, stats)
    pipeline = CallPipeline("test-call", fake_manager(settings, llm, tts=tts), out, stats)
    results = []
    for i, text in enumerate(user_texts, 1):
        now = time.monotonic()
        timing = TurnTiming(speech_end=now, transcript=now)
        results.append((await pipeline.reply(i, text, language, timing), timing))
    await pipeline.close()
    await out.close()
    return results, writer, pipeline


def test_first_sentence_plays_before_llm_finishes(caplog):
    caplog.set_level("DEBUG")
    text = ("Good morning, thanks for calling. "
            "I don't have that information right now, but I can take a message.")
    s, tts = Settings(), FakeTTS()
    llm = ScriptedLLM([text], word_delay=0.05).client(s)
    (results, writer, pipeline) = asyncio.run(run_turns(s, llm, tts, ["Hello"], "en"))
    reply, timing = results[0]

    assert reply == text
    assert [t for _, t, _ in tts.calls] == ["Good morning, thanks for calling.",
                                           "I don't have that information right now, but I can take a message."]
    assert timing.first_audio < timing.llm_done  # streaming: audio started while the LLM was generating
    expected = sum(int(np.ceil(0.04 * len(t) * 8000 / 160)) for _, t, _ in tts.calls)
    assert len(writer.frames) == expected and all(len(raw) == 3 + FRAME_BYTES for _, raw in writer.frames)
    line = next(r.message for r in caplog.records if "] latency" in r.message)
    for step in ("stt", "llm_first_token", "llm_first_sentence", "tts_first_sentence", "playback_start"):
        assert re.search(step + r" \d+", line), (step, line)
    assert any("] totals" in r.message and "tokens=" in r.message for r in caplog.records)
    assert pipeline.conversation.turns[-1] == {"role": "assistant", "content": reply}


def test_llm_down_gives_spoken_apology():
    s = Settings()
    llm = LLMClient(s, httpx.AsyncClient(
        base_url="http://llm/v1", transport=httpx.MockTransport(lambda r: httpx.Response(503, text="loading"))))
    results, writer, pipeline = asyncio.run(run_turns(s, llm, FakeTTS(), ["Hello"], "en"))
    assert results[0][0].startswith("Sorry") and writer.frames
    assert pipeline.conversation.turns == []  # failed turns stay out of the history


# ---------- real llama.cpp + real Kokoro ----------

REAL = Settings()


def llm_up() -> bool:
    try:
        return httpx.get(REAL.llm_base_url.removesuffix("/v1") + "/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


real = pytest.mark.skipif(not (llm_up() and os.path.isdir(REAL.tts_model_dir)),
                          reason="needs the llm service and TTS models (docker compose --profile test run --rm voice-tests)")


@pytest.fixture(scope="module")
def real_tts():
    from app.tts import KokoroTTS

    return KokoroTTS(REAL)


@real
@pytest.mark.parametrize("language,turns,check", [
    ("en", ["Hi, I'd like to know what time you open tomorrow."],
     lambda replies: re.search(r"\b(the|you|I|a|to|we)\b", replies[0], re.I)),
    ("en", ["Hi, my name is Daniel and I have a question about my bill.", "Do you remember my name?"],
     lambda replies: "daniel" in replies[1].lower()),
])
def test_real_turn(real_tts, language, turns, check):
    async def go():
        llm = LLMClient(REAL)
        try:
            return await run_turns(REAL, llm, real_tts, turns, language)
        finally:
            await llm.aclose()

    results, writer, _ = asyncio.run(go())
    replies = [r for r, _ in results]
    for reply in replies:
        assert reply and "<think>" not in reply
        assert not re.search(r"[*#`]|^\s*[-•]", reply, re.M), reply  # no markdown
    assert check(replies), replies  # right language / remembers the conversation
    assert writer.frames and all(timing.first_audio is not None for _, timing in results)
