"""Incremental sentence splitting for streamed LLM output (English + Spanish), plus TTS text cleanup.

Feed text deltas as they stream in; complete sentences come out as soon as their end is known,
so the first sentence can go to TTS while the LLM is still generating the rest.
"""

from __future__ import annotations

import re

# Words that end with "." but don't end a sentence.
ABBREVIATIONS = {
    # English
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "e.g", "i.e", "approx", "ext",
    # Spanish
    "sra", "srta", "dra", "dña", "ud", "uds", "vd", "vds", "pág", "aprox", "núm", "tel", "p.ej", "ej",
    "av", "avda", "dpto", "depto",
}

_END = ".!?…"
_CLOSERS = "\"')]»”’"
_SOFT = ",;:"
_LAST_WORD = re.compile(r"([\w.]+)$")  # the word just before a "."


class SentenceSplitter:
    """Collects streamed text and returns finished sentences.

    A sentence ends at . ! ? … (plus closing quotes/brackets) followed by whitespace, unless the
    "." belongs to an abbreviation, a number ("3.5", "9.30") or an initial. If a sentence grows
    past `soft_split_chars` without ending, it is cut at the last , ; : so speech can start sooner.
    """

    def __init__(self, soft_split_chars: int = 100, min_chars: int = 2) -> None:
        self.soft_split_chars = soft_split_chars
        self.min_chars = min_chars
        self._buf = ""

    def push(self, delta: str) -> list[str]:
        """Add a streamed delta; return the sentences it completed (often none)."""
        self._buf += delta
        out: list[str] = []
        while True:
            cut = self._find_boundary()
            if cut is None:
                break
            sentence, self._buf = self._buf[:cut].strip(), self._buf[cut:].lstrip()
            if len(sentence) >= self.min_chars:
                out.append(sentence)
            elif sentence:  # too short to say on its own: keep for the next sentence
                self._buf = sentence + " " + self._buf
                break
        return out

    def flush(self) -> list[str]:
        """End of stream: whatever is left is the last sentence."""
        rest, self._buf = self._buf.strip(), ""
        return [rest] if rest else []

    def _find_boundary(self) -> int | None:
        """Index just past the first complete sentence in the buffer, or None if there isn't one yet."""
        buf = self._buf
        i = 0
        while i < len(buf):
            ch = buf[i]
            if ch in _END:
                j = i + 1
                while j < len(buf) and (buf[j] in _END or buf[j] in _CLOSERS):
                    j += 1
                if j >= len(buf):
                    return None  # need to see what follows
                if buf[j].isspace():
                    if ch != ".":
                        return j
                    verdict = self._is_abbreviation_or_number(i)
                    if verdict is None:
                        return None  # depends on the next word, which hasn't streamed in yet
                    if not verdict:
                        return j
                i = j
                continue
            if ch == "\n" and buf[:i].strip():
                return i + 1
            i += 1
        if len(buf) > self.soft_split_chars:
            k = max(buf.rfind(c, 0, len(buf) - 1) for c in _SOFT)
            if k > self.soft_split_chars // 3 and k + 1 < len(buf) and buf[k + 1].isspace():
                return k + 1
        return None

    def _is_abbreviation_or_number(self, dot: int) -> bool | None:
        """True/False, or None if it can't be decided until more text arrives."""
        buf = self._buf
        nxt = buf[dot + 1 :].lstrip()
        if dot > 0 and buf[dot - 1].isdigit() and nxt[:1].isdigit():
            return True  # 3.5 / 9. 30 (rare)
        m = _LAST_WORD.search(buf, 0, dot)
        if not m:
            return False
        word = m.group(1).lower()
        if word in ABBREVIATIONS:
            return True
        if len(word) == 1 and word.isalpha() and word.upper() == m.group(1):  # initial "J."
            return nxt[:1].isupper() if nxt else None
        return False


_MD_PATTERNS = [
    (re.compile(r"<think>.*?</think>", re.S), " "),  # safety net: thinking must never be spoken
    (re.compile(r"\[interrupted[^\]]*\]", re.I), " "),  # history marker (see Conversation.add)
    (re.compile(r"```.*?```", re.S), " "),
    (re.compile(r"`([^`]*)`"), r"\1"),
    (re.compile(r"\[([^\]]+)\]\([^)]+\)"), r"\1"),  # [text](url)
    (re.compile(r"^\s{0,3}#{1,6}\s*", re.M), ""),  # headings
    (re.compile(r"^\s*(?:[-*•+]|\d+[.)])\s+", re.M), ""),  # list markers
    (re.compile(r"(\*\*|__|\*|_)(?=\S)(.+?)(?<=\S)\1"), r"\2"),  # bold/italics
    (re.compile(r"[*#_~|>]+"), " "),
    (re.compile(r"[\U0001F000-\U0001FAFF☀-➿️]"), ""),  # emoji
    (re.compile(r"\s+"), " "),
]


def clean_for_speech(text: str) -> str:
    """Remove markdown/emoji the model may still produce, so TTS doesn't read symbols aloud."""
    for pattern, repl in _MD_PATTERNS:
        text = pattern.sub(repl, text)
    return text.strip()
