-- Immutable navigation from an exact plan to a worker-signed observation.
-- The plan binding is also inside the signed artifact; an index is not proof.
CREATE TABLE sova_control.plan_worker_evidence (
    tenant_id text NOT NULL,
    application_id text NOT NULL,
    plan_id text NOT NULL,
    plan_digest text NOT NULL,
    obligation_id text NOT NULL CHECK (length(obligation_id) BETWEEN 1 AND 256),
    evidence_id text NOT NULL,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, application_id, evidence_id),
    FOREIGN KEY (tenant_id, application_id, plan_id, plan_digest)
      REFERENCES sova_control.plans (tenant_id, application_id, plan_id, digest),
    FOREIGN KEY (tenant_id, application_id, evidence_id)
      REFERENCES sova_control.signed_security_evidence (tenant_id, application_id, evidence_id)
);
CREATE INDEX plan_worker_evidence_recent ON sova_control.plan_worker_evidence
    (tenant_id, application_id, plan_id, plan_digest, obligation_id, observed_at DESC, evidence_id DESC);
ALTER TABLE sova_control.plan_worker_evidence ENABLE ROW LEVEL SECURITY;
ALTER TABLE sova_control.plan_worker_evidence FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_scope ON sova_control.plan_worker_evidence
    USING (tenant_id = current_setting('sova.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('sova.tenant_id', true));
REVOKE ALL ON sova_control.plan_worker_evidence FROM PUBLIC;
