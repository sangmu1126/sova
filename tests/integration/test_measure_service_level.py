"""The operator CLI captures real TLS traffic without granting execution."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import stat

import pytest

from sova.application.service_contracts import example_service_contract
from sova.domain.contracts import ContractError, ResourceScope
from sova.domain.evidence import RevisionSet
from sova.domain.migration_program import MigrationProgramReference, six_area_program
from sova.domain.service_contracts import ServiceContract
from sova.qualification.__main__ import main
from sova.qualification.service_level import summarize_request_window


@pytest.mark.parametrize("parallel", (False, True))
def test_registered_https_canary_captures_only_verified_request_outcomes(tmp_path, capsys, monkeypatch, parallel):
    pytest.importorskip("httpx")
    fastapi = pytest.importorskip("fastapi")
    from qualification_orders import serve
    from qualification_postgres import certificates
    from qualification_runtime import private_file

    tmp_path.chmod(0o700)
    tls = tmp_path / "tls"
    tls.mkdir(mode=0o700)
    certificates(tls)
    credential = "private-verifier-read"
    body = b"registered synthetic order confirmation"
    seen = []
    requests = 20 if parallel else 4
    app = fastapi.FastAPI()

    @app.get("/observed-order")
    async def observed_order(request: fastapi.Request):
        seen.append(request.headers.get("authorization") == "Bearer " + credential)
        ordinal = len(seen)
        if not seen[-1]:
            return fastapi.Response(status_code=403)
        if parallel and ordinal == 1:
            await asyncio.sleep(.65)
        if ordinal == 4:
            return fastapi.Response(status_code=307, headers={"location": "/unexpected"})
        environment = "other-application" if ordinal == 2 else "source"
        return fastapi.Response(
            b"wrong result" if ordinal == 3 else body, headers={"x-sova-environment": environment},
        )

    @app.get("/unexpected")
    async def unexpected():
        seen.append(False)
        return fastapi.Response(body)

    ca = private_file(tmp_path / "probe-ca.pem", (tls / "ca.pem").read_text())
    token = private_file(tmp_path / "probe-token", credential)
    with serve(app, certificate=tls / "server/server.pem", key=tls / "server/server-key.pem") as origin:
        probe = json.dumps({"schema_version": 1, "url": origin + "/observed-order", "auth": "bearer",
                            "ca_sha256": sha256(ca.read_bytes()).hexdigest(), "timeout_ms": 900 if parallel else 500,
                            "response_sha256": {side: sha256(body).hexdigest() for side in ("source", "target")}})
        document = example_service_contract().document
        document["spec"]["security"]["program_gate_required"] = True
        policy = {
            "probe_sha256": sha256(probe.encode()).hexdigest(), "window_seconds": 10, "minimum_requests": requests,
            "latency_ms": 900 if parallel else 500, "maximum_error_ppm": 0, "minimum_within_latency_ppm": 1_000_000,
            "maximum_traffic_drop_ppm": 0,
        }
        if parallel:
            policy["maximum_concurrency"] = 2
        document["spec"]["availability"]["post_change_slo"] = policy
        contract = ServiceContract.from_document(document)
        source = ResourceScope(contract.tenant_id, contract.service_id, "source", "source-order-app")
        run = {"run_id": "slo-window", "cutover_operation_id": "slo-cutover", "postcheck_operation_id": "slo-postcheck"}
        now = datetime.now(UTC)
        target = replace(source, environment_id="target", resource_id="target-order-app")
        revisions = RevisionSet(*("a" * 64,) * 4)
        issued, expires = now - timedelta(seconds=1), now + timedelta(minutes=2)
        draft = six_area_program(source, target, revisions, issued_at=issued, valid_until=expires, run=run)
        issuers = {item.obligation.verifier_version: "test-verifier" for item in draft.requirements}
        program = six_area_program(source, target, revisions, issued_at=issued, valid_until=expires, run=run,
                                   service_contract_digest=contract.fingerprint, issuers=issuers)
        reference = MigrationProgramReference(program.fingerprint, **run)
        inputs = {"program": json.dumps(program.document), "contract": contract.canonical,
                  "run-binding": json.dumps(reference.document), "probe": probe}
        files = {key: private_file(tmp_path / (key + ".json"), data) for key, data in inputs.items()}
        args = ["measure-slo-window", "--side", "source", "--requests", str(requests),
                "--ca-file", str(ca), "--bearer-token-file", str(token)]
        for key, path in files.items():
            args.extend(["--" + key, str(path)])
        result = tmp_path / "private-window.json"
        args.extend(["--output", str(result)])
        files["probe"].write_text(probe + " ")
        assert main(args) == 2
        assert not result.exists() and not seen
        assert credential not in capsys.readouterr().err
        files["probe"].write_text(probe)
        # The verifier ignores ambient proxy settings and uses the registered TLS CA.
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("NO_PROXY", "")
        assert main(args) == 0
        output = capsys.readouterr().out
        summary = json.loads(output)
        assert seen == [True] * requests
        assert summary["signed"] is summary["authorizes_execution"] is False
        assert summary["window"]["requests"] == requests and summary["window"]["errors"] == 3
        assert summary["window"]["within_latency"] == requests - 3
        raw = result.read_bytes()
        assert sha256(raw).hexdigest() == summary["window"]["report_sha256"]
        assert not any(value in raw + output.encode() for value in (body, credential.encode(), origin.encode()))
        assert stat.S_IMODE(result.stat().st_mode) == 0o600
        if parallel:
            assert summary["window"]["peak_in_flight"] == 2
            tampered = json.loads(raw)
            for row in tampered["samples"][:2]:
                row["duration_ns"] = 1_250_000_000
            altered = json.dumps(tampered).encode()
            with pytest.raises(ContractError, match="exceeded its registered concurrency"):
                summarize_request_window(altered, sha256(altered).hexdigest(), reference, source, policy)
        assert main(args) == 2 and seen == [True] * requests
        assert result.read_bytes() == raw
        assert not list(tmp_path.glob(".sova-output-*"))
