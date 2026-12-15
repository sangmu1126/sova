CREATE TABLE sova_control.ai_provider_attempts (
    tenant_id text NOT NULL,
    application_id text NOT NULL,
    request_id text NOT NULL,
    authorized_at timestamptz NOT NULL CHECK (isfinite(authorized_at)),
    PRIMARY KEY (tenant_id, application_id, request_id),
    FOREIGN KEY (tenant_id, application_id, request_id)
        REFERENCES sova_control.ai_text_dispatches (tenant_id, application_id, request_id)
);
ALTER TABLE sova_control.ai_provider_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE sova_control.ai_provider_attempts FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON sova_control.ai_provider_attempts
    USING (tenant_id = current_setting('sova.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('sova.tenant_id', true));
REVOKE ALL ON sova_control.ai_provider_attempts FROM PUBLIC;
