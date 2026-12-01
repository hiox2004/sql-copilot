# 19 - Northwind second database: setup, PII scan, role design (2026-11-30)

Scope: the second sample database chosen in `docs/research/006-second-db-candidates.md`. Set up in the
running `t2sql-postgres` container as database `northwind`. The `saas` database was only read (catalog
count), never written.

## Source (pinned)
- Upstream: https://github.com/pthom/northwind_psql, license Ms-PL (LICENSE file kept as data/external/northwind/LICENSE).
- Commit: `cd0ef28d66369fbe177778e604e4be0f153c9e5c` (default branch HEAD at pin time, from `git ls-remote`).
- `northwind.sql` SHA-256: `0ee30c01ba282f7194f38bf7f99cd6be0470b7ee5f67d0f7ca41fb058d735e0c` (349,810 bytes).
- `LICENSE` SHA-256: `113e017bde8b63ce79bcdd00609039dab93bb846a561b8d28c999b6c4bd1906c`.
- The file is downloaded, not committed: `data/external/` is gitignored. `scripts/setup_northwind.sh` verifies both hashes.
- The dump starts with `DROP TABLE IF EXISTS`, so the script loads only into an empty database.

## Result
- Tables: 14 (base tables, schema `public`, no views). Row counts: categories 8, customers 91, employees 9,
  orders 830, order_details 2155, products 77, suppliers 29, shippers 6, territories 53, region 4, us_states 51,
  employee_territories 49. `customer_demographics` and `customer_customer_demo` are empty in the upstream dump.
- Setup is idempotent: a second run downloads nothing and reports "already loaded (14 tables)".

## PII scan (fictional data, treated as personal data anyway)
25 columns are unreadable to the copilot role:
- customers: contact_name, address, postal_code, phone, fax
- employees: first_name, last_name, title_of_courtesy, birth_date, address, postal_code, home_phone, extension, photo, photo_path, notes
- suppliers: contact_name, address, postal_code, phone, fax
- shippers: phone
- orders: ship_name, ship_address, ship_postal_code

Kept readable on purpose: city, region, country (same rule as saas, which keeps city and country but not street
or postal code), company names, contact_title, job titles, hire dates. `categories.picture` is a binary image,
not personal data, and stays readable.

Consequence: `orders.ship_name` is blocked, so questions about named recipients cannot be answered.

## Role design
- The existing `copilot_ro` role is reused, not a new role. It is cluster-wide and already read-only with
  `statement_timeout = 10s` (infra/postgres/init/01_roles.sh). A new role would need a second password in `.env`.
- Its privileges are per database. In `northwind` it gets CONNECT plus the column grants in
  `data/schema_northwind/grants/copilot_ro.sql` (table grants where no PII, column grants elsewhere).
- Trade-off: one login now reaches two databases. If a database-level split is ever needed, create `copilot_ro_nw`.
- The grants file is hand-written in the format of `render_readonly_grants()`, from the scan above. It is not
  generated from a dictionary yet, because the dictionary is a draft (see below).

## Verification (2026-11-30)
- Admin: 14 tables, row counts as above.
- `copilot_ro`: `SELECT count(*) FROM orders` returns 830.
- Permitted column on a PII-bearing table: `customers.company_name, city` returns a row.
- Refused: `SELECT contact_name FROM customers` and `SELECT birth_date FROM employees` ("permission denied").
- Refused at the grant layer, not only the read-only setting: `BEGIN READ WRITE; INSERT ...` and a PII read in a
  writable transaction both return "permission denied".
- Plain `INSERT` is refused by the read-only setting ("cannot execute INSERT in a read-only transaction").
- `SET statement_timeout = 0` is accepted by the session (known gap, same as saas). The Guard and executor
  handle it (CLAUDE.md).

## Dictionary draft: PII flags do not match the grants
`POSTGRES_DB=northwind .venv/Scripts/python.exe scripts/draft_dictionary.py northwind` wrote
`data/dictionaries/northwind.draft.yaml` (14 tables, gitignored). The drafter flags 15 columns, not 25.
Missing from its flags: customers.contact_name, customers.fax, suppliers.contact_name, suppliers.fax,
employees.title_of_courtesy, employees.extension, employees.photo, employees.photo_path, employees.notes,
orders.ship_name. Fix these by hand in the finished `northwind.yaml`. The Guard reads the dictionary, so the
lists must agree.

## What in src/ assumes one database (listed, not fixed)
- `src/t2sql/core/config.py`: `Settings.db_name` comes from `POSTGRES_DB` (default `saas`). `ro_dsn` and
  `admin_dsn` both connect to that one database. To use Northwind, set `POSTGRES_DB=northwind` for the process.
- `Settings.profile_id` (`PROFILE_ID`) chooses the profile but not the database, so both must be set together.
  Nothing checks that they match.
- `scripts/draft_dictionary.py`: uses `Settings.ro_dsn`, so the database is chosen only by the `POSTGRES_DB`
  environment override. The `northwind` argument picks the profile file only.
- Hard-wired to `saas`: `scripts/gen_column_grants.py` (profile path, psql example, output path under
  `data/schema/`), `scripts/check_golden.py`, `scripts/freeze_eval.py`, `scripts/run_baseline.py`,
  `scripts/run_consistency_eval.py`, `scripts/run_sql.py` (default `--profile saas`), `scripts/run_rag_eval.py`
  (default `saas`), `scripts/show_schema.py`, `scripts/eval_example_selectors.py`, `scripts/promote_feedback.py`.
- `infra/postgres/init/02_load_schema.sh` and `01_roles.sh` set up `saas` only. The Northwind setup does not use them.
- Default `DEFAULT_PROFILE_ID = "saas"` in `core/config.py`.
- The `api/` and `app/` directories contain no database-name hard-coding.

## Not done here (owed by the project rules)
- `docs/setup.md` and `docs/study-guide.html` need a Northwind entry (CLAUDE.md "Docs upkeep"). This doc is the only new doc in this step.
- `data/dictionaries/northwind.yaml` (finished) and the eval set for Northwind are not written.
