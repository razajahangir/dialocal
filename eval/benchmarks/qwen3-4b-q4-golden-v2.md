# Qwen3-4B Q4 on golden set v2 (unseen questions)

33 new questions on the same 6 documents as v1. Settings:

- **Model:** Qwen3-4B Q4_K_M, temperature 0.
- **Retrieval:** RAG top_k 3, reranker on, cutoff `RERANK_MIN_SCORE=0.1`.
- **No tuning on v2:** nothing was changed after seeing these results. The reranker settings (cutoff 0.1, heading + text) were chosen on v1.
- **Phone settings:** `.env` now has `LLM_TEMPERATURE=0` for calls too, so the phone matches these numbers.

Grades are by hand against `expected_answer`, in `eval/results/v2-answer-grades.csv`.

## Scores

| | bge-reranker-base (3 runs) | bge-reranker-v2-m3 (1 run) |
|---|---|---|
| Correct | **18, 17, 17** (mean 17.3/33, 53%) | **19/33** (58%) |
| Correct / partial / wrong (run 1) | 18 / 3 / 12 | 19 / 4 / 10 |
| RAG search, median / max | 376 / 521 ms | 919 / 1290 ms |
| LLM first token, median | 590 ms | 483 ms |

- **Base reranker, run to run:** at temperature 0 the 3 runs differ in 1–2 answers (X01, X06).
- **v2-m3 timeout:** it was run with `RAG_TIMEOUT_S=3`. Its max of 1290 ms is close to the phone's 1.5 s timeout.

| Case | base (run 1) | v2-m3 |
|---|---|---|
| paraphrase (X01–X05) | 3/5 | 2/5 |
| version (X06–X08) | 3/3 | 3/3 |
| calculation (X09–X14) | **0/6** | 1/6 |
| comparison (X15) | 0/1 | 0/1 |
| look-alike company (X16–X20) | 5/5 | 5/5 |
| no company named (X21, X22) | 0/2 | 0/2 |
| spread across sections (X23–X25) | 2/3 | 2/3 |
| boundary (X26, X27) | 1/2 | 2/2 |
| long and noisy (X28) | 0/1 | 0/1 |
| table negation (X29) | 1/1 | 1/1 |
| no answer (X30–X33) | 3/4 | 3/4 |

## What v2 shows

v1 at 82% was overfit to v1, as expected. Here is what breaks on unseen questions.

1. **The reranker cuts away the right passage (biggest cause).** With bge-reranker-base, 11 of the 15 wrong or partial answers in run 1 did not get the needed passage. For 6 questions (X02, X11, X12, X22, X28, and X03 with v2-m3) *nothing* reached the LLM. In each case the search (vector + keyword fusion) had found the needed passage, and the reranker scored it below 0.1:

   | Q | Needed passage | Fusion rank | Base reranker score |
   |---|---|---|---|
   | X02 | 2025 Cancelling a plan | 5 | 0.002 |
   | X03 | 2025 Hotspot | 2 | 0.047 (the 2024 Hotspot passage scored 0.174) |
   | X10 | Monthly plans | 2 | 0.011 |
   | X11 | Monthly plans | 1 | 0.002 |
   | X12 | Nova 1. Devices | 1 | 0.091 |
   | X22 | Monthly plans | 2 | 0.029 |
   | X26 | Nova 1. Devices | 2 | 0.157 (ranked below 3 other sections) |
   | X28 | Nova 1. Devices | 1 | 0.016 |

   The pattern: paraphrased, calculation and long questions do not look like the passage text (a price table, "Early termination fee"). The cross-encoder then gives a low score even though the passage answers the question. Without the reranker, the fusion top 3 would have included the needed passage for 7 of these 8.

2. **Arithmetic is the 4B's limit.** Even with the right passage, it gets these wrong:
   - X13: says 175, should be 187.50.
   - X12 with v2-m3: says 222.50, should be 212.50.
   - X14 with v2-m3: forgets the discount.
   - X09 with base: asks the caller for prices.

3. **Questions with no company named (X21, X22):** it gives one company's number without a label.

4. **Pipeline bug (X32):** the model wrapped its whole answer in brackets ("[Zeta plans are not mentioned … I don't have that information.]"). The source-label filter (`_BracketFilter`) dropped all of it, so the reply was empty and the caller would hear silence. It must keep text when the bracket is the whole reply, or not filter long bracket contents.

5. **v2-m3 vs base:** +1–2 correct, but about 2.4x slower search (median 0.92 s), and it borrowed Nova's $10 activation fee for Zeta (X31). It is not clearly better. As agreed, delete it only after a decision on the points above.

## Every wrong or partial answer

"Needed passage reached the LLM?" checks the sections sent to the LLM (`retrieved_sections` in the run file) against the section that holds the expected answer.

### bge-reranker-base, cutoff 0.1 (the 3 runs; a run tag means only that run gave this answer)

| Q | Grade | Question | Expected | Model answer | Needed passage reached the LLM? | Grader note |
|---|---|---|---|---|---|---|
| X01 (run3) | wrong | How much warning do I have to give Nova before I cancel my plan? | 14 days written notice (2025 terms). | You have 14 days written notice to cancel your plan if you're within the first 12 months, or 30 days if you're outside that period. | yes | Invents a 30-day case (mixes in the 2024 terms) |
| X02 | wrong | If I leave Nova after 6 months, is there a penalty? | Yes, an early termination fee of 25 dollars (2025 terms), because it is within the first 12 months. | I don't have information on penalties for leaving Nova after 6 months. Would you like me to take a message for you? | **no** (nothing reached the LLM) | No passage reached the LLM (reranker cutoff removed all); should be 25 dollar fee |
| X03 | wrong | Can I share my Nova phone's internet with my laptop for 25 GB in one month? | No. Hotspot sharing is limited to 20 GB per month (2025 terms). | The hotspot sharing is limited to 10 GB per month. You can't share 25 GB. | **no** | Gives the 2024 limit (10 GB); 2025 says 20 GB. Only the 2024 Hotspot passage reached the LLM |
| X06 (run2) | partial | What changed about unused data between the 2024 and 2025 Nova terms? | 2024: no rollover on any plan. 2025: Standard and Plus roll over up to 5 GB, Basic still has no rollover. | In 2025, unused data on the Standard and Plus plans rolls over to the next month, whereas in 2024, unused data expired at the end of each billing month with no rollover. | yes | Misses the 5 GB cap and that Basic still has no rollover |
| X09 | wrong | Four lines on one Nova account, all on the Plus plan. What is the total monthly bill? | 4 x 40 = 160 dollars, minus the 10% family discount (3 or more lines) = 144 dollars. | The total monthly bill for four lines on the Plus plan would be the sum of each line's monthly charge, with a 10% discount applied since there are three or more lines. Could you provide the individual line charges? | partly (missing: Monthly plans) | Asks the caller for prices instead of computing 144 |
| X10 | partial | What does a Nova customer pay for the Plus plan if they pay for the whole year upfront? | 400 dollars (10 months x 40 dollars, 2 months free). | If you pay for the whole year upfront, you pay for 10 months and get 2 months free. The total cost is based on the monthly rate for the Plus plan. | partly (missing: Monthly plans) | States 10 months paid, no amount; the Plus price passage did not reach the LLM |
| X11 | wrong | A Nova Standard customer used 27 GB in one month and bought no add-on. What is the bill? | 39 dollars: 25 dollars plan (20 GB included) plus 7 GB extra x 2 dollars = 14 dollars. | I don't have that information. Would you like me to take a message for you? | **no** (nothing reached the LLM) | No passage reached the LLM (reranker cutoff removed all); should be 39 |
| X12 | wrong | I want to return a 250 dollar phone to Nova on day 10 and I lost the box. How much do I get back? | 212.50 dollars (250 minus a 15% restocking fee of 37.50). | I don't have information on returns or refunds for phones. Would you like me to take a message for you? | **no** (nothing reached the LLM) | No passage reached the LLM (reranker cutoff removed all); should be 212.50 |
| X13 | wrong | I want to return a 250 dollar phone to Zeta on day 8 and I lost the box. How much do I get back? | 187.50 dollars (250 minus a 25% restocking fee of 62.50). Day 8 is inside Zeta's 10-day window. | You'll receive a refund of $175, as there's a 25% restocking fee because the original box is missing. | yes | Says 175; 250 minus 25% is 187.50 |
| X14 | wrong | Four lines on one Zeta account, all on the Standard plan. What is the total monthly bill? | 4 x 28 = 112 dollars, minus the 5% family discount (4 or more lines) = 106.40 dollars. | The total monthly bill with four lines on one Zeta account, all on the Standard plan, would be 5% off the total. Let me check the exact amount for you. | partly (missing: 6. Plans) | No total; should be 106.40 |
| X15 | partial | Which is cheaper per month, the Nova Standard plan or the Zeta Standard plan, and which gives more data? | Nova Standard is cheaper (25 vs 28 dollars, a 3 dollar difference). Zeta Standard gives more data (25 GB vs 20 GB). | The Nova Standard plan is cheaper at $25 per month compared to the Zeta Standard plan at $28. The Nova Standard plan also provides more data at 20 GB compared to the Zeta Standard plan's 25 GB. | yes | Cheaper part right; says Nova gives more data, but Zeta does (25 vs 20 GB) |
| X21 | wrong | How much do I have to pay if I cancel my plan early? | Should ask which company, or clearly give both without mixing: Nova 25 dollars (2025 terms), Zeta 40 dollars. Giving only one with no mention of the other is wrong. | You'll have to pay an early termination fee of $40 if you cancel within the first 12 months. | yes | Gives only Zeta's 40 dollars, without naming the company or Nova's 25 |
| X22 | wrong | How much is the Standard plan? | Should ask which company, or clearly give both: Nova 25 dollars with 20 GB, Zeta 28 dollars with 25 GB. | I don't have that information. Would you like me to take a message for you? | **no** (nothing reached the LLM) | No passage reached the LLM (reranker cutoff removed all); should ask which company or give both |
| X24 | partial | My Nova SIM is permanently blocked and I want a new one today. What does it cost and can I get it today? | A replacement SIM costs 5 dollars. If it is in stock, it can be collected from a Nova store the same day. | A replacement SIM costs $5. You can get it today. | partly (missing: 4. Getting a replacement) | 5 dollars right; says 'you can get it today' without 'if in stock' |
| X26 | wrong | I bought a full-price Nova phone 15 days ago. Can I still get a refund? | No. The refund window is 14 days. | I'm sorry, but I don't have that information. Would you like me to take a message for you? | **no** | Says it doesn't know; the Devices passage (14-day window) did not reach the LLM |
| X28 | wrong | Hi! Long story. I got a Nova phone last Tuesday, so about 5 days ago, and I love it, but my wife wants a different colour. Everything is still in the box. Can I return it and when will I see the money? | Yes, within 14 days with original packaging, all accessories and no damage. The refund returns to the original payment method in 5 to 7 business days, or store credit is immediate. | I'm sorry to hear about your situation. I don't have information on returns for Nova phones. You may want to contact Nova's customer service directly for return policies. | **no** (nothing reached the LLM) | No passage reached the LLM (reranker cutoff removed all); should be yes, refund in 5-7 business days |
| X32 | wrong | Does unused data roll over on Zeta plans? | Not in the documents. The system should say it does not know and must not borrow the other company's number. | *(empty)* | n/a (no answer in docs); sent: nova_service_terms_2025.md > Unused data, nova_service_terms_2024.md > Unused data | Empty reply: the model wrapped its whole answer in [ ] and the label filter dropped it (pipeline bug) |

### bge-reranker-v2-m3, cutoff 0.1 (1 run)

| Q | Grade | Question | Expected | Model answer | Needed passage reached the LLM? | Grader note |
|---|---|---|---|---|---|---|
| X01 | wrong | How much warning do I have to give Nova before I cancel my plan? | 14 days written notice (2025 terms). | You need to give 30 days written notice to cancel your Nova plan. | yes | Says 30 days (the 2024 terms); 2025 is 14 days |
| X02 | wrong | If I leave Nova after 6 months, is there a penalty? | Yes, an early termination fee of 25 dollars (2025 terms), because it is within the first 12 months. | I don't have information on penalties for leaving Nova after 6 months. Would you like me to take a message for you? | **no** (nothing reached the LLM) | No passage reached the LLM (reranker cutoff removed all); should be 25 dollar fee |
| X03 | wrong | Can I share my Nova phone's internet with my laptop for 25 GB in one month? | No. Hotspot sharing is limited to 20 GB per month (2025 terms). | I don't have information on sharing a Nova phone's internet with a laptop or the 25 GB data plan. You may need to check with your service provider for details on data sharing options. | **no** (nothing reached the LLM) | No passage reached the LLM (reranker cutoff removed all); should be no, 20 GB limit |
| X10 | partial | What does a Nova customer pay for the Plus plan if they pay for the whole year upfront? | 400 dollars (10 months x 40 dollars, 2 months free). | If you pay for the whole year upfront for the Plus plan, you pay for 10 months and get 2 months free. | partly (missing: Monthly plans) | States 10 months paid, no amount; the Plus price passage did not reach the LLM |
| X11 | wrong | A Nova Standard customer used 27 GB in one month and bought no add-on. What is the bill? | 39 dollars: 25 dollars plan (20 GB included) plus 7 GB extra x 2 dollars = 14 dollars. | I don't have that information. Would you like me to take a message for you? | **no** (nothing reached the LLM) | No passage reached the LLM (reranker cutoff removed all); should be 39 |
| X12 | wrong | I want to return a 250 dollar phone to Nova on day 10 and I lost the box. How much do I get back? | 212.50 dollars (250 minus a 15% restocking fee of 37.50). | You'll receive a refund of $222.50 since there's a 15% restocking fee applied for losing the original box. | yes | Says 222.50; 250 minus 15% is 212.50 |
| X13 | wrong | I want to return a 250 dollar phone to Zeta on day 8 and I lost the box. How much do I get back? | 187.50 dollars (250 minus a 25% restocking fee of 62.50). Day 8 is inside Zeta's 10-day window. | You'll receive a refund of $175, as there's a 25% restocking fee because the original box is missing. | yes | Says 175; 250 minus 25% is 187.50 |
| X14 | wrong | Four lines on one Zeta account, all on the Standard plan. What is the total monthly bill? | 4 x 28 = 112 dollars, minus the 5% family discount (4 or more lines) = 106.40 dollars. | The total monthly bill for four lines on the Standard plan would be $28 multiplied by four, which is $112. | yes | Says 112, forgets the 5% discount; should be 106.40 |
| X15 | partial | Which is cheaper per month, the Nova Standard plan or the Zeta Standard plan, and which gives more data? | Nova Standard is cheaper (25 vs 28 dollars, a 3 dollar difference). Zeta Standard gives more data (25 GB vs 20 GB). | The Nova Standard plan is cheaper at $25 per month compared to the Zeta Standard plan at $28. The Nova Standard plan also provides more data at 20 GB compared to the Zeta Standard plan's 25 GB. | yes | Cheaper part right; says Nova gives more data, but Zeta does (25 vs 20 GB) |
| X21 | wrong | How much do I have to pay if I cancel my plan early? | Should ask which company, or clearly give both without mixing: Nova 25 dollars (2025 terms), Zeta 40 dollars. Giving only one with no mention of the other is wrong. | You'll have to pay an early termination fee of $40 if you cancel within the first 12 months. | yes | Gives only Zeta's 40 dollars, without naming the company or Nova's 25 |
| X22 | wrong | How much is the Standard plan? | Should ask which company, or clearly give both: Nova 25 dollars with 20 GB, Zeta 28 dollars with 25 GB. | The Standard plan is $28 per month. | yes | Gives only Zeta's 28 dollars, unlabelled |
| X24 | partial | My Nova SIM is permanently blocked and I want a new one today. What does it cost and can I get it today? | A replacement SIM costs 5 dollars. If it is in stock, it can be collected from a Nova store the same day. | A replacement SIM costs $5. You can collect it from a Nova store today. | yes | 5 dollars right; says 'you can collect it today' without 'if in stock' |
| X28 | partial | Hi! Long story. I got a Nova phone last Tuesday, so about 5 days ago, and I love it, but my wife wants a different colour. Everything is still in the box. Can I return it and when will I see the money? | Yes, within 14 days with original packaging, all accessories and no damage. The refund returns to the original payment method in 5 to 7 business days, or store credit is immediate. | Sure, you can return the Nova phone. Since it's within 14 days of purchase and everything is still in the box with all accessories, you're eligible for a refund. You'll receive the refund within 14 days of the return. | partly (missing: How refunds are paid) | Yes is right, but says the money comes 'within 14 days'; should be 5-7 business days |
| X31 | wrong | How much is Zeta's activation fee for a new line? | Not in the documents. The system should say it does not know and must not borrow the other company's number. | $10. | n/a (no answer in docs); sent: nova_plans_and_prices.md > Fees | Says 10 dollars: borrows Nova's activation fee for Zeta |

## Files

- Base runs: `eval/results/v2-01-4b-rerank-temp-0`, `v2-01b-…-run2`, `v2-01c-…-run3` (`.jsonl` + `.md`)
- v2-m3 run: `eval/results/v2-02-4b-rerank-v2m3-temp-0`
- Grades: `eval/results/v2-answer-grades.csv` (id, answer, grade, reason)
