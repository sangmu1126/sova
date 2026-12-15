-- Audit archivists can read one bounded committed snapshot through a dedicated
-- login. The service's blanket sova_control grants do not include the bindings.
CREATE SCHEMA sova_audit_export;
REVOKE ALL ON SCHEMA sova_audit_export FROM PUBLIC;

CREATE TABLE sova_audit_export.bindings (
    role_id oid NOT NULL,
    tenant_id text NOT NULL CHECK (length(tenant_id) BETWEEN 1 AND 256),
    application_id text NOT NULL CHECK (length(application_id) BETWEEN 1 AND 256),
    expires_at timestamptz NOT NULL CHECK (isfinite(expires_at)),
    PRIMARY KEY (role_id, tenant_id, application_id)
);
REVOKE ALL ON TABLE sova_audit_export.bindings FROM PUBLIC;

CREATE FUNCTION sova_audit_export.capture(
    tenant text, application text, window_start timestamptz, window_end timestamptz, max_rows integer
) RETURNS TABLE (
    event_id bigint, record_id text, action text, actor_id text, revision bigint,
    recorded_at timestamptz
)
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog
SET sova.tenant_id TO ''
AS $function$
DECLARE
    login_id oid;
    deadline timestamptz;
    checked_at timestamptz;
BEGIN
    IF window_start IS NULL OR window_end IS NULL OR NOT isfinite(window_start) OR NOT isfinite(window_end)
        OR window_start >= window_end OR window_end - window_start > interval '24 hours'
        OR window_end > statement_timestamp() OR max_rows IS NULL OR max_rows NOT BETWEEN 1 AND 4096
    THEN
        RAISE EXCEPTION 'Lifecycle audit export window is outside bounds' USING ERRCODE = '22023';
    END IF;

    SELECT role.oid INTO login_id
    FROM pg_roles AS role
    WHERE role.rolname = session_user AND role.rolcanlogin AND NOT role.rolsuper
        AND NOT role.rolbypassrls AND NOT role.rolcreaterole AND NOT role.rolcreatedb AND NOT role.rolreplication
        AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member = role.oid)
        AND NOT has_schema_privilege(role.oid, 'sova_control', 'USAGE');

    SELECT binding.expires_at INTO deadline
    FROM sova_audit_export.bindings AS binding
    WHERE binding.role_id = login_id AND binding.tenant_id = tenant AND binding.application_id = application
        AND binding.expires_at > statement_timestamp()
    FOR SHARE;

    checked_at := clock_timestamp();
    IF deadline IS NULL OR deadline <= checked_at THEN
        RAISE EXCEPTION 'Lifecycle audit export is outside the active login binding' USING ERRCODE = '42501';
    END IF;

    PERFORM set_config('sova.tenant_id', tenant, true);
    RETURN QUERY SELECT event.event_id,
        CASE WHEN octet_length(event.record_id) <= 1024 THEN event.record_id END,
        CASE WHEN octet_length(event.action) <= 1024 THEN event.action END,
        CASE WHEN octet_length(event.actor_id) <= 1024 THEN event.actor_id END,
        event.revision, event.recorded_at
    FROM sova_control.lifecycle_audit AS event
    WHERE event.tenant_id = tenant AND event.application_id = application
        AND event.recorded_at >= window_start AND event.recorded_at < window_end
    ORDER BY event.recorded_at, event.event_id LIMIT max_rows + 1;

    IF clock_timestamp() >= deadline THEN
        RAISE EXCEPTION 'Lifecycle audit binding expired during capture' USING ERRCODE = '42501';
    END IF;
END
$function$;
REVOKE ALL ON FUNCTION sova_audit_export.capture(text, text, timestamptz, timestamptz, integer) FROM PUBLIC;
