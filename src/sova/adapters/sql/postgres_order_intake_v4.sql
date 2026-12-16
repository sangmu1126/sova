-- Replace per-insert table scans with a counter maintained in the same transaction.
-- Block intake and other table access during the owner-only backfill.
LOCK TABLE sova_order_intake.orders IN ACCESS EXCLUSIVE MODE;
CREATE TABLE IF NOT EXISTS sova_order_intake.run_totals (
    tenant_id text NOT NULL,
    run_id text NOT NULL,
    total integer NOT NULL CHECK (total BETWEEN 1 AND 4096),
    PRIMARY KEY (tenant_id, run_id)
);
REVOKE ALL ON sova_order_intake.run_totals FROM PUBLIC;

DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_trigger WHERE tgrelid='sova_order_intake.orders'::regclass
          AND tgname='order_intake_count_rows' AND tgenabled IN ('O','A')
          AND tgfoid=to_regprocedure('sova_order_intake.maintain_run_totals()')
    ) THEN
        ALTER TABLE sova_order_intake.orders NO FORCE ROW LEVEL SECURITY;
        DELETE FROM sova_order_intake.run_totals;
        INSERT INTO sova_order_intake.run_totals (tenant_id, run_id, total)
            SELECT tenant_id, run_id, count(*) FROM sova_order_intake.orders GROUP BY tenant_id, run_id;
        ALTER TABLE sova_order_intake.orders FORCE ROW LEVEL SECURITY;
    END IF;
END
$migration$;

CREATE OR REPLACE FUNCTION sova_order_intake.registered_total(tenant text, run text)
RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $function$
    SELECT coalesce(t.total,0)
    FROM sova_order_intake.admitted_scope(false) s
    LEFT JOIN sova_order_intake.run_totals t ON (t.tenant_id,t.run_id)=(s.tenant_id,s.run_id)
    WHERE (s.tenant_id,s.run_id)=(tenant,run)
$function$;
REVOKE ALL ON FUNCTION sova_order_intake.registered_total(text,text) FROM PUBLIC;

DO $migration$
DECLARE login_name name;
BEGIN
    FOR login_name IN
        SELECT p.rolname FROM pg_catalog.pg_roles p
        JOIN sova_order_intake.run_roles r ON p.oid=r.role_oid AND p.rolname=r.role_name
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION sova_order_intake.registered_total(text,text) TO %I', login_name);
    END LOOP;
END
$migration$;

CREATE OR REPLACE FUNCTION sova_order_intake.enforce_storage_bound()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $function$
BEGIN
    IF current_setting('fsync') <> 'on' OR current_setting('synchronous_commit') = 'off' THEN
        RAISE EXCEPTION 'Unsafe PostgreSQL durability configuration' USING ERRCODE='55000';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtext(NEW.tenant_id),hashtext(NEW.run_id));
    RETURN NEW;
END
$function$;

CREATE OR REPLACE FUNCTION sova_order_intake.reject_scope_update()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog AS $function$
BEGIN
    RAISE EXCEPTION 'The accepted order cannot move to a different intake scope' USING ERRCODE='55000';
END
$function$;
REVOKE ALL ON FUNCTION sova_order_intake.reject_scope_update() FROM PUBLIC;

CREATE OR REPLACE FUNCTION sova_order_intake.maintain_run_totals()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $function$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO sova_order_intake.run_totals AS t (tenant_id, run_id, total)
            VALUES (NEW.tenant_id,NEW.run_id,1)
            ON CONFLICT (tenant_id,run_id) DO UPDATE SET total=t.total+1 WHERE t.total<4096;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Order intake storage limit reached' USING ERRCODE='54000';
        END IF;
    ELSIF TG_OP = 'DELETE' THEN
        PERFORM pg_advisory_xact_lock(hashtext(OLD.tenant_id),hashtext(OLD.run_id));
        DELETE FROM sova_order_intake.run_totals
            WHERE (tenant_id,run_id)=(OLD.tenant_id,OLD.run_id) AND total=1;
        IF NOT FOUND THEN
            UPDATE sova_order_intake.run_totals SET total=total-1
                WHERE (tenant_id,run_id)=(OLD.tenant_id,OLD.run_id) AND total>1;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Order intake run total is missing' USING ERRCODE='55000';
            END IF;
        END IF;
    ELSE
        DELETE FROM sova_order_intake.run_totals;
    END IF;
    RETURN NULL;
END
$function$;
REVOKE ALL ON FUNCTION sova_order_intake.maintain_run_totals() FROM PUBLIC;

CREATE OR REPLACE TRIGGER order_intake_count_rows
    AFTER INSERT OR DELETE ON sova_order_intake.orders
    FOR EACH ROW EXECUTE FUNCTION sova_order_intake.maintain_run_totals();
CREATE OR REPLACE TRIGGER order_intake_count_truncate
    AFTER TRUNCATE ON sova_order_intake.orders
    FOR EACH STATEMENT EXECUTE FUNCTION sova_order_intake.maintain_run_totals();
CREATE OR REPLACE TRIGGER order_intake_immutable_scope
    BEFORE UPDATE OF tenant_id,run_id ON sova_order_intake.orders
    FOR EACH ROW WHEN ((OLD.tenant_id,OLD.run_id) IS DISTINCT FROM (NEW.tenant_id,NEW.run_id))
    EXECUTE FUNCTION sova_order_intake.reject_scope_update();
