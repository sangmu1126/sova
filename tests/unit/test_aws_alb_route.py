from copy import deepcopy
from types import SimpleNamespace

from botocore.exceptions import ClientError
import pytest

from aws_fixtures import _retire_alb_fixture
from sova.adapters.aws_alb_route import AlbListenerRoute
from sova.domain.contracts import ContractError


PREFIX = "arn:aws:elasticloadbalancing:us-east-1:000000000000:"
LISTENER = PREFIX + "listener/app/test/example/one"
SIDES = {side: PREFIX + f"targetgroup/{side}/one" for side in ("source", "target")}


class LoadBalancer:
    def __init__(self):
        self.actions = [{"Type": "forward", "TargetGroupArn": SIDES["source"]}]
        self.rules = [{"IsDefault": True, "Actions": deepcopy(self.actions), "Conditions": []}]
        self.marker = None
        self.changes = []

    def describe_listeners(self, *, ListenerArns):
        assert ListenerArns == [LISTENER]
        return {"Listeners": [{"ListenerArn": LISTENER, "DefaultActions": self.actions}]}

    def describe_rules(self, *, ListenerArn, PageSize):
        assert (ListenerArn, PageSize) == (LISTENER, 2)
        return {"Rules": self.rules, "NextMarker": self.marker}

    def modify_listener(self, *, ListenerArn, DefaultActions):
        assert ListenerArn == LISTENER
        self.changes.append(DefaultActions)
        self.actions = DefaultActions
        self.rules[0]["Actions"] = deepcopy(DefaultActions)


def route(world, *, observe=lambda: "source"):
    return AlbListenerRoute(world, listener_arn=LISTENER, sides=SIDES, observe=observe, sync_wait_seconds=0)


def test_a_single_registered_forward_can_switch_even_during_a_backend_failure():
    world = LoadBalancer()
    assert route(world).get() == "source"
    assert route(world, observe=lambda: None).get() is None
    route(world, observe=lambda: None).set("target")
    assert route(world, observe=lambda: "target").get() == "target"
    route(world, observe=lambda: "target").set("target")
    assert len(world.changes) == 1


def test_routes_with_a_different_account_or_region_cannot_be_registered():
    world = LoadBalancer()
    for changed in (SIDES["target"].replace("000000000000", "111111111111"),
                    SIDES["target"].replace("us-east-1", "us-east-2")):
        with pytest.raises(ContractError, match="registered listener account and region"):
            AlbListenerRoute(world, listener_arn=LISTENER, sides=SIDES | {"target": changed}, observe=lambda: "source")


def test_consistent_http_responses_do_not_verify_a_rule_that_changed_during_sampling():
    world = LoadBalancer()

    def sample():
        world.marker = "another-rule"
        return "source"

    assert route(world, observe=sample).get() is None
    assert world.changes == []


@pytest.mark.parametrize("kind", ["additional-rule", "additional-page", "missing-default", "rule-action-mismatch",
                                 "weighted-standby", "sticky-forward"])
def test_unowned_rule_and_action_shapes_neither_qualify_nor_change(kind):
    world = LoadBalancer()
    if kind == "additional-rule":
        world.rules.append({"IsDefault": False, "Actions": deepcopy(world.actions)})
    elif kind == "additional-page":
        world.marker = "more"
    elif kind == "missing-default":
        world.rules = []
    elif kind == "rule-action-mismatch":
        world.rules[0]["Actions"][0]["TargetGroupArn"] = SIDES["target"]
    else:
        forward = {"TargetGroups": [{"TargetGroupArn": SIDES["source"], "Weight": 1}]}
        if kind == "weighted-standby":
            forward["TargetGroups"].append({"TargetGroupArn": SIDES["target"], "Weight": 0})
        else:
            forward["TargetGroupStickinessConfig"] = {"Enabled": True, "DurationSeconds": 60}
        world.actions = [{"Type": "forward", "ForwardConfig": forward}]
        world.rules[0]["Actions"] = deepcopy(world.actions)
    assert route(world).get() is None
    with pytest.raises(ContractError, match="listener does something else"):
        route(world).set("target")
    assert world.changes == []


@pytest.mark.parametrize("certificate_error", ["ResourceInUseException", "AccessDeniedException"])
def test_alb_fixture_cleanup_still_reconciles_other_owned_resources(monkeypatch, certificate_error):
    calls = []

    def delete_certificate(*, CertificateArn):
        calls.append(CertificateArn)
        if calls.count(CertificateArn) == 1:
            raise ClientError({"Error": {"Code": certificate_error}}, "DeleteCertificate")

    monkeypatch.setattr("aws_fixtures.time.sleep", lambda _: None)
    options = {"ec2": SimpleNamespace(delete_security_group=lambda GroupId: calls.append(GroupId)),
               "elb": None, "lam": None, "iam": None,
               "acm": SimpleNamespace(delete_certificate=delete_certificate)}
    created = {"certificate": "trial-certificate", "sg": "trial-group", "functions": [], "groups": []}
    if certificate_error == "ResourceInUseException":
        _retire_alb_fixture(created, **options)
        assert calls == ["trial-certificate", "trial-certificate", "trial-group"]
    else:
        with pytest.raises(ClientError, match="AccessDeniedException"):
            _retire_alb_fixture(created, **options)
        assert calls == ["trial-certificate", "trial-group"]
