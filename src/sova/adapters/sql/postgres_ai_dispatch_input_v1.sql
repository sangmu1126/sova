ALTER TABLE sova_control.ai_text_dispatches
    ADD COLUMN reserved_input_bytes integer
        CHECK (reserved_input_bytes BETWEEN 0 AND 262144);
