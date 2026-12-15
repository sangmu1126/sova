-- Recheck the dedicated login at use time, including on existing pooled sessions.
CREATE OR REPLACE FUNCTION sova_order_intake.admitted_scope(dispatch boolean)
RETURNS TABLE (tenant_id text, run_id text) LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog AS $function$
    SELECT r.tenant_id, r.run_id
    FROM sova_order_intake.run_roles r
    JOIN pg_roles p ON p.oid=r.role_oid AND p.rolname=r.role_name
    WHERE p.rolname=session_user AND (NOT dispatch OR r.can_dispatch)
      AND p.rolcanlogin AND NOT p.rolsuper AND NOT p.rolbypassrls
      AND NOT p.rolcreaterole AND NOT p.rolcreatedb AND NOT p.rolreplication
      AND (p.rolvaliduntil IS NULL OR p.rolvaliduntil > statement_timestamp())
      AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=p.oid)
      AND NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname='sova_order_intake' AND nspowner=p.oid)
      AND NOT EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                      WHERE n.nspname='sova_order_intake' AND c.relowner=p.oid)
$function$;

CREATE OR REPLACE FUNCTION sova_order_intake.run_allowed(tenant text, run text, dispatch boolean)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog AS $function$
    SELECT EXISTS (SELECT 1 FROM sova_order_intake.admitted_scope(dispatch) s
                   WHERE s.tenant_id=tenant AND s.run_id=run)
$function$;
