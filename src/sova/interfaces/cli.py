"""Sova operator CLI for registration, portability and scoped runtime tasks."""

import argparse
from datetime import datetime, timezone, timedelta
import json
import sys
import os
import time
from pathlib import Path

from sova.adapters.registration.graph_codec import decode_graph, read_document
from sova.application.portability import assess_portability
from sova.domain.contracts import ContractError
from sova.adapters.kubernetes.inventory import snapshot_graph
from sova.application.examples import example_graph
from sova.adapters.kubernetes.https import KubernetesHTTPS, private_text
from sova.adapters.kubernetes.registration import decode_registration
from sova.adapters.registration.graph_codec import json_document
from sova.application.kubernetes_discovery import KubernetesDiscovery
from sova.adapters.kubernetes.posture import posture_projection


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="sova",
        description="Sova independent system registration and portability assessment",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    from sova.interfaces.security_program import add_commands
    add_commands(commands)
    from sova.interfaces.security_intake import add_commands as add_intake_commands
    add_intake_commands(commands)
    from sova.interfaces.security_image_scan import add_command as add_scan_command
    add_scan_command(commands)
    commands.add_parser(
        "service-contract-example",
        help="Print synthetic service requirements; no registration or live resources",
    )
    contract_inspect = commands.add_parser(
        "service-contract-inspect",
        help="Normalize a local service contract; no registration, qualification or approval",
    )
    contract_inspect.add_argument("contract")
    contract_inspect.add_argument("--tenant", required=True)
    explain = commands.add_parser(
        "plan-explain",
        help="Verify and explain a frozen compiled plan for review; authorizes nothing",
    )
    explain.add_argument("plan", help="File with the plan's exact canonical text")
    explain.add_argument("--expect-digest", help="Digest the approver was asked to approve")
    placement = commands.add_parser("sign-placement-observation", help="Sign one independently collected placement inventory offline")
    for option in ("plan-details", "expect-plan-digest", "inventory", "issuer", "key-id", "key-file", "output"):
        placement.add_argument("--" + option, required=True)
    placement.add_argument("--valid-minutes", type=int, default=15)
    commands.add_parser("dependency-example", help="Print a synthetic shared-write snapshot; coverage stays unverified")
    boundary = commands.add_parser("boundary-analyze", help="Analyze an unsigned local dependency snapshot; never registers or authorizes a unit")
    boundary.add_argument("contract")
    boundary.add_argument("snapshot")
    boundary.add_argument("--tenant", required=True)
    boundary.add_argument("--node", action="append", required=True)
    commands.add_parser(
        "example",
        help="Print a synthetic registration valid for one hour; no live resources",
    )
    inspect = commands.add_parser(
        "inspect", help="Validate a registered graph; no live inspection"
    )
    inspect.add_argument("registration")
    assess = commands.add_parser(
        "assess", help="Produce a non-executable portability proposal"
    )
    assess.add_argument("registration")
    assess.add_argument("--target-environment", required=True)
    assess.add_argument("--target-backend", required=True)
    inventory = commands.add_parser(
        "import-kubernetes",
        help="Normalize a scoped local export; no cluster connection",
    )
    inventory.add_argument("snapshot")
    for option in ("tenant", "application", "environment", "namespace", "location"):
        inventory.add_argument("--" + option, required=True)
    discover = commands.add_parser(
        "discover-kubernetes",
        help="Operator-only bounded HTTPS reads using a private registration; no kubeconfig execution",
    )
    for option in ("registration", "ca-file", "token-file"):
        discover.add_argument("--" + option, required=True)
    discover.add_argument(
        "--posture",
        action="store_true",
        help="Include sanitized pod-template security configuration findings; not runtime qualification",
    )
    rds = commands.add_parser(
        "discover-rds-security",
        help="Owner-only fixed RDS configuration reads; no SQL, Secret access or modifications",
    )
    rds.add_argument("--registration", required=True)
    rds.add_argument(
        "--aws-profile",
        help="Existing operator AWS profile; credentials are never accepted in registration JSON",
    )
    cloud_sql = commands.add_parser("discover-gcp-cloud-sql", help="Read one pinned Cloud SQL PostgreSQL configuration")
    cloud_sql.add_argument("--registration", required=True)
    cloud_sql.add_argument("--registration-sha256", required=True)
    azure = commands.add_parser("discover-azure-arm", help="Read one pinned Azure ARM resource's declared settings")
    for option in ("registration", "registration-sha256", "access-token-file"):
        azure.add_argument("--" + option, required=True)
    azure_cost = commands.add_parser("observe-azure-cost", help="Read daily costs attributed to one registered Azure resource")
    for option in ("registration", "registration-sha256", "access-token-file"):
        azure_cost.add_argument("--" + option, required=True)
    blob = commands.add_parser("observe-azure-blob", help="Read and hash one registered Azure Blob version over Private Link")
    for option in ("registration", "registration-sha256", "arm-token-file", "blob-token-file", "ca-file"):
        blob.add_argument("--" + option, required=True)
    blob_inventory = commands.add_parser("inventory-azure-blob-versions", help="Write a private manifest for a registered Azure Blob prefix")
    for option in ("registration", "registration-sha256", "arm-token-file", "blob-token-file", "ca-file", "output"):
        blob_inventory.add_argument("--" + option, required=True)
    blob_prefix = commands.add_parser("compare-azure-blob-prefix", help="Compare a registered prefix with an independent source manifest")
    for option in ("registration", "registration-sha256", "arm-token-file", "blob-token-file", "ca-file", "source-manifest"):
        blob_prefix.add_argument("--" + option, required=True)
    blob_source = commands.add_parser("capture-azure-comparison-source", help="Hash independent local files for Azure Blob comparison")
    for option in ("registration", "registration-sha256", "output"):
        blob_source.add_argument("--" + option, required=True)
    vault = commands.add_parser("observe-azure-vault-secret", help="Compare one registered Key Vault version without returning its value")
    for option in ("registration", "registration-sha256", "arm-token-file", "vault-token-file", "ca-file", "comparison-key-file"):
        vault.add_argument("--" + option, required=True)
    audit = commands.add_parser("collect-cloud-audit", help="Append scoped AWS, Google Cloud or Azure audit observations")
    for option in ("registration", "registration-sha256", "dsn-file"):
        audit.add_argument("--" + option, required=True)
    audit.add_argument("--aws-profile")
    audit.add_argument("--azure-token-file")
    seal_audit = commands.add_parser("seal-lifecycle-audit", help="Encrypt one scoped committed audit snapshot to a private file")
    for option in ("registration", "registration-sha256", "dsn-file", "recipient-file", "age", "age-sha256", "output"):
        seal_audit.add_argument("--" + option, required=True)
    compare_audit = commands.add_parser("compare-lifecycle-audit", help="Verify retained audit rows against a pinned later snapshot")
    for option in ("baseline", "baseline-sha256", "candidate", "candidate-sha256"):
        compare_audit.add_argument("--" + option, required=True)
    archive_profile = commands.add_parser("recovery-archive-profile", help="Derive a profile digest from a pinned archive registration")
    archive_profile.add_argument("--registration", required=True)
    archive_profile.add_argument("--registration-sha256", required=True)
    retain_sealed = commands.add_parser("publish-sealed-recovery", help="Publish one encrypted file to a retained version")
    recover_sealed = commands.add_parser("recover-sealed-version", help="Restore one pinned encrypted version from a retained store")
    for archive_cmd in (retain_sealed, recover_sealed):
        for option in ("registration", "registration-sha256", "output"):
            archive_cmd.add_argument("--" + option, required=True)
        for option in ("ca-file", "reader-credential-file", "reader-profile"):
            archive_cmd.add_argument("--" + option)
    retain_sealed.add_argument("--sealed", required=True)
    retain_sealed.add_argument("--writer-credential-file")
    retain_sealed.add_argument("--writer-profile")
    recover_sealed.add_argument("--receipt", required=True)
    recover_sealed.add_argument("--receipt-sha256", required=True)
    tls_probe = commands.add_parser(
        "observe-postgres-tls", help="Measure a registered PostgreSQL TLS peer for an independent verifier",
    )
    for option in ("policy", "policy-digest", "peer", "ca-file"):
        tls_probe.add_argument("--" + option, required=True)
    tls_probe.add_argument("--side", choices=("source", "target"), required=True)
    for command, action in (("onprem-vm-inspect", "Inspect"),
                            ("onprem-vm-prepare", "Prepare and inspect")):
        vm = commands.add_parser(
            command, help=f"{action} one registered app on the VM-local OCI runtime"
        )
        vm.add_argument("--registration", required=True, help="Private VM registration JSON")
        vm.add_argument("--profile", required=True, help="Registered environment profile JSON")
    args = parser.parse_args(argv)
    try:
        now = datetime.now(timezone.utc)
        if args.command == "sign-placement-observation":
            from sova.interfaces.placement_evidence import sign_placement_file

            sign_placement_file(args, now=now)
            return 0
        if args.command == "collect-cloud-audit":
            from sova.interfaces.cloud_audit import AuditCollectionIncomplete, collect

            try:
                result = collect(args.registration, args.registration_sha256, args.dsn_file,
                                 aws_profile=args.aws_profile, azure_token_file=args.azure_token_file)
            except AuditCollectionIncomplete as error:
                print(f"Sova: cloud audit collection incomplete at {error.stage}; coverage remains unknown", file=sys.stderr)
                return 2
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command in ("seal-lifecycle-audit", "compare-lifecycle-audit"):
            from sova.interfaces.lifecycle_audit import compare_archives, seal_snapshot

            try:
                result = (seal_snapshot(args.registration, args.registration_sha256, args.dsn_file,
                           args.recipient_file, args.age, args.age_sha256, args.output)
                          if args.command == "seal-lifecycle-audit" else
                          compare_archives(args.baseline, args.baseline_sha256, args.candidate, args.candidate_sha256))
            except Exception:
                print("Sova: scoped lifecycle audit input or capture could not be verified", file=sys.stderr)
                return 2
            print(json.dumps(result, sort_keys=True))
            return 0 if result["state"] in ("sealed", "verified") else 3
        if args.command in ("recovery-archive-profile", "publish-sealed-recovery", "recover-sealed-version"):
            from sova.interfaces.recovery_archive import describe_archive, run_archive

            try:
                result = (describe_archive(args.registration, args.registration_sha256)
                          if args.command == "recovery-archive-profile"
                          else run_archive(args, publish=args.command == "publish-sealed-recovery"))
            except Exception:
                print("Sova: registered encrypted object operation could not be verified", file=sys.stderr)
                return 2
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "discover-azure-arm":
            from sova.interfaces.azure_inventory import collect_registered_azure

            print(json.dumps(collect_registered_azure(args.registration, args.registration_sha256, args.access_token_file),
                             ensure_ascii=False, indent=2))
            return 0
        if args.command == "discover-gcp-cloud-sql":
            from sova.interfaces.gcp_inventory import collect_registered_cloud_sql

            print(json.dumps(collect_registered_cloud_sql(args.registration, args.registration_sha256), sort_keys=True))
            return 0
        if args.command == "observe-azure-cost":
            from sova.interfaces.azure_cost import collect_registered_azure_cost

            print(json.dumps(collect_registered_azure_cost(args.registration, args.registration_sha256,
                                                          args.access_token_file), sort_keys=True))
            return 0
        if args.command == "observe-azure-blob":
            from sova.interfaces.azure_blob_verification import observe_registered_blob

            result = observe_registered_blob(args.registration, args.registration_sha256, args.arm_token_file,
                                             args.blob_token_file, args.ca_file)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "inventory-azure-blob-versions":
            from sova.interfaces.azure_blob_inventory import inventory_registered_blob

            result = inventory_registered_blob(args.registration, args.registration_sha256, args.arm_token_file,
                                               args.blob_token_file, args.ca_file, args.output)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "compare-azure-blob-prefix":
            from sova.interfaces.azure_blob_inventory import compare_registered_blob_prefix

            result = compare_registered_blob_prefix(args.registration, args.registration_sha256, args.arm_token_file,
                                                    args.blob_token_file, args.ca_file, args.source_manifest)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "capture-azure-comparison-source":
            from sova.interfaces.azure_blob_source_manifest import capture_blob_source_manifest

            print(json.dumps(capture_blob_source_manifest(args.registration, args.registration_sha256, args.output), sort_keys=True))
            return 0
        if args.command == "observe-azure-vault-secret":
            from sova.interfaces.azure_vault_verification import observe_registered_vault_secret

            result = observe_registered_vault_secret(args.registration, args.registration_sha256, args.arm_token_file,
                                                     args.vault_token_file, args.ca_file, args.comparison_key_file)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.command == "observe-postgres-tls":
            from sova.adapters.protection_codec import decode_protection_policy
            from sova.adapters.tls_protection_probe import observe_postgres_tls, PostgresTLSPeer, REQUIREMENT
            from sova.domain.signed_evidence import evidence_document

            policy = decode_protection_policy(json_document(private_text(args.policy, limit=131072), 131072))
            if policy.fingerprint != args.policy_digest:
                raise ContractError("TLS observation policy digest differs from operator pin")
            candidates = [req for req in policy.requirements if req.requirement_id == REQUIREMENT]
            if len(candidates) != 1:
                raise ContractError("Missing TLS protection requirement")
            config = json_document(private_text(args.peer, limit=4096))
            if type(config) is not dict or set(config) != {"address", "port", "hostname"}:
                raise ContractError("Exact registered TLS peer configuration required")
            endpoint = getattr(candidates[0], args.side)
            peer = PostgresTLSPeer(endpoint.scope, ca_pem=private_text(args.ca_file), **config)
            artifact, evidence = observe_postgres_tls(policy, args.side, peer, lambda: datetime.now(timezone.utc))
            print(json.dumps({"observation": artifact, "unsigned_evidence": evidence_document(evidence)}, indent=2))
            return 0 if str(evidence.result) == "pass" else 1
        if args.command in {"onprem-vm-inspect", "onprem-vm-prepare"}:
            from sova.adapters.linux_vm_runtime import LinuxVmOciRuntime
            from sova.adapters.registration.registry_codec import decode

            vm = LinuxVmOciRuntime(
                json_document(private_text(args.registration)),
                decode("environment_profile", read_document(args.profile, limit=65536)),
                clock=lambda: datetime.now(timezone.utc),
            )
            result = vm.prepare() if args.command == "onprem-vm-prepare" else vm.inspect()
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["runtime_healthy"] else 1
        if args.command == "plan-explain":
            from sova.application.plan_explanation import (
                MAX_PLAN_BYTES,
                explain_plan,
                load_canonical_plan,
            )
            path = Path(args.plan)
            if path.is_symlink() or not path.is_file():
                raise ContractError("A regular local plan file is required")
            raw = path.read_bytes()
            if len(raw) > MAX_PLAN_BYTES + 1:
                raise ContractError("Plan size limit exceeded")
            revision = load_canonical_plan(raw.decode("utf-8"),
                                           expect_digest=args.expect_digest)
            print(json.dumps(explain_plan(revision), ensure_ascii=False, indent=2))
            return 0
        if args.command == "dependency-example":
            from sova.application.boundary_examples import example_dependency_snapshot
            print(json.dumps(example_dependency_snapshot(now).document, ensure_ascii=False, indent=2))
            return 0
        if args.command == "boundary-analyze":
            from sova.adapters.registration.dependency_codec import decode_dependency_snapshot
            from sova.domain.migration_units import MAX_SNAPSHOT_BYTES, analyze_boundary
            from sova.domain.service_contracts import MAX_CONTRACT_BYTES, ServiceContract
            contract = ServiceContract.from_document(read_document(args.contract, limit=MAX_CONTRACT_BYTES))
            snapshot = decode_dependency_snapshot(read_document(args.snapshot, limit=MAX_SNAPSHOT_BYTES))
            result = analyze_boundary(contract, snapshot, requested_nodes=tuple(args.node), expected_tenant=args.tenant, authenticate=None, clock=lambda: datetime.now(timezone.utc))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "service-contract-example":
            from sova.application.service_contracts import example_service_contract
            print(json.dumps(example_service_contract().document, ensure_ascii=False, indent=2))
            return 0
        if args.command == "service-contract-inspect":
            from sova.domain.service_contracts import MAX_CONTRACT_BYTES, ServiceContract
            contract = ServiceContract.from_document(read_document(args.contract, limit=MAX_CONTRACT_BYTES))
            print(json.dumps(contract.inspect(expected_tenant=args.tenant), ensure_ascii=False, indent=2))
            return 0
        if args.command == "security-intake-plan":
            from sova.interfaces.security_intake import run as run_intake
            return run_intake(args, now)
        if args.command in {"security-project-debian-python-scan", "security-project-alpine-python-scan"}:
            from sova.interfaces.security_image_scan import run as run_image_scan
            return run_image_scan(args, now)
        if args.command.startswith("security-program-"):
            from sova.interfaces.security_program import run
            return run(args, now)
        if args.command == "discover-rds-security":
            from sova.adapters.aws_security_codec import decode_rds_registration
            from sova.adapters.aws_rds_security import (
                RdsSecurityCollector,
                fixed_clients,
            )

            registration = decode_rds_registration(
                json_document(private_text(args.registration))
            )
            actor = "local-uid:" + str(os.geteuid())

            def authorize_rds(current_actor, current_registration, action):
                fresh = decode_rds_registration(
                    json_document(private_text(args.registration))
                )
                if (
                    current_actor != actor
                    or action != "security:rds-metadata-read"
                    or fresh != current_registration
                ):
                    raise ContractError("Local RDS operator registration changed")

            authorize_rds(actor, registration, "security:rds-metadata-read")
            registration.require_current(now)
            try:
                import boto3
            except ImportError as exc:
                raise ContractError(
                    "RDS discovery requires the AWS optional dependency"
                ) from exc

            def clients(reg):
                try:
                    return fixed_clients(
                        boto3.Session(profile_name=args.aws_profile), reg
                    )
                except Exception as exc:
                    raise ContractError(
                        "AWS operator reader could not be initialized"
                    ) from exc

            snapshot = RdsSecurityCollector(
                registration,
                clients=clients,
                authorize=authorize_rds,
                clock=lambda: datetime.now(timezone.utc),
                monotonic=time.monotonic,
            ).collect(actor=actor)
            print(json.dumps(snapshot.document, ensure_ascii=False, indent=2))
            return 0
        if args.command == "discover-kubernetes":
            registration = decode_registration(
                json_document(private_text(args.registration))
            )
            actor = "local-uid:" + str(os.geteuid())

            def authorize(current_actor, scope, action):
                current = decode_registration(
                    json_document(private_text(args.registration))
                )
                if (
                    current_actor != actor
                    or action != "inventory:read"
                    or current.fingerprint != scope.fingerprint
                ):
                    raise ContractError("Local operator registration changed")

            # No network or credential access before local authorization.
            authorize(actor, registration, "inventory:read")
            with Path(args.ca_file).open("rb") as ca_file:
                ca = ca_file.read(65537)
            if len(ca) > 65536:
                raise ContractError("CA file size limit exceeded")
            transport = KubernetesHTTPS(
                registration,
                ca_pem=ca,
                token_provider=lambda: private_text(
                    args.token_file, limit=16384
                ).strip(),
            )
            service = KubernetesDiscovery(
                registration,
                transport,
                authorize=authorize,
                clock=lambda: datetime.now(timezone.utc),
                projection=posture_projection if args.posture else None,
            )
            print(
                json.dumps(service.inspect(actor=actor), ensure_ascii=False, indent=2)
            )
            return 0
        if args.command == "example":
            print(json.dumps(example_graph(now).document, ensure_ascii=False, indent=2))
            return 0
        if args.command == "import-kubernetes":
            graph = snapshot_graph(
                read_document(args.snapshot),
                tenant_id=args.tenant,
                application_id=args.application,
                environment_id=args.environment,
                namespace=args.namespace,
                location=args.location,
                observed_at=now,
                valid_until=now + timedelta(hours=1),
            )
            print(json.dumps(graph.document, ensure_ascii=False, indent=2))
            return 0
        graph = decode_graph(read_document(args.registration))
        if args.command == "inspect":
            result = {
                "status": "valid-registration",
                "live_verified": False,
                "graph_digest": graph.fingerprint,
                "application_id": graph.application_id,
                "resources": len(graph.resources),
                "relations": len(graph.relations),
                "valid_until": graph.valid_until.isoformat(),
                "review_units": [list(g) for g in graph.movement_groups()],
            }
        else:
            result = assess_portability(
                graph,
                target_environment=args.target_environment,
                target_backend=args.target_backend,
                now=datetime.now(timezone.utc),
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ContractError, OSError, ValueError):
        print(
            "Sova: invalid, expired or unreadable registration/assessment input",
            file=sys.stderr,
        )
        return 2
