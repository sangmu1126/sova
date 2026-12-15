ALTER TABLE sova_control.handoff_authority_events
    ADD COLUMN program_gate_receipt jsonb CHECK (
        program_gate_receipt IS NULL OR (
            action = 'effect.effect_confirmed'
            AND jsonb_typeof(program_gate_receipt) = 'object'
            AND octet_length(program_gate_receipt::text) <= 524288
        )
    );

CREATE INDEX handoff_authority_events_gate_receipts
    ON sova_control.handoff_authority_events (tenant_id, application_id, unit_digest, plan_digest, revision DESC)
    WHERE program_gate_receipt IS NOT NULL;
