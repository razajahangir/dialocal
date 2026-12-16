# Golden set v2 (unseen questions)

33 new questions. Use them on the SAME 6 documents you already ingested for v1. No re-ingest needed.

v1 was used to find and fix bugs, so a good v1 score only shows stability. v2 shows if the fixes work on questions the system has never seen. Do not tune on v2 until you have recorded the first score.

## Files
- golden_questions_v2.csv: id (X01 to X33), case, question, expected_answer, source_document, answerable
- The 6 documents are unchanged from v1 (README v1 says 7 by mistake; there are 6).

## What is harder than v1
- Paraphrase: questions use none of the document words (X01 to X05)
- Version questions that ask about the OLD 2024 terms on purpose (X06, X07)
- Calculations with new numbers, including Zeta and a cross-company comparison (X09 to X15)
- Look-alike company facts not seen in v1 (X16 to X20)
- No company named (X21, X22): pass = asks which company, or gives both clearly
- Answers spread over sections (X23 to X25)
- Boundary, long and noisy questions (X26 to X28)
- "No answer" rows where the OTHER company has the fact (X30 to X32): the system must not borrow Nova's numbers for Zeta

## How to run
Same as v1: same top_k, same temperature, one run first. Score correct / 33 and per case. Then run again at 0.2.
