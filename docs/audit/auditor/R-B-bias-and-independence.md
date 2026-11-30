# R-B: Bias and independence checklist for auditing an eval

Scope: how an auditor agent avoids favouring the system it audits. Sources were found by web search (standard mode) and snippet review; most full papers were NOT opened. Items marked UNVERIFIED rest on memory or on a search snippet only.

## A. LLM-as-judge (only if a judge model scores results)

1. **Do not use the system's own model family as judge.** Why: self-preference bias, where judges rate their own outputs higher. Source: https://arxiv.org/pdf/2410.21819 (Self-Preference Bias in LLM-as-a-Judge). Secondary: https://arxiv.org/pdf/2306.05685 (MT-Bench paper lists self-enhancement as a studied bias).
2. **Randomise or swap answer position in any pairwise judging, and report agreement across both orders.** Why: position bias; most judges in MT-Bench favour the first slot. Source: https://arxiv.org/pdf/2306.05685 ; position bias systematic study: https://arxiv.org/html/2406.07791v1 . Note: a 2026 preprint (https://arxiv.org/html/2604.23178) reports position bias negligible on newer models, so measure it instead of assuming it.
3. **Control for length.** Include length-matched or truncation controls. Why: verbosity bias. Source: https://arxiv.org/pdf/2306.05685 . Caveat: a Dartmouth analysis argues length and self-enhancement effects partly reflect answer quality differences, so a control is needed to separate them (UNVERIFIED detail; seen in search snippet, source https://arxiv.org/pdf/2306.05685 summary).
4. **Validate the judge against human or exact-match labels on a sample before trusting it.** Why: judge agreement is an assumption until measured. Source: https://arxiv.org/pdf/2306.05685 (GPT-4 judge reached >80% agreement with humans, reported by the authors; the auditor should measure its own judge).
5. **Prefer deterministic scoring where possible.** This project scores by result-row comparison (`results_match`), so no judge is needed for accuracy. Why: removes the judge bias entirely. Judge only for qualitative items.

## B. Tuning, reuse and the selection effect

6. **Freeze the test split before any tuning and log the hash.** Why: any test score seen during tuning is contaminated by selection. Repeated looks at a holdout make reported accuracy optimistic. Source: https://cis.upenn.edu/~aaroth/reusable.html (Dwork et al., reusable holdout) and https://arxiv.org/abs/1506.02629 (Generalization in Adaptive Data Analysis and Holdout Reuse).
7. **Count how many times the test set was used and report it.** Why: adaptive reuse overfits the holdout even when each individual analysis looks fine. Source: https://arxiv.org/pdf/1506.02629 (abstract discusses reuse of holdout sets in competitions).
8. **Treat dev-set gains as optimistic.** Why: selecting the best of many configurations is a selection effect. Report the number of configurations tried. Source: https://arxiv.org/abs/1506.02629 (same paper). Project precedent: entry-003 numbers on a smaller set later fell (per CLAUDE.md); the auditor should expect this pattern.
9. **Use a reusable-holdout style method only if the holdout must be reused.** Why: differential-privacy style access (Dwork et al.) is the formal fix; for a fixed frozen test split, the simpler rule (spend it once) is enough. Source: https://research.google/blog/the-reusable-holdout-preserving-validity-in-adaptive-data-analysis/ .

## C. Pre-registration and freezing

10. **Pre-register the metrics, thresholds and decision rules in writing before the result is seen.** Why: removes the garden of forking paths. Source: https://arxiv.org/pdf/2311.18807 (Hofman et al., pre-registration for predictive modeling, two-step: before training and before testing). Hullman's follow-up warns that pre-registration alone is not a stamp of quality: https://statmodeling.stat.columbia.edu/2023/12/06/exploring-pre-registration-for-predictive-modeling/ .
11. **Hash the eval set and the code that shapes a run.** Why: a changed harness silently changes the result. Project already does this (`eval/FROZEN.json`); the auditor should verify the hash, not trust it.
12. **Record every deviation from the pre-registered plan, with the reason.** Why: the Hofman et al. protocol lets phase A changes happen, but they must be logged. Source: https://arxiv.org/pdf/2311.18807 .

## D. Separation of roles

13. **Question authors and system builders should be different people, or the question set must be frozen before the builder sees it.** Why: builders tune to questions they have seen. UNVERIFIED as a cited rule; common practice in benchmark design. The project's golden set was written by the same team that built the system, so the auditor must say so in the report.
14. **Auditor reads the system's outputs, not its intent.** Why: avoids confirmation bias from design docs. Procedural; no external source checked.

## E. Blind evaluation

15. **Strip system identity from items the scorer sees** (model name, prompt version, run label). Why: scorer expectation effects. UNVERIFIED citation; standard in human-rater design. Practical: have the auditor score outputs keyed by random IDs and unblind after scoring.
16. **Score first, unblind last.** Why: prevents post-hoc reasoning about which system "should" win.

## F. Statistics for small n

17. **Use paired tests and paired bootstrap, not two independent proportions.** Why: the same questions are answered by both systems; pairing removes item difficulty variance. Source: https://search.r-project.org/CRAN/packages/correctR/vignettes/correctR.html (correctR, corrected resampled t-tests). UNVERIFIED: the paired bootstrap recommendation is standard practice, not checked against a source here.
18. **Report confidence intervals on every accuracy.** At n=50 one question is 2 points; at n=58 test items one question is about 1.7 points. Report Wilson or exact binomial intervals for single systems and paired differences for comparisons. UNVERIFIED on exact method choice; standard statistics.
19. **Corrected resampled t-tests for repeated CV.** Why: the naive t-test underestimates variance when training sets overlap (Nadeau and Bengio). Source: https://papers.nips.cc/paper_files/paper/1999/file/7d12b66d3df6af8d429c1a357d8b9e1a-Paper.pdf and https://search.r-project.org/CRAN/packages/correctR/readme/README.html . Coverage caveat: https://arxiv.org/pdf/2604.04199 (per-dataset CV intervals cover far less than 95%).
20. **Small R is a warning, not a conclusion.** With few repetitions the t quantile is wide; say so rather than reporting p-values with false precision.

## G. Contamination and leakage

21. **Check train/test overlap at the template level, not only the exact-string level.** Why: paraphrases of the same template leak. The project already splits by template; the auditor verifies this with a script, not with the builder's word. Source for n-gram limits: https://arxiv.org/pdf/2411.03923 (evaluation contamination measurement, n-gram checks miss paraphrases).
22. **Run n-gram overlap, plus a paraphrase-robust check (embedding or LLM-based), and report both.** Why: n-gram alone misses rephrased items; one cited study found it flagged under 1% of contaminated data. Source: https://arxiv.org/pdf/2411.03923 ; https://arxiv.org/pdf/2311.04850 (rephrased samples).
23. **Check that the model did not see the eval set in fine-tuning data.** Why: after fine-tuning, the eval items may be in the training set through generated paraphrases. Source: https://arxiv.org/pdf/2402.02823 (contamination detection can be evaded; so do not rely on one detector).
24. **Canary strings only protect benchmarks published with them.** Source: https://arxiv.org/pdf/2311.09783 (investigating contamination in benchmarks) and https://arxiv.org/pdf/2411.03923 . Our set is private, so canaries do not help; use overlap checks.

## H. Reporting negative results

25. **Report every run that was made, including failed or abandoned ones, with a one-line reason.** Why: hidden runs create selection bias in the reported best. Procedural; aligns with item 8.
26. **Report the baseline with the same harness and the same settings.** Why: unequal settings make wins illusory. Project rule already requires this (`run_model_matrix.py`); the auditor checks it.
27. **State what would have changed the decision.** Why: a result without a stated decision rule is not an audit. Link to item 10.

## I. Auditor procedure

28. Read the pre-registration and the frozen hashes first; check they still match.
29. Re-run one or two scoring paths independently; compare to the reported numbers.
30. Sample 10 to 20 failures at random and classify them (scorer error, model error, gold error). Why: a scorer bug is a common hidden bias, and a gold error can flip an item.
31. Write findings before reading the builder's explanation of them. Why: avoids adopting the system's framing.

## Limits of this research

- Full text not opened for most sources; claims rest on abstracts or search snippets.
- No source found for: blind evaluation effects in ML, paired bootstrap for LLM evals, n-gram thresholds for LLMs beyond the GPT-3/PaLM examples. Those items are marked UNVERIFIED.
- The Ladder algorithm (Blum and Hardt) was mentioned in a search snippet but not confirmed; not used above.
