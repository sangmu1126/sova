-- External audit readers can append an observation for one registered binding.
-- The runtime's general ledger privileges stay in sova_control.
CREATE SCHEMA sova_change_observation;
REVOKE ALL ON SCHEMA sova_change_observation FROM PUBLIC;

CREATE TABLE sova_change_observation.bindings (
    role_id oid NOT NULL,
    tenant_id text NOT NULL CHECK (length(tenant_id) BETWEEN 1 AND 256),
    application_id text NOT NULL CHECK (length(application_id) BETWEEN 1 AND 256),
    environment_id text NOT NULL CHECK (length(environment_id) BETWEEN 1 AND 256),
    resource_uid text NOT NULL CHECK (length(resource_uid) BETWEEN 1 AND 256),
    collector_id text NOT NULL CHECK (length(collector_id) BETWEEN 1 AND 160),
    provider text NOT NULL CHECK (provider IN ('aws', 'gcp')),
    expires_at timestamptz NOT NULL CHECK (isfinite(expires_at)),
    PRIMARY KEY (role_id, tenant_id, application_id, environment_id, resource_uid, collector_id, provider)
);
REVOKE ALL ON TABLE sova_change_observation.bindings FROM PUBLIC;

CREATE FUNCTION sova_change_observation.require_binding(
    tenant text, application text, environment text, resource text, collector text,
    expected_provider text
) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog
AS $function$
DECLARE
    login_id oid;
BEGIN
    SELECT role.oid INTO login_id
    FROM pg_roles AS role
    WHERE role.rolname = session_user AND role.rolcanlogin AND NOT role.rolsuper
        AND NOT role.rolbypassrls AND NOT role.rolcreaterole AND NOT role.rolcreatedb
        AND NOT role.rolreplication
        AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member = role.oid)
        AND NOT has_schema_privilege(role.oid, 'sova_control', 'USAGE');

    PERFORM 1
    FROM sova_change_observation.bindings AS binding
    WHERE binding.role_id = login_id AND binding.tenant_id = tenant
        AND binding.application_id = application AND binding.environment_id = environment
        AND binding.resource_uid = resource AND binding.collector_id = collector
        AND binding.provider = expected_provider AND binding.expires_at > statement_timestamp()
    FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'External observation is outside its active binding' USING ERRCODE = '42501';
    END IF;
END
$function$;
REVOKE ALL ON FUNCTION sova_change_observation.require_binding(text, text, text, text, text, text) FROM PUBLIC;

CREATE FUNCTION sova_change_observation.record(
    tenant text, application text, environment text, resource text, collector text,
    event text, change_kind text, observed timestamptz
) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog
SET sova.tenant_id TO ''
AS $function$
DECLARE
    provider text;
    event_prefix text;
BEGIN
    IF starts_with(event, collector || ':cloudtrail-v2:') THEN
        provider := 'aws';
        event_prefix := collector || ':cloudtrail-v2:';
    ELSIF starts_with(event, collector || ':gcp-audit-v2:') THEN
        provider := 'gcp';
        event_prefix := collector || ':gcp-audit-v2:';
    END IF;
    IF provider IS NULL OR change_kind IS NULL
        OR change_kind NOT IN ('resource', 'policy', 'unclassified')
        OR observed IS NULL OR NOT isfinite(observed) OR observed > statement_timestamp()
        OR observed < statement_timestamp() - interval '24 hours'
        OR substring(event FROM length(event_prefix) + 1) !~ '^[a-f0-9]{64}$'
    THEN
        RAISE EXCEPTION 'External observation is outside its active binding' USING ERRCODE = '42501';
    END IF;
    PERFORM sova_change_observation.require_binding(tenant, application, environment, resource, collector, provider);

    PERFORM set_config('sova.tenant_id', tenant, true);
    INSERT INTO sova_control.change_events
        (tenant_id, application_id, environment_id, subject, collector_id, event_id, kind, observed_at)
    VALUES (tenant, application, environment, resource, collector, event, change_kind, observed)
    ON CONFLICT (tenant_id, event_id) DO NOTHING;
    IF FOUND THEN
        RETURN true;
    END IF;
    IF NOT EXISTS (
        SELECT FROM sova_control.change_events AS stored
        WHERE stored.tenant_id = tenant AND stored.event_id = event AND stored.application_id = application
            AND stored.environment_id = environment AND stored.subject = resource
            AND stored.collector_id = collector AND stored.kind = change_kind AND stored.observed_at = observed
            AND stored.artifact_digest IS NULL AND stored.cause_plan_digest IS NULL AND stored.cause_step_id IS NULL
    ) THEN
        RAISE EXCEPTION 'External observation event ID conflicts with existing content' USING ERRCODE = '23505';
    END IF;
    RETURN false;
END
$function$;
REVOKE ALL ON FUNCTION sova_change_observation.record(text, text, text, text, text, text, text, timestamptz) FROM PUBLIC;
