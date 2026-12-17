ALTER TABLE sova_order_intake.run_roles ADD COLUMN IF NOT EXISTS metrics_only boolean NOT NULL DEFAULT false
    CHECK (NOT (metrics_only AND (can_accept OR can_dispatch)));

CREATE OR REPLACE FUNCTION sova_order_intake.metrics_projection_role(tenant text, run text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $function$
    SELECT EXISTS (
        SELECT 1 FROM sova_order_intake.admitted_scope(false) s
        JOIN sova_order_intake.run_roles r ON r.role_name=session_user
            AND r.role_oid=to_regrole(quote_ident(session_user))::oid
            AND (r.tenant_id,r.run_id)=(s.tenant_id,s.run_id)
        WHERE (s.tenant_id,s.run_id)=(tenant,run) AND r.metrics_only
    )
$function$;
REVOKE ALL ON FUNCTION sova_order_intake.metrics_projection_role(text,text) FROM PUBLIC;

DO $migration$
DECLARE login_name name;
BEGIN
    FOR login_name IN
        SELECT p.rolname FROM pg_catalog.pg_roles p
        JOIN sova_order_intake.run_roles r ON p.oid=r.role_oid AND p.rolname=r.role_name
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION sova_order_intake.metrics_projection_role(text,text) TO %I', login_name);
    END LOOP;
END
$migration$;
