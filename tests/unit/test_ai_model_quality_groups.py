from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

from sova.domain import ai_dispatch_evidence, ai_quality_evidence
from sova.domain.contracts import ContractError, ResourceScope, canonical_json
from sova.domain.evidence import VerificationResult


def digest(value):
    return sha256(value.encode()).hexdigest()


def inputs(cases=3):
    start = datetime(2026, 12, 16, tzinfo=UTC)
    at = start + timedelta(seconds=2)
    expires = start + timedelta(seconds=30)
    program = SimpleNamespace(run_digest="a" * 64, fingerprint="b" * 64, issued_at=start,
                              valid_until=expires, target_scope=ResourceScope("t", "a", "target", "app"))
    dispatch = {"endpoint_id": "model", "policy_digest": "c" * 64, "deployment_revision": "d" * 64,
                "samples": cases, "max_age_seconds": 60}
    groups = [["en", "en-login"] if index % 3 else ["ko", "ko-login"] for index in range(cases)]
    manifest = {"version": 1, "cases": [
        {"input_sha256": digest(str(index)), "expected_output_sha256": digest("login"), "groups": names}
        for index, names in enumerate(groups)]}
    policy = {"suite_sha256": digest(canonical_json(manifest, limit=65536)), "minimum_correct": 2, "maximum_case_ms": 200,
              "minimum_correct_by_group": {"en": 1, "en-login": 1, "ko": 1, "ko-login": 1}}
    ids = ai_dispatch_evidence.request_ids(program, dispatch)
    receipts = [{"request_id": request, "environment_id": "target", "endpoint_id": "model",
                 "policy_digest": dispatch["policy_digest"], "deployment_revision": dispatch["deployment_revision"],
                 "reserved_at": start.isoformat(), "provider_attempt_authorized_at": start.isoformat(),
                 "validated_at": at.isoformat(), "reserved_output_tokens": 64, "reserved_input_bytes": 100,
                 "state": "validated", "delivery_confirmed": False} for request in ids]
    results = [{"request_id": request, "input_sha256": digest(str(index)), "output_sha256": digest("login"), "elapsed_ms": 125}
               for index, request in enumerate(ids)]
    return program, policy, dispatch, manifest, receipts, results, at, expires


def test_aggregate_accuracy_cannot_hide_a_registered_language_failure():
    program, policy, dispatch, manifest, receipts, results, at, expires = inputs()
    assessment = ai_quality_evidence.summarize(program, policy, dispatch, manifest, receipts, results)
    ai_quality_evidence.check_observation(assessment, policy, dispatch, program, observed_at=at, valid_until=expires)
    assert ai_quality_evidence.verdict(assessment, policy, dispatch, program, observed_at=at, valid_until=expires) == VerificationResult.PASS
    with pytest.raises(ContractError, match="satisfies every registered bound"):
        ai_quality_evidence.check_observation(assessment, policy, dispatch, program, observed_at=at,
                                               valid_until=expires, result=VerificationResult.FAIL)
    results[0]["output_sha256"] = digest("other")
    assessment = ai_quality_evidence.summarize(program, policy, dispatch, manifest, receipts, results)
    assert assessment["correct"] == policy["minimum_correct"]
    assert ai_quality_evidence.verdict(assessment, policy, dispatch, program, observed_at=at, valid_until=expires) == VerificationResult.FAIL
    ai_quality_evidence.check_observation(assessment, policy, dispatch, program, observed_at=at, valid_until=expires,
                                          result=VerificationResult.FAIL)
    with pytest.raises(ContractError, match="group did not meet"):
        ai_quality_evidence.check_observation(assessment, policy, dispatch, program, observed_at=at, valid_until=expires)


def test_group_enrollment_and_redacted_summary_have_exact_bounds():
    program, policy, dispatch, manifest, receipts, results, at, expires = inputs(54)
    assessment = ai_quality_evidence.summarize(program, policy, dispatch, manifest, receipts, results)
    ai_quality_evidence.check_observation(assessment, policy, dispatch, program, observed_at=at, valid_until=expires)
    assert assessment["dispatch"]["verified_requests"] == 54
    hidden = deepcopy(assessment)
    hidden["groups"].pop("ko-login")
    with pytest.raises(ContractError, match="Every registered"):
        ai_quality_evidence.check_observation(hidden, policy, dispatch, program, observed_at=at, valid_until=expires)
    manifest["cases"][0]["groups"] = ["ko", "ko"]
    with pytest.raises(ContractError, match="Exact ordered"):
        ai_quality_evidence.summarize(program, policy, dispatch, manifest, receipts, results)
    with pytest.raises(ContractError, match="registered, distinct"):
        ai_quality_evidence.summarize(program, policy | {"suite_sha256": digest(canonical_json(manifest, limit=65536))},
                                      dispatch, manifest, receipts, results)
    with pytest.raises(ContractError, match="sample size"):
        ai_dispatch_evidence.request_ids(program, dispatch | {"samples": 65})
