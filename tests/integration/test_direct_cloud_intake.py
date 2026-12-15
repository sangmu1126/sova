"""Exercise the direct-cloud intake driver with a real isolated PostgreSQL ledger."""

import json
import os
from pathlib import Path
import secrets
import time
from types import SimpleNamespace

import pytest


@pytest.mark.postgres_tls
def test_durable_cloud_order_survives_fences_and_gateway_restarts(tmp_path, monkeypatch):
    provisioned_postgres = os.environ.get("SOVA_TEST_DIRECT_INTAKE_PG_BIN")
    if provisioned_postgres is None:
        pytest.skip("Requires a locally pinned PostgreSQL binary directory")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "infra/personal-journey"))
    from direct_cloud_intake import owned_cloud_intake
    from qualify_gcp_rke2 import LocalEntry

    class ControlledCloudApps:
        rows = {}
        writer = None

        def request(self, side, method, path, data=None, headers=None):
            if path == "/healthz":
                return 200, json.dumps({"application_id": config.application, "side": side}).encode()
            assert headers["authorization"] == "Bearer " + config.token
            if side != self.writer:
                return 503, b"{}"
            key = headers["idempotency-key"]
            if method == "GET" and key not in self.rows:
                return 404, b"{}"
            if method == "POST" and key not in self.rows:
                intent = json.loads(data)
                self.rows[key] = intent | {"order_id": len(self.rows) + 1, "idempotency_key": key, "result": "confirmed"}
            return 200, json.dumps(self.rows[key]).encode()

    report = {}
    config = SimpleNamespace(directory=tmp_path, name="sova-durable-intake-unit", application="test-orders",
                             token=secrets.token_urlsafe(40))
    apps = ControlledCloudApps()
    apps.config = config
    names = {"src": "source-db", "tgt": "target-db"}
    with owned_cloud_intake(config, Path(provisioned_postgres), report) as workload:
        with LocalEntry(apps, names, tls=workload.tls) as entry:
            for direction, previous, writer, database in (("forward", "source", "target", "tgt"),
                                                           ("failback", "target", "source", "src")):
                apps.writer = None
                workload.accept_while_fenced(entry.origin, direction, side=previous, paused_at=time.monotonic())
                assert workload.key(direction) not in apps.rows
                apps.writer = writer
                entry.set(names[database])
                receipt = workload.complete(entry.origin, direction, side=writer)
                assert receipt == apps.rows[workload.key(direction)]
                assert workload.measurement(direction)["dispatch_deferred_while_fenced"]
            assert len(apps.rows) == 2
    assert all(report["durable_intake_local_control"].values())
