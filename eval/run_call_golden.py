"""Run a RAG golden set as real phone calls: audio in, audio out, through the running voice-service.

Each question is one call over AudioSocket, exactly as Asterisk would place it: the question is spoken
by a Kokoro voice that is not the assistant's (8 kHz slin, 20 ms frames, sent in real time), then
silence is sent while the assistant answers. This adds what the text runner (run_golden.py) skips:
Whisper on 8 kHz phone audio, turn detection, TTS and playback.

Step 1, in the voice-tests container (it reaches voice-service:9092 on the internal rag-api network).
voice-service should run with LOG_LEVEL=DEBUG so every stage is logged in ms:

    LOG_LEVEL=DEBUG docker compose up -d voice-service
    docker compose run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v ./eval:/srv/eval voice-tests \
        python eval/run_call_golden.py call eval/golden/v1/golden_questions.csv eval/results/v1-call-01

Step 2, on the host: join the calls with voice-service's logs (transcript, passages, reply, timings):

    python3 eval/run_call_golden.py join eval/results/v1-call-01

Writes <out>.calls.jsonl (step 1), then <out>.jsonl and <out>.md in the same shape as run_golden.py,
plus the STT transcript and the phone-side timings, so score_runs.py can grade it.
"""

from __future__ import annotations

import asyncio
import csv
import json
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))  # see run_golden.py: /srv holds the voice-service `app` package

CALLER_VOICE = "am_michael"  # not the assistant's voice (af_heart)
FRAME_BYTES, FRAME_S = 320, 0.020
LEAD_SILENCE_S = 1.0  # before the caller speaks, as after a call is answered
REPLY_DONE_SILENCE_S = 2.0  # assistant silent this long after it spoke: the reply is over
NO_REPLY_TIMEOUT_S = 25.0  # nothing heard this long after the question: give up on the call
REFUSAL = re.compile(r"don'?t have|do not have|not sure|no information|can'?t find|cannot find|take a message|"
                     r"don'?t know|do not know|not available|not mentioned", re.I)


# ---------- step 1: place the calls (voice-tests container) ----------

def spoken(question: str) -> str:
    """The question as a caller would say it: "(Nova Telecom) How ..." -> "Nova Telecom, how ...".
    Read literally, the brackets make the TTS pause long enough to end the turn early."""
    if m := re.match(r"\((.+?)\)\s*(.+)", question):
        return f"{m[1]}, {m[2][0].lower()}{m[2][1:]}"
    return question


def synth_frames(tts, text: str) -> list[bytes]:
    from app.tts import to_slin_frames
    audio, rate = tts.create(text, voice=CALLER_VOICE, speed=1.0, lang="en-us")
    return to_slin_frames(audio, rate)


async def one_call(host: str, port: int, question_frames: list[bytes]) -> dict:
    from app.audiosocket import Kind, encode_frame, read_frame

    call_id = uuid.uuid4()
    reader, writer = await asyncio.open_connection(host, port)
    writer.write(encode_frame(Kind.UUID, call_id.bytes))
    silence = b"\x00" * FRAME_BYTES
    script = [silence] * int(LEAD_SILENCE_S / FRAME_S) + question_frames
    state = {"speech_end": None, "first_audio": None, "last_audio": None, "frames_in": 0, "audio_in": bytearray()}

    async def receive() -> None:
        while (frame := await read_frame(reader)) is not None:
            if frame.kind == Kind.AUDIO_SLIN and any(frame.payload):
                now = time.monotonic()
                state["first_audio"] = state["first_audio"] or now
                state["last_audio"] = now
                state["frames_in"] += 1
                state["audio_in"] += frame.payload
            elif frame.kind in (Kind.HANGUP, Kind.ERROR):
                return

    rx = asyncio.create_task(receive())
    start, i = time.monotonic(), 0
    while True:  # send one frame every 20 ms, on a fixed clock like an RTP stream
        if i < len(script):
            writer.write(encode_frame(Kind.AUDIO_SLIN, script[i]))
            if i == len(script) - 1:
                state["speech_end"] = time.monotonic()
        else:
            writer.write(encode_frame(Kind.AUDIO_SLIN, silence))
            now = time.monotonic()
            if state["last_audio"] and now - state["last_audio"] > REPLY_DONE_SILENCE_S:
                break
            if not state["first_audio"] and now - state["speech_end"] > NO_REPLY_TIMEOUT_S:
                break
            if rx.done():
                break
        await writer.drain()
        i += 1
        await asyncio.sleep(max(0.0, start + i * FRAME_S - time.monotonic()))

    writer.write(encode_frame(Kind.HANGUP))
    await writer.drain()
    writer.close()
    rx.cancel()
    end = state["speech_end"]
    return {
        "call_id": str(call_id),
        "question_audio_s": round(len(question_frames) * FRAME_S, 2),
        "phone_first_audio_ms": round((state["first_audio"] - end) * 1000) if state["first_audio"] else None,
        "reply_audio_s": round(state["frames_in"] * FRAME_S, 2),
    }


def call_main(questions_csv: str, out: str, host: str = "voice-service", port: int = 9092) -> None:
    from kokoro_onnx import Kokoro

    tts = Kokoro("/models/tts/kokoro/kokoro-v1.0.int8.onnx", "/models/tts/kokoro/voices-v1.0.bin")
    rows = list(csv.DictReader(open(questions_csv, encoding="utf-8")))
    path = Path(f"{out}.calls.jsonl")
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            frames = synth_frames(tts, spoken(row["question"]))
            result = asyncio.run(one_call(host, port, frames))
            rec = {**row, **result}
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            print(f"{row['id']:4} first audio {result['phone_first_audio_ms']} ms  reply {result['reply_audio_s']} s",
                  flush=True)
            time.sleep(1.0)  # let the service log the call end before the next one
    print(f"wrote {path}")


# ---------- step 2: join with voice-service logs (host) ----------

STAGE = re.compile(r"\[(?P<cid>[0-9a-f]{8}) t(?P<turn>\d+)\] (?P<stage>\w+)\s+(?P<ms>-|\d+) ms \| (?P<detail>.*)")
TEXT = re.compile(r'text=(".*")\s*$')


def parse_logs() -> dict[str, dict[int, dict]]:
    logs = subprocess.run(["docker", "compose", "logs", "--no-log-prefix", "--no-color", "voice-service"],
                          capture_output=True, text=True, check=True).stdout
    calls: dict[str, dict[int, dict]] = {}
    for line in logs.splitlines():
        if m := STAGE.search(line):
            turn = calls.setdefault(m["cid"], {}).setdefault(int(m["turn"]), {})
            stage, detail = m["stage"], m["detail"]
            turn[f"{stage}_ms"] = None if m["ms"] == "-" else int(m["ms"])
            if stage in ("stt", "reply") and (t := TEXT.search(detail)):
                turn[f"{stage}_text"] = json.loads(t[1])
            if stage == "rag":
                turn["rag_detail"] = detail
            if stage == "latency":
                turn["latency_parts"] = dict((k, int(v)) for k, v in re.findall(r"(\w+) (\d+)(?= |$)", detail.split("=", 1)[-1]))
            if stage == "totals":
                turn["totals"] = detail
    return calls


def join_main(out: str) -> None:
    calls = parse_logs()
    recs = [json.loads(l) for l in open(f"{out}.calls.jsonl", encoding="utf-8")]
    rows = []
    for r in recs:
        turns = calls.get(r["call_id"][:8], {})
        if len(turns) > 1:
            print(f"warning: {r['id']} was split into {len(turns)} turns; joining their text", file=sys.stderr)
        stt = " ".join(t.get("stt_text", "") for _, t in sorted(turns.items())).strip()
        answer = " ".join(t.get("reply_text", "") for _, t in sorted(turns.items())).strip()
        last = turns[max(turns)] if turns else {}
        rag = last.get("rag_detail", "")
        rows.append({
            **{k: r[k] for k in ("id", "case", "question", "expected_answer", "source_document", "answerable")
               if k in r},
            "stt_text": stt,
            "turns": len(turns),
            "answer": answer,
            "refused": bool(REFUSAL.search(answer)),
            "retrieval_hit": (r.get("source_document", "none") != "none" and
                              any(d.strip() in rag for d in r.get("source_document", "").split(" and "))) or None,
            "rag_detail": rag,
            "stt_ms": last.get("stt_ms"), "rag_ms": last.get("rag_ms"),
            "latency": last.get("latency_parts", {}),
            "server_first_audio_ms": last.get("latency_ms"),
            "phone_first_audio_ms": r["phone_first_audio_ms"],
            "question_audio_s": r["question_audio_s"], "reply_audio_s": r["reply_audio_s"],
            "totals": last.get("totals"),
            "call_id": r["call_id"],
        })
    with open(f"{out}.jsonl", "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def med(key: str) -> str:
        vals = sorted(v for row in rows if (v := row.get(key)) is not None)
        return f"{vals[len(vals) // 2]}" if vals else "-"

    md = [f"# {Path(out).name}: golden set as phone calls", "",
          f"- Questions: {len(rows)}; split into several turns: {sum(r['turns'] > 1 for r in rows)}; "
          f"no turn logged: {sum(r['turns'] == 0 for r in rows)}",
          f"- First audio after the caller stops, median: {med('server_first_audio_ms')} ms (service) / "
          f"{med('phone_first_audio_ms')} ms (phone side, includes the 400 ms end-of-turn silence)",
          f"- STT median {med('stt_ms')} ms, RAG median {med('rag_ms')} ms", "",
          "| id | heard (STT) | answer | first audio ms |", "|---|---|---|---|"]
    for r in rows:
        cell = lambda s: (s or "").replace("|", "/").replace("\n", " ")
        md.append(f"| {r['id']} | {cell(r['stt_text'])} | {cell(r['answer'])} | {r['phone_first_audio_ms']} |")
    Path(f"{out}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"wrote {out}.jsonl and {out}.md")


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "call":
        call_main(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 3 and sys.argv[1] == "join":
        join_main(sys.argv[2])
    else:
        sys.exit(__doc__)
