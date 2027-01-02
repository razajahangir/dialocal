import asyncio
import json

import httpx
import pytest

from app import config
from app.config import Settings
from app.llm import Conversation, LLMClient, StreamStats, _ThinkFilter


def test_think_filter_across_deltas():
    f = _ThinkFilter()
    deltas = ["<th", "ink>\nlet me", " think</thi", "nk>\n\nHola", ", ¿qué tal?"]
    assert "".join(f.feed(d) for d in deltas) + f.flush() == "\n\nHola, ¿qué tal?"
    assert f.dropped > 0


def sse(*deltas, reasoning=None) -> bytes:
    chunks = []
    if reasoning:
        chunks.append({"choices": [{"delta": {"reasoning_content": reasoning}}]})
    chunks += [{"choices": [{"delta": {"content": d}}]} for d in deltas]
    chunks.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    return b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"


def test_stream_reply_drops_thinking_and_sends_no_think_flag():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, content=sse("<think>x</think>", "Buenos ", "días."), headers={"content-type": "text/event-stream"})

    async def go():
        s = Settings()
        client = LLMClient(s, httpx.AsyncClient(base_url="http://llm/v1", transport=httpx.MockTransport(handler)))
        stats = StreamStats()
        text = "".join([d async for d in client.stream_reply([{"role": "user", "content": "hola"}], stats)])
        return text, stats

    text, stats = asyncio.run(go())
    assert text == "Buenos días."
    assert stats.finish_reason == "stop"
    assert seen["chat_template_kwargs"] == {"enable_thinking": False} and seen["stream"] is True


def test_conversation_keeps_context_and_trims_history():
    c = Conversation("sys", max_turns=2)
    c.add("u0", "a0")
    c.add("u1", "a1")
    assert [m["content"] for m in c.messages("now")] == ["sys", "u0", "a0", "u1", "a1", "now"]
    c.add("u2", "a2")  # over the limit: the oldest half goes in one step
    assert [m["content"] for m in c.messages("now")] == ["sys", "u2", "a2", "now"]


def test_conversation_prefix_stays_stable_between_trims():
    """Only one turn in max_turns/2 changes the prompt prefix, so the llama.cpp KV cache is reused."""
    c = Conversation("sys", max_turns=8)
    prefix_changes, prev = 0, None
    for i in range(40):
        msgs = c.messages(f"q{i}")
        first = msgs[1]["content"] if len(msgs) > 2 else None
        if prev is not None and first != prev:
            prefix_changes += 1
        prev = first
        c.add(f"u{i}", f"a{i}")
        assert len(c.turns) <= 16
    # history fills at turn 9, then is cut to 4 pairs and refills: one prefix change every 5 turns
    assert prefix_changes == len(range(9, 40, 5))


def test_conversation_without_history():
    c = Conversation("sys", max_turns=0)
    c.add("u0", "a0")
    assert [m["content"] for m in c.messages("now")] == ["sys", "now"]


def test_stream_reply_drops_copied_source_labels():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse("[Zeta Telecom - Returns", " (2025) > 3. SIM", " cards]\n",
                                               "SIM cards are never ", "refundable."),
                              headers={"content-type": "text/event-stream"})

    async def go():
        s = Settings()
        client = LLMClient(s, httpx.AsyncClient(base_url="http://llm/v1", transport=httpx.MockTransport(handler)))
        return "".join([d async for d in client.stream_reply([{"role": "user", "content": "q"}], StreamStats())])

    assert asyncio.run(go()).strip() == "SIM cards are never refundable."


def _reply(*deltas: str) -> str:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse(*deltas), headers={"content-type": "text/event-stream"})

    async def go():
        client = LLMClient(Settings(), httpx.AsyncClient(base_url="http://llm/v1", transport=httpx.MockTransport(handler)))
        return "".join([d async for d in client.stream_reply([{"role": "user", "content": "q"}], StreamStats())])

    return asyncio.run(go())


def test_reply_wholly_in_brackets_is_spoken_without_them():
    # Seen with Qwen3-4B on "Does unused data roll over on Zeta plans?": the filter used to leave nothing.
    out = _reply("[Zeta plans are not", " mentioned. I don't have", " that information.]")
    assert out == "Zeta plans are not mentioned. I don't have that information."


def test_unclosed_bracket_reply_is_never_empty():
    assert _reply("[I don't have", " that information.") == "I don't have that information."


def test_bracketed_reply_keeps_words_split_across_tokens():
    # Token deltas split words ("Z" + "eta", "don" + "'t"): rescuing them must not add spaces.
    assert _reply("[Z", "eta plans are not", " mentioned. I don", "'t have that", " information", ".]") == (
        "Zeta plans are not mentioned. I don't have that information.")


def test_label_used_as_sentence_subject_is_spoken_as_its_title():
    # Seen with Qwen3-4B on "Can I exchange a sale item at Zeta?": dropping the label left "says sale items ...".
    out = _reply("[Zeta", " Telecom - Returns (2025)", " > 2. Sale", " items]", " says", " sale items cannot", " be exchanged.")
    assert out == "Zeta Telecom - Returns (2025) says sale items cannot be exchanged."


def test_label_at_end_of_delta_waits_for_next_text():
    assert _reply("Yes. [Nova Terms > Fees]", " states", " a fee.") == "Yes. Nova Terms states a fee."
    assert _reply("Yes. [Nova Terms > Fees]", " The fee is", " 5 dollars.") == "Yes.  The fee is 5 dollars."


def test_file_name_label_is_spoken_without_extension():
    assert _reply("[policy_terms.md, page 3] says", " 14 days.") == "policy terms says 14 days."


def test_interrupted_marker_is_never_spoken():
    assert _reply("Sure [interrupted by the caller]", " and more.") == "Sure  and more."


def test_system_prompt_comes_from_the_file(tmp_path, monkeypatch):
    assert "voice assistant" in Settings().llm_system_prompt  # the shipped default
    monkeypatch.setattr(config, "PROMPTS_DIR", tmp_path)
    (tmp_path / "mine.local.txt").write_text("You answer for a bakery.\n\nSé breve.\n", encoding="utf-8")
    monkeypatch.setenv("LLM_SYSTEM_PROMPT_FILE", "mine.local.txt")
    assert Settings().llm_system_prompt == "You answer for a bakery.\n\nSé breve."


@pytest.mark.parametrize("content", [None, " \n"])
def test_missing_or_empty_system_prompt_is_an_error(tmp_path, monkeypatch, content):
    monkeypatch.setattr(config, "PROMPTS_DIR", tmp_path)
    if content is not None:
        (tmp_path / "system_prompt.txt").write_text(content)
    with pytest.raises(ValueError, match="system prompt"):
        Settings().llm_system_prompt
