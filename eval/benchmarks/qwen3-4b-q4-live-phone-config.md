# Qwen3-4B Q4 as the phone's model (2026-12-12)

`.env` was switched from Qwen3-1.7B to Qwen3-4B Q4_K_M, with reranker setup C (cutoff 0.1, keep the best 2) and temperature 0. These runs check the live stack against the setup C benchmark ([qwen3-4b-q4-rerank-setups.md](qwen3-4b-q4-rerank-setups.md)).

What changed since the setup C runs (2026-12-11 17:10):

- The system prompt grew by 83 tokens (greetings and "the reference information is not about you" rules).
- Label fix: a copied source label used as the subject of a sentence (`[Zeta Telecom - … > 2. Sale items] says …`) used to be cut, leaving "says sale items cannot be exchanged.". The document title is now spoken in its place (`_BracketFilter` in `voice-service/app/llm.py`).

## Results

| | Setup C (2026-12-11) | Live | Live + label fix |
|---|---|---|---|
| v1 correct /44 | 35 | **34** (`v1-30`) | - |
| v2 correct /33 | 20 | 19 (`v2-03`) | **21** (`v2-04`) |
| RAG search, median | 350 / 425 ms | 359 ms | 363 ms |
| LLM first token, median | 592 / 620 ms | **1040 ms** | **1092 ms** |

- **Answers:** both sets together 55/77, the same as setup C. The 1–2 answer moves on each set are within run-to-run noise. On v2, the label fix turned X17 from a cut sentence into a correct answer.
- **First token is ~0.45 s slower** than in the setup C runs, on every question (median +420 ms on v1, with the same passages). Measured on 2026-12-12:
  - The system prompt is reused from llama.cpp's cache (295 tokens cached), so its 83 new tokens are not the cause.
  - Prefill runs at ~150 tokens/s with flash attention on (145 with it off). The GPU holds 1785 MHz with no throttling.
  - Each turn processes 100–180 new tokens (the passages and the caller's words), which takes ~0.7–1.2 s at that speed.
  - The cause is still open. The setup C numbers imply prefill about twice as fast, and that could not be reproduced.

## Files

- Runs: `eval/results/v1-30-4b-live-phone-config`, `v2-03-4b-live-phone-config`, `v2-04-4b-live-label-fix`
- Grades: added to `eval/results/v1-answer-grades.csv` and `v2-answer-grades.csv`
