# Qwen3-4B Q4: golden sets as text and as phone calls (2026-12-12)

Both golden sets were run twice on the live dialocal stack, which uses Qwen3-4B Q4_K_M at temperature 0 with reranker setup C:

- **Text** (`eval/run_golden.py`): the question goes straight into the call pipeline, with no audio.
- **Call** (`eval/run_call_golden.py`, new): each question is one real call over AudioSocket, as Asterisk places it.
  - The question is spoken by Kokoro `am_michael`, sent as 8 kHz slin in 20 ms frames at real-time pace.
  - Silence is sent while the assistant answers.
  - This adds Whisper on phone audio, turn detection, TTS and playback.
  - Questions written as "(Nova Telecom) How …" are spoken as "Nova Telecom, how …". Read literally, the brackets made the TTS pause long enough to end the turn early.

No other calls ran during these runs. A separate softphone call at 11:00–11:15 started after the call runs had finished (10:15–10:45).

## Answers

| | Text | Call |
|---|---|---|
| v1 correct /44 | 34 (`v1-31-4b-dialocal`) | 34 (`v1-call-01-4b`) |
| v2 correct /33 | 20 (`v2-05-4b-dialocal`) | 18 (`v2-call-01-4b`) |
| **Both, /77** | **54 (70%)** | **52 (68%)** |
| No-answer refused, /12 | - | 9 |

11 questions changed grade between text and call:

- **5 got worse because of the call path.** Three of these were STT errors:
  - R07: "refund take" was heard as "reef intake".
  - X30: "Zeta" was heard as "Zayr", and the model then gave Nova's limit.
  - X14: "Zeta" was heard as "Zader". The answer was wrong in text too.

  The other two (V01, V05) were given the 2024 rule instead of the 2025 one, from the same retrieved passages.
- **The rest moved both ways** (P03, P10, V04, X15 better; X02, X03, X13 worse). That is temperature-0 run-to-run noise plus slightly different wording, as heard by Whisper.

STT got 56 of 77 questions word for word. Most of the other 21 differ only in how numbers and units are written ("5" vs "five", "8 GB" vs "8GB"). The errors that change the meaning are:

- "sale" heard as "cell" (R03)
- "sell" heard as "cell" (S07)
- "refund take" heard as "reef intake" (R07)
- "Zeta" heard as "Zader" (X14) and as "Zayr" (X30)

## Turn splitting

**44 of 77 questions reached the service as 2–3 turns.** Kokoro pauses between sentences ("…after 6 months. Is there a penalty?") and after "Nova Telecom,". Those pauses are longer than `VAD_END_SILENCE_MS=400`.

The barge-in merge handles this: the earlier part never gets a reply, and the LLM answers the whole question once (`turn merged … reason=caller_kept_talking`). It costs ~0.2 s: first audio has a median of 4.64 s when split, against 4.46 s when not split.

A real caller pausing between sentences will hit the same split.

## Latency (call, both sets, n = 77)

| Stage | Median |
|---|---|
| STT (incl. 400 ms end-of-turn silence) | 1546 ms |
| RAG search + rerank | 321 ms |
| LLM first token | 1128 ms |
| LLM first sentence | 351 ms |
| TTS first sentence | 1105 ms |
| **First audio after caller stops** | **4.56 s** (p90 5.65 s, max 6.6 s) |

STT and TTS together take ~2.6 s on CPU, more than the LLM does.

## Files

- Runs: `eval/results/{v1-31-4b-dialocal,v2-05-4b-dialocal}` (text) and `eval/results/{v1-call-01-4b,v2-call-01-4b}` (call; `.calls.jsonl` holds the raw phone-side data)
- Grades: added to `eval/results/v1-answer-grades.csv` and `v2-answer-grades.csv`
