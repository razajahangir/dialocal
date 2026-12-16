# Benchmark: Qwen3-4B Q4_K_M on the Nova RAG golden set v1

Date: 2026-12-11. Result: **27/44 correct (61%) at temperature 0**, the same in all 3 runs. Qwen3-1.7B scored 24/44 (55%) at temperature 0. Single runs at 0.2 and 0.7 scored 28/44. The cost is about 2.5 times more LLM latency.

The setup, method and grading are the same as in [qwen3-1.7b-q4-golden-v1.md](qwen3-1.7b-q4-golden-v1.md). Only the model changed: `unsloth/Qwen3-4B-GGUF`, `Qwen3-4B-Q4_K_M.gguf`, all layers on the GTX 1650 (3.1 of 4 GB in use).

Temperature 0 was run 3 times. Temperatures 0.2 and 0.7 were run once each. All answers are graded in `eval/results/v1-answer-grades.csv`.

## Results

| Model | Temperature | Correct | Partial | Wrong |
|---|---|---|---|---|
| Qwen3-1.7B | 0 (mean of 3 runs, all identical) | 24.0 | 3 | 17 |
| Qwen3-1.7B | 0.2 (mean of 3) | 23.3 | | |
| Qwen3-1.7B | 0.7 (mean of 3) | 23.3 | | |
| **Qwen3-4B** | **0 (3 runs: 27, 27, 27)** | **27** | 2 | 15 |
| **Qwen3-4B** | 0.2 (1 run) | **28** | 2 | 14 |
| **Qwen3-4B** | 0.7 (1 run) | **28** | 2 | 14 |

### By question type

| Type | 1.7B (temp 0) | 4B (0.2 / 0.7) |
|---|---|---|
| no answer (should say "I don't know") | 1/8 | **3/8** / **3/8** |
| version (2025 should replace 2024) | 0/3 | **2/3** / **2/3** |
| calculation | 1/4 | 1/4 / 1/4 |
| look-alike company | 5/6 | 5/6 / 5/6 |
| conditions | 1/2 | 2/2 / 1/2 |
| exception | 1/2 | 1/2 / 1/2 |
| threshold, limit, ambiguous, spread across sections | 0/4 | 0/4 / 0/4 |
| basic, table, negation, different wording, steps, comparison, exception to exception | all correct | all correct |

### Latency (text only, after retrieval)

| | 1.7B (temp 0) | 4B (0.2) | 4B (0.7) |
|---|---|---|---|
| LLM first token, median | ~430 ms | ~1270 ms | ~1080 ms |
| LLM full reply, median | ~670 ms | ~1830 ms | ~1630 ms |

In a real call, the first audio came about 4.3 to 5.7 s after the caller stopped speaking, compared with about 3.1 to 3.3 s on 1.7B.

## What 4B fixed and what it did not

- **Better:**
  - Says "I don't have that information" for student discount, insurance and store hours.
  - Uses the 2025 terms for cancellation notice and the termination fee.
  - Works out the yearly price (250).
- **Still wrong:**
  - Made-up answers on 5 of 8 "no answer" questions (shipping refund, return at any store, router plan, pausing a plan, smartwatch eSIM).
  - The hotspot limit still comes from the 2024 terms.
  - Arithmetic: 360 or 370 instead of 340, 75 instead of 67.50.
  - Discount thresholds (Nova 3 lines, Zeta 4 lines).
  - Rollover limit: says 60 GB.
  - New errors: says 2 GB is "within the 1 GB limit" (temp 0.2), and says chat is closed at midnight (temp 0.7).
- **Fixed in the pipeline (not a model change):**
  - 4B sometimes copied a passage's source label (`[Zeta Telecom - ... > 3. SIM cards and eSIMs]`) into its answer, which TTS would have read aloud.
  - Bracketed text is now removed from the LLM stream (`_BracketFilter` in `voice-service/app/llm.py`), with a test.

## Temperature 0 (3 runs)

- **Score:** all three runs scored 27/44. Only one answer changed between runs: R04 said 360 in one run and 370 in the others. Both are wrong; the correct answer is 340.
- **Wrong at 0 but right in the 0.2 run:** V06 says chat is closed at midnight; it is open 24 hours.
- **By type:** no answer 3/8, version 2/3, calculation 1/4, look-alike company 5/6, negation and conditions 0/1 (R06 refund rule).
- **Latency:** first token median ~1050 ms; full reply median ~1450 ms.
- **Source labels:** none appeared in the answers. The bracket filter was already active for these runs.

## Caveats

- The 0.2 and 0.7 rows are single runs. On 1.7B, runs at those temperatures differed by up to 3 correct answers, so the 28 is within noise of the 27.
- Use temperature 0 to compare models and settings: 4B at 0 scores **27 vs 24** for 1.7B, so 4B is better by 3 questions out of 44.

## With the reranker (RAG_RERANKER=local)

Same model (Qwen3-4B Q4), temperature 0, 3 runs. rag-service now runs a cross-encoder after fusion:

- **Model:** `Xenova/bge-reranker-base`, int8 ONNX, on CPU.
- **Candidates:** scores the top 10 fused hits.
- **What it reads:** the heading path plus the chunk text.
- **Cutoff:** drops passages below 0.1.
- **Nothing left:** the LLM is told "nothing relevant was found".

| | Without reranker | **With reranker** |
|---|---|---|
| Correct (3 runs) | 27, 27, 27 | **36, 36, 36** |
| Correct / partial / wrong | 27 / 2 / 15 | **36 / 2 / 6** |
| no answer (says it doesn't know) | 3/8 | **7/8** |
| version | 2/3 | **3/3** |
| look-alike company | 5/6 | **6/6** |
| calculation | 1/4 | 2/4 |
| limit | 0/1 | **1/1** |
| RAG search, median | 28 ms | 417 ms |
| LLM first token, median | 1070 ms | **717 ms** |
| RAG + LLM first token, median | ~1.10 s | ~1.13 s |

- **Fixed (10):** R04, R06, R09, R10, P10, V05, V06, V07, Z04, S09.
- **Broken (1):** V04. It now says the unused 3 GB is lost.
- **Speed:** the reranker adds ~0.39 s to search, but the LLM starts ~0.35 s sooner. Its context is shorter and holds only relevant passages, and for 5 questions it is just "nothing relevant was found". Time to the first word is about the same.
- **One fix that mattered:** the cross-encoder first read only the chunk text. Chunk text often lacks the words that say what it is about, such as "Zeta" or "Version 2025". Zeta's refund passage then scored 0.009 for "What is Zeta's refund window?". Giving it the heading path plus the text fixed this. Every needed passage now scores 0.41 or more, except P04, whose passage search never finds.
- **Cutoff 0.1:** chosen up front, not tuned on this set. A higher cutoff would drop more "no answer" passages, but it would be fitted to these 44 questions.

Still wrong or partial with the reranker:

| Question | Problem | Kind |
|---|---|---|
| A01 | Answers for one company only | LLM |
| R02 | No exchange check | LLM |
| P02 | Asks the caller for prices instead of computing | LLM |
| P03 | States the rule without applying it | LLM |
| V04 | Says the data is lost | LLM |
| V08 | Invents a way to pause the plan | LLM |
| S03 | Says it costs nothing; should be 5 dollars | LLM |
| P04 | Says it doesn't know; the Fees passage is never retrieved, which is honest but unanswered | retrieval |
