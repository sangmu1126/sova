import json
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

from sova.adapters.kubernetes.image_patch_runtime import KubernetesRuntimeSnapshot
from sova.application.service_contracts import example_service_contract
from sova.domain import harbor_runtime_evidence as evidence
from sova.domain.contracts import ContractError, ResourceScope
from sova.domain.evidence import RevisionSet
from sova.domain.migration_program import MigrationProgramReference, six_area_program
from sova.domain.service_contracts import ServiceContract
from sova.qualification.harbor_runtime_report import read_kubernetes_snapshot


def test_read_current_kubernetes_runtime_requires_every_reported_replica_and_exact_run(now, tmp_path):
    document = example_service_contract().document
    document["spec"]["security"]["program_gate_required"] = True
    document["spec"]["operations"][evidence.POLICY_FIELD] = {
        "rehearsal_sha256": "a" * 64, "registration_sha256": "b" * 64, "image_sha256": "c" * 64,
    }
    contract = ServiceContract.from_document(document)
    scope = ResourceScope(contract.tenant_id, contract.service_id, "destination", "demo-app")
    run = {"run_id": "fixture-run", "cutover_operation_id": "shift", "postcheck_operation_id": "watch"}
    base = six_area_program(replace(scope, environment_id="source"), scope, RevisionSet(*("a" * 64,) * 4),
                            issued_at=now - timedelta(minutes=1), valid_until=now + timedelta(minutes=1), run=run)
    issuers = tuple(sorted({(test.obligation.verifier_version, "qualifier") for test in base.requirements}))
    program = replace(base, verifier_issuers=issuers, service_contract_digest=contract.fingerprint)
    reference = MigrationProgramReference(program.fingerprint, **run)
    snapshot = KubernetesRuntimeSnapshot(scope, "e" * 64, "f" * 64, "c" * 64, "v1", True,
        (), "e" * 64, ("c" * 64, "c" * 64), now, now + timedelta(seconds=20))
    document = {"version": 1, "program_sha256": program.fingerprint, "contract_sha256": contract.fingerprint,
                "run": run, "snapshot": snapshot.document}
    record = tmp_path / "private-runtime.json"
    record.touch(mode=0o600)

    def observation(value):
        raw = json.dumps(value).encode()
        record.write_bytes(raw)
        args = SimpleNamespace(runtime_snapshot=record, runtime_snapshot_sha256=sha256(raw).hexdigest())
        return read_kubernetes_snapshot(args, reference, contract, program, now=now)

    artifact, observed, expires = observation(document)
    assert artifact["run"] == run and artifact["observation"]["image_sha256"] == snapshot.image_digest
    assert observed == now and expires == snapshot.valid_until
    with pytest.raises(ContractError, match="enrolled migration run"):
        observation(document | {"run": run | {"run_id": "foreign-run"}})
    for changed in (replace(snapshot, observed_image_digests=()),
                    replace(snapshot, observed_image_digests=("c" * 64, "d" * 64)),
                    replace(snapshot, scope=replace(scope, resource_id="different-app")),
                    replace(snapshot, rollout_ready=False, reasons=("rollout-incomplete",))):
        with pytest.raises(ContractError, match="rollout readback required"):
            observation(document | {"snapshot": changed.document})
