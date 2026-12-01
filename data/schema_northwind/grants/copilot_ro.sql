-- Read-only grants for the Northwind database (fictional sample data, treated as personal data anyway).
-- Written by hand from the PII scan in docs/audit/19-northwind-setup.md, in the same format that
-- t2sql.dialects.postgres.grants.render_readonly_grants() produces. Apply with (scripts/setup_northwind.sh does this):
--   psql -v ro_user=copilot_ro -d northwind -f copilot_ro.sql
-- A column not listed here is unreadable to the copilot role. Tables with no personal columns get a table grant.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM :"ro_user";
GRANT SELECT ON "categories" TO :"ro_user";
GRANT SELECT ON "customer_customer_demo" TO :"ro_user";
GRANT SELECT ON "customer_demographics" TO :"ro_user";
GRANT SELECT ("customer_id", "company_name", "contact_title", "city", "region", "country") ON "customers" TO :"ro_user";
GRANT SELECT ON "employee_territories" TO :"ro_user";
GRANT SELECT ("employee_id", "title", "hire_date", "city", "region", "country", "reports_to") ON "employees" TO :"ro_user";
GRANT SELECT ON "order_details" TO :"ro_user";
GRANT SELECT ("order_id", "customer_id", "employee_id", "order_date", "required_date", "shipped_date", "ship_via", "freight", "ship_city", "ship_region", "ship_country") ON "orders" TO :"ro_user";
GRANT SELECT ON "products" TO :"ro_user";
GRANT SELECT ON "region" TO :"ro_user";
GRANT SELECT ("shipper_id", "company_name") ON "shippers" TO :"ro_user";
GRANT SELECT ("supplier_id", "company_name", "contact_title", "city", "region", "country", "homepage") ON "suppliers" TO :"ro_user";
GRANT SELECT ON "territories" TO :"ro_user";
GRANT SELECT ON "us_states" TO :"ro_user";
