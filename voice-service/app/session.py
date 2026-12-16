"""Call handling: one AudioSocket connection = one call.

Caller audio -> 16 kHz -> Silero VAD -> turn detector -> Whisper -> knowledge-base search (RAG) ->
LLM (streamed) -> sentence splitter -> Kokoro TTS -> 8 kHz frames -> caller.

Every turn logs one line per stage as it finishes, then a latency breakdown and the totals, all
prefixed "[<call id> t<turn>]" so one turn can be followed with grep.

The caller can interrupt at any point (barge-in): queued audio is dropped, the reply is cancelled,
and their speech becomes the next turn. Audio and history are only held in memory.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Callable
from concurrent.futures import Executor
from dataclasses import dataclass

from .audio import Upsampler
from .audiosocket import FRAME_MS, Kind, ProtocolError, encode_frame, parse_uuid, read_frame
from .config import Settings
from .llm import Conversation, LLMClient, StreamStats
from .rag import Passage, RagClient, format_context
from .sentences import SentenceSplitter, clean_for_speech
from .stt import Transcriber
from .tts import TTSEngine, to_slin_frames
from .vad import WINDOW_MS, SileroVad, TurnDetector, TurnEnded

log = logging.getLogger("voice.call")

# Spoken to a caller who arrives while MAX_CONCURRENT_CALLS calls are already in the pipeline.
BUSY_MESSAGE = "All lines are busy."

# Send audio up to this far ahead of real time, to absorb event-loop hiccups.
PLAYBACK_LEAD_S = 0.06
# Synthesise the next sentence only when less audio than this is queued. Keeps TTS from competing
# with Whisper for the CPU, and limits the work thrown away when the caller interrupts.
TTS_LOOKAHEAD_MS = 3000

FALLBACK_REPLY = {
    "en": "Sorry, I had a problem. Could you say that again, please?",
}


@dataclass
class CallStats:
    frames_out: int = 0
    turns: int = 0  # turns detected by the VAD
    replies: int = 0  # replies played to the end
    barge_ins: int = 0
    turns_ignored: int = 0  # short caller speech while the assistant kept talking


@dataclass
class _Queued:
    generation: int  # AudioOut generation when queued; a flush makes older frames stale
    frame: bytes
    on_first: Callable[[float], None] | None  # set on a clip's first frame
    done: asyncio.Future | None  # set on a clip's last frame


class AudioOut:
    """Sends audio to Asterisk: `play()` queues 20 ms frames, a background task sends them in real time.

    `flush()` (barge-in) drops everything not sent yet. Frames already sent (at most
    PLAYBACK_LEAD_S ahead of real time) are with Asterisk and still play.
    """

    def __init__(self, writer: asyncio.StreamWriter, stats: CallStats) -> None:
        self._writer = writer
        self._stats = stats
        self._queue: asyncio.Queue[_Queued] = asyncio.Queue()
        self._generation = 0
        self._holding = False  # the pacer has taken a frame off the queue and is waiting to send it
        self._playing_until = 0.0  # monotonic time when the last sent frame finishes playing
        self.playback_started: float | None = None  # monotonic time the current playback began
        self._task = asyncio.create_task(self._pace())

    def play(self, frames: list[bytes], on_first_frame: Callable[[float], None] | None = None) -> asyncio.Future:
        """Queue one clip. Returns a future that completes when its last frame is sent (cancelled if flushed).

        `on_first_frame(monotonic_time)` is called when the clip's first frame is sent.
        """
        done = asyncio.get_running_loop().create_future()
        if not frames:
            done.set_result(None)
        last = len(frames) - 1
        for i, f in enumerate(frames):
            self._queue.put_nowait(_Queued(self._generation, f, on_first_frame if i == 0 else None,
                                           done if i == last else None))
        return done

    def flush(self) -> int:
        """Drop every frame not sent yet, at once. Returns how many were dropped."""
        dropped = int(self._holding)
        while not self._queue.empty():
            q = self._queue.get_nowait()
            dropped += 1
            if q.done is not None and not q.done.done():
                q.done.cancel()
        self._generation += 1  # makes the frame the pacer is holding (if any) stale
        self._playing_until = min(self._playing_until, time.monotonic())
        return dropped

    @property
    def queued_ms(self) -> int:
        return self._queue.qsize() * FRAME_MS

    @property
    def is_playing(self) -> bool:
        return self._holding or not self._queue.empty() or time.monotonic() < self._playing_until

    async def _pace(self) -> None:
        """Send one frame per 20 ms, keeping at most PLAYBACK_LEAD_S ahead of real time."""
        loop = asyncio.get_running_loop()
        next_t = 0.0  # when the next frame is due to start playing
        while True:
            q = await self._queue.get()
            self._holding = True
            try:
                now = loop.time()
                next_t = max(next_t, now)
                if next_t - PLAYBACK_LEAD_S > now:
                    await asyncio.sleep(next_t - PLAYBACK_LEAD_S - now)
                if q.generation != self._generation or self._writer.is_closing():
                    if q.done is not None:
                        q.done.cancel()  # flushed while we waited, or the caller hung up
                    continue
                next_t += FRAME_MS / 1000
                try:
                    self._writer.write(encode_frame(Kind.AUDIO_SLIN, q.frame))
                    await self._writer.drain()
                except (ConnectionError, OSError):
                    continue
                self._stats.frames_out += 1
                sent = time.monotonic()
                if sent >= self._playing_until:
                    self.playback_started = sent  # (re)starting after silence
                self._playing_until = max(self._playing_until, sent) + FRAME_MS / 1000
                if q.on_first is not None:
                    q.on_first(sent)
            finally:
                self._holding = False
                if q.done is not None and not q.done.done():
                    q.done.set_result(None)

    async def close(self) -> None:
        self.flush()
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)


@dataclass
class TurnTiming:
    """Monotonic timestamps of one turn, for the latency log line."""

    speech_end: float  # caller stopped speaking
    transcript: float  # Whisper done
    rag_start: float | None = None
    rag_done: float | None = None
    first_token: float | None = None  # first LLM text
    first_sentence: float | None = None  # first complete sentence handed to TTS
    first_tts_done: float | None = None  # first sentence synthesised
    first_audio: float | None = None  # first audio frame sent to the caller
    llm_done: float | None = None
    playback_done: float | None = None
    whisper_ms: int | None = None  # Whisper alone (the stt stage also includes waiting for the worker)
    tts_ms: float = 0.0  # synthesis time, all sentences
    tts_sentences: int = 0
    caller: str = ""  # what the caller said (as transcribed), for the turn block
    found: str = "-"  # what the knowledge-base search gave, for the turn block

    def since_speech_end(self, t: float | None) -> int | str:
        return round((t - self.speech_end) * 1000) if t is not None else "-"

    def waterfall(self) -> str:
        """How the wait until the caller hears the first word adds up, stage by stage (ms)."""
        steps = [("stt", self.transcript), ("rag", self.rag_done), ("llm_first_token", self.first_token),
                 ("llm_first_sentence", self.first_sentence), ("tts_first_sentence", self.first_tts_done),
                 ("playback_start", self.first_audio)]
        prev, parts = self.speech_end, []
        for name, t in steps:
            if t is None:
                continue
            parts.append(f"{name} {round((t - prev) * 1000)}")
            prev = t
        total = self.since_speech_end(self.first_audio)
        return f"first audio {total} ms after caller stopped = " + " + ".join(parts)

    def short_waterfall(self) -> str:
        """The same wait in seconds, by component: "4.9 s = stt 1.6 + rag 0.3 + llm 1.6 + tts 1.4"."""
        def sec(a: float | None, b: float | None) -> str | None:
            return f"{b - a:.1f}" if a is not None and b is not None else None

        llm_from = self.rag_done or self.transcript
        steps = [("stt", sec(self.speech_end, self.transcript)), ("rag", sec(self.transcript, self.rag_done)),
                 ("llm", sec(llm_from, self.first_sentence)), ("tts", sec(self.first_sentence, self.first_audio))]
        parts = " + ".join(f"{name} {v}" for name, v in steps if v is not None)
        if self.first_audio is None:
            return f"no audio played ({parts})" if parts else "no audio played"
        return f"{self.first_audio - self.speech_end:.1f} s = {parts}"


def short_source(p: Passage) -> str:
    """"zeta_telecom_policy > 2. Sale and clearance items": the file and the passage's own heading."""
    name = p.filename.rsplit(".", 1)[0]
    last = (p.section or "").split(" > ")[-1]
    return f"{name} > {last}" if last and last != name else name


class CallPipeline:
    """Everything that happens to one call's audio once the AudioSocket handshake is done."""

    def __init__(self, call_id: str, manager: CallManager, out: AudioOut, stats: CallStats) -> None:
        s = manager.settings
        self.call_id = call_id
        self.m = manager
        self.s = s
        self.out = out
        self.stats = stats
        self.upsampler = Upsampler()
        self.vad = manager.vad.new_stream()
        self.turns = TurnDetector(s.vad_threshold, s.vad_min_speech_ms, s.vad_end_silence_ms,
                                  s.vad_preroll_ms, s.vad_end_pad_ms, s.vad_max_turn_s)
        self.conversation = Conversation(s.llm_system_prompt, s.llm_max_history_turns)
        self._queue: asyncio.Queue[TurnEnded] = asyncio.Queue()  # finished caller turns, handled in order
        self._turn_no = 0
        self._current: asyncio.Task | None = None  # the turn being handled (STT -> reply -> playback)
        self._speaker: asyncio.Task | None = None  # the current reply's TTS + playback

        # Barge-in state.
        self._responding = False  # from the start of a reply until its audio has played
        self._in_stt = False  # the current turn is being transcribed
        self._superseded = False  # the caller kept talking while the current turn was transcribed
        self._carry = ""  # caller text not answered yet; prepended to their next turn
        self._reply_phase = "-"  # llm | tts | playing: what a barge-in interrupted
        self._bi_needed = max(1, math.ceil(s.barge_in_min_speech_ms / WINDOW_MS))
        self._bi_windows = 0  # consecutive speech windows heard while responding
        self._bi_onset = 0.0
        self._bi_neg_threshold = max(s.vad_threshold - 0.15, 0.01)
        self.last_barge_in: dict | None = None  # timings of the latest interruption (logs, tests)

        self._worker = asyncio.create_task(self._process_turns())

    # ---------- inbound audio (runs on the event loop for every 20 ms frame: keep it cheap) ----------

    def on_audio(self, pcm: bytes) -> None:
        """Feed one caller frame through the VAD, barge-in check and turn detector."""
        now = time.monotonic()
        for window, prob in self.vad.process(self.upsampler.process(pcm)):
            if self._in_echo_grace(now):
                prob = 0.0  # treat as silence; the window still goes into the turn's pre-roll
            self._check_barge_in(prob, now)
            for event in self.turns.push(window, prob, now):
                if isinstance(event, TurnEnded):
                    self._turn_ended(event)

    def _turn_ended(self, turn: TurnEnded) -> None:
        self.stats.turns += 1
        if self._responding:
            # Too short to interrupt (a "yes", a cough, line echo) and the assistant is still
            # talking. Answering it afterwards would talk over the caller, so drop it.
            self.stats.turns_ignored += 1
            log.info("turn ignored uuid=%s reason=assistant_speaking audio_ms=%d", self.call_id, turn.audio_ms)
            return
        self._queue.put_nowait(turn)

    # ---------- barge-in ----------

    def _in_echo_grace(self, now: float) -> bool:
        """True just after playback starts, when the line may echo our own voice back."""
        started = self.out.playback_started
        return (self._responding and started is not None and self.out.is_playing
                and (now - started) * 1000 < self.s.barge_in_grace_ms)

    def _check_barge_in(self, prob: float, now: float) -> None:
        """Count speech windows while we reply (or transcribe); enough of them is an interruption."""
        if not (self.s.barge_in_enabled and (self._responding or self._in_stt)):
            self._bi_windows = 0
            return
        if prob >= self.s.vad_threshold:
            if self._bi_windows == 0:
                self._bi_onset = now - WINDOW_MS / 1000  # the window that just ended began ~32 ms ago
            self._bi_windows += 1
        elif prob < self._bi_neg_threshold:
            self._bi_windows = 0  # a dip into the hysteresis band neither counts nor resets
        if self._bi_windows >= self._bi_needed:
            self._interrupt(now)

    def _interrupt(self, detected: float) -> None:
        """The caller barged in: stop audio, cancel the reply (closing the LLM stream). Synchronous."""
        flushed = self.out.flush()
        stopped = time.monotonic()
        phase = "stt" if self._in_stt else self._reply_phase
        self._bi_windows = 0
        if self._in_stt:
            # They are adding to what Whisper is still transcribing: let it finish, then merge.
            self._superseded, self._in_stt = True, False
        else:
            self._responding = False
            for task in (self._speaker, self._current):  # speaker first, so no new clip gets queued
                if task is not None and not task.done():
                    task.cancel()  # reply() then records what was heard
        self.stats.barge_ins += 1
        self.last_barge_in = {"speech_start": self._bi_onset, "detected": detected, "stopped": stopped,
                              "frames_flushed": flushed, "phase": phase}
        log.info("barge-in uuid=%s turn=%d phase=%s speech_to_stop_ms=%d frames_flushed=%d",
                 self.call_id, self._turn_no, phase, round((stopped - self._bi_onset) * 1000), flushed)

    async def close(self) -> None:
        """Call ended: stop whatever is in progress."""
        self._worker.cancel()
        await asyncio.gather(self._worker, return_exceptions=True)

    # ---------- per turn ----------

    def _text(self, text: str) -> str:
        """Text for the log: quoted when LOG_TRANSCRIPTS=true, otherwise only its length."""
        return json.dumps(text, ensure_ascii=False) if self.s.log_transcripts else f"<{len(text)} chars>"

    async def _process_turns(self) -> None:
        """Handle caller turns one at a time, each in its own task so a barge-in can cancel it."""
        while True:
            turn = await self._queue.get()
            self._turn_no += 1
            task = self._current = asyncio.create_task(self._handle_turn(self._turn_no, turn))
            try:
                await asyncio.wait([task])
            except asyncio.CancelledError:  # call ending
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise
            finally:
                self._current = None
            if not task.cancelled() and task.exception() is not None:
                log.error("uuid=%s turn=%d failed", self.call_id, self._turn_no, exc_info=task.exception())

    async def _handle_turn(self, n: int, turn: TurnEnded) -> None:
        """Transcribe one turn, then reply (unless the caller is still talking)."""
        loop = asyncio.get_running_loop()
        self._in_stt, self._superseded = True, False
        try:
            t = await loop.run_in_executor(self.m.stt_executor, self.m.transcriber.transcribe, turn.audio)
        finally:
            self._in_stt = False
        timing = TurnTiming(speech_end=turn.speech_end_time, transcript=time.monotonic(), whisper_ms=t.stt_ms)
        self._trace(n, "stt", timing.since_speech_end(timing.transcript),
                    f"whisper={t.stt_ms}ms audio={turn.audio_ms}ms lang={t.language} detected={t.detected} "
                    f"text={self._text(t.text)}")

        text = " ".join(x for x in (self._carry, t.text) if x)
        self._carry = ""
        timing.caller = text
        if not text:
            log.info("── call %s · turn %d: nothing understood (audio %.1f s) ──", self.call_id[:8], n,
                     turn.audio_ms / 1000)
            return
        if self._superseded:
            self._carry = text  # answered together with what the caller is saying now
            log.info("turn merged uuid=%s turn=%d reason=caller_kept_talking", self.call_id, n)
            return
        await self.reply(n, text, t.language, timing)

    async def reply(self, n: int, user_text: str, language: str, timing: TurnTiming) -> str:
        """LLM (streamed) -> sentences -> TTS -> caller. Returns once the reply has been played.

        If the caller barges in this task is cancelled: only the fully played sentences go into the
        history, marked as interrupted. If they heard nothing, their text is carried to the next turn.
        """
        splitter = SentenceSplitter(soft_split_chars=self.s.tts_soft_split_chars)
        sentences: asyncio.Queue[str | None] = asyncio.Queue()  # None = no more sentences
        played: list[str] = []
        stats = StreamStats()
        parts: list[str] = []
        error = False

        def on_first_audio(t: float) -> None:
            timing.first_audio = t
            self._reply_phase = "playing"

        def emit(sentence: str) -> None:
            if self._reply_phase == "llm":
                self._reply_phase = "tts"
            timing.first_sentence = timing.first_sentence or time.monotonic()
            sentences.put_nowait(sentence)

        self._responding, self._reply_phase = True, "rag"
        speaker = self._speaker = asyncio.create_task(
            self._speak(sentences, language, on_first_audio, played, timing))
        try:
            context = await self._retrieve(n, user_text, timing)
            self._reply_phase = "llm"
            try:
                async for delta in self.m.llm.stream_reply(self.conversation.messages(user_text, context), stats):
                    timing.first_token = timing.first_token or time.monotonic()
                    parts.append(delta)
                    for sentence in splitter.push(delta):
                        emit(sentence)
            except Exception as exc:  # LLM down or timed out: apologise rather than go silent
                error = True
                log.error("uuid=%s turn=%d llm error: %r", self.call_id, n, exc)
                if not parts:
                    parts = [FALLBACK_REPLY.get(language, FALLBACK_REPLY["en"])]
                    for sentence in splitter.push(parts[0]):
                        emit(sentence)
            timing.llm_done = time.monotonic()
            for sentence in splitter.flush():
                emit(sentence)
            sentences.put_nowait(None)
            await speaker
            timing.playback_done = time.monotonic()
        except asyncio.CancelledError:  # barge-in, or the call ended
            speaker.cancel()
            self.out.flush()
            await asyncio.gather(speaker, return_exceptions=True)
            heard = " ".join(played)
            if timing.first_audio is None:
                self._carry = user_text  # heard nothing: answer it together with what they say now
            elif not error:
                self.conversation.add(user_text, heard, interrupted=True)
            self._log_reply(n, language, stats, "interrupted", timing, "".join(parts).strip(), heard=heard,
                            heard_sentences=len(played))
            raise
        finally:
            self._responding, self._reply_phase, self._speaker = False, "-", None

        reply = "".join(parts).strip()
        if not error:  # a failed turn stays out of the history
            self.conversation.add(user_text, reply)
        self.stats.replies += 1
        self._log_reply(n, language, stats, "error" if error else stats.finish_reason or "-", timing, reply)
        return reply

    def _trace(self, n: int, stage: str, ms: int | str, detail: str) -> None:
        """One stage of one turn, in full: "[call t3] rag      38 ms | ...". DEBUG: the INFO view is
        the turn block written by _log_reply."""
        log.debug("[%s t%d] %-7s %5s ms | %s", self.call_id[:8], n, stage, ms, detail)

    async def _retrieve(self, n: int, user_text: str, timing: TurnTiming) -> str | None:
        """Search the knowledge base for this turn; the passages for the prompt, or None."""
        rag = self.m.rag
        if rag is None or not rag.enabled:
            self._trace(n, "rag", "-", "off (RAG_URL not set)")
            timing.found = "knowledge base off (RAG_URL not set)"
            return None
        query = user_text
        prev = self.conversation.last_user_text()
        if prev and len(user_text.split()) <= self.s.rag_followup_words:
            query = f"{prev} {user_text}"  # "¿y los domingos?" alone finds nothing useful
        timing.rag_start = time.monotonic()
        result = await rag.search(query)
        timing.rag_done = time.monotonic()
        server = " ".join(f"{k}={round(v)}" for k, v in result.server_ms.items() if v is not None)
        if result.error:
            self._trace(n, "rag", result.ms, f"FAILED, answering without the knowledge base: {result.error}")
            log.warning("[%s t%d] knowledge-base search FAILED after %d ms: %s", self.call_id[:8], n, result.ms,
                        result.error)
            timing.found = f"SEARCH FAILED ({result.error}): answered without the knowledge base"
            return None
        sources = " ; ".join(f"{p.source} ({p.score:.3f})" for p in result.passages) or "none"
        q = f" query={self._text(query)}" if query != user_text else ""
        self._trace(n, "rag", result.ms, f"hits={len(result.passages)} mode={result.mode} server[{server}]{q} "
                                         f"| {sources}")
        found = " · ".join(f"{short_source(p)} {p.score:.2f}" for p in result.passages) or "nothing relevant"
        searched = f"  (searched: {self._text(query)})" if query != user_text else ""
        timing.found = f"{found}  [{result.ms} ms]{searched}"
        return format_context(result.passages)  # no passages -> "nothing relevant was found"

    def _log_reply(self, n: int, language: str, stats: StreamStats, finish: str, timing: TurnTiming,
                   text: str, heard: str | None = None, heard_sentences: int = 0) -> None:
        """End of a turn: one readable block (INFO), plus the detailed stage lines (DEBUG)."""
        t = timing
        self._log_block(n, stats, finish, t, text, heard, heard_sentences)
        self._trace(n, "reply", t.since_speech_end(t.llm_done), f"lang={language} finish={finish} text={self._text(text)}")
        self._trace(n, "latency", t.since_speech_end(t.first_audio), t.waterfall())
        llm_ms = round((t.llm_done - t.rag_done) * 1000) if t.llm_done and t.rag_done else (
            round((t.llm_done - t.transcript) * 1000) if t.llm_done else "-")
        prompt = (f" prompt_new={stats.prompt_tokens} prompt_cached={stats.cached_tokens} "
                  f"prefill={round(stats.prefill_ms)}ms gen={round(stats.gen_ms or 0)}ms"
                  if stats.prefill_ms is not None else "")
        playback = round((t.playback_done - t.first_audio) * 1000) if t.playback_done and t.first_audio else "-"
        self._trace(n, "totals", t.since_speech_end(t.playback_done or time.monotonic()),
                    f"llm={llm_ms}ms tokens={stats.tokens}{prompt} | tts={round(t.tts_ms)}ms "
                    f"sentences={t.tts_sentences} | playback={playback}ms")

    def _log_block(self, n: int, stats: StreamStats, finish: str, t: TurnTiming, text: str,
                   heard: str | None, heard_sentences: int) -> None:
        """
        ── call 7510fcd9 · turn 1 ─────────────────────────────
         caller  "Can I exchange a sale item at Zeta?"
         found   zeta_telecom_policy > 2. Sale and clearance items 0.99 · ...  [289 ms]
         reply   "No, sale items cannot be exchanged."
         time    first audio 4.9 s = stt 1.6 + rag 0.3 + llm 1.6 + tts 1.4 · turn 9.4 s · 33 tokens
        """
        status = {"stop": "", "length": "  [cut: hit LLM_MAX_TOKENS]", "error": "  [LLM ERROR: apology spoken]"}
        if finish == "interrupted":
            note = (f"  [caller interrupted: heard {heard_sentences} sentence(s)]" if t.first_audio is not None
                    else "  [caller interrupted before any audio]")
        else:
            note = status.get(finish, f"  [{finish}]")
        cached = (f", prompt {stats.prompt_tokens} new + {stats.cached_tokens} cached"
                  if stats.prompt_tokens is not None else "")
        turn_s = (t.playback_done or time.monotonic()) - t.speech_end
        lines = [
            f"── call {self.call_id[:8]} · turn {n} " + "─" * 40,
            f" caller  {self._text(t.caller)}",
            f" found   {t.found}",
            f" reply   {self._text(text) if text else '(nothing)'}{note}",
            f" time    first audio {t.short_waterfall()} · turn {turn_s:.1f} s · {stats.tokens} tokens{cached}",
        ]
        log.info("\n".join(lines))

    async def _speak(self, sentences: asyncio.Queue[str | None], language: str,
                     on_first_audio: Callable[[float], None], played: list[str], timing: TurnTiming) -> None:
        """Synthesise sentences one at a time and queue them for playback; return when all have played."""
        loop = asyncio.get_running_loop()
        clips: list[asyncio.Future] = []
        while (sentence := await sentences.get()) is not None:
            text = clean_for_speech(sentence)
            if not text:
                continue
            while self.out.queued_ms > TTS_LOOKAHEAD_MS:  # enough audio queued: don't run ahead
                await asyncio.sleep(0.05)
            t0 = time.monotonic()
            audio = await loop.run_in_executor(self.m.tts_executor, self.m.tts.synthesize, text, language)
            done = time.monotonic()
            timing.tts_ms += (done - t0) * 1000
            timing.tts_sentences += 1
            timing.first_tts_done = timing.first_tts_done or done
            frames = to_slin_frames(audio, self.m.tts.sample_rate, self.s.tts_gain)
            clip = self.out.play(frames, None if clips else on_first_audio)
            clip.add_done_callback(lambda f, text=text: None if f.cancelled() else played.append(text))
            clips.append(clip)
        if clips:
            await asyncio.wait(clips)


class CallManager:
    """Accepts AudioSocket connections and runs one call per connection. Models are shared by all calls.

    STT and TTS each run in a single worker thread: they are CPU-bound and already multi-threaded
    internally, so running several at once would only make each one slower.
    """

    def __init__(self, settings: Settings, vad: SileroVad, transcriber: Transcriber, stt_executor: Executor,
                 llm: LLMClient, tts: TTSEngine, tts_executor: Executor, rag: RagClient | None = None) -> None:
        self.settings = settings
        self.rag = rag  # None = knowledge base off
        self.vad = vad
        self.transcriber = transcriber
        self.stt_executor = stt_executor
        self.llm = llm
        self.tts = tts
        self.tts_executor = tts_executor
        self.active: set[asyncio.Task] = set()
        self.live_calls = 0  # calls inside the pipeline (a busy rejection does not take a slot)
        self.total_calls = 0

    async def handle_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """asyncio server callback: run the call, then always close the socket."""
        task = asyncio.current_task()
        self.active.add(task)
        try:
            await self._run_call(reader, writer)
        finally:
            self.active.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def _run_call(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Handshake, then read frames until hangup, timeout or error."""
        s = self.settings
        peer = writer.get_extra_info("peername")
        try:  # Asterisk always sends the call's UUID first.
            first = await asyncio.wait_for(read_frame(reader), timeout=s.handshake_timeout_s)
            if first is None or first.kind != Kind.UUID:
                raise ProtocolError(f"expected UUID frame first, got {first.kind if first else 'EOF'}")
            call_id = str(parse_uuid(first.payload))
        except (TimeoutError, ProtocolError, ConnectionError) as exc:
            log.warning("call rejected peer=%s reason=%r", peer, exc)
            return

        self.total_calls += 1
        stats = CallStats()
        out = AudioOut(writer, stats)
        started = time.monotonic()
        if self.live_calls >= s.max_concurrent_calls:
            await self._turn_away(call_id, peer, writer, out, started, stats)
            return

        self.live_calls += 1
        pipeline = CallPipeline(call_id, self, out, stats)
        deadline = started + s.max_call_duration_s
        reason = "unknown"
        log.info("call start uuid=%s peer=%s active_calls=%d", call_id, peer, len(self.active))
        try:
            while True:
                remaining = deadline - time.monotonic()
                try:
                    frame = await asyncio.wait_for(read_frame(reader), timeout=min(s.idle_timeout_s, remaining))
                except TimeoutError:
                    reason = "max_duration" if time.monotonic() >= deadline else "idle_timeout"
                    writer.write(encode_frame(Kind.HANGUP))
                    await writer.drain()
                    break
                if frame is None:
                    reason = "asterisk_closed"  # the caller hung up
                    break
                if frame.kind == Kind.AUDIO_SLIN:
                    if len(frame.payload) % 2 == 0:  # a half sample would be corrupt audio
                        pipeline.on_audio(frame.payload)
                elif frame.kind == Kind.HANGUP:
                    reason = "hangup"
                    break
                elif frame.kind == Kind.ERROR:
                    reason = f"asterisk_error_{frame.payload[:1].hex()}"
                    break
                # DTMF and anything else: ignored (digits are never logged: they may be private).
        except ProtocolError as exc:
            reason = f"protocol_error: {exc}"
        except (ConnectionError, OSError) as exc:
            reason = f"connection_lost: {exc.__class__.__name__}"
        except asyncio.CancelledError:
            reason = "service_shutdown"
            raise
        finally:
            self.live_calls -= 1
            await pipeline.close()
            await out.close()
            log.info("call end uuid=%s reason=%s duration=%.1fs turns=%d replies=%d barge_ins=%d turns_ignored=%d",
                     call_id, reason, time.monotonic() - started, stats.turns, stats.replies,
                     stats.barge_ins, stats.turns_ignored)

    async def _turn_away(self, call_id: str, peer, writer: asyncio.StreamWriter, out: AudioOut,
                         started: float, stats: CallStats) -> None:
        """MAX_CONCURRENT_CALLS is full: speak one short line and hang up. The call pipeline does not run."""
        reason = "busy"
        log.info("call busy uuid=%s peer=%s live_calls=%d limit=%d", call_id, peer,
                 self.live_calls, self.settings.max_concurrent_calls)
        try:
            audio = await asyncio.get_running_loop().run_in_executor(
                self.tts_executor, self.tts.synthesize, BUSY_MESSAGE, "en")
            await out.play(to_slin_frames(audio, self.tts.sample_rate, self.settings.tts_gain))
            writer.write(encode_frame(Kind.HANGUP))
            await writer.drain()
        except asyncio.CancelledError:
            reason = "service_shutdown"
            raise
        except (ConnectionError, OSError) as exc:
            reason = f"connection_lost: {exc.__class__.__name__}"
        finally:
            await out.close()
            log.info("call end uuid=%s reason=%s duration=%.1fs turns=%d replies=%d barge_ins=%d turns_ignored=%d",
                     call_id, reason, time.monotonic() - started, stats.turns, stats.replies,
                     stats.barge_ins, stats.turns_ignored)
