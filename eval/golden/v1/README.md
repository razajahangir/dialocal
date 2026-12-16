# Nova Telecom RAG golden set

A small, fake test set for measuring any RAG pipeline. Keep it versioned and never change it between runs.

## Files
- 7 documents (all fake). Two are older/lookalike on purpose:
  - nova_service_terms_2024.md is the OLD version (the correct answers come from the 2025 version).
  - zeta_telecom_policy.md is a look-alike company with different numbers.
- golden_questions.csv has 44 questions with the expected answer, source document, case type, and whether the answer exists in the documents.

## How to run
1. Put all 7 documents in one knowledge base.
2. Ask every question. For each, note: (a) did it retrieve the right document, (b) was the answer correct, (c) for "no" rows, did it say it does not know, (d) time taken.
3. Score: correct answers / 44. Also score per case type to see where it is weak.
4. Change one thing (chunk size, top K, reranking, model), run again, compare before and after.

## Watch out for
- Look-alike mistakes: Nova questions answered with Zeta numbers, or the reverse.
- Version mistakes: old 2024 numbers given instead of 2025.
- Made-up answers on the "no" rows.

Add 5 to 10 new questions now and then, so you are not just tuning to this set.
