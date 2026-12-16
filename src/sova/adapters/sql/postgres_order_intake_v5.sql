-- Preserve the inserting top-level transaction after later order updates.
-- Existing rows retain NULL because their admission transaction is not recoverable.
ALTER TABLE sova_order_intake.orders ADD COLUMN IF NOT EXISTS admission_xid xid8;
ALTER TABLE sova_order_intake.orders ALTER COLUMN admission_xid SET DEFAULT pg_current_xact_id();
