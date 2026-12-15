-- Extend the append-only provider binding while preserving its existing grants.
ALTER TABLE sova_change_observation.bindings DROP CONSTRAINT bindings_provider_check;
ALTER TABLE sova_change_observation.bindings
    ADD CONSTRAINT bindings_provider_check CHECK (provider IN ('aws', 'gcp', 'azure'));

CREATE OR REPLACE FUNCTION sova_change_observation.record(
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
    ELSIF starts_with(event, collector || ':azure-activity-v1:') THEN
        provider := 'azure';
        event_prefix := collector || ':azure-activity-v1:';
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
