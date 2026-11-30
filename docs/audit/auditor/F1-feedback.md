# F1: feedback loop core (pure logic)

Status: core built and tested (43 unit tests, no DB, no model). Not wired to the API, the UI or
the loader. Nothing in the running copilot reads feedback yet.

## Design

| Piece | File | Job |
|---|---|---|
| Feedback log | `src/t2sql/feedback/store.py` | Append-only JSONL at `data/feedback/feedback.jsonl`. Fields: id (UUID), ts (UTC ISO), question, sql, verdict (`up`/`down`), corrected_sql, comment. |
| Reviews file | same module, `feedback.reviews.jsonl` | Append-only human decisions (`approve`/`reject`, reviewed_at). Only the CLI writes it. |
| Promotion | `src/t2sql/feedback/promote.py` | `promote(records, dictionary, dialect, run, golden_items, existing_store_rows)` returns (accepted training rows, [(record, reason)]). |
| CLI | `scripts/promote_feedback.py` | `--list`, `--review --approve/--reject IDs`, `--promote` (dry run unless `--write`). |

Write safety: each append takes an O_CREAT|O_EXCL lock file (`<log>.lock`, stale after 30 s),
then writes the whole line in one `os.write` loop with O_APPEND. Works on Windows and POSIX.

Size caps: question 500, sql 4000 (also corrected_sql), comment 500. Over-cap input is refused,
not truncated. Control characters (Unicode category Cc) are removed; SQL keeps tab, LF and CR.

Output row format: same as `data/training/examples_b1.jsonl` (system text with the pinned date,
user `"\n\n## Question\n" + question`, assistant `{"sql", "assumptions": []}`), plus
`meta = {source: "feedback", kind: "example_store", feedback_id, reviewed_at}`. The comment is
never copied into a row.

## Threat model: poisoning the example store through feedback

Attacker: any user who can reach the feedback endpoint (later), or a crafted line in the log file.
Goal: get attacker text into a few-shot example that the model imitates (prompt injection, wrong
SQL that is then trusted, a PII-leaking query shown as a "good" pattern, or a copy of a golden
item that inflates scores).

| Attack | Blocked by |
|---|---|
| Self-approval (`"reviewed": true` in the log line) | `read_feedback` ignores the field; `reviewed` comes only from the reviews file. |
| Forged approval through the API | The API never imports `append_review` or `apply_reviews`; reviews are written only by the CLI. Promotion itself rejects `reviewed=False`. |
| Instructions hidden in the comment | Comment is stored for humans, never copied into rows (test covers an injection string). |
| Instructions in the question | Control characters removed (no newlines, so no fake turn or `## Question` line). The question is still free text, so the human reviewer must read it (`--list` shows it). |
| Down vote with no fix, or a bogus fix | Down needs `corrected_sql`; the fix goes through the same guard and execution as an up vote. |
| Destructive or write SQL, stacked statements, unknown tables | `guard_sql` (read-only, SELECT only, allowed tables, LIMIT added). |
| PII column read as an example | Guard `blocked_columns` from `dictionary.blocked_columns()`; e-mail addresses in question or SQL refused. |
| Question with an identifier or personal data | Refused when it holds an e-mail or a run of 7+ digits. |
| SQL that returns nothing, too much, or only NULLs | Executed read-only (`run_guarded`); must return 1 to 100 rows, not all NULL. |
| Copy or near-copy of a golden item (eval leakage) | Question equal to a golden question (normalised), or SQL with difflib ratio >= 0.85 to a golden SQL. |
| Duplicates that skew retrieval | Normalised question checked against the existing store and earlier rows in the batch. |
| Writes that race or corrupt the log | Lock file plus one-write appends; malformed lines are counted and skipped, never crash a read. |

Residual risks: a reviewer can approve a harmful but valid-looking question (human judgement);
guard rules are only as complete as the red-team set; ratio 0.85 is a heuristic that can miss
paraphrased golden SQL.

## Not wired yet

- API endpoint to record feedback (must call `append_feedback` only; never review functions).
- UI thumbs buttons in `app/streamlit_app.py`.
- Loader support for a second store: `ExampleStore` reads one file today; `examples_feedback.jsonl`
  is not loaded by any retrieval path, so promoted rows have no effect until that is added and
  evaluated (a new docs/results entry is required).
- Rate limiting and abuse controls on the endpoint.
- `.gitignore`: `data/feedback/` needs a line (not added here, per the brief). `data/training/` is
  already ignored, which covers `examples_feedback.jsonl`.

## Notes for the reviewer

- `promote` takes `golden_items` (objects with `.question` and `.sql`), not bare questions, because
  the SQL-similarity rule needs golden SQL.
- The DB is opened only when at least one item is approved, so `--list` and `--review` never touch it.
