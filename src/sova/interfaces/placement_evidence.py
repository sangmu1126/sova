"""Build a private signed publication from an independently collected inventory."""

from datetime import datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from sova.adapters.kubernetes.https import private_text
from sova.adapters.local_output import new_owned_output
from sova.adapters.plan_codec import decode_plan
from sova.domain.contracts import ContractError, canonical_json, digest, utc
from sova.domain.evidence import EvidenceRecord
from sova.domain.json_documents import json_document
from sova.domain.placement import PLACEMENT_ARTIFACT, PLACEMENT_VERIFIER, placement_requirements, placement_result
from sova.domain.plan_compiler import MAX_PLAN_BYTES, PlanRevision


def sign_placement(detail, inventory, *, expect_plan_digest, signer, now, valid_minutes):
    if type(detail) is not dict or not {"plan", "compiled", "plan_digest", "compiled_digest",
                                        "authorizes_execution"} <= detail.keys():
        raise ContractError("The frozen plan details from the workspace API are required")
    if type(inventory) is not dict or set(inventory) != {"category", "coverage", "assets", "observed_at"}:
        raise ContractError("The inventory requires its category, coverage, assets and observation time")
    plan = decode_plan(detail["plan"])
    compiled = PlanRevision(canonical_json(detail["compiled"], limit=MAX_PLAN_BYTES))
    if (detail["authorizes_execution"] is not False or plan.fingerprint != digest(expect_plan_digest)
            or detail["plan_digest"] != plan.fingerprint
            or detail["compiled_digest"] != compiled.digest or plan.origin_plan_digest != compiled.digest):
        raise ContractError("The independent plan confirmation does not agree with both frozen digests")
    if type(inventory["category"]) is not str or type(valid_minutes) is not int or not 1 <= valid_minutes <= 60:
        raise ContractError("Expected a declared placement category and validity of 1 to 60 minutes")
    obligation_id = "residency." + inventory["category"]
    obligation = next((item for item in plan.obligations if item.obligation_id == obligation_id), None)
    requirement = placement_requirements(compiled).get(obligation_id)
    if requirement is None or obligation is None or obligation.verifier_version != PLACEMENT_VERIFIER:
        raise ContractError("The plan does not name an independent observer for this category")
    try:
        observed = utc(datetime.fromisoformat(inventory["observed_at"]))
    except (TypeError, ValueError):
        raise ContractError("An aware inventory observation time is required") from None
    now = utc(now)
    until = min(plan.valid_until, observed + timedelta(minutes=valid_minutes))
    if not observed <= now < until:
        raise ContractError("The inventory or plan is outside its valid time")
    artifact = {"schema": PLACEMENT_ARTIFACT, "plan_digest": plan.fingerprint, "compiled_digest": compiled.digest,
                "category": inventory["category"], "coverage": inventory["coverage"], "assets": inventory["assets"]}
    result = placement_result(artifact, plan=plan, requirement=requirement)
    record = EvidenceRecord("placement-" + uuid4().hex, obligation_id, obligation.scope, plan.revisions,
                            PLACEMENT_VERIFIER, observed, until, result, PLACEMENT_ARTIFACT,
                            sha256(canonical_json(artifact, limit=65536).encode()).hexdigest())
    return {"envelope": signer.sign(record, issued_at=now).document, "artifact": artifact}


def sign_placement_file(args, *, now):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from sova.adapters.ed25519_evidence import Ed25519EvidenceSigner

    try:
        key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private_text(args.key_file, limit=128).strip()))
    except ValueError:
        raise ContractError("A valid private Ed25519 signing key file is required") from None
    signer = Ed25519EvidenceSigner(key, issuer_id=args.issuer, key_id=args.key_id)
    limit = 1048576
    detail = json_document(private_text(args.plan_details, limit=limit), limit)
    inventory = json_document(private_text(args.inventory, limit=65536), 65536)
    document = sign_placement(detail, inventory, expect_plan_digest=args.expect_plan_digest, signer=signer,
                              now=now, valid_minutes=args.valid_minutes)
    try:
        with new_owned_output(args.output, label="Signed placement observation") as target:
            target.write(canonical_json(document, limit=131072).encode())
            target.write(b"\n")
    except OSError:
        raise ContractError("Signed observation requires a new private output path") from None
