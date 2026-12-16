"""Compare an enrolled model's behavior using pinned, redacted case digests."""

from hashlib import sha256
import re

from sova.domain import ai_dispatch_evidence
from sova.domain.contracts import ContractError, canonical_json, digest
from sova.domain.evidence import VerificationResult


POLICY_FIELD = "ai_quality_evidence"
OBLIGATION = "ai_residency:approved-model-quality"
VERIFIER = "ai-model-quality-v1"
METHOD = "run_bound_exact_model_outputs_v1"
_GROUP = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_GROUP_THRESHOLDS = "minimum_correct_by_group"


def check_policy(policy, dispatch):
    ai_dispatch_evidence.check_policy(dispatch)
    if type(policy) is not dict or set(policy) - {_GROUP_THRESHOLDS} != {"suite_sha256", "minimum_correct", "maximum_case_ms"}:
        raise ContractError("Exact AI quality suite and thresholds required")
    digest(policy["suite_sha256"])
    if (type(policy["minimum_correct"]) is not int or not 1 <= policy["minimum_correct"] <= dispatch["samples"]
            or type(policy["maximum_case_ms"]) is not int or not 1 <= policy["maximum_case_ms"] <= 30000):
        raise ContractError("Invalid model quality acceptance thresholds")
    if _GROUP_THRESHOLDS in policy:
        groups = policy[_GROUP_THRESHOLDS]
        if (type(groups) is not dict or not 1 <= len(groups) <= 16
                or any(type(group) is not str or not _GROUP.fullmatch(group)
                       or type(minimum) is not int or not 1 <= minimum <= dispatch["samples"]
                       for group, minimum in groups.items())):
            raise ContractError("Bounded, named model quality group thresholds required")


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
    thresholds = policy.get(_GROUP_THRESHOLDS, {})
    groups = {name: {"cases": 0, "correct": 0} for name in thresholds}
    case_fields = {"input_sha256", "expected_output_sha256"}
    if thresholds:
        case_fields.add("groups")
    for request_id, case, row in zip(request_ids, manifest["cases"], results, strict=True):
        if (type(case) is not dict or set(case) != case_fields
                or type(row) is not dict or set(row) != {"request_id", "input_sha256", "output_sha256", "elapsed_ms"}
                or row["request_id"] != request_id or row["input_sha256"] != digest(case["input_sha256"])
                or type(row["elapsed_ms"]) is not int or not 1 <= row["elapsed_ms"] <= 30000):
            raise ContractError("A quality result does not match its registered input and AI request")
        match = digest(row["output_sha256"]) == digest(case["expected_output_sha256"])
        correct += match
        if thresholds:
            names = case["groups"]
            if (type(names) is not list or not 1 <= len(names) <= 3
                    or any(type(name) is not str or name not in groups for name in names)
                    or sorted(set(names)) != names):
                raise ContractError("A model quality case must belong to registered, distinct groups")
            for name in names:
                groups[name]["cases"] += 1
                groups[name]["correct"] += match
    observation = {"method": METHOD, "suite_sha256": policy["suite_sha256"], "correct": correct,
                   "longest_case_ms": max(row["elapsed_ms"] for row in results), "dispatch": summary,
                   "results_sha256": sha256(canonical_json({"outcomes": results}, limit=65536).encode()).hexdigest()}
    if thresholds:
        observation["groups"] = groups
    return observation


def _quality_failure(observation, policy, dispatch, program, *, observed_at, valid_until, captured_after=None):
    check_policy(policy, dispatch)
    thresholds = policy.get(_GROUP_THRESHOLDS, {})
    fields = {"method", "suite_sha256", "correct", "longest_case_ms", "dispatch", "results_sha256"}
    if thresholds:
        fields.add("groups")
    if (type(observation) is not dict or set(observation) != fields
            or observation["method"] != METHOD or observation["suite_sha256"] != policy["suite_sha256"]
            or type(observation["correct"]) is not int or not 0 <= observation["correct"] <= dispatch["samples"]
            or type(observation["longest_case_ms"]) is not int
            or not 1 <= observation["longest_case_ms"] <= 30_000):
        raise ContractError("Incomplete or invalid measured model quality evidence")
    failed_group = False
    if thresholds:
        groups = observation["groups"]
        if type(groups) is not dict or set(groups) != set(thresholds):
            raise ContractError("Every registered model quality group must be verified")
        for name, minimum in thresholds.items():
            group = groups[name]
            if (type(group) is not dict or set(group) != {"cases", "correct"}
                    or type(group["cases"]) is not int or type(group["correct"]) is not int
                    or not 0 <= group["correct"] <= min(group["cases"], observation["correct"])
                    or not 1 <= group["cases"] <= dispatch["samples"]
                    or group["cases"] - group["correct"] > dispatch["samples"] - observation["correct"]):
                raise ContractError("A registered model quality group contains inconsistent measurements")
            failed_group |= group["correct"] < minimum
        if sum(group["cases"] for group in groups.values()) < dispatch["samples"]:
            raise ContractError("Model quality groups do not cover the registered case count")
    digest(observation["results_sha256"])
    ai_dispatch_evidence.check_observation(observation["dispatch"], dispatch, program, observed_at=observed_at,
                                           valid_until=valid_until, captured_after=captured_after)
    if observation["correct"] < policy["minimum_correct"] or observation["longest_case_ms"] > policy["maximum_case_ms"]:
        return "The enrolled model did not meet its accuracy or response-time bounds"
    if failed_group:
        return "A registered model quality group did not meet its accuracy bound"
    return None


def verdict(observation, policy, dispatch, program, *, observed_at, valid_until, captured_after=None):
    failure = _quality_failure(observation, policy, dispatch, program, observed_at=observed_at,
                               valid_until=valid_until, captured_after=captured_after)
    return VerificationResult.FAIL if failure else VerificationResult.PASS


def check_observation(observation, policy, dispatch, program, *, observed_at, valid_until, captured_after=None,
                      result=VerificationResult.PASS):
    failure = _quality_failure(observation, policy, dispatch, program, observed_at=observed_at,
                               valid_until=valid_until, captured_after=captured_after)
    if result != (VerificationResult.FAIL if failure else VerificationResult.PASS):
        raise ContractError(failure or "The measured model quality satisfies every registered bound")


def applies(record, operations, observation):
    return (POLICY_FIELD in operations and record.obligation_id == OBLIGATION
            and record.verifier_version == VERIFIER and (record.result == VerificationResult.PASS
                or (record.result == VerificationResult.FAIL and type(observation) is dict and observation.get("method") == METHOD)))
