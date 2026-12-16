"""Knowledge-base lookup: one /search call to rag-service per caller turn.

Retrieval only. The passages found go into that turn's LLM prompt (see Conversation.messages);
rag-service never writes the answer. Any failure (service down, timeout, bad reply) returns no
passages, so the call carries on as if the knowledge base were empty: calls never break on RAG.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import httpx

from .config import Settings

log = logging.getLogger("voice.rag")


@dataclass
class Passage:
    filename: str
    section: str | None
    text: str
    score: float

    @property
    def source(self) -> str:
        return f"{self.filename} > {self.section}" if self.section else self.filename


@dataclass
class RagResult:
    passages: list[Passage] = field(default_factory=list)
    ms: int = 0  # round trip as seen from the voice service
    server_ms: dict[str, float | None] = field(default_factory=dict)  # rag-service's own breakdown
    mode: str = "-"  # hybrid | vector
    error: str | None = None  # why there are no passages, when the search failed
    skipped: bool = False  # RAG is turned off (no RAG_URL)


class RagClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.s = settings
        self.enabled = bool(settings.rag_url) or client is not None
        headers = {}
        if settings.rag_api_key:
            headers["Authorization"] = f"Bearer {settings.rag_api_key.get_secret_value()}"
        self.client = client or httpx.AsyncClient(
            base_url=settings.rag_url or "http://rag.invalid", headers=headers,
            timeout=httpx.Timeout(settings.rag_timeout_s, connect=min(settings.rag_timeout_s, 1.0)))

    async def aclose(self) -> None:
        await self.client.aclose()

    async def health(self) -> bool:
        """True when rag-service answers and the configured collection exists."""
        if not self.enabled:
            return False
        try:
            r = await self.client.get(f"/collections/{self.s.rag_collection}", timeout=3.0)
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def search(self, query: str) -> RagResult:
        """The top passages for `query`. Never raises (except cancellation, e.g. a barge-in)."""
        if not self.enabled:
            return RagResult(skipped=True)
        start = time.monotonic()
        body = {"query": query[:2000], "collection": self.s.rag_collection, "top_k": self.s.rag_top_k}
        try:
            r = await self.client.post("/search", json=body)
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            data = r.json()
            passages = [Passage(h["filename"], h.get("section"), h["text"].strip(), float(h.get("score", 0.0)))
                        for h in data.get("hits", []) if h.get("text", "").strip()]
            return RagResult(passages, self._ms(start), data.get("timings_ms") or {}, data.get("mode", "-"))
        except httpx.TimeoutException:
            return RagResult(ms=self._ms(start), error=f"timeout after {self.s.rag_timeout_s}s")
        except Exception as exc:  # noqa: BLE001 - any failure means "no passages", never a broken call
            return RagResult(ms=self._ms(start), error=repr(exc)[:200])

    @staticmethod
    def _ms(start: float) -> int:
        return round((time.monotonic() - start) * 1000)


def label(p: Passage) -> str:
    """Where a passage comes from, as the LLM sees it: the heading path (which usually starts with the
    document's title), or the file name when there is no heading or only a PDF page number."""
    if p.section and not p.section.startswith("page "):
        return p.section
    return f"{p.filename}, {p.section}" if p.section else p.filename


NOTHING_FOUND = "Reference information: nothing relevant was found for this question."


def format_context(passages: list[Passage]) -> str:
    """The block put in front of the caller's words in the LLM prompt. Each passage carries its source,
    so the model can tell apart two companies or an old and a new version of the same document.
    No passages (e.g. the reranker found nothing relevant) is said explicitly, so the model does not
    take the missing block as permission to answer from its own knowledge."""
    if not passages:
        return NOTHING_FOUND
    blocks = [f"[{label(p)}]\n{p.text}" for p in passages]
    return "Reference information (each passage starts with its source in brackets):\n\n" + "\n\n".join(blocks)
