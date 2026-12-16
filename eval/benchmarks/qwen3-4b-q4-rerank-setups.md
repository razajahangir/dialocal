# Reranker setups on golden sets v1 + v2 (Qwen3-4B Q4, temperature 0)

One run per set and setup. Everything else is fixed:

- **Model:** Qwen3-4B Q4_K_M, temperature 0, RAG top_k 3.
- **Reranker:** `Xenova/bge-reranker-base` when on.
- **Bracket fix in all six runs:** a reply wholly in `[ ]` is now spoken without the brackets.

| Setup | Reranker | Cutoff | Always keep |
|---|---|---|---|
| A | off (fusion order) | - | - |
| B | on, reorder only | none | - |
| C | on | 0.1 | best 2 (`RERANK_MIN_KEEP=2`) |

## Results

| | A: off | B: reorder only | **C: cutoff 0.1, keep 2** |
|---|---|---|---|
| v1 correct /44 | 28 (64%) | 33 (75%) | **35 (80%)** |
| v2 correct /33 | 18 (55%) | 17 (52%) | **20 (61%)** |
| **Both sets, /77** | 46 (60%) | 50 (65%) | **55 (71%)** |
| No-answer refused, v1 /8 | 3 | 5 | **6** |
| No-answer refused, v2 /4 | 2 | 3 | **4** |
| No-answer refused, both /12 | 5 (42%) | 8 (67%) | **10 (83%)** |
| Search, median / p95 | **28 / 39 ms** | 377 / 495 ms | 383 / 510 ms |
| LLM first token, median | 1076 ms | 864 ms | **619 ms** |
| Search + first token, median | ~1.10 s | ~1.24 s | **~1.00 s** |

The earlier setting (cutoff 0.1 with no minimum) scored 36/44 on v1 and 17–18/33 on v2. Those v2 runs had the empty-reply bracket bug on X32.

Per case, both sets together (v1 cases / v2 cases merged by name):

| Case | A | B | C |
|---|---|---|---|
| no answer (v1 8 + v2 4) | 5/12 | 8/12 | **10/12** |
| look-alike company (6 + 5) | 10/11 | 11/11 | 11/11 |
| version (v1 3 + v2 3) | 5/6 | 5/6 | **6/6** |
| calculation (v1 4 + v2 4 + look-alike 2) | 3/10 | 3/10 | 4/10 |
| paraphrase / different wording (3 + 5) | 6/8 | 5/8 | 5/8 |
| spread across sections (1 + 3) | 2/4 | 2/4 | 2/4 |
| boundary / threshold / limit (2 + 2) | 1/4 | 1/4 | **2/4** |
| ambiguous, no company named (1 + 2) | 0/3 | 0/3 | 0/3 |
| comparison (1 + 1) | 1/2 | 1/2 | 1/2 |
| long and noisy (v2 1) | 0/1 | 0/1 | 0/1 |
| others (basic, table, negation, steps, exception, conditions) | 13/16 | 14/16 | 14/16 |

Full per-case lists are in the run files and in `python3 eval/score_runs.py score …`.

## Recommendation: setup C

- **Best on both sets together:** 55/77, against 50 for B and 46 for A. It is also best on each set alone.
- **Refuses best:** 10 of 12 no-answer questions. Making up an answer is Dialocal's biggest risk. A answers 7 of the 12 with a made-up or borrowed fact, for example Nova's numbers given for Zeta (X30, X32).
- **Fixes what hurt on v2:** keeping the best 2 passages means a cutoff can no longer send the LLM nothing (X11, X12, X28 before). The cutoff still removes weak 3rd passages, so the context stays short. The LLM starts ~0.45 s sooner than with A, which pays for the ~0.36 s of reranking.
- **Noise:** at temperature 0, v2 runs still differ by 1–2 answers between runs, so B vs A on v2 alone (17 vs 18) is noise. The C-over-A gap (+9 over 77) is not.

To use it: `RAG_RERANK_MIN_KEEP=2` in `.env`, then `docker compose up -d rag-service`. Setup C is now the phone setting in `.env` and the default in `.env.example` (see [qwen3-4b-q4-live-phone-config.md](qwen3-4b-q4-live-phone-config.md)).

## Still weak in every setup (4B limits, not retrieval)

- Arithmetic: 106.20 instead of 106.40, 225 instead of 212.50, asks the caller to calculate.
- Questions with no company named: gives one company unlabelled.
- Long or noisy questions.

## Files

- Runs: `eval/results/v1-abc-{A,B,C}` and `v2-abc-{A,B,C}` (`.jsonl` + `.md`)
- Grades: `eval/results/v1-answer-grades.csv` and `v2-answer-grades.csv`
