"""Barge-in: the caller interrupts the assistant.

Caller audio is fed in real time (one 20 ms frame per 20 ms). Most tests use an energy "VAD"
(loud window = speech) so timings are exact; one test uses real Silero on real speech.
LLM and TTS are fakes: the LLM streams a scripted reply, the TTS makes 40 ms of audio per character.
"""

import asyncio
import re
import time

import pytest

from app.config import Settings
from app.llm import INTERRUPTED_MARK
from app.session import AudioOut, CallPipeline, CallStats
from conftest import FakeSTT, FakeTTS, FakeWriter, ScriptedLLM, fake_manager, load_wav_8k, silence, to_frames, tone

LONG = "This second sentence is quite a lot longer, so it is still playing when you speak."


class Call:
    """One call fed with caller audio in real time; the LLM, STT and TTS are fakes."""

    def __init__(self, replies, texts, first_delay=None, vad=None, stt_delay=0.0, **settings) -> None:
        self.s = Settings(**settings)
        self.llm = ScriptedLLM(replies, first_delay)
        self.stt = FakeSTT(texts, stt_delay)
        self.tts = FakeTTS()
        self.vad = vad

    async def __aenter__(self) -> "Call":
        self.writer, self.stats = FakeWriter(), CallStats()
        self.out = AudioOut(self.writer, self.stats)
        self.manager = fake_manager(self.s, self.llm.client(self.s), self.vad, self.stt, self.tts)
        self.p = CallPipeline("test-call", self.manager, self.out, self.stats)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.p.close()
        await self.out.close()
        await self.manager.llm.aclose()

    async def feed(self, pcm: bytes) -> None:
        for frame in to_frames(pcm):
            self.p.on_audio(frame)
            await asyncio.sleep(0.02)

    async def wait_for(self, cond, timeout: float = 10.0) -> None:
        """Keep sending caller silence (like a real line) until `cond()` is true."""
        t0 = time.monotonic()
        while not cond():
            assert time.monotonic() - t0 < timeout, "timed out"
            await self.feed(silence(20))

    def playing_for(self, seconds: float) -> bool:
        started = self.out.playback_started
        return self.p._reply_phase == "playing" and started is not None and time.monotonic() - started > seconds

    def idle(self) -> bool:
        return not self.p._responding and self.p._current is None and self.p._queue.empty()

    def history(self) -> list[tuple[str, str]]:
        return [(t["role"], t["content"]) for t in self.p.conversation.turns]


def speak_turn(ms: int = 400) -> bytes:
    """Caller speech followed by enough silence to end the turn (VAD_END_SILENCE_MS=400)."""
    return tone(ms) + silence(500)


def barge_in_lines(caplog) -> list[str]:
    return [r.message for r in caplog.records if r.message.startswith("barge-in ")]


def test_interruption_mid_sentence_stops_playback_and_starts_new_turn(caplog):
    caplog.set_level("INFO")

    async def go():
        async with Call(["Hello there. " + LONG, "Okay, sure."], ["question one", "question two"],
                        log_transcripts=True) as c:
            await c.feed(speak_turn())
            await c.wait_for(lambda: c.playing_for(1.0))  # first sentence (0.5 s) done, second playing
            await c.feed(tone(500) + silence(500))  # caller interrupts and asks something else
            await c.wait_for(lambda: len(c.llm.requests) == 2 and c.idle())
            return c

    c = asyncio.run(go())
    bi = c.p.last_barge_in
    assert c.stats.barge_ins == 1 and bi["phase"] == "playing"
    assert bi["stopped"] - bi["detected"] < 0.020  # stopped within one 20 ms frame of detection
    assert bi["frames_flushed"] > 20  # most of the long sentence was never sent
    # nothing from the interrupted reply was sent after the stop
    sent_after = [t for t, _ in c.writer.frames if bi["stopped"] < t < bi["stopped"] + 0.5]
    assert sent_after == []
    # the LLM stream was finished; the second turn saw the trimmed history
    assert c.llm.requests[1][-3:] == [
        {"role": "user", "content": "question one"},
        {"role": "assistant", "content": f"Hello there. {INTERRUPTED_MARK}"},
        {"role": "user", "content": "question two"},
    ]
    assert c.history()[-1] == ("assistant", "Okay, sure.")
    # no words lost: the new turn's audio starts at (or before) the interruption's speech onset
    assert c.stt.audio_ms[1] >= 500
    line = barge_in_lines(caplog)[0]
    for field in ("speech_to_stop_ms", "frames_flushed"):
        assert re.search(field + r"=\d+", line), line
    # the turn block shows what the LLM said and how much the caller heard
    block = next(r.message for r in caplog.records if r.message.startswith("── call ") and "turn 1 " in r.message)
    assert "Hello there." in block and "[caller interrupted: heard 1 sentence(s)]" in block, block


def test_history_keeps_only_played_sentences():
    async def go():
        async with Call(["One. Two. " + LONG, "Fine."], ["q1", "q2"]) as c:
            await c.feed(speak_turn())
            await c.wait_for(lambda: c.playing_for(0.8))  # "One." + "Two." (2 x 160 ms) played
            await c.feed(speak_turn())
            await c.wait_for(lambda: len(c.llm.requests) == 2 and c.idle())
            return c

    c = asyncio.run(go())
    assert c.history()[:2] == [("user", "q1"), ("assistant", f"One. Two. {INTERRUPTED_MARK}")]


def test_short_noises_do_not_interrupt():
    text = "This one sentence is long enough to keep playing for a good few seconds."

    async def go():
        async with Call([text], ["question"]) as c:
            await c.feed(speak_turn())
            await c.wait_for(lambda: c.playing_for(0.5))  # past the echo guard
            # cough (150 ms), click (40 ms), "mm" (200 ms): each below BARGE_IN_MIN_SPEECH_MS=250
            await c.feed(tone(150) + silence(200) + tone(40) + silence(300) + tone(200) + silence(300))
            await c.wait_for(c.idle)
            return c

    c = asyncio.run(go())
    assert c.stats.barge_ins == 0
    assert c.history() == [("user", "question"), ("assistant", text)]
    assert c.stats.frames_out == round(0.04 * len(text) * 50)  # every frame of the reply was played
    assert len(c.llm.requests) == 1


@pytest.mark.parametrize("grace_ms,expect_barge_in", [(700, False), (0, True)])
def test_echo_guard_ignores_speech_right_after_playback_starts(grace_ms, expect_barge_in):
    async def go():
        async with Call([LONG], ["question"], barge_in_grace_ms=grace_ms) as c:
            await c.feed(speak_turn())
            await c.wait_for(lambda: c.stats.frames_out > 0)
            await c.feed(tone(400))  # "echo" of our own voice in the first 400 ms of playback
            await c.wait_for(c.idle)
            return c

    c = asyncio.run(go())
    assert (c.stats.barge_ins == 1) is expect_barge_in


def test_interrupt_while_llm_still_generating_then_next_turn_works(caplog):
    caplog.set_level("INFO")

    async def go():
        async with Call(["Sorry for the wait, here is the answer.", "Fine."], ["q1", "q2"],
                        first_delay=[2.0, 0.0]) as c:
            await c.feed(speak_turn())
            await c.wait_for(lambda: c.p._responding)  # LLM is working, nothing synthesised yet
            await c.feed(speak_turn())
            await c.wait_for(lambda: len(c.llm.requests) == 2 and c.idle())
            return c

    c = asyncio.run(go())
    assert c.stats.barge_ins == 1 and c.p.last_barge_in["phase"] == "llm"
    assert c.llm.aborted == 1  # the first LLM stream was cancelled
    assert [t for _, t, _ in c.tts.calls] == ["Fine."]  # nothing from the cancelled reply was spoken
    # the caller heard nothing, so what they said first is answered together with what they added
    assert c.llm.requests[1][-1] == {"role": "user", "content": "q1 q2"}
    assert c.history() == [("user", "q1 q2"), ("assistant", "Fine.")]


def test_speech_while_previous_turn_is_transcribed_is_merged_not_queued():
    """The caller pauses, then keeps talking while Whisper is still busy: answer once, not twice."""
    async def go():
        async with Call(["Here you go.", "Second answer."], ["Can you read me", "a long paragraph?"],
                        stt_delay=1.0) as c:
            await c.feed(speak_turn())  # turn 1 ends; Whisper takes 1 s
            await c.feed(speak_turn())  # caller carries on during that second
            await c.wait_for(lambda: len(c.llm.requests) >= 1 and c.idle())
            return c

    c = asyncio.run(go())
    assert c.stats.barge_ins == 1 and c.p.last_barge_in["phase"] == "stt"
    assert len(c.llm.requests) == 1
    assert c.llm.requests[0][-1] == {"role": "user", "content": "Can you read me a long paragraph?"}
    assert c.history() == [("user", "Can you read me a long paragraph?"), ("assistant", "Here you go.")]


def test_tts_does_not_run_far_ahead_of_playback():
    """Only ~3 s of audio is synthesised ahead, so an interruption wastes little CPU."""
    story = " ".join(f"This is sentence number {i} of a long story." for i in range(1, 11))  # ~18 s

    async def go():
        async with Call([story, "Okay."], ["q1", "q2"]) as c:
            await c.feed(speak_turn())
            await c.wait_for(lambda: c.playing_for(1.0))
            await c.feed(speak_turn())
            await c.wait_for(lambda: len(c.llm.requests) == 2 and c.idle())
            return c

    c = asyncio.run(go())
    story_calls = [t for _, t, _ in c.tts.calls if t != "Okay."]
    assert c.stats.barge_ins == 1 and len(story_calls) <= 4  # not all 10 sentences


def test_interrupted_inside_first_sentence_is_still_marked():
    async def go():
        async with Call([LONG, "Okay."], ["q1", "q2"]) as c:
            await c.feed(speak_turn())
            await c.wait_for(lambda: c.playing_for(0.8))  # part of the only sentence heard
            await c.feed(speak_turn())
            await c.wait_for(lambda: len(c.llm.requests) == 2 and c.idle())
            return c

    c = asyncio.run(go())
    assert c.history()[:2] == [("user", "q1"), ("assistant", INTERRUPTED_MARK)]


def test_repeated_interruptions_and_the_call_keeps_working():
    replies = [f"Reply {i} starts here. " + LONG for i in (1, 2, 3)] + ["All done."]

    async def go():
        # reply 2 is slow to start, so the second interruption lands while the LLM is still generating
        async with Call(replies, ["q1", "q2", "q3", "q4"], first_delay=[0, 1.5, 0, 0]) as c:
            await c.feed(speak_turn())
            await c.wait_for(lambda: c.playing_for(0.5))
            await c.feed(speak_turn())  # interrupts reply 1 while playing
            await c.wait_for(lambda: c.p._responding and len(c.llm.requests) == 2)
            await c.feed(speak_turn())  # interrupts reply 2 before any audio
            await c.wait_for(lambda: c.playing_for(0.5) and len(c.llm.requests) == 3)
            await c.feed(tone(300))  # interrupts reply 3 ...
            await c.feed(tone(300) + silence(500))  # ... and keeps talking
            await c.wait_for(lambda: len(c.llm.requests) == 4 and c.idle())
            return c

    c = asyncio.run(go())
    assert c.stats.barge_ins == 3
    # reply 2 was interrupted before any audio, so q2 is answered together with q3
    assert [text for role, text in c.history() if role == "user"] == ["q1", "q2 q3", "q4"]
    assistant = [text for role, text in c.history() if role == "assistant"]
    assert all(t.endswith(INTERRUPTED_MARK) for t in assistant[:2])
    assert assistant[2] == "All done."
    assert c.stt.audio_ms[3] >= 600  # both bits of the last interruption are in one turn


def test_real_speech_interrupts_with_silero(vad_model):
    speech = load_wav_8k("en_customer_8k.wav")

    async def go():
        async with Call(["Hola. " + LONG, "Vale."], ["q1", "q2"], vad=vad_model) as c:
            await c.feed(speech + silence(600))
            await c.wait_for(lambda: c.playing_for(0.6))
            await c.feed(speech + silence(600))
            await c.wait_for(lambda: len(c.llm.requests) == 2 and c.idle())
            return c

    c = asyncio.run(go())
    bi = c.p.last_barge_in
    assert c.stats.barge_ins == 1 and bi["stopped"] - bi["detected"] < 0.020
    assert c.history()[1] == ("assistant", f"Hola. {INTERRUPTED_MARK}")
    assert c.stt.audio_ms[1] >= 3000  # the whole interrupting sentence reached Whisper
