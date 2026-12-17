import json
import os
from pathlib import Path

import pytest
from psycopg.conninfo import make_conninfo
from qualification_workspace_cloud import (
    preflight_workspace_cloud_pair, read_workspace_cloud_peer, require_workspace_cloud_pair,
)


@pytest.mark.parametrize(("source", "target", "allow_temporary", "gcp_state", "aws_mode"), [
    ("aws", "gcp", False, "ready", "missing"),
    ("gcp", "aws", True, "ready", "temporary_requested"),
    ("gcp", "aws", True, "unavailable", "temporary_requested"),
    ("aws", "gcp", False, "unselected", "missing"),
])
def test_cloud_pair_preflight_only_reads_both_sides(tmp_path, monkeypatch, source, target, allow_temporary, gcp_state, aws_mode):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "infra/personal-journey"))
    import aws_native_trial
    import gcp_native_trial
    import gcp_trial_source

    observed = []

    class AWS:
        def __init__(self, directory, run_id, profile):
            assert directory == tmp_path and len(run_id) == 12 and profile == "default"

        def preflight(self):
            observed.append("aws-image")
            return {"ImageId": "test-image"}

        def get_eice_role(self):
            return None

        def inventory(self):
            return {"instance": [], "volume": []}

    class GCP:
        def __init__(self, directory, run_id, *, direct, personal_read_quota):
            assert directory == tmp_path and len(run_id) == 12 and direct and personal_read_quota

        def preflight(self):
            observed.append("gcp-project")
            if gcp_state == "unavailable":
                raise RuntimeError("Private provider response")

    def image(*args, project):
        assert args == ("compute", "images", "describe", gcp_native_trial.GCE_IMAGE) and project == "debian-cloud"
        return {"name": gcp_native_trial.GCE_IMAGE, "status": "READY", "architecture": "X86_64"}

    monkeypatch.setattr(aws_native_trial, "AWSPeer", AWS)
    monkeypatch.setattr(gcp_native_trial, "Source", GCP)
    monkeypatch.setattr(gcp_native_trial, "cloud", image)
    monkeypatch.setattr(gcp_trial_source, "PROJECT", "" if gcp_state == "unselected" else "personal-fixture")
    providers = {"source": source, "target": target}
    findings = preflight_workspace_cloud_pair(tmp_path, providers, allow_temporary_aws_role=allow_temporary)
    results = {entry["provider"]: entry for entry in findings.values()}
    assert results["aws"] == {"provider": "aws", "access_role": aws_mode, "readback_passed": True,
                              "ready_to_attempt": allow_temporary}
    expected_gcp = {"provider": "gcp", "readback_passed": gcp_state == "ready", "ready_to_attempt": gcp_state == "ready"}
    expected_reads = ["aws-image"]
    if gcp_state == "unselected":
        expected_gcp.update(error_type="ValueError", reason="gcp_personal_project_required")
    else:
        expected_reads.append("gcp-project")
    if gcp_state == "unavailable":
        expected_gcp["error_type"] = "RuntimeError"
    assert results["gcp"] == expected_gcp
    assert sorted(observed) == expected_reads
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("readback_ready", "preflight_only", "exit_code"), [(False, False, 1), (True, True, 0)])
def test_cloud_intake_stops_before_provisioning(tmp_path, monkeypatch, readback_ready, preflight_only, exit_code):
    import qualification_native_postgres as runner
    import qualification_workspace_cloud as cloud

    postgres = tmp_path / "postgres"
    postgres.write_text("#!/bin/sh\nprintf 'fixture PostgreSQL\n'\n")
    postgres.chmod(0o700)
    monkeypatch.setattr(runner, "checked_inputs", lambda _args: (tmp_path, tmp_path, None))
    monkeypatch.setattr(runner, "record_sources", lambda *_args: {
        "sources_sha256": {}, "source_links_sha256": {}, "source_checkout_mismatches": [],
    })

    def read_peers(output, providers, *, allow_temporary_aws_role):
        assert output == tmp_path / "results" and not allow_temporary_aws_role
        assert providers == {"source": "aws", "target": "gcp"}
        return {side: {"provider": provider, "readback_passed": True, "ready_to_attempt": readback_ready}
                for side, provider in providers.items()}

    def started(*_args, **_kwargs):
        pytest.fail("The preflight result must stop both local startup and cloud allocation")

    monkeypatch.setattr(cloud, "preflight_workspace_cloud_pair", read_peers)
    monkeypatch.setattr(cloud, "start_workspace_cloud_peer", started)
    monkeypatch.setattr(runner, "start", started)
    args = [
        "--suite", "intake", "--capture-intake-client-evidence", "--intake-program-gate", "--intake-cloud-pair",
        "--postgres-bin", str(tmp_path), "--postgres-sha256", "0" * 64, "--initdb-sha256", "0" * 64,
        "--security-source", str(tmp_path), "--artifacts", str(tmp_path / "results"),
        "--journey-aws-artifacts", str(tmp_path / "aws"), "--journey-target-gcp-artifacts", str(tmp_path / "gcp"),
    ]
    if preflight_only:
        args.append("--intake-cloud-preflight-only")
    previous_umask = os.umask(0o077)
    try:
        assert runner.main(args) == exit_code
    finally:
        os.umask(previous_umask)
    receipt = json.loads((tmp_path / "results/run.json").read_text())
    assert receipt["cloud_preflight_ready"] is readback_ready
    assert receipt["passed"] is receipt["cloud_resources_created"] is receipt["qualification_issued"] is False
    assert not (tmp_path / "aws").exists() and not (tmp_path / "gcp").exists()


@pytest.mark.parametrize("provider", ["aws", "gcp"])
def test_cloud_replication_receipt_accepts_only_a_private_scoped_source(tmp_path, provider):
    ca = tmp_path / "cloud-source-ca.pem"
    ca.write_text("fixture CA")
    passfile = tmp_path / "cloud-source-replication.pgpass"
    expected_passfile = "db.example:15432:source_orders:sova_trial_replica:" + "c" * 40 + "\n"
    passfile.write_text(expected_passfile)
    passfile.chmod(0o600)
    settings = {
        "host": "db.example", "hostaddr": "127.0.0.1", "port": 15432, "dbname": "source_orders",
        "user": "sova_trial_replica", "sslmode": "verify-full", "sslrootcert": str(ca),
        "passfile": str(passfile), "connect_timeout": 5, "options": "-c row_security=off",
    }
    peer = {
        "provider": provider, "tenant": "personal", "run": "workspace-" + "1" * 32,
        "database": "source_orders", "role": "orders_user", "password": "a" * 40, "app_token": "b" * 40,
        "app_port": 18080, "app_name": "app.example", "app_ca": str(ca), "app_digest": "sha256:" + "1" * 64,
    }
    receipt = tmp_path / "cloud-source.json"
    receipt.touch(mode=0o600)

    def read(config=peer, parameters=settings):
        receipt.write_text(json.dumps(config | {"replication_dsn": make_conninfo(**parameters)}))
        return read_workspace_cloud_peer(receipt, "source")

    assert read()["replication_dsn"] == make_conninfo(**settings)
    for overrides in ({"sslmode": "require"}, {"hostaddr": "192.0.2.1"}, {"user": "postgres"},
                      {"password": "inline"}, {"passfile": str(tmp_path / "other")}, {"dbname": "postgres"}):
        with pytest.raises(ValueError, match="scoped loopback TLS"):
            read(parameters=settings | overrides)
    with pytest.raises(ValueError, match="run-owned cloud app peer"):
        read(config=peer | {"provider": "azure"})
    passfile.write_text(expected_passfile + "other.example:15432:postgres:postgres:extra\n")
    with pytest.raises(ValueError, match="only the registered"):
        read()


@pytest.mark.parametrize(("source_provider", "target_provider"), [("aws", "gcp"), ("gcp", "aws")])
def test_cloud_subscription_uses_only_the_other_peers_registered_loopback_relay(tmp_path, source_provider, target_provider):
    ca = tmp_path / "target-ca.pem"
    ca.write_text("fixture CA")
    config = {"provider": target_provider, "tenant": "personal", "run": "workspace-" + "1" * 32,
        "database": "target_orders", "role": "orders_user", "password": "a" * 40, "app_token": "b" * 40,
        "app_port": 18080, "app_name": "target.example", "app_ca": str(ca), "app_digest": "sha256:" + "1" * 64}
    source = config | {"provider": source_provider, "database": "source_orders", "password": "s" * 40,
        "app_port": 18081, "app_name": "source.example", "app_ca": str(tmp_path / "source-ca.pem"),
        "replication_dsn": make_conninfo(host="db.source.example", hostaddr="127.0.0.1", dbname="source_orders")}
    settings = {"host": "db.source.example", "hostaddr": "127.0.0.1", "port": 15443, "dbname": "source_orders",
        "user": "sova_trial_replica", "passfile": "/etc/sova-pg/replication.pgpass", "sslmode": "verify-full",
        "sslrootcert": "/etc/sova-pg/replication-ca.pem", "connect_timeout": 5}
    receipt = tmp_path / "cloud-target.json"
    receipt.touch(mode=0o600)

    def read(**params):
        receipt.write_text(json.dumps(config | {"subscription_dsn": make_conninfo(**(settings | params))}))
        return read_workspace_cloud_peer(receipt, "target")

    require_workspace_cloud_pair(source, read())
    with pytest.raises(ValueError, match="independent cloud peers"):
        require_workspace_cloud_pair(source | {"provider": target_provider}, read())
    with pytest.raises(ValueError, match="reach the enrolled publisher"):
        require_workspace_cloud_pair(source, read(host="other.example"))
    for changed in ({"hostaddr": "192.0.2.33"}, {"port": 5432}, {"password": "inline"}, {"sslmode": "require"},
                    {"dbname": "postgres"}, {"user": "postgres"}, {"passfile": "/tmp/other"}):
        with pytest.raises(ValueError, match="private TLS relay"):
            read(**changed)
