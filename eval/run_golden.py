"""Run a RAG golden set through the real call pipeline (text in, text out; no audio).

Each question is one fresh call: CallPipeline.reply() runs exactly what a phone turn runs
(rag-service search -> prompt -> streamed LLM -> sentence splitter), with a silent TTS.

    docker compose run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v ./eval:/srv/eval -e RAG_COLLECTION=nova voice-tests \
        python eval/run_golden.py eval/golden/v1/golden_questions.csv eval/results/v1-baseline

Writes <out>.jsonl (everything per question) and <out>.md (a table to read and grade).
Answers are not graded here: correctness is judged by reading each answer against expected_answer.
The script only flags what it can check mechanically: whether the source document was retrieved,
and whether a "no answer" question got a refusal.
"""

from __future__ import annotations

import asyncio
import csv
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

# `python eval/run_golden.py` puts /srv/eval (this file's folder) on sys.path, not the working
# directory /srv that holds the voice-service `app` package.
sys.path.insert(0, str(Path.cwd()))

from app.config import Settings  # noqa: E402
from app.llm import LLMClient  # noqa: E402
from app.rag import RagClient  # noqa: E402
from app.session import AudioOut, CallManager, CallPipeline, CallStats, TurnTiming # noqa: E402

REFUSAL = re.compile(r"don'?t have|do not have|not sure|no information|can'?t find|cannot find|take a message|"
                     r"don'?t know|do not know|not available", re.I)


class SilentTTS:
    sample_rate = 24_000

    def synthesize(self, text: str, language: str) -> np.ndarray:
        return np.zeros(0, np.float32)


class NoVad:
    def new_stream(self):
        return self


class NullWriter:
    def write(self, data: bytes) -> None: ...

    async def drain(self) -> None: ...

    def is_closing(self) -> bool:
        return False


async def run(csv_path: Path, out: Path) -> None:
    s = Settings()
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    llm, rag = LLMClient(s), RagClient(s)
    manager = CallManager(s, NoVad(), None, ThreadPoolExecutor(1), llm, SilentTTS(), ThreadPoolExecutor(1), rag)

    # Record what each turn retrieved and what llama.cpp reported, without changing the pipeline.
    seen: dict = {}
    search, stream = rag.search, llm.stream_reply

    async def recording_search(query):
        seen["rag"] = r = await search(query)
        return r

    def recording_stream(messages, stats):
        seen["messages"], seen["stats"] = messages, stats
        return stream(messages, stats)

    rag.search, llm.stream_reply = recording_search, recording_stream

    print(f"{len(rows)} questions, collection={s.rag_collection} top_k={s.rag_top_k} "
          f"model={s.llm_model_name} temperature={s.llm_temperature}", flush=True)
    results = []
    for row in rows:
        seen.clear()
        stats = CallStats()
        out_audio = AudioOut(NullWriter(), stats)
        p = CallPipeline(f"eval-{row['id']}", manager, out_audio, stats)
        now = time.monotonic()
        timing = TurnTiming(speech_end=now, transcript=now)
        answer = await p.reply(1, row["question"], "en", timing)
        await p.close()
        await out_audio.close()

        r, st = seen.get("rag"), seen.get("stats")
        retrieved = [x.filename for x in r.passages] if r else []
        sources = [x.strip() for x in re.split(r"\band\b|,", row["source_document"]) if x.strip() not in ("", "none")]
        answerable = row["answerable"].strip().lower() == "yes"
        res = {
            **row,
            "answer": answer,
            "retrieved": retrieved,
            "retrieved_sections": [x.source for x in r.passages] if r else [],
            "retrieval_hit": all(src in retrieved for src in sources) if answerable else None,
            "refused": bool(REFUSAL.search(answer)),
            "rag_ms": r.ms if r else None,
            "rag_error": r.error if r else None,
            "first_token_ms": round((timing.first_token - timing.rag_done) * 1000) if timing.first_token else None,
            "llm_ms": round((timing.llm_done - timing.rag_done) * 1000) if timing.llm_done else None,
            "prompt_tokens": (st.prompt_tokens or 0) + (st.cached_tokens or 0) if st else None,
            "tokens": st.tokens if st else None,
        }
        results.append(res)
        flag = ("hit " if res["retrieval_hit"] else "MISS") if answerable else ("refused" if res["refused"] else "ANSWERED")
        print(f"{row['id']:4} {flag:8} {res['llm_ms']:>5}ms  {answer}", flush=True)

    await llm.aclose()
    await rag.aclose()
    write(results, out, s)


def write(results: list[dict], out: Path, s: Settings) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    jsonl, md = out.parent / f"{out.name}.jsonl", out.parent / f"{out.name}.md"  # names may contain dots
    with jsonl.open("w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    ans = [r for r in results if r["answerable"].lower() == "yes"]
    no = [r for r in results if r["answerable"].lower() != "yes"]
    hits = sum(bool(r["retrieval_hit"]) for r in ans)
    refused = sum(r["refused"] for r in no)
    llm_ms = sorted(r["llm_ms"] for r in results if r["llm_ms"] is not None)
    lines = [
        f"# Golden set run: {out.name}",
        "",
        f"collection `{s.rag_collection}`, top_k {s.rag_top_k}, model `{s.llm_model_name}`, "
        f"temperature {s.llm_temperature}",
        "",
        f"- Retrieval: source document in the top {s.rag_top_k} for {hits}/{len(ans)} answerable questions",
        f"- No-answer questions refused: {refused}/{len(no)}",
        f"- LLM time (after retrieval): median {llm_ms[len(llm_ms) // 2]} ms, max {llm_ms[-1]} ms",
        "",
        "| id | case | question | expected | answer | retrieved |",
        "|---|---|---|---|---|---|",
    ]
    cell = lambda t: str(t).replace("|", "\\|").replace("\n", " ")  # noqa: E731
    for r in results:
        mark = "" if r["retrieval_hit"] is not False else " ⚠ MISS"
        lines.append(f"| {r['id']} | {cell(r['case'])} | {cell(r['question'])} | {cell(r['expected_answer'])} | "
                     f"{cell(r['answer'])} | {cell(', '.join(r['retrieved']))}{mark} |")
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nwrote {jsonl} and {md}")


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1]), Path(sys.argv[2])))
