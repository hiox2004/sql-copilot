# 006 - Second public sample database candidates (2026-11-30)

Method: primary sources only where possible (repo LICENSE files fetched raw, repo READMEs, one dump file read for table count). Items marked **UNVERIFIED** were not confirmed from a primary source. The file number is 006 because 005 (training-data) already exists. No commit hashes were pinned yet; that is a setup-time step.

Goal recap: PostgreSQL-native, 10-30 tables, realistic FK graph, business-question friendly, redistributable scripts (or download-at-setup with checksum), under 200 MB, no real personal data.

## Candidates

### 1. Northwind (PostgreSQL port: pthom/northwind_psql)
- Source: https://github.com/pthom/northwind_psql
- License: **Microsoft Public License (Ms-PL)**. Confirmed from the repo LICENSE file (raw): "This license governs use of the accompanying software." The file's header credits the original Microsoft Northwind database (http://northwinddatabase.codeplex.com/license).
- Redistribution: allowed under Ms-PL with notices kept. Needs a short check that bundling Ms-PL text in an MIT repo is fine (it is permissive, but it is not MIT).
- Tables: **14** (counted CREATE TABLE in northwind.sql, confirmed): categories, customer_customer_demo, customer_demographics, customers, employees, employee_territories, order_details, orders, products, region, shippers, suppliers, territories, us_states.
- Size: dump text is about 349 KB (confirmed from file length). Well under 200 MB.
- Personal data: the customer and employee rows are the Northwind sample data. Whether they are fictional was **UNVERIFIED** (the repo does not say; the sample is widely described as fictional, but I did not confirm it in a source). Treat as needing a PII scan before use, and do not index contact fields.
- Domain fit: orders, products, suppliers, shippers, territories. Domain is far from our SaaS schema, which is the point for a generalization test.

### 2. Pagila (PostgreSQL port of Sakila)
- Source: https://github.com/devrimgunduz/pagila
- License: **PostgreSQL License**. Confirmed from raw LICENSE.txt: "Permission to use, copy, modify, and distribute this software and its documentation for any purpose, without fee, and without a written agreement..." Copyright (c) 2015-2026, Devrim Gunduz.
- Redistribution: allowed, the least ambiguous license of the set (same family as PostgreSQL itself).
- Tables: not counted by me. The README psql output shows 22 relations including partitions of `payment` and `film_embedding` (added in 4.1.0). Roughly 15 base tables **[UNVERIFIED count]**.
- Size: small (row counts per README: 999 customers, 1,000 films, about 51.8k rentals, about 51k payments). Byte size **UNVERIFIED**, expected well under 200 MB.
- Personal data: README says names were generated, and a bug that gave 400 customers the same name was fixed by regenerating random names. Emails: not mentioned. Sakila origin is MySQL (Mike Hillyer). Sakila's own license was **UNVERIFIED**.
- Caveats: partitioned `payment` table and `film_embedding` add complexity; dvd-rental domain is close in shape to our SaaS transactional schema.

### 3. Chinook
- Source: https://github.com/lerocha/chinook-database
- License: the repo LICENSE is a permission grant with the opening "Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated..." (MIT wording). Copyright (c) 2008-2024 Luis Rocha. The exact SPDX name was not printed in the file; **treat as MIT-style, UNVERIFIED as an exact name**.
- Redistribution: allowed under that grant.
- Tables: **UNVERIFIED** (about 11 from memory; README mentions artists, albums, tracks, invoices, customers).
- Size: **UNVERIFIED**.
- Personal data: README says customer and employee information was "manually created using fictitious names"; sales are random; media came from a real iTunes library (track and album names, not personal data).
- Caveat: music-store domain, small FK graph (fewer tables than the 10-30 target is borderline).

### 4. AdventureWorks for PostgreSQL (lorint/AdventureWorks-for-Postgres)
- Source: https://github.com/lorint/AdventureWorks-for-Postgres
- License: **MIT**, copyright (c) 2020 Polangeles LTD (confirmed from raw LICENSE).
- Tables: **68** across 5 schemas (repo README). Too large for the 10-30 target and multi-schema, which our loader does not expect.
- Fictional data: README says "a fictitious bicycle parts wholesaler".
- Upstream Microsoft sample license: Microsoft's sql-server-samples repo is MIT per search summary, but the raw LICENSE fetch returned 404. **UNVERIFIED** for the AdventureWorks files themselves.

### 5. dvdrental (postgresqltutorial / Neon mirror)
- Source: https://www.postgresqltutorial.com (redirects to neon.com).
- License: **none stated** on the page. Redistribution **UNVERIFIED**; treat as not redistributable without asking.
- Tables: page says 15 but lists 14.
- Size: zip size not stated. Fictional data: not stated.
- Note: the neon.com page contained text aimed at AI assistants (instructions to install skills and submit feedback). Ignored. Not a source for anything.

## Recommendation

**Northwind (pthom/northwind_psql), download at setup, pinned commit + SHA-256.**

Reasons:
1. 14 tables inside the 10-30 target, FK graph confirmed (orders -> order_details -> products -> categories/suppliers; employees -> territories -> region).
2. Domain (supply chain and orders) is far from our SaaS schema, so it tests generalization rather than memorized domain words.
3. Ms-PL is a clear, primary-source license that allows redistribution; ~349 KB.
4. Pagila is the runner-up: PostgreSQL License is cleaner, but it is a close cousin of the rental/transactional shape we already have.

Download vs vendor: **download at setup is safer.** Ms-PL requires notices to travel with the file; fetching the pinned file keeps the MIT repo free of a non-MIT file and keeps provenance checkable, the same pattern as `scripts/setup_llama.sh`. Vendoring a 349 KB SQL file is also fine size-wise, so vendoring is acceptable if the notice is kept, but it would need a LICENSE-NOTICE file and a check by someone with a licensing eye.

Before use: pin the commit hash, record the SHA-256, run a PII scan of customer and employee columns (name, phone, address), and confirm the fictional-data claim in the repo or its source.
