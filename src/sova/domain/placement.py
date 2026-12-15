"""Independent observations of where a handoff retains regulated data."""

from datetime import timedelta
import hashlib
import json
import re

from sova.domain.contracts import ContractError, canonical_json, digest, utc
from sova.domain.evidence import VerificationResult


PLACEMENT_VERIFIER = "independent-placement-v1"
PLACEMENT_KIND = "placement_evidence"
PLACEMENT_ARTIFACT = "sova.placement-observation/v1"
MAX_PLACEMENT_LIFETIME = timedelta(hours=1)
_ASSET = re.compile(r"[a-z0-9][a-z0-9_.-]{0,95}")


def placement_requirements(revision):
    """Use the zones and categories frozen into the approved compilation."""
    return {item["id"]: item for item in json.loads(revision.canonical)["obligations"]
            if item["kind"] == PLACEMENT_KIND}


def placement_result(artifact, *, plan, requirement):
    fields = {"schema", "plan_digest", "compiled_digest", "category", "coverage", "assets"}
    if (type(artifact) is not dict or set(artifact) != fields
            or artifact["schema"] != PLACEMENT_ARTIFACT
            or artifact["plan_digest"] != plan.fingerprint
            or artifact["compiled_digest"] != plan.origin_plan_digest
            or artifact["category"] != requirement["category"]):
        raise ContractError("Placement artifact must identify this exact plan and category")
    coverage, assets = artifact["coverage"], artifact["assets"]
    if coverage not in ("complete", "incomplete") or type(assets) is not list or len(assets) > 128:
        raise ContractError("Placement requires explicit bounded inventory coverage")
    if coverage == "complete" and not assets:
        raise ContractError("A complete placement inventory must contain at least one asset")
    asset_ids = set()
    outside = False
    for asset in assets:
        if type(asset) is not dict or set(asset) != {"asset_id", "zone", "observation_sha256"}:
            raise ContractError("Each asset requires an opaque ID, zone and source observation digest")
        asset_id, zone = asset["asset_id"], asset["zone"]
        if (type(asset_id) is not str or not _ASSET.fullmatch(asset_id) or asset_id in asset_ids
                or type(zone) is not str or not zone or len(zone) > 96
                or not zone.isascii() or any(ord(char) < 33 or ord(char) > 126 for char in zone)):
            raise ContractError("Placement assets require unique IDs and exact printable zones")
        digest(asset["observation_sha256"])
        asset_ids.add(asset_id)
        outside |= zone not in requirement["allowed_zones"]
    if outside:
        return VerificationResult.FAIL
    return VerificationResult.PASS if coverage == "complete" else VerificationResult.UNKNOWN


def validate_placement(record, artifact, *, plan, obligation, requirement, now):
    now = utc(now)
    if (obligation.verifier_version != PLACEMENT_VERIFIER
            or record.obligation_id != obligation.obligation_id
            or record.scope != obligation.scope or record.revisions != plan.revisions
            or record.verifier_version != obligation.verifier_version
            or record.artifact_id != PLACEMENT_ARTIFACT
            or not record.observed_at <= now < min(record.valid_until, plan.valid_until)
            or record.valid_until - record.observed_at > MAX_PLACEMENT_LIFETIME):
        raise ContractError("Current placement evidence must match the frozen plan scope and revisions")
    expected = placement_result(artifact, plan=plan, requirement=requirement)
    if (record.result != expected or record.artifact_digest != hashlib.sha256(
            canonical_json(artifact, limit=65536).encode()).hexdigest()):
        raise ContractError("Signed placement decision or artifact digest differs from the inventory")
    return expected
