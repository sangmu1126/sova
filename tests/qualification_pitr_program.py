"""Submit the actual retained recovery and audit readback for one owned run."""

from contextlib import ExitStack, redirect_stdout
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import psycopg

from oidc_fixture import AUDIENCE, ISSUER, Issuer
from qualification_native_postgres import start
from witness_support import MemoryAuthorityWitness

from sova.adapters.postgres_migration_programs import PostgresMigrationProgramRepository
from sova.adapters.postgres_plans import PostgresLifecycleRepository
from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
from sova.adapters.registration.registry_codec import encode
from sova.application.service_contracts import example_service_contract
from sova.domain import audit_continuity, retained_restore
from sova.domain.contracts import ResourceScope
from sova.domain.evidence import Gate, RevisionSet, VerificationObligation
from sova.domain.migration_program import MigrationArea, ProgramRequirement, six_area_program
from sova.domain.service_contracts import ServiceContract
from sova.domain.signed_evidence import VerifierTrust
from sova.domain.verifier_registry import VerifierTrustChange
from sova.qualification.__main__ import main as qualify
from sova.service.api import create_app
from sova.service.auth import BearerAuthenticator
from sova.service.control_plane import ControlPlane, Principal, Role, Settings
from sova.service.operational_reads import OperationalReadModels
from sova.service.schema import apply, grant_runtime


def _private_json(directory, name, value):
    file = directory / name
    with file.open("x") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True)
    return file


class RecoveryProgram:
    def __init__(self, directory, archive_profile_sha256):
        self.directory, self.archive_profile_sha256 = directory, archive_profile_sha256
        self.signed = {}
        self.keys = {channel: Ed25519PrivateKey.generate() for channel in (audit_continuity, retained_restore)}
        self.issuers = {audit_continuity: "pitr-independent-audit", retained_restore: "pitr-independent-recovery"}

    def enroll(self, scope, baseline_sha256):
        source = ResourceScope(scope["tenant_id"], scope["application_id"], "pitr-source", "orders")
        target = replace(source, environment_id="pitr-destination")
        issued = datetime.now(UTC)
        expires = issued + timedelta(minutes=10)
        name = "pitr-" + uuid4().hex
        self.run = {"run_id": name, "cutover_operation_id": name + "-shift", "postcheck_operation_id": name + "-verify"}
        contract = example_service_contract().document
        contract["metadata"].update(tenant_id=source.tenant_id, id=source.application_id)
        contract["spec"]["security"]["program_gate_required"] = True
        contract["spec"]["operations"].update(restore_test_required=True, retained_restore={
            "archive_profile_sha256": self.archive_profile_sha256, "maximum_recovery_ms": 60000,
            "maximum_recovery_point_gap_ms": 500, "minimum_retention_seconds": 3600,
        }, audit_continuity={"baseline_sha256": baseline_sha256, "stream_id": scope["stream_id"],
            "minimum_records": 2, "maximum_age_seconds": 600})
        self.contract = ServiceContract.from_document(contract)
        base = six_area_program(source, target, RevisionSet(*("a" * 64,) * 4), issued_at=issued, valid_until=expires,
                                run=self.run)
        audit = VerificationObligation(audit_continuity.OBLIGATION, target, Gate.PROTECTION, audit_continuity.VERIFIER)
        issuers = {row.obligation.verifier_version: "unused-in-this-fixture" for row in base.requirements}
        issuers.update({channel.VERIFIER: issuer for channel, issuer in self.issuers.items()})
        self.program = replace(base, requirements=base.requirements + (
            ProgramRequirement(MigrationArea.DESTINATION, audit, "Verify recovered audit records"),),
            verifier_issuers=tuple(sorted(issuers.items())), service_contract_digest=self.contract.fingerprint)
        self.binding = {"program_sha256": self.program.fingerprint, "run": self.run}
        self.inputs = ["--program", str(_private_json(self.directory, "paired-program.json", self.program.document)),
                       "--contract", str(_private_json(self.directory, "paired-contract.json", contract)),
                       "--run-binding", str(_private_json(self.directory, "paired-run.json", self.binding))]

    def _seal(self, channel, command, inputs):
        with TemporaryDirectory(prefix="pitr-signer-") as stage:
            secret = Path(stage) / "key"
            secret.touch(mode=0o600)
            secret.write_text(self.keys[channel].private_bytes_raw().hex())
            sealed = self.directory / (channel.VERIFIER + ".signed.json")
            with redirect_stdout(StringIO()):
                status = qualify([command, *self.inputs, *inputs, "--issuer", self.issuers[channel],
                    "--key-id", channel.VERIFIER, "--key-file", str(secret), "--output", str(sealed)])
        if status != 0:
            raise RuntimeError("The physical recovery report did not satisfy its enrolled verification channel")
        self.signed[channel] = sealed

    def seal_audit(self, baseline, candidate):
        with TemporaryDirectory(prefix="pitr-audit-comparison-") as stage:
            report = _private_json(Path(stage), "candidate.json", self.binding | {
                "version": 1, "contract_sha256": self.contract.fingerprint,
                "target": asdict(self.program.target_scope), "snapshot": candidate,
            })
            self._seal(audit_continuity, "sign-audit-continuity", ["--audit-baseline", str(baseline),
                       "--audit-candidate", str(report), "--audit-candidate-sha256", sha256(report.read_bytes()).hexdigest()])

    def seal_restore(self, report):
        file = _private_json(self.directory, "paired-restore-report.json", report)
        self._seal(retained_restore, "sign-retained-restore-observation", ["--restore-report", str(file),
                   "--restore-report-sha256", sha256(file.read_bytes()).hexdigest()])

    def verify(self, pg, env, *, orders_per_phase=1):
        stopped, denied = {}, {}
        target = self.program.target_scope
        with TemporaryDirectory(prefix="pitr-program-control-") as control:
            with ExitStack() as stack:
                dsn = start(Path(control), "control", stack, pg=pg, output=self.directory, env=env,
                            stopped=stopped, transport_denials=denied)
                with psycopg.connect(dsn) as admin, admin.transaction():
                    apply(admin)
                    admin.execute("CREATE ROLE sova_pitr_program_runtime LOGIN NOSUPERUSER NOBYPASSRLS")
                    grant_runtime(admin, "sova_pitr_program_runtime")

                def connect():
                    return psycopg.connect(dsn, user="sova_pitr_program_runtime")

                tenant, app = target.tenant_id, target.application_id
                witness = MemoryAuthorityWitness()
                plane = ControlPlane(connect, clock=lambda: datetime.now(UTC),
                    settings=Settings("fixture-registry", "fixture-worker", "fixture-worker", lambda _: witness))
                registrar = Principal("pitr-registrar", tenant, frozenset({Role.REGISTRAR}))
                plane.register(registrar, "service_contract", app, encode(self.contract), expected_revision=0)
                lifecycle = PostgresLifecycleRepository(connect, tenant_id=tenant)
                PostgresMigrationProgramRepository(lifecycle).save_program(self.program, actor_id=registrar.subject)
                verifiers = PostgresVerifierRegistry(connect, tenant_id=tenant, application_id=app)
                for channel, key in self.keys.items():
                    verifiers.publish(VerifierTrustChange(tenant, app, 1, VerifierTrust(self.issuers[channel], channel.VERIFIER,
                        key.public_key().public_bytes_raw().hex(), (target,), (channel.VERIFIER,),
                        self.program.issued_at, self.program.valid_until), "pitr-key-requester", "pitr-key-approver",
                        "Register bounded test verifier", datetime.now(UTC), self.program.valid_until))
                profile = OperationalReadModels([{"tenant_id": tenant, "application_id": app, "health": None, "cost": None,
                    "migration_program": self.binding | {"contract_sha256": self.contract.fingerprint,
                    "issuers": dict(self.program.verifier_issuers)}}])
                oidc = Issuer()
                auth = BearerAuthenticator(issuer=ISSUER, audience=AUDIENCE, fetch_jwks=oidc.jwks)
                with TestClient(create_app(plane, auth, operational_reads=profile)) as api:
                    base = f"/v1/tenants/{tenant}/applications/{app}"
                    auditor, verifier = oidc.token(tenant, "auditor"), oidc.token(tenant, "attestor")
                    for file in self.signed.values():
                        petition = json.loads(file.read_text())
                        assert api.post(base + "/migration-observations", headers=auditor, json=petition).status_code == 403
                        response = api.post(base + "/migration-observations", headers=verifier, json=petition)
                        assert response.status_code == 201
                        assert api.post(base + "/migration-observations", headers=verifier, json=petition).json() == response.json()
                    report = api.get(base + "/migration-readiness", headers=auditor).json()["report"]
                    rows = {row["id"]: row for area in report["areas"] for row in area["requirements"]}
                    restore, audit = (rows[channel.OBLIGATION] for channel in (retained_restore, audit_continuity))
                    assert restore["result"] == audit["result"] == "pass"
                    restore_summary = restore["proof"]["retained_restore"]
                    assert restore_summary["recovered_rows"] == 2 * orders_per_phase
                    assert restore_summary["excluded_later_rows"] == orders_per_phase
                    assert audit["proof"]["audit_continuity"] == {"matched_records": 2, "new_records": 0, "provider_coverage": "UNKNOWN"}
                    assert report["execution_authorized"] is False
            assert stopped["control"] and denied["control"]
        return {"paired_readback": True, "recovered_rows": restore_summary["recovered_rows"],
                "excluded_later_rows": restore_summary["excluded_later_rows"], "matched_audit_records": 2,
                "independent_verifiers": len(set(self.issuers.values())), "authorizes_execution": False,
                "control_database_removed": not Path(control).exists(), "program_sha256": self.program.fingerprint,
                "observation_sha256": {channel.OBLIGATION: sha256(file.read_bytes()).hexdigest() for channel, file in self.signed.items()}}
