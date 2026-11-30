-- Semantic layer: friendly views over the raw tables, so a small model can write simple SQL.
-- Money is DOLLARS here (numeric, = cents / 100.0). Business definitions: CLAUDE.md.
-- Views run with the owner's rights (admin). They expose NO pii columns (no emails, no person
-- names). The read-only role gets SELECT on them from data/schema/grants/copilot_ro.sql.
-- Loads after 04_seed_extra and before 99_checks.sql (name order), so the checks can use them.
-- Re-runnable: each view is dropped first.

DROP VIEW IF EXISTS v_ticket_resolution;
DROP VIEW IF EXISTS v_churn_events;
DROP VIEW IF EXISTS v_customers;
DROP VIEW IF EXISTS v_mrr;
DROP VIEW IF EXISTS v_revenue;

-- Revenue: every succeeded payment, from orders AND invoices. Order payments take the org from
-- orders; invoice payments take it from the invoice's subscription. One row per payment.
CREATE VIEW v_revenue AS
SELECT p.id                                   AS payment_id,
       COALESCE(o.org_id, s.org_id)           AS org_id,
       p.paid_at                              AS paid_at,
       p.amount_cents / 100.0                 AS amount_usd,
       p.method                               AS method,
       CASE WHEN p.order_id IS NOT NULL THEN 'order' ELSE 'invoice' END AS source
FROM payments p
LEFT JOIN orders o        ON o.id = p.order_id
LEFT JOIN invoices i      ON i.id = p.invoice_id
LEFT JOIN subscriptions s ON s.id = i.subscription_id
WHERE p.status = 'succeeded';

COMMENT ON VIEW v_revenue IS 'Collected revenue: succeeded payments from orders and invoices, in dollars. One row per payment.';
COMMENT ON COLUMN v_revenue.payment_id IS 'Payment id (one row each).';
COMMENT ON COLUMN v_revenue.org_id IS 'Organization that paid.';
COMMENT ON COLUMN v_revenue.paid_at IS 'When the payment succeeded (timestamptz, UTC).';
COMMENT ON COLUMN v_revenue.amount_usd IS 'Payment amount in dollars.';
COMMENT ON COLUMN v_revenue.method IS 'card, bank_transfer or paypal.';
COMMENT ON COLUMN v_revenue.source IS 'order or invoice: which kind of payment this is.';

-- MRR: subscriptions that count toward monthly recurring revenue (active and past_due).
CREATE VIEW v_mrr AS
SELECT s.id              AS subscription_id,
       s.org_id          AS org_id,
       s.plan_tier       AS plan_tier,
       s.status          AS status,
       s.mrr_cents / 100.0 AS mrr_usd
FROM subscriptions s
WHERE s.status IN ('active', 'past_due');

COMMENT ON VIEW v_mrr IS 'Subscriptions that count toward MRR (status active or past_due), MRR in dollars.';
COMMENT ON COLUMN v_mrr.subscription_id IS 'Subscription id.';
COMMENT ON COLUMN v_mrr.org_id IS 'Organization (customer) of the subscription.';
COMMENT ON COLUMN v_mrr.plan_tier IS 'free, pro or enterprise.';
COMMENT ON COLUMN v_mrr.status IS 'active or past_due (the only statuses in this view).';
COMMENT ON COLUMN v_mrr.mrr_usd IS 'Monthly recurring revenue of this subscription, in dollars.';

-- Customers: one row per organization. An organization can in principle have several
-- subscriptions. Rule (deterministic): its PRIMARY subscription is the first of
--   active, then past_due, then trialing, then canceled; ties go to the latest started_at, then the highest id.
-- plan_tier and subscription_status come from the primary subscription; the flags are
-- computed from it (an active or past_due subscription is always the primary one when one exists).
-- mrr_usd SUMS every active or past_due subscription of the organization.
-- Today every organization has exactly one subscription (checked in 99_checks.sql).
CREATE VIEW v_customers AS
WITH primary_sub AS (
  SELECT DISTINCT ON (s.org_id) s.org_id, s.plan_tier, s.status
  FROM subscriptions s
  ORDER BY s.org_id,
           CASE s.status WHEN 'active' THEN 1 WHEN 'past_due' THEN 2 WHEN 'trialing' THEN 3 ELSE 4 END,
           s.started_at DESC,
           s.id DESC
),
org_mrr AS (
  SELECT s.org_id, SUM(s.mrr_cents) / 100.0 AS mrr_usd
  FROM subscriptions s
  WHERE s.status IN ('active', 'past_due')
  GROUP BY s.org_id
)
SELECT o.id                                    AS org_id,
       o.name                                  AS name,
       o.country                               AS country,
       o.industry                              AS industry,
       ps.plan_tier                            AS plan_tier,
       ps.status                               AS subscription_status,
       COALESCE(m.mrr_usd, 0)                  AS mrr_usd,
       COALESCE(ps.status = 'active', false)   AS is_active_customer,
       COALESCE(ps.status IN ('active', 'past_due'), false) AS is_paying,
       COALESCE(ps.plan_tier = 'enterprise', false)         AS is_big_account
FROM organizations o
LEFT JOIN primary_sub ps ON ps.org_id = o.id
LEFT JOIN org_mrr m      ON m.org_id = o.id;

COMMENT ON VIEW v_customers IS 'One row per customer organization with its plan, MRR in dollars and status flags.';
COMMENT ON COLUMN v_customers.org_id IS 'Organization id (the customer).';
COMMENT ON COLUMN v_customers.name IS 'Organization name.';
COMMENT ON COLUMN v_customers.country IS 'Country code of the organization.';
COMMENT ON COLUMN v_customers.industry IS 'Industry of the organization.';
COMMENT ON COLUMN v_customers.plan_tier IS 'Plan tier of the primary subscription (free, pro, enterprise); NULL if none.';
COMMENT ON COLUMN v_customers.subscription_status IS 'Status of the primary subscription; NULL if none.';
COMMENT ON COLUMN v_customers.mrr_usd IS 'Total MRR in dollars (active and past_due subscriptions); 0 if none.';
COMMENT ON COLUMN v_customers.is_active_customer IS 'True when the organization has an active subscription (past_due is not active).';
COMMENT ON COLUMN v_customers.is_paying IS 'True when the organization has an active or past_due subscription.';
COMMENT ON COLUMN v_customers.is_big_account IS 'True when the primary plan is enterprise.';

-- Churn: canceled subscriptions, with the MRR they took away (dollars). Filter canceled_at for a window.
CREATE VIEW v_churn_events AS
SELECT s.id                  AS subscription_id,
       s.org_id              AS org_id,
       s.plan_tier           AS plan_tier,
       s.canceled_at         AS canceled_at,
       s.mrr_cents / 100.0   AS mrr_lost_usd
FROM subscriptions s
WHERE s.status = 'canceled';

COMMENT ON VIEW v_churn_events IS 'Canceled subscriptions (churn events). Filter on canceled_at for a time window.';
COMMENT ON COLUMN v_churn_events.subscription_id IS 'Subscription id.';
COMMENT ON COLUMN v_churn_events.org_id IS 'Organization that churned.';
COMMENT ON COLUMN v_churn_events.plan_tier IS 'Plan tier the subscription had (free, pro, enterprise).';
COMMENT ON COLUMN v_churn_events.canceled_at IS 'When the subscription was canceled (timestamptz, UTC).';
COMMENT ON COLUMN v_churn_events.mrr_lost_usd IS 'Monthly recurring revenue lost, in dollars.';

-- Support: tickets that have been resolved, with the time it took in hours.
CREATE VIEW v_ticket_resolution AS
SELECT t.id                                                     AS ticket_id,
       t.org_id                                                 AS org_id,
       t.category                                               AS category,
       t.priority                                               AS priority,
       t.status                                                 AS status,
       t.created_at                                             AS created_at,
       t.resolved_at                                            AS resolved_at,
       EXTRACT(EPOCH FROM (t.resolved_at - t.created_at)) / 3600.0 AS hours_to_resolve
FROM support_tickets t
WHERE t.resolved_at IS NOT NULL;

COMMENT ON VIEW v_ticket_resolution IS 'Support tickets with a resolved_at (resolved or closed), with hours to resolve.';
COMMENT ON COLUMN v_ticket_resolution.ticket_id IS 'Ticket id.';
COMMENT ON COLUMN v_ticket_resolution.org_id IS 'Organization that raised the ticket.';
COMMENT ON COLUMN v_ticket_resolution.category IS 'billing, bug, how_to or feature_request.';
COMMENT ON COLUMN v_ticket_resolution.priority IS 'low, normal, high or urgent.';
COMMENT ON COLUMN v_ticket_resolution.status IS 'resolved or closed.';
COMMENT ON COLUMN v_ticket_resolution.created_at IS 'When the ticket was created (timestamptz, UTC).';
COMMENT ON COLUMN v_ticket_resolution.resolved_at IS 'When the ticket was resolved (timestamptz, UTC).';
COMMENT ON COLUMN v_ticket_resolution.hours_to_resolve IS 'Hours from creation to resolution.';
