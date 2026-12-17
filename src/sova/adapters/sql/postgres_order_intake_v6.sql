-- Store the admission duty independently of read permission or current SQL grants.
ALTER TABLE sova_order_intake.run_roles
    ADD COLUMN IF NOT EXISTS can_accept boolean CHECK (NOT (can_accept AND can_dispatch));

UPDATE sova_order_intake.run_roles r SET can_accept=(
    NOT r.can_dispatch AND EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles p WHERE p.oid=r.role_oid AND p.rolname=r.role_name
          AND NOT pg_catalog.has_table_privilege(p.oid,'sova_order_intake.orders','INSERT')
          AND NOT EXISTS (
            SELECT 1 FROM pg_catalog.pg_attribute a
            WHERE a.attrelid='sova_order_intake.orders'::regclass AND a.attnum>0 AND NOT a.attisdropped
              AND pg_catalog.has_column_privilege(p.oid,a.attrelid,a.attnum,'INSERT')
                  IS DISTINCT FROM (a.attname IN ('tenant_id','run_id','customer','idempotency_key','amount','expires_at'))
          )
    )
) WHERE can_accept IS NULL;
ALTER TABLE sova_order_intake.run_roles ALTER COLUMN can_accept SET NOT NULL;

CREATE OR REPLACE FUNCTION sova_order_intake.admission_allowed(tenant text, run text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $function$
    SELECT EXISTS (
        SELECT 1 FROM sova_order_intake.admitted_scope(false) s
        JOIN sova_order_intake.run_roles r ON r.role_name=session_user
            AND r.role_oid=to_regrole(quote_ident(session_user))::oid
            AND (r.tenant_id,r.run_id)=(s.tenant_id,s.run_id)
        WHERE (s.tenant_id,s.run_id)=(tenant,run) AND r.can_accept
    )
$function$;
REVOKE ALL ON FUNCTION sova_order_intake.admission_allowed(text,text) FROM PUBLIC;

DO $migration$
DECLARE login_name name;
BEGIN
    FOR login_name IN
        SELECT p.rolname FROM pg_catalog.pg_roles p
        JOIN sova_order_intake.run_roles r ON p.oid=r.role_oid AND p.rolname=r.role_name
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION sova_order_intake.admission_allowed(text,text) TO %I', login_name);
    END LOOP;
END
$migration$;

ALTER POLICY registered_intake ON sova_order_intake.orders
    WITH CHECK (sova_order_intake.admission_allowed(tenant_id,run_id));
