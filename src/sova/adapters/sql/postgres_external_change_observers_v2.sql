-- A lock wait may outlast the grant. Recheck the deadline after acquiring the row lock.
CREATE OR REPLACE FUNCTION sova_change_observation.require_binding(
    tenant text, application text, environment text, resource text, collector text,
    expected_provider text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog
AS $function$
DECLARE
    login_id oid;
    checked_expiry timestamptz;
BEGIN
    SELECT role.oid INTO login_id
    FROM pg_roles AS role
    WHERE role.rolname = session_user AND role.rolcanlogin AND NOT role.rolsuper
        AND NOT role.rolbypassrls AND NOT role.rolcreaterole AND NOT role.rolcreatedb
        AND NOT role.rolreplication
        AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member = role.oid)
        AND NOT has_schema_privilege(role.oid, 'sova_control', 'USAGE');

    SELECT binding.expires_at INTO checked_expiry
    FROM sova_change_observation.bindings AS binding
    WHERE binding.role_id = login_id AND binding.tenant_id = tenant
        AND binding.application_id = application AND binding.environment_id = environment
        AND binding.resource_uid = resource AND binding.collector_id = collector
        AND binding.provider = expected_provider AND binding.expires_at > statement_timestamp()
    FOR SHARE;
    IF checked_expiry IS NULL OR checked_expiry <= clock_timestamp() THEN
        RAISE EXCEPTION 'External observation is outside its active binding' USING ERRCODE = '42501';
    END IF;
END
$function$;
REVOKE ALL ON FUNCTION sova_change_observation.require_binding(text, text, text, text, text, text) FROM PUBLIC;
