from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path

import pytest


@pytest.fixture
def managed(monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "infra/personal-journey"))
    return import_module("qualify_private_managed_workspace")


@pytest.mark.parametrize("first_raises", [True, False])
def test_cleanup_retries_once_and_retains_the_original_attempt(managed, tmp_path, monkeypatch, first_raises):
    monkeypatch.setattr(managed, "sleep", lambda _: None)
    calls = []

    def cleanup(record):
        calls.append(record["cleanup_verified"])
        if len(calls) == 1:
            if first_raises:
                raise RuntimeError("private provider error")
            return
        record["cleanup_verified"] = True

    managed.finalize_trial(tmp_path, {"provisioning_started": True, "cleanup_verified": True}, cleanup)
    persisted = json.loads((tmp_path / "run.json").read_text())
    assert calls == [False, False] and persisted["cleanup_verified"] is True
    assert [row["verified"] for row in persisted["cleanup_attempts"]] == [False, True]
    assert persisted["cleanup_attempts"][0]["operation_error"] is first_raises
    assert "private provider error" not in json.dumps(persisted)


def test_cleanup_receipt_rejects_replaced_scope_before_readback(managed, tmp_path):
    tmp_path.chmod(0o700)
    aws, gcp = (tmp_path / name for name in ("aws", "gcp"))
    for directory in (aws, gcp):
        directory.mkdir(mode=0o700)

    original = ('{"direction":"gcp-to-aws","operational_qualification":false,"aws_cleanup_verified":false,'
                '"passed":false,"completed_at":"2026-12-15T07:42:00Z"}')
    path = tmp_path / "run.json"
    path.touch(mode=0o600)
    path.write_text(original)
    records = {
        aws: {"scope": "personal-private-rds-postgres", "account": managed.ACCOUNT, "run_id": "a" * 12},
        gcp: {"scope": "personal-private-cloud-sql-psc", "project": managed.PROJECT, "run_id": "b" * 12},
    }
    for directory, record in records.items():
        location = directory / "run.json"
        location.touch(mode=0o600)
        location.write_text(json.dumps(record | {"provisioning_started": True}))

    digest, *_ = managed.read_cleanup_receipts(tmp_path)
    assert digest == sha256(original.encode()).hexdigest()
    with managed.cleanup_lock(tmp_path), pytest.raises(BlockingIOError):
        with managed.cleanup_lock(tmp_path):
            pytest.fail("A second reconciliation obtained the same lock")
    path.write_text(json.dumps(json.loads(original) | {"passed": None}))
    with pytest.raises(ValueError, match="completed managed trial"):
        managed.read_cleanup_receipts(tmp_path)
    path.write_text(original)
    (gcp / "run.json").write_text(json.dumps(records[gcp] | {"project": "wrong-project", "provisioning_started": True}))
    with pytest.raises(ValueError, match="run-owned"):
        managed.read_cleanup_receipts(tmp_path)
    assert path.read_text() == original
