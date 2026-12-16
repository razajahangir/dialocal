"""Knowledge base in the call flow: rag-service is faked with httpx.MockTransport."""

import asyncio
import json
import time

import httpx

from app.config import Settings
from app.llm import Conversation
from app.rag import RagClient
from app.session import AudioOut, CallPipeline, CallStats, TurnTiming
from conftest import FakeTTS, FakeWriter, ScriptedLLM, fake_manager

HOURS = "We are open Monday to Friday from 9 am to 2 pm. On Saturdays we open from 10 am to 1 pm."


class FakeRag:
    """rag-service /search: records each query, answers with `hits` (or fails)."""

    def __init__(self, hits=None, status=200, timeout=False) -> None:
        self.hits = hits if hits is not None else [
            {"filename": "hours.md", "section": "Opening hours", "text": HOURS, "score": 0.033}]
        self.status, self.timeout = status, timeout
        self.queries: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.queries.append(body["query"])
        assert body["collection"] == "clinic" and body["top_k"] == 3
        if self.timeout:
            raise httpx.ReadTimeout("slow", request=request)
        if self.status != 200:
            return httpx.Response(self.status, text="boom")
        return httpx.Response(200, json={"collection": "clinic", "query": body["query"], "mode": "hybrid",
                                         "hits": self.hits, "timings_ms": {"embed": 20.0, "search": 8.0}})

    def client(self, settings: Settings) -> RagClient:
        return RagClient(settings, httpx.AsyncClient(base_url="http://rag", transport=httpx.MockTransport(self.handler)))


async def call(texts, rag: FakeRag | None, reply="On Saturdays we open from ten to one."):
    s = Settings(rag_url="", rag_collection="clinic", rag_top_k=3)
    llm = ScriptedLLM([reply])
    manager = fake_manager(s, llm.client(s), tts=FakeTTS())
    manager.rag = rag.client(s) if rag else None
    stats, out = CallStats(), None
    out = AudioOut(FakeWriter(), stats)
    p = CallPipeline("abcdef12-0000", manager, out, stats)
    replies = []
    for i, text in enumerate(texts, 1):
        now = time.monotonic()
        replies.append(await p.reply(i, text, "en", TurnTiming(speech_end=now, transcript=now)))
    await p.close()
    await out.close()
    return llm, p, replies


def test_passages_reach_the_llm_prompt_but_not_the_history(caplog):
    caplog.set_level("DEBUG")
    rag = FakeRag()
    llm, p, _ = asyncio.run(call(["What time do you open on Saturdays?"], rag))

    assert rag.queries == ["What time do you open on Saturdays?"]
    last = llm.requests[0][-1]
    assert last["role"] == "user" and HOURS in last["content"]
    assert last["content"].endswith("Caller: What time do you open on Saturdays?")
    assert llm.requests[0][0]["content"] == Settings().llm_system_prompt  # system prompt unchanged per turn
    assert p.conversation.turns[0] == {"role": "user", "content": "What time do you open on Saturdays?"}

    msgs = [r.message for r in caplog.records]
    rag_line = next(m for m in msgs if "] rag" in m)
    assert m_has(rag_line, "[abcdef12 t1]", "hits=1", "hours.md > Opening hours", "embed=20", "search=8")
    latency = next(m for m in msgs if "] latency" in m)
    assert "rag " in latency and "llm_first_token" in latency


def m_has(line: str, *parts: str) -> bool:
    missing = [x for x in parts if x not in line]
    assert not missing, (missing, line)
    return True


def test_short_followup_searches_with_previous_turn():
    rag = FakeRag()
    asyncio.run(call(["What time do you open on Saturdays?", "And on Sundays?"], rag))
    assert rag.queries[1] == "What time do you open on Saturdays? And on Sundays?"


def test_no_hits_tells_the_llm_nothing_relevant_was_found():
    from app.rag import NOTHING_FOUND

    llm, _, _ = asyncio.run(call(["Do you offer a student discount?"], FakeRag(hits=[])))
    assert llm.requests[0][-1]["content"] == f"{NOTHING_FOUND}\n\nCaller: Do you offer a student discount?"


def test_rag_down_or_slow_the_call_still_answers(caplog):
    caplog.set_level("DEBUG")
    for rag in (FakeRag(status=500), FakeRag(timeout=True)):
        llm, p, replies = asyncio.run(call(["What time do you open?"], rag))
        assert replies == ["On Saturdays we open from ten to one."]
        assert llm.requests[0][-1]["content"] == "What time do you open?"
    fails = [r.message for r in caplog.records if "] rag" in r.message and "FAILED" in r.message]
    assert len(fails) == 2 and "HTTP 500" in fails[0] and "timeout" in fails[1]


def test_rag_off_is_logged_and_prompt_is_plain(caplog):
    caplog.set_level("DEBUG")
    llm, _, _ = asyncio.run(call(["Hello"], None))
    assert llm.requests[0][-1]["content"] == "Hello"
    assert any("] rag" in r.message and "off" in r.message for r in caplog.records)


def test_conversation_context_only_in_last_message():
    c = Conversation("sys", 4)
    c.add("u0", "a0")
    msgs = c.messages("now", "Reference information:\n- x")
    assert [m["content"] for m in msgs[:3]] == ["sys", "u0", "a0"]
    assert msgs[-1]["content"] == "Reference information:\n- x\n\nCaller: now"
    assert c.last_user_text() == "u0"


def test_context_labels_each_passage_with_its_source():
    from app.rag import Passage, format_context

    ctx = format_context([
        Passage("terms_2025.md", "Nova - Service Terms (Version 2025) > Cancelling a plan", "14 days notice.", 0.03),
        Passage("normas.pdf", "page 2", "PDF text.", 0.02),
        Passage("notes.txt", None, "Plain text.", 0.01),
    ])
    assert "[Nova - Service Terms (Version 2025) > Cancelling a plan]\n14 days notice." in ctx
    assert "[normas.pdf, page 2]\nPDF text." in ctx
    assert "[notes.txt]\nPlain text." in ctx


def test_turn_block_is_one_readable_info_record(caplog):
    caplog.set_level("INFO")
    asyncio.run(call(["What time do you open on Saturdays?"], FakeRag()))
    blocks = [r.message for r in caplog.records if r.levelname == "INFO" and r.message.startswith("── call ")]
    assert len(blocks) == 1, blocks
    lines = blocks[0].splitlines()
    assert lines[0].startswith("── call abcdef12 · turn 1 ")
    assert [ln.split()[0] for ln in lines[1:]] == ["caller", "found", "reply", "time"]
    assert "hours > Opening hours" in lines[2] and "first audio" in lines[4]
    assert not any(r.levelname == "INFO" and "] rag" in r.message for r in caplog.records)  # details are DEBUG
