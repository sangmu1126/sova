"""Compare an enrolled model's behavior using pinned, redacted case digests."""

from hashlib import sha256

from sova.domain import ai_dispatch_evidence
from sova.domain.contracts import ContractError, canonical_json, digest
from sova.domain.evidence import VerificationResult


POLICY_FIELD = "ai_quality_evidence"
OBLIGATION = "ai_residency:approved-model-quality"
VERIFIER = "ai-model-quality-v1"
METHOD = "run_bound_exact_model_outputs_v1"


def check_policy(policy, dispatch):
    ai_dispatch_evidence.check_policy(dispatch)
    if type(policy) is not dict or set(policy) != {"suite_sha256", "minimum_correct", "maximum_case_ms"}:
        raise ContractError("Exact AI quality suite and thresholds required")
    digest(policy["suite_sha256"])
    if (type(policy["minimum_correct"]) is not int or not 1 <= policy["minimum_correct"] <= dispatch["samples"]
            or type(policy["maximum_case_ms"]) is not int or not 1 <= policy["maximum_case_ms"] <= 30000):
        raise ContractError("Invalid model quality acceptance thresholds")


def summarize(program, policy, dispatch, manifest, receipts, results):
    check_policy(policy, dispatch)
    summary = ai_dispatch_evidence.summarize_receipts(receipts, program, dispatch)
    request_ids = ai_dispatch_evidence.request_ids(program, dispatch)
    if (type(manifest) is not dict or set(manifest) != {"version", "cases"}
            or type(manifest["version"]) is not int or manifest["version"] != 1
            or type(manifest["cases"]) is not list or len(manifest["cases"]) != len(request_ids)
            or type(results) is not list or len(results) != len(request_ids)
            or sha256(canonical_json(manifest, limit=65536).encode()).hexdigest() != policy["suite_sha256"]):
        raise ContractError("Exact ordered AI quality suite and all registered results required")
    correct = 0
    for request_id, case, row in zip(request_ids, manifest["cases"], results, strict=True):
        if (type(case) is not dict or set(case) != {"input_sha256", "expected_output_sha256"}
                or type(row) is not dict or set(row) != {"request_id", "input_sha256", "output_sha256", "elapsed_ms"}
                or row["request_id"] != request_id or row["input_sha256"] != digest(case["input_sha256"])
                or type(row["elapsed_ms"]) is not int or not 1 <= row["elapsed_ms"] <= 30000):
            raise ContractError("A quality result does not match its registered input and AI request")
        correct += digest(row["output_sha256"]) == digest(case["expected_output_sha256"])
    return {"method": METHOD, "suite_sha256": policy["suite_sha256"], "correct": correct,
            "longest_case_ms": max(row["elapsed_ms"] for row in results), "dispatch": summary,
            "results_sha256": sha256(canonical_json({"outcomes": results}, limit=65536).encode()).hexdigest()}


def check_observation(observation, policy, dispatch, program, *, observed_at, valid_until, captured_after=None):
    check_policy(policy, dispatch)
    if (type(observation) is not dict or set(observation) != {
            "method", "suite_sha256", "correct", "longest_case_ms", "dispatch", "results_sha256",
        } or observation["method"] != METHOD or observation["suite_sha256"] != policy["suite_sha256"]
            or type(observation["correct"]) is not int or not policy["minimum_correct"] <= observation["correct"] <= dispatch["samples"]
            or type(observation["longest_case_ms"]) is not int
            or not 1 <= observation["longest_case_ms"] <= policy["maximum_case_ms"]):
        raise ContractError("The enrolled model did not meet its accuracy or response-time bounds")
    digest(observation["results_sha256"])
    ai_dispatch_evidence.check_observation(observation["dispatch"], dispatch, program, observed_at=observed_at,
                                           valid_until=valid_until, captured_after=captured_after)


def applies(record, operations):
    return (POLICY_FIELD in operations and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and record.result == VerificationResult.PASS)
