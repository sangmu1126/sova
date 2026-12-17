"""Real PKCE and native DB with fixture observations or pinned actual trial estimates."""

import pytest
from test_order_http_handoff import http_business as http_business  # noqa: F401

pytestmark = pytest.mark.postgres


def scoped_billing_projections(directory, scope, collected_at, valid_until):
    import csv
    from datetime import timedelta
    import hashlib
    import json
    from io import StringIO

    from qualification_private_files import private_file
    from sova.service.focus_billing import compile_focus_projection, publish_projection

    registrations = []
    for provider, name, currency, billed, effective in (
        ("aws", "Amazon Web Services", "USD", "12.50", "10.00"),
        ("gcp", "Google Cloud", "KRW", "12400", "10700"),
        ("azure", "Microsoft", "JPY", "1860", "1430"),
    ):
        row = {
            "ProviderName": name, "BillingAccountId": "fixture-private-billing-account",
            "SubAccountId": "fixture-private-sub-account", "BillingPeriodStart": "2026-11-01",
            "BillingPeriodEnd": "2026-12-01", "BillingCurrency": currency, "BilledCost": billed,
            "EffectiveCost": effective, "Tags": json.dumps(dict(zip(("tenant", "app"), scope, strict=True))),
        }
        unrelated = row | {"Tags": json.dumps({"tenant": scope[0], "app": "unselected-app"}),
                           "BilledCost": "987654.32"}
        stream = StringIO(newline="")
        writer = csv.DictWriter(stream, row.keys())
        writer.writeheader()
        writer.writerows([row, unrelated] if provider != "azure" else [unrelated])
        export = private_file(directory / f"{provider}-focus.csv", stream.getvalue())
        binding = {
            "provider": provider, "provider_name": name, "environment_id": f"{provider}-billing-fixture",
            "file": str(export), "file_sha256": hashlib.sha256(export.read_bytes()).hexdigest(),
            "billing_account_id": row["BillingAccountId"], "sub_account_id": row["SubAccountId"],
            "currency": currency, "period_start": row["BillingPeriodStart"], "period_end": row["BillingPeriodEnd"],
            "collected_at": collected_at.isoformat(), "valid_until": valid_until.isoformat(),
            "tenant_tag": "tenant", "application_tag": "app",
        }
        projection = compile_focus_projection(binding, scope)
        encoded = (json.dumps(projection) + "\n").encode()
        path = directory / f"{provider}-projection.json"
        publish_projection(path, encoded)
        current = binding | {"format": projection["format"], "file": str(path),
                             "file_sha256": hashlib.sha256(encoded).hexdigest()}
        if provider == "aws":
            old_csv = StringIO(newline="")
            old_writer = csv.DictWriter(old_csv, row.keys())
            old_writer.writeheader()
            old_writer.writerow(row | {"BilledCost": "13.75", "EffectiveCost": "9.75"})
            old_file = private_file(directory / "aws-historical-focus.csv", old_csv.getvalue())
            current["previous_export"] = {
                "format": "focus-csv-v1", "file": str(old_file),
                "file_sha256": hashlib.sha256(old_file.read_bytes()).hexdigest(),
                "collected_at": (collected_at - timedelta(days=1)).isoformat(),
                "valid_until": (collected_at - timedelta(hours=23)).isoformat(),
            }
        registrations.append(current)
    return registrations


def register_harbor_browser_fixture(h, registrar, scope, issued_at, valid_until):
    from dataclasses import replace
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from contract_world import profiles
    from security_patch_support import patch_bundle
    from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
    from sova.adapters.postgres_signed_evidence import PostgresSignedEvidence
    from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
    from sova.adapters.registration.registry_codec import encode
    from sova.domain.evidence import EvidenceRecord, RevisionSet, VerificationResult
    from sova.domain.sandbox import SandboxRequest
    from sova.domain.sandbox_artifacts import HarborPatchRegistration, SandboxArtifact, artifact_obligations
    from sova.domain.signed_evidence import VerifierTrust
    from sova.domain.verifier_registry import VerifierTrustChange
    from sova_security.adapters.postgres_modernization import PostgresSecurityArtifacts

    inputs, assessment, request, receipt = patch_bundle(scope, issued_at)
    store = PostgresSecurityArtifacts(h.connect, tenant_id=h.tenant)
    for value in (*inputs, assessment, request, receipt):
        store.register(scope, value, actor_id=registrar.subject)
    profile = request.profile
    sandbox = SandboxRequest(scope, "browser-harbor-readback", request.proposal.base_source_digest,
        profile.test_bundle_digest, "sandbox/agent@sha256:" + profile.runner_image_digest,
        "sandbox/verifier@sha256:" + profile.verifier_image_digest, profile.max_seconds, valid_until)
    environment = replace(profiles()[1], profile_id=scope.environment_id)
    artifact = SandboxArtifact(sandbox.request_id, sandbox.fingerprint, sandbox.source_digest,
        request.proposal.patch_artifact_digest, receipt.artifacts[0].image_digest, sandbox.tests_digest, issued_at, valid_until,
        image_architecture=environment.architecture, image_index_digest="9" * 64)
    h.plane.register(registrar, "environment_profile", environment.profile_id, encode(environment), expected_revision=0)
    signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="browser-harbor-verifier", key_id="browser-harbor-key")
    obligations = artifact_obligations(sandbox)
    issuers = tuple((row.verifier_version, signer.issuer_id) for row in obligations)
    registration = HarborPatchRegistration(request.fingerprint, sandbox, artifact, environment.fingerprint, issuers,
                                           proposal_scope=request.proposal.scope)
    h.plane.register(registrar, "harbor_patch", registration.subject_id, registration.document, expected_revision=0)
    trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (scope,),
                          tuple(row.verifier_version for row in obligations), issued_at, valid_until)
    PostgresVerifierRegistry(h.connect, tenant_id=h.tenant, application_id=h.app).publish(
        VerifierTrustChange(h.tenant, h.app, 1, trust, "test-requester", "test-approver",
                            "Browser Harbor readback", issued_at, valid_until))
    revisions = RevisionSet(artifact.source_digest, artifact.fingerprint, request.proposal.policy_digest, environment.fingerprint)
    proofs = PostgresSignedEvidence(h.connect, tenant_id=h.tenant)
    for index, row in enumerate(obligations):
        record = EvidenceRecord(f"browser-harbor-proof-{index}", row.obligation_id, scope, revisions, row.verifier_version,
            issued_at, valid_until, VerificationResult.PASS, "synthetic-browser-proof", "c" * 64)
        proofs.save_envelope(signer.sign(record, issued_at=issued_at))
    return {"candidate": registration.subject_id, "digest": artifact.image_digest,
            "architecture": artifact.image_architecture, "index": artifact.image_index_digest}


def measured_trial_cost(registration, fingerprint, now):
    from hashlib import sha256
    from pathlib import Path

    from sova.adapters.kubernetes.https import private_text
    from sova.domain.contracts import digest, identifier
    from sova.domain.json_documents import json_document
    from sova.service.direct_cloud_reads import trial_cost_projection

    def load(path, expected):
        assert path.is_absolute()
        raw = private_text(path, limit=262144)
        assert sha256(raw.encode()).hexdigest() == digest(expected)
        return json_document(raw, 262144)

    inputs = load(Path(registration), fingerprint)
    assert set(inputs) in ({"monitoring", "monitoring_sha256", "cost", "cost_sha256"},
                           {"monitoring", "monitoring_sha256", "cost", "cost_sha256", "billing", "billing_sha256"})
    observation = load(Path(inputs["monitoring"]), inputs["monitoring_sha256"])
    costs = load(Path(inputs["cost"]), inputs["cost_sha256"])
    scope = tuple(identifier(observation[key]) for key in ("tenant_id", "application_id"))
    run_id = identifier(observation["run_id"])
    projected = trial_cost_projection(
        costs, scope, run_id, observation | {"record_sha256": inputs["monitoring_sha256"]}, now,
    )
    cross_cloud = {"run_id": run_id, "monitoring_file": inputs["monitoring"],
                   "trial_cost": {"file": inputs["cost"], "record_sha256": inputs["cost_sha256"]}}
    billing = None
    if "billing" in inputs:
        billing = load(Path(inputs["billing"]), inputs["billing_sha256"])
        assert (billing["tenant_id"], billing["application_id"], billing["run_id"]) == (*scope, run_id)
        cross_cloud["billing"] = {"file": inputs["billing"], "record_sha256": inputs["billing_sha256"],
                                 "start": billing["start"], "end_exclusive": billing["end_exclusive"]}
    return scope, cross_cloud, projected, billing


@pytest.mark.parametrize("first_upload_overage", [False, True], ids=["completion", "first-upload-overage"])
def test_real_pkce_browser_reads_history_and_scoped_billing(postgres_database, http_business, tmp_path, first_upload_overage):
    from dataclasses import replace
    import hashlib
    import json
    import os
    from datetime import UTC, datetime, timedelta
    from pathlib import Path
    import subprocess
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from qualification_runtime import RuntimeJourney
    from qualification_private_files import private_file
    from qualification_workspace_oidc import identity_provider
    from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner
    from sova.adapters.postgres_change_feed import PostgresChangeFeed
    from sova.adapters.postgres_evidence_observations import PostgresEvidenceObservations
    from sova.adapters.postgres_migration_programs import PostgresMigrationProgramRepository
    from sova.adapters.postgres_plans import PostgresLifecycleRepository
    from sova.adapters.postgres_signed_evidence import PostgresSignedEvidence
    from sova.adapters.postgres_verifier_registry import PostgresVerifierRegistry
    from sova.adapters.registration import registry_codec as codecs
    from sova.domain import post_change_slo
    from sova.domain.change_impact import ChangeEvent, ChangeKind
    from sova.domain.contracts import ResourceScope
    from sova.domain.evidence import EvidenceRecord, Gate, RevisionSet, VerificationObligation, VerificationResult
    from sova.domain.migration_program import (
        CLIENT_COMPLETION_METHOD, CLIENT_COMPLETION_VERIFIER, MigrationArea, ProgramRequirement, bind_program_observation,
        require_program_publication_summary, six_area_program,
    )
    from sova.domain.signed_evidence import VerifierTrust
    from sova.domain.service_contracts import ServiceContract
    from sova.domain.verifier_registry import VerifierTrustChange
    from sova.service.control_plane import Principal, Role
    from sova.service.direct_cloud_reads import RATE_PROFILES

    measured = None if first_upload_overage else os.environ.get("SOVA_TEST_HISTORY_MEASURED_COST_FILE")
    scope, cross_cloud, trial_expected, trial_billing = (measured_trial_cost(
        measured, os.environ["SOVA_TEST_HISTORY_MEASURED_COST_SHA256"], datetime.now(UTC),
    ) if measured else ((None, None), None, {"window_seconds": 55, "providers": {
        "aws": {"estimate_usd": "0.00040001"}, "gcp": {"estimate_usd": "0.00030002"},
    }}, None))
    h = RuntimeJourney(postgres_database, http_business, tmp_path, tenant=scope[0], application=scope[1])
    h.case_name = "workspace-first-upload-overage" if first_upload_overage else "workspace-change-history"
    artifacts = Path(os.environ["SOVA_TEST_QUALIFICATION_ARTIFACTS"])
    visible = artifacts / ("first-upload-overage-browser" if first_upload_overage else "change-history-browser")
    visible.mkdir(mode=0o700)
    policy = {"probe_sha256": "1" * 64, "window_seconds": 30, "minimum_requests": 40, "latency_ms": 250,
              "maximum_error_ppm": 20_000, "minimum_within_latency_ppm": 950_000, "maximum_traffic_drop_ppm": 200_000}
    document = h.world["contract"].document
    document["spec"]["availability"]["post_change_slo"] = policy
    document["spec"]["security"]["program_gate_required"] = True
    workload = {"sha256": "b" * 64, "scheduled_requests": 120, "max_first_upload_delay_ms": 125}
    if first_upload_overage:
        document["spec"]["availability"]["client_workload_profile"] = workload
    record = ServiceContract.from_document(document)
    registrar = Principal("fixture-bootstrap", h.tenant, frozenset({Role.REGISTRAR}))
    contract = h.plane.register(registrar, "service_contract", h.app, codecs.encode(record), expected_revision=0)
    at = datetime.now(UTC) - timedelta(seconds=2)
    until = at + timedelta(minutes=16)
    run = {"run_id": "browser-observed-run", "cutover_operation_id": "browser-cutover",
           "postcheck_operation_id": "browser-postcheck"}
    program = six_area_program(ResourceScope(h.tenant, h.app, "aws", "browser-orders"),
        ResourceScope(h.tenant, h.app, "onprem", "browser-orders"), RevisionSet("a" * 64, "b" * 64, "c" * 64, "d" * 64),
        issued_at=at - timedelta(minutes=2), valid_until=until, run=run)
    receipt_check = VerificationObligation("migration:client-receipts", program.target_scope,
                                           Gate.POSTFLIGHT, CLIENT_COMPLETION_VERIFIER)
    program = replace(program, requirements=program.requirements + (
        ProgramRequirement(MigrationArea.MIGRATION, receipt_check, "클라이언트 업무 완료 시간"),
    ))
    lifecycle = PostgresLifecycleRepository(h.connect, tenant_id=h.tenant)
    PostgresMigrationProgramRepository(lifecycle).save_program(program, actor_id="browser-program-publisher")
    signer = Ed25519EvidenceSigner(Ed25519PrivateKey.generate(), issuer_id="browser-verifier", key_id="browser-test-key")
    obligation = program.requirements[0].obligation
    different_plan = next(r.obligation for r in program.requirements if r.obligation.obligation_id == "destination:identity")
    slo = next(r.obligation for r in program.requirements if r.obligation.obligation_id == post_change_slo.OBLIGATION)
    trust = VerifierTrust(signer.issuer_id, signer.key_id, signer.public_key_hex, (obligation.scope,),
                         (obligation.verifier_version, receipt_check.verifier_version, different_plan.verifier_version,
                          slo.verifier_version), at, until)
    registry = PostgresVerifierRegistry(h.connect, tenant_id=h.tenant, application_id=h.app)
    registry.publish(VerifierTrustChange(h.tenant, h.app, 1, trust, "test-requester", "test-approver",
                                        "Browser assurance observation", at, at + timedelta(minutes=1)))
    artifact = bind_program_observation(program, contract.digest, obligation.obligation_id,
                                        {"fixture_status": 200}, run=run)
    observations = PostgresEvidenceObservations(h.connect, tenant_id=h.tenant)
    artifact_digest = observations.record(h.app, obligation.obligation_id, artifact)
    evidence = EvidenceRecord("browser-target-http-proof", obligation.obligation_id, obligation.scope,
        program.revisions, obligation.verifier_version, at, until, VerificationResult.PASS,
        "synthetic-signed-readback", artifact_digest)
    evidence_store = PostgresSignedEvidence(h.connect, tenant_id=h.tenant)
    evidence_store.save_envelope(signer.sign(evidence, issued_at=at))
    wrong = bind_program_observation(program, contract.digest, different_plan.obligation_id,
                                     {"report_sha256": "a" * 64}, run=run)
    wrong["run"] = run | {"run_id": "unselected-run"}
    wrong_digest = observations.record(h.app, different_plan.obligation_id, wrong)
    wrong_evidence = replace(evidence, evidence_id="browser-unbound-proof", obligation_id=different_plan.obligation_id,
                             verifier_version=different_plan.verifier_version, artifact_digest=wrong_digest)
    evidence_store.save_envelope(signer.sign(wrong_evidence, issued_at=at))
    budgets = record.document["spec"]["availability"]
    client_report = {
        "method": CLIENT_COMPLETION_METHOD, "latency_budget_ref": budgets["latency_budget_ref"],
        "report_sha256": hashlib.sha256(b"synthetic browser target readback").hexdigest(),
        "scheduled": 120, "first_attempt_accepted": 120, "client_confirmed": 120, "database_reconciled": 120,
        "maximum_completion_ms": 1250, "write_admission_pause_ms": 250,
    }
    if first_upload_overage:
        client_report = {"report_sha256": client_report["report_sha256"], "first_upload_overage": {
            "workload_profile_sha256": workload["sha256"], "completed_requests": 120, "maximum_delay_ms": 287, "late_requests": 9,
        }}
    complete = bind_program_observation(program, contract.digest, receipt_check.obligation_id, client_report, run=run)
    completion_digest = observations.record(h.app, receipt_check.obligation_id, complete)
    measurement = replace(evidence, evidence_id="browser-client-completion",
                          obligation_id=receipt_check.obligation_id, verifier_version=receipt_check.verifier_version,
                          result=VerificationResult.FAIL if first_upload_overage else VerificationResult.PASS,
                          artifact_digest=completion_digest)
    require_program_publication_summary(measurement, record.document["spec"], client_report)
    evidence_store.save_envelope(signer.sign(measurement, issued_at=at))
    before = {"environment_id": "aws", "started_at": (at - timedelta(seconds=70)).isoformat(),
              "ended_at": (at - timedelta(seconds=40)).isoformat(), "requests": 100, "errors": 2,
              "within_latency": 96, "report_sha256": "2" * 64}
    after = before | {"environment_id": "onprem", "started_at": (at - timedelta(seconds=35)).isoformat(),
                      "ended_at": (at - timedelta(seconds=5)).isoformat(), "within_latency": 97, "report_sha256": "3" * 64}
    service_level = bind_program_observation(program, contract.digest, slo.obligation_id, {
        "method": post_change_slo.METHOD, "probe_sha256": policy["probe_sha256"], "latency_ms": policy["latency_ms"],
        "before": before, "after": after,
    }, run=run)
    slo_digest = observations.record(h.app, slo.obligation_id, service_level)
    measured_slo = replace(evidence, evidence_id="browser-service-level", obligation_id=slo.obligation_id,
                           verifier_version=slo.verifier_version, artifact_digest=slo_digest)
    evidence_store.save_envelope(signer.sign(measured_slo, issued_at=at))
    older = at - timedelta(days=2)
    prices = []
    for provider, observed, hourly in (("aws", at, "0.026"), ("azure", older, "0.106")):
        region, machine, url = RATE_PROFILES[provider]
        prices.append({"provider": provider, "region": region, "machine": machine, "source_url": url,
                       "hourly_usd": hourly, "observed_at": observed.isoformat(), "source_sha256": "c" * 64})
    pricing = private_file(tmp_path / "public-rate-fixture.json", json.dumps({
        "version": 2, "kind": "public_vm_hourly_rates", "currency": "USD",
        "observed_at": older.isoformat(), "rates": prices,
    }))
    cost_source = {"source_ref": "fixture-private-meter-quote", "source_sha256": "f" * 64}
    onprem = private_file(tmp_path / "onprem-metered.json", json.dumps({
        "version": 2, "tenant_id": h.tenant, "application_id": h.app, "environment_id": "onprem",
        "currency": "USD", "period_hours": "720", "workload_sha256": "a" * 64, "slo_sha256": "b" * 64,
        "observed_at": at.isoformat(), "valid_until": until.isoformat(), "allocation_ref": "fixture-allocation",
        "compute": {"hardware_purchase": "1200", "rated_lifetime_hours": "36000", "allocation_share": "0.5",
                    "electricity_rate": "0.2", **cost_source},
        "meter": {"id": "fixture-private-meter-id", "scope": "shared_host", "start_kwh": "100", "end_kwh": "150.25",
                  "application_share": "0.4", "start_at": (at - timedelta(hours=720)).isoformat(),
                  "end_at": at.isoformat(), **cost_source},
        "recurring": {key: {"amount": "1.25", **cost_source}
                      for key in ("storage", "network", "backup", "operations", "shared")},
    }))
    monitoring = private_file(tmp_path / "cross-cloud-trial-observations.json", json.dumps({
        "version": 1, "tenant_id": h.tenant, "application_id": h.app, "run_id": run["run_id"],
        "observed_at": (at - timedelta(seconds=12)).isoformat(), "method": "otel_client_sdk", "workload_digest": "a" * 64,
        "unreconciled_attempts": 0, "write_windows_ms": {"forward": 250},
        "windows": [{"provider": provider, "kind": "health", "phase": "baseline", "attempts": 1, "responses": 1,
                     "http_5xx": 0, "transport_failures": 0, "response_p95_ms": 15} for provider in ("aws", "gcp")],
    }))
    trial_cost = private_file(tmp_path / "cross-cloud-trial-costs.json", json.dumps({
        "version": 1, "tenant_id": h.tenant, "application_id": h.app, "run_id": run["run_id"], "currency": "USD",
        "observed_at": at.isoformat(), "monitoring_sha256": hashlib.sha256(monitoring.read_bytes()).hexdigest(),
        "trial_receipt_sha256": "e" * 64, "window_start": (at - timedelta(seconds=60)).isoformat(),
        "window_end": (at - timedelta(seconds=5)).isoformat(), "window_seconds": 55,
        "providers": {"aws": {"basis": "configured_footprint", "estimate_usd": "0.00040001"},
                      "gcp": {"basis": "observed_footprint", "estimate_usd": "0.00030002"}},
    }))
    if cross_cloud is None:
        trial_expected.update(window_start=(at - timedelta(seconds=60)).isoformat(),
                              window_end=(at - timedelta(seconds=5)).isoformat())
        cross_cloud = {"run_id": run["run_id"], "monitoring_file": str(monitoring),
                       "trial_cost": {"file": str(trial_cost), "record_sha256": hashlib.sha256(trial_cost.read_bytes()).hexdigest()}}
    fixture_trial_billing = trial_billing is None
    if fixture_trial_billing:
        trial_start = datetime.fromisoformat(trial_expected["window_start"])
        trial_end = datetime.fromisoformat(trial_expected["window_end"])
        trial_billing = {"version": 1, "tenant_id": h.tenant, "application_id": h.app, "run_id": cross_cloud["run_id"],
            "observed_at": at.isoformat(), "start": trial_start.date().isoformat(),
            "end_exclusive": ((trial_end - timedelta(microseconds=1)).date() + timedelta(days=1)).isoformat(),
            "providers": {"aws": {"source": "aws_cost_explorer", "status": "reported", "amount": "0.01412501",
                                  "currency": "USD", "reason": None},
                          "gcp": {"source": "gcp_bigquery_export", "status": "provisional", "amount": "0.00874102",
                                  "currency": "USD", "reason": None}}}
        billing_file = private_file(tmp_path / "cross-cloud-trial-billing.json", json.dumps(trial_billing))
        cross_cloud["billing"] = {"file": str(billing_file), "record_sha256": hashlib.sha256(billing_file.read_bytes()).hexdigest(),
                                 "start": trial_billing["start"], "end_exclusive": trial_billing["end_exclusive"]}
    registration = private_file(tmp_path / "observations.json", json.dumps({"version": 1, "applications": [{
        "tenant_id": h.tenant, "application_id": h.app, "health": None, "cost": None,
        "cross_cloud": cross_cloud | {"pricing_file": str(pricing)},
        "focus_billing": scoped_billing_projections(tmp_path, (h.tenant, h.app), at, until),
        "onprem_tco": {"file": str(onprem), "environment_id": "onprem",
                       "record_sha256": hashlib.sha256(onprem.read_bytes()).hexdigest()},
        "migration_program": {"program_sha256": program.fingerprint, "contract_sha256": contract.digest, "run": run,
                              "issuers": {method: signer.issuer_id for method in trust.allowed_verifiers}},
    }]}))
    harbor = register_harbor_browser_fixture(h, registrar, program.target_scope, at, until)
    h.environment["SOVA_OPERATIONAL_READ_MODELS_FILE"] = str(registration)
    event_id = "synthetic-browser-schema-change"
    feed = PostgresChangeFeed(h.connect, tenant_id=h.tenant)
    feed.record(ChangeEvent(event_id, h.tenant, h.app, ChangeKind.SCHEMA, "synthetic-source",
                            "synthetic-db", None, datetime.now(UTC)), collector_id="fixture-collector")
    feed.record(ChangeEvent("other-app-private-event", h.tenant, "unselected-app", ChangeKind.POLICY,
                            "synthetic-source", "private-resource", None, datetime.now(UTC)),
                collector_id="fixture-collector")
    try:
        # This checks authenticated UI presentation. Cold-start latency is
        # measured separately and is not a browser admission threshold.
        with identity_provider(h, startup_seconds=600) as idp:
            h.start_api()
            config = {"origin": h.origin, "idpOrigin": idp["origin"], "user": idp["users"]["planner"],
                      "application": h.app, "tenant": h.tenant, "event": event_id, "program": program.fingerprint,
                      "artifactDigest": artifact_digest,
                      "harbor": harbor,
                      "run": run["run_id"],
                      "trialCost": trial_expected,
                      "trialBilling": {key: trial_billing[key] for key in ("start", "end_exclusive", "providers")}
                          | {"record_sha256": cross_cloud["billing"]["record_sha256"]},
                      "billingFixtureFile": str(billing_file) if fixture_trial_billing else None,
                      "monitoringFixtureFile": str(monitoring) if fixture_trial_billing and not measured else None,
                      "firstUploadOverage": first_upload_overage,
                      "tools": os.environ["SOVA_TEST_RECOVERY_BROWSER_TOOLS"],
                      "executable": os.environ["SOVA_TEST_RECOVERY_BROWSER_EXECUTABLE"],
                      "directory": str(visible)}
            result = subprocess.run([os.environ["SOVA_TEST_RECOVERY_BROWSER_NODE"],
                str(Path(__file__).resolve().parents[1] / "qualification_change_history_browser.mjs")],
                input=json.dumps(config), capture_output=True, text=True, timeout=120)
            if result.returncode:
                # Never persist private stdin, passwords, bearer tokens or arbitrary JS diagnostics.
                if not (visible / "failure.json").exists():
                    (visible / "failure.json").write_text(json.dumps({"returncode": result.returncode}))
                raise AssertionError("History browser failed; see safe phase/result artifact")
            report = json.loads(result.stdout)
            assert report["pkce"] >= 1 and report["token_exchanges"] >= 1
            assert report["history_http_status"] == 200 and report["private_app_absent"]
            assert report["readiness_http_status"] == 200 and report["signed_readiness_visible"]
            assert report["artifact_digest_visible"]
            assert report["bounded_client_completion_visible"] is not first_upload_overage
            assert report["signed_first_upload_failure_visible"] is first_upload_overage
            assert report["post_change_service_level_visible"]
            assert report["incomplete_run_visible"]
            assert report["unbound_evidence_reason_visible"]
            assert report["billing_http_status"] == 200 and report["scoped_billing_visible"]
            assert report["provider_rate_capture_visible"] is True
            assert report["same_run_trial_cost_visible"] is True
            assert report["pinned_trial_billing_visible"] is True
            assert report["altered_trial_billing_rejected"] is fixture_trial_billing
            assert report["unlinked_trial_billing_rejected"] is (fixture_trial_billing and not measured)
            assert report["onprem_metered_estimate_visible"] is True
            assert report["onprem_meter_window_visible"] is True
            assert report["harbor_scoped_readback_visible"] is True
            assert report["logout_cleared"] and report["persistent_tokens_absent"]
            report.update(aws_vm_migration=False, operational_qualification=False,
                          fixture_events=True, fixture_inventory=True, fixture_billing_exports=True, fixture_public_rates=True,
                          fixture_trial_costs=not bool(measured), fixture_trial_billing=fixture_trial_billing,
                          fixture_onprem_meter=True, fixture_harbor_proofs=True,
                          fixture_service_level=True,
                          trial_cost_screenshot_sha256=hashlib.sha256((visible / "trial-costs.png").read_bytes()).hexdigest(),
                          screenshot_sha256=hashlib.sha256((visible / "history.png").read_bytes()).hexdigest())
            (visible / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    finally:
        h.stop_api()
