"""Operator inputs fail before credential use and output stays observational."""

from hashlib import sha256
import json

import pytest

from sova.domain.contracts import ContractError
from sova.interfaces import cloud_audit
from sova.interfaces.cli import main


REGISTRATION = {"provider": "gcp", "project": "test-orders", "tenant_id": "tenant-a",
                "application_id": "orders", "collector_id": "audit",
                "lookback_minutes": 60,
                "resources": {"projects/_/buckets/ordered": ["source", "bucket"]}}


def private(path, text):
    path.write_text(text)
    path.chmod(0o600)
    return path, sha256(path.read_bytes()).hexdigest()


def test_audit_registration_is_digest_bound_and_uses_private_files(tmp_path):
    path, digest = private(tmp_path / "audit.json", json.dumps(REGISTRATION))
    assert cloud_audit.registration(path, digest) == REGISTRATION
    with pytest.raises(ContractError, match="digest mismatch"):
        cloud_audit.registration(path, "0" * 64)
    path.chmod(0o644)
    with pytest.raises(ContractError, match="permissions"):
        cloud_audit.registration(path, digest)


@pytest.mark.parametrize("override", [
    {"lookback_minutes": 0}, {"lookback_minutes": True}, {"resources": {}},
    {"resources": {'name" OR true': ["source", "bucket"]}}, {"secret": "unapproved"},
    {"provider": "aws"}, {"project": "x/y"},
])
def test_ambiguous_audit_registration_is_refused(tmp_path, override):
    path, digest = private(tmp_path / "audit.json", json.dumps(REGISTRATION | override))
    with pytest.raises(ContractError):
        cloud_audit.registration(path, digest)


@pytest.mark.parametrize("options", ["sslmode=require", "sslmode=verify-full service=other",
                                      "sslmode=verify-full host=one,other"])
def test_observer_database_requires_one_verified_endpoint(tmp_path, options):
    path, _ = private(tmp_path / "runtime.dsn", "host=localhost port=5432 dbname=sova user=audit "
                      "sslrootcert=/certs/ca.pem " + options)
    with pytest.raises(ContractError, match="hostname-verified"):
        cloud_audit.connection_factory(path)


def test_audit_cli_errors_do_not_echo_provider_payloads(tmp_path, monkeypatch, capsys):
    def fail(*_args, **_options):
        raise RuntimeError("payload example includes a protected field")

    path, fingerprint = private(tmp_path / "audit.json", json.dumps(REGISTRATION))
    monkeypatch.setattr(cloud_audit, "connection_factory", fail)
    assert main(["collect-cloud-audit", "--registration", str(path), "--registration-sha256", fingerprint,
                 "--dsn-file", "db"]) == 2
    emitted = capsys.readouterr()
    assert "at registration" in emitted.err and "coverage remains unknown" in emitted.err
    assert "payload" not in emitted.err and emitted.out == ""
