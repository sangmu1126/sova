from contextlib import nullcontext
from datetime import timedelta

from botocore.session import get_session
from botocore.stub import Stubber
import pytest

from sova.adapters.ai_text_routes import BedrockTextRoute
from sova.domain.ai_residency import AIEndpointFacts, DataPhase, LocationRule
from sova.domain.contracts import ContractError


MODEL = "amazon.nova-lite-v1:0"
TOKYO = f"arn:aws:bedrock:ap-northeast-1::foundation-model/{MODEL}"
SEOUL = f"arn:aws:bedrock:ap-northeast-2::foundation-model/{MODEL}"
PROFILE = "arn:aws:bedrock:ap-northeast-2:111122223333:inference-profile/apac.amazon.nova-lite-v1:0"


@pytest.mark.parametrize("mode", [
    "allowed", "drift", "region-denied", "expired", "truncated", "short-endpoint", "short-policy", "late-response",
])
def test_bedrock_uses_only_the_verified_model_and_complete_text(scope, now, mode):
    route = BedrockTextRoute(PROFILE, (TOKYO, SEOUL), 64)
    locations = ("ap-northeast-2",) if mode == "region-denied" else ("ap-northeast-1", "ap-northeast-2")
    facts = AIEndpointFacts(
        scope, "bedrock-chat", "deployment", "bedrock", ("chat",),
        tuple(LocationRule(p, locations if p is DataPhase.PROCESSING else ()) for p in DataPhase),
        now - timedelta(minutes=1), now + timedelta(seconds=5 if mode == "short-endpoint" else 60),
    )
    session = get_session()
    service = {
        name: session.create_client(name, region_name="ap-northeast-2",
                                    aws_access_key_id="testing", aws_secret_access_key="testing")
        for name in ("bedrock", "bedrock-runtime")
    }
    with Stubber(service["bedrock"]) as control, Stubber(service["bedrock-runtime"]) as runtime:
        requested = []

        def factory(name, region):
            assert region == "ap-northeast-2"
            requested.append(name)
            return nullcontext(service[name])

        if mode != "region-denied":
            control.add_response("get_inference_profile", {
                "inferenceProfileName": "qualification",
                "status": "ACTIVE", "type": "SYSTEM_DEFINED", "inferenceProfileId": "qualification",
                "inferenceProfileArn": PROFILE,
                "models": [{"modelArn": v} for v in ((SEOUL,) if mode == "drift" else (SEOUL, TOKYO))],
            }, {"inferenceProfileIdentifier": PROFILE})
        if mode in {"allowed", "truncated", "late-response"}:
            runtime.add_response("converse", {
                "output": {"message": {"role": "assistant", "content": [{"text": "summary"}]}},
                "stopReason": "max_tokens" if mode == "truncated" else "end_turn",
                "usage": {"inputTokens": 3, "outputTokens": 5, "totalTokens": 8},
                "metrics": {"latencyMs": 3},
            }, {"modelId": PROFILE, "messages": [{"role": "user", "content": [{"text": "synthetic"}]}],
                "inferenceConfig": {"maxTokens": 64}})
        when = facts.valid_until if mode == "expired" else now
        clocks = iter((when, when, facts.valid_until if mode == "late-response" else when))

        def send():
            policy = {"policy_valid_until": now + timedelta(seconds=5)} if mode == "short-policy" else {}
            return route.invoke(facts, "synthetic", client_factory=factory, clock=lambda: next(clocks), **policy)

        if mode == "allowed":
            assert send() == "summary"
        else:
            with pytest.raises(ContractError):
                send()
        control.assert_no_pending_responses()
        runtime.assert_no_pending_responses()
        metadata_only = {"drift", "expired", "short-endpoint", "short-policy"}
        assert len(requested) == (0 if mode == "region-denied" else 1 if mode in metadata_only else 2)
