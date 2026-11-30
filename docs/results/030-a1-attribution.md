# 030 - Who is to blame for the A1 result: our data, not QLoRA (a correction of wording, no new run)

**Date:** 2026-11-23  **Commit:** 59d7172 + uncommitted work  **Raw results:** none new (reads entries 026, 027, docs/audit/01 to 08)

## Why this entry exists
Several of our own summaries said the fine-tune "made it worse" or "regressed", which reads as if QLoRA, the method, was at fault. The evidence we measured says otherwise. This entry fixes the attribution without editing entries 026 and 027.

## What the evidence supports (MEASURED unless marked)
- A1 (QLoRA r16, 2 epochs) scored 51.5% on dev against 67.6/69.1% for the same base model (entry 026).
- **Training data did not look like the exam.** Training SQL had joins in 12 to 13% of rows against 33 to 35% in golden dev/test; A1 lost most on joins (1 join 64% to 33%, 2+ joins 50% to 21%) (entry 027, audit 01).
- **Style was copied from our generator.** The alias `AS n` was in 69% of training SQL and 41% of A1 outputs against 0% for the base (entry 027).
- **Labels were noisy.** 42 of 200 LLM-written paraphrase rows were not clean in two independent readings; 50 questions had SQL that contradicted our metric definitions, all produced by the paraphraser (audit 02a-d, 07).
- **Validation loss could not warn us.** The validation rows were template-disjoint but came from the same generator, so loss 0.0049 measured fit to our generator, not to the exam (entry 026 correction, audit 03, 06).
- Context shift was ruled out: giving A1 the perfect tables did not help (52.2% vs 51.5%) (entry 027).

## About the word "overfitting"
In plain words, the model did fit our training data very well, and our training data was the wrong shape. That is a data mismatch. What we did **not** show is classic memorisation (the same questions reproduced): there was no train-versus-held-out gap on the generator's own distribution, and the paraphrase gap on validation was small. So "overfit to the generator's distribution" is fair; "memorised the training set" is not shown.

## What is NOT established
- Whether a retrain on clean data would beat base plus examples. The clean pipeline (B1 gates, hand audit, devlike validation loss) was built but no model was trained on it.
- Whether learning rate, epoch count, or Q4_K_M versus Q8_0 contributed. None was tested (audit 08 section 1, row 9).
- The size of each data cause. We have a list of causes, not a decomposition.

## Consequence
We stopped fine-tuning because retrieval gave 79.4% on dev with no training and was cheaper to get right (entry 028), not because QLoRA was shown to fail. Fine-tuning stays parked under the stop rule in audit 08 section 7 and can be reopened with the clean data.
