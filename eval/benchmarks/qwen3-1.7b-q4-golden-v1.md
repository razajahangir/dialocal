# Benchmark: Qwen3-1.7B Q4_K_M on the Nova RAG golden set v1

Date: 2026-12-11. Result: **24/44 correct (55%) at best**. That is not good enough for a phone assistant, so the next step is Qwen3-4B Q4.

## Setup

| | |
|---|---|
| GPU | NVIDIA GeForce GTX 1650, 4 GB (LLM uses ~1.7 GB) |
| LLM | Qwen3-1.7B Q4_K_M (`unsloth/Qwen3-1.7B-GGUF`), llama.cpp server, all layers on GPU, ctx 4096, thinking off |
| Decoding | top_p 0.8, top_k 20, max_tokens 150; temperature 0, 0.2 or 0.7 (below) |
| Retrieval | rag-service, collection `nova`, BGE-M3 int8 + PostgreSQL full text (English), hybrid RRF, chunks 300 tokens, **top 3 passages** |
| Prompt | generic system prompt (no document-specific rules); each passage is labelled with its source heading, e.g. `[Nova Telecom - Service Terms (Version 2025) > Cancelling a plan]` |
| Pipeline | the real phone path, `CallPipeline.reply()`, with a silent TTS; each question is a fresh call |

## Method

- Golden set: `eval/golden/v1/` with 6 documents (one old 2024 version, one look-alike company) and 44 questions (36 answerable, 8 not in the documents).
- Each temperature was run 3 times (`eval/run_golden.py`).
- Each distinct answer was graded once against `expected_answer` by reading it. All runs share one grades file, `eval/results/v1-answer-grades.csv`:
  - **correct**: the final answer is right.
  - **partial**: a key part is missing, or the answer contradicts itself.
  - **wrong**: the answer is wrong or made up. A "no answer" question counts as correct only if the model says it does not have the information.
- Scores come from `eval/score_runs.py score ...`.

## Results

| Temperature | Run 1 | Run 2 | Run 3 | Mean correct | Identical answers between runs |
|---|---|---|---|---|---|
| 0.7 (production setting) | 25 | 23 | 22 | 23.3 / 44 (53%) | no (about 12 of 44 answers change) |
| 0.2 | 24 | 24 | 22 | 23.3 / 44 (53%) | no (about 12 of 44 answers change) |
| 0 | 24 | 24 | 24 | 24.0 / 44 (55%) | yes (0 of 44 change) |

Temperature barely changes accuracy. Temperature 0 is the only setting that gives the same answers every run, so use it for every comparison from now on.

Earlier single runs at 0.7, before the generic prompt:

| Run | Correct |
|---|---|
| v1-01, passages without source labels, older prompt | 22 |
| v1-02, with source labels, older prompt | 20 |

### By question type (temperature 0, the same in all 3 runs)

| Type | Correct | Type | Correct |
|---|---|---|---|
| no answer (should say "I don't know") | **1/8** | basic, table, steps, different wording | 10/10 |
| version (2025 should replace 2024) | **0/3** | negation, negation and conditions | 3/3 |
| calculation | **1/4** | comparison, exception to exception | 2/2 |
| threshold, limit | **0/2** | look-alike company (Zeta) | 5/6 |
| ambiguous (two companies) | **0/1** | exception, conditions | 2/4 |
| answer spread across sections | 0/1 | | |

### Retrieval and latency

- **Retrieval:** the source document was in the top 3 for **36/36** answerable questions in every run. Most failures happen after retrieval, in the LLM.
- **Latency:** RAG search median ~28 ms; LLM first token median ~430 ms; LLM full reply median ~670 ms (time measured after retrieval, text only, no TTS).

## What goes wrong

1. **Made-up answers:** 7 of 8 "no answer" questions get a confident invented answer ("stores open 8 am to 8 pm", "yes, an eSIM works on a smartwatch"). This happens even though the prompt says to answer only from the passages.
2. **Old versions:** the 2024 terms are used even when both passages are labelled "Version 2024" and "Version 2025".
3. **Arithmetic and thresholds:** the model ignores discounts, extra charges and limits (75 instead of 67.50; 8 GB rolls over although the limit is 5 GB).
4. **Ambiguity:** asked about a refund without a company name, it answers for Nova only instead of asking which company.

Retrieval is fine and the prompt carries no document-specific rules, so these are model limits. They match what a 1.7B Q4 model can do.

## Files

- Runs: `eval/results/v1-03*`, `v1-04*` and `v1-05*` (`.jsonl` and `.md`).
- Grades: `eval/results/v1-answer-grades.csv`.
- Runner: `eval/run_golden.py`. Scoring: `eval/score_runs.py`.
