"""Streaming chat client for llama.cpp's OpenAI-compatible server, plus per-call history.

Qwen3 "thinking" is off on the server (`--reasoning off`) and per request (`enable_thinking=false`).
As a last guard, any <think>...</think> text that still arrives is dropped here so it is never spoken.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

from .config import Settings

log = logging.getLogger("voice.llm")

INTERRUPTED_MARK = "[interrupted by the caller]"


@dataclass
class Conversation:
    """One call's chat history. Memory only; discarded when the call ends."""

    system_prompt: str
    max_turns: int  # caller+assistant pairs to keep
    turns: list[dict] = field(default_factory=list)

    def messages(self, user_text: str, context: str | None = None) -> list[dict]:
        """The full prompt for the next reply.

        `context` (knowledge-base passages) goes into this turn's user message only. The system prompt
        and history stay byte-identical, so llama.cpp keeps reusing its KV cache for them, and the
        history holds only what was said, so passages don't fill up the context window turn after turn.
        """
        last = f"{context}\n\nCaller: {user_text}" if context else user_text
        return [{"role": "system", "content": self.system_prompt}, *self.turns, {"role": "user", "content": last}]

    def last_user_text(self) -> str:
        """What the caller said in the previous exchange ("" if nothing yet)."""
        return next((t["content"] for t in reversed(self.turns) if t["role"] == "user"), "")

    def add(self, user_text: str, reply: str, interrupted: bool = False) -> None:
        """Record one exchange.

        `interrupted`: the caller barged in, `reply` holds only what was actually played, and it is
        marked so the model knows the rest was never heard.

        Past the limit the oldest half is dropped at once rather than one pair per turn. The start of
        the prompt then stays the same for several turns, so llama.cpp can reuse its KV cache.
        """
        if interrupted:
            reply = f"{reply} {INTERRUPTED_MARK}".strip()
        if not self.max_turns:
            return
        self.turns += [{"role": "user", "content": user_text}, {"role": "assistant", "content": reply}]
        if len(self.turns) > 2 * self.max_turns:
            del self.turns[: -2 * max(1, self.max_turns // 2)]


@dataclass
class StreamStats:
    tokens: int = 0
    finish_reason: str | None = None  # "stop", "length", ...
    # From llama.cpp's "timings" in the last chunk (None if the server doesn't send them).
    prompt_tokens: int | None = None  # prompt tokens actually processed (not taken from the KV cache)
    cached_tokens: int | None = None  # prompt tokens reused from the KV cache
    prefill_ms: float | None = None  # time to process the prompt
    gen_ms: float | None = None  # time to generate the reply


class _ThinkFilter:
    """Removes <think>...</think> from a stream of text deltas. Tags may be split across deltas."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.inside = False
        self.pending = ""  # possible start of a tag, held back until the next delta
        self.dropped = 0  # characters removed

    def feed(self, delta: str) -> str:
        text, out = self.pending + delta, []
        self.pending = ""
        while text:
            tag = self.CLOSE if self.inside else self.OPEN
            idx = text.find(tag)
            found = idx != -1
            if found:
                body, text = text[:idx], text[idx + len(tag):]
            else:
                # Hold back a trailing partial tag ("<thi") until the next delta shows what it is.
                keep = next((k for k in range(min(len(tag) - 1, len(text)), 0, -1) if tag.startswith(text[-k:])), 0)
                body, self.pending, text = text[: len(text) - keep], text[len(text) - keep:], ""
            if self.inside:
                self._drop(body)
            else:
                out.append(body)
            if found:
                if self.inside:
                    self._closed(out)
                self.inside = not self.inside
        return "".join(out)

    def _drop(self, body: str) -> None:
        self.dropped += len(body)

    def _closed(self, out: list[str]) -> None:
        """Called when a removed block ends, with the text kept so far in this delta."""

    def flush(self) -> str:
        """End of stream: return any held-back text (unless it is inside a think block)."""
        rest, self.pending = self.pending, ""
        if self.inside:
            self._drop(rest)
            return ""
        return rest


def _spoken_title(label: str) -> str:
    """A source label as words to speak: its document title (the part before the first " > "),
    or a file name without its extension and underscores. Empty for anything else in brackets,
    such as the history's [interrupted by the caller] marker."""
    title = " ".join(label.split(" > ")[0].split())
    if not title or title.lower().startswith("interrupted"):
        return ""
    if " > " not in label and re.fullmatch(r"[\w.-]+\.\w{2,5}(, .*)?", title):  # "nova_terms.md, page 3"
        title = re.sub(r"[_-]+", " ", title.split(",")[0].rsplit(".", 1)[0]).strip()
    return title


class _BracketFilter(_ThinkFilter):
    """Removes [...] from the reply. The model sometimes copies a passage's source label
    ("[Zeta Telecom - Returns ... > 3. SIM cards]") into its answer; a spoken reply never needs
    brackets. Done on the stream, before sentence splitting, because a label can contain "3. ".

    When the label is the subject of a sentence ("[Zeta Telecom - Terms > 2. Sale items] says sale
    items cannot be exchanged"), dropping it would leave "says sale items ..."; then the label's
    document title is spoken in its place. A label followed by a new sentence is just dropped."""

    OPEN, CLOSE = "[", "]"
    _MARK = "\x00"  # brackets a closed label's title in the kept text until the next text shows its use

    def __init__(self) -> None:
        super().__init__()
        self.removed: list[str] = []  # the bracketed text, kept for fallback()
        self._body: list[str] = []  # the bracket being removed, as token deltas
        self._carry = ""  # kept text that starts with a marked title still waiting for the next text

    def _drop(self, body: str) -> None:
        super()._drop(body)
        self.removed.append(body)
        self._body.append(body)

    def _closed(self, out: list[str]) -> None:
        title = _spoken_title("".join(self._body))
        self._body = []
        out.append(self._MARK + title + self._MARK)

    def feed(self, delta: str) -> str:
        return self._resolve(self._carry + super().feed(delta), final=False)

    def flush(self) -> str:
        return self._resolve(self._carry + super().flush(), final=True)

    def _resolve(self, text: str, final: bool) -> str:
        out, self._carry = [], ""
        while (i := text.find(self._MARK)) != -1:
            j = text.find(self._MARK, i + 1)
            title, rest = text[i + 1:j], text[j + 1:]
            out.append(text[:i])
            if not rest.strip() and not final:
                self._carry = text[i:]  # wait: the next delta shows whether a sentence continues
                break
            if title and rest.lstrip()[:1].islower():
                out.append(title if rest[:1].isspace() else title + " ")
            text = rest
        else:
            out.append(text)
        return "".join(out)

    def fallback(self) -> str:
        """The bracketed text without its brackets. Spoken when filtering left nothing to say:
        the model sometimes wraps its whole answer in brackets, and a reply must never be empty."""
        return " ".join("".join(self.removed).split())  # pieces are token deltas: join without spaces


class LLMClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.s = settings
        self.client = client or httpx.AsyncClient(
            base_url=settings.llm_base_url, timeout=httpx.Timeout(settings.llm_timeout_s, connect=5.0))

    async def aclose(self) -> None:
        await self.client.aclose()

    async def health(self) -> bool:
        """True when llama-server has the model loaded."""
        try:
            r = await self.client.get(self.s.llm_base_url.removesuffix("/v1") + "/health", timeout=3.0)
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def stream_reply(self, messages: list[dict], stats: StreamStats) -> AsyncIterator[str]:
        """Yield the reply's text as it is generated (thinking removed). Raises on HTTP errors.

        Closing the generator early (barge-in) closes the HTTP stream, which stops llama.cpp generating.
        """
        s = self.s
        body = {
            "model": s.llm_model_name,
            "messages": messages,
            "stream": True,
            "max_tokens": s.llm_max_tokens,
            "temperature": s.llm_temperature,
            "top_p": s.llm_top_p,
            "top_k": s.llm_top_k,
            "chat_template_kwargs": {"enable_thinking": False},
            "cache_prompt": True,  # reuse the KV cache for the unchanged start of the conversation
        }
        think, labels = _ThinkFilter(), _BracketFilter()
        spoken = False  # any non-blank text yielded yet
        async with self.client.stream("POST", "/chat/completions", json=body) as r:
            if r.status_code != 200:
                detail = (await r.aread()).decode(errors="replace")[:300]
                raise RuntimeError(f"LLM HTTP {r.status_code}: {detail}")
            async for line in r.aiter_lines():  # server-sent events: "data: {...}"
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if t := chunk.get("timings"):
                    stats.prompt_tokens, stats.cached_tokens = t.get("prompt_n"), t.get("cache_n")
                    stats.prefill_ms, stats.gen_ms = t.get("prompt_ms"), t.get("predicted_ms")
                choice = (chunk.get("choices") or [{}])[0]
                stats.finish_reason = choice.get("finish_reason") or stats.finish_reason
                delta = choice.get("delta") or {}
                think.dropped += len(delta.get("reasoning_content") or "")  # server-parsed thinking
                if text := delta.get("content"):
                    stats.tokens += 1
                    if visible := labels.feed(think.feed(text)):
                        spoken = spoken or bool(visible.strip())
                        yield visible
        if tail := labels.feed(think.flush()) + labels.flush():
            spoken = spoken or bool(tail.strip())
            yield tail
        if not spoken and (rescued := labels.fallback()):
            log.info("the whole LLM reply was in [brackets]: speaking it without them")
            labels.dropped = 0
            yield rescued
        if think.dropped:
            log.warning("dropped %d chars of thinking output from the LLM", think.dropped)
        if labels.dropped:
            log.info("dropped %d chars of [bracketed] text from the LLM reply (e.g. a copied source label)",
                     labels.dropped)
