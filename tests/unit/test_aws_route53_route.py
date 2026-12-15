"""Route 53 route decisions against a stub (no AWS)."""

import pytest

from sova.adapters.aws_route53_route import Route53Route
from sova.domain.contracts import ContractError

SIDES = {"src": "198.51.100.10", "tgt": "203.0.113.20"}


class R53:
    class exceptions:
        class InvalidChangeBatch(Exception):
            pass

    def __init__(self, configured, answered):
        self.configured, self.answered, self.batches = configured, answered, []

    def list_resource_record_sets(self, **_):
        if self.configured is None:
            return {"ResourceRecordSets": []}
        return {"ResourceRecordSets": [{"Name": "orders.example.test.", "Type": "A",
                                        "TTL": 60, "ResourceRecords": [
                                            {"Value": self.configured}]}]}

    def test_dns_answer(self, **_):
        if self.answered is None:
            return {"ResponseCode": "NXDOMAIN", "RecordData": []}
        return {"ResponseCode": "NOERROR", "RecordData": [self.answered]}

    def change_resource_record_sets(self, *, HostedZoneId, ChangeBatch):
        self.batches.append(ChangeBatch["Changes"])
        deleted = [c for c in ChangeBatch["Changes"] if c["Action"] == "DELETE"]
        if deleted and deleted[0]["ResourceRecordSet"]["ResourceRecords"][0]["Value"] != \
                self.configured:
            raise self.exceptions.InvalidChangeBatch("record changed")
        self.configured = self.answered = ChangeBatch["Changes"][-1]["ResourceRecordSet"][
            "ResourceRecords"][0]["Value"]
        return {"ChangeInfo": {"Id": "C1"}}

    def get_change(self, Id):
        return {"ChangeInfo": {"Status": "INSYNC"}}


def route(r53):
    return Route53Route(r53, zone_id="Z0123456789", name="orders.example.test", sides=SIDES)


def test_a_switch_deletes_exactly_what_was_read_and_creates_the_new_record():
    r53 = R53(SIDES["src"], SIDES["src"])
    r = route(r53)
    assert r.get() == "src"
    r.set("tgt")
    actions = [(c["Action"], c["ResourceRecordSet"]["ResourceRecords"][0]["Value"])
               for c in r53.batches[0]]
    assert actions == [("DELETE", SIDES["src"]), ("CREATE", SIDES["tgt"])]
    assert r.get() == "tgt"
    r.set("tgt")  # already there: no second change
    assert len(r53.batches) == 1


def test_configured_and_answered_must_agree():
    assert route(R53(SIDES["tgt"], SIDES["src"])).get() is None  # still propagating
    assert route(R53("192.0.2.99", "192.0.2.99")).get() is None  # neither side


def test_a_record_changed_in_between_is_refused():
    r53 = R53(SIDES["src"], SIDES["src"])
    r = route(r53)
    stale = r._record()
    r53.configured = "192.0.2.99"
    r._record = lambda: stale
    with pytest.raises(ContractError, match="changed in between"):
        r.set("tgt")


def test_an_authoritatively_empty_name_can_be_registered():
    r53 = R53(None, None)
    r = route(r53)
    r.set("src")
    assert [change["Action"] for change in r53.batches[0]] == ["CREATE"]
    assert r.get() == "src"


def test_a_pending_owned_change_never_starts_a_second_change():
    r53 = R53(SIDES["src"], SIDES["src"])
    r = route(r53)
    r.last_change = "C1"
    r53.get_change = lambda **_: {"ChangeInfo": {"Status": "PENDING"}}
    assert r.get() is None
    with pytest.raises(ContractError, match="precondition"):
        r.set("tgt")
    assert r53.batches == []


def test_a_route_with_a_longer_cache_duration_cannot_qualify_or_switch():
    r53 = R53(SIDES["src"], SIDES["src"])
    r = Route53Route(r53, zone_id="Z0123456789", name="orders.example.test", sides=SIDES, ttl=30)
    observation = r.observe()
    assert (observation["route"], observation["ttl"], observation["reason"]) == (
        None, 60, "ttl_differs_from_registration")
    with pytest.raises(ContractError, match="registered cache duration"):
        r.set("tgt")
    assert r53.batches == []


@pytest.mark.parametrize("configured,answered", [
    (SIDES["src"], SIDES["tgt"]),
    ("192.0.2.99", "192.0.2.99"),
    (None, SIDES["src"]),
    (SIDES["src"], None),
])
def test_unconfirmed_route_never_changes(configured, answered):
    r53 = R53(configured, answered)
    r = route(r53)
    assert r.get() is None
    with pytest.raises(ContractError, match="precondition"):
        r.set("tgt")
    assert r53.batches == []


@pytest.mark.parametrize("extra", [
    {"SetIdentifier": "a", "Weight": 1},
    {"HealthCheckId": "123"},
    {"AliasTarget": {"DNSName": "upstream.example.test."}},
    {"MultiValueAnswer": True},
    {"ResourceRecords": [{"Value": SIDES["src"]}, {"Value": SIDES["tgt"]}]},
])
def test_non_simple_record_neither_qualifies_nor_changes(extra):
    r53 = R53(SIDES["src"], SIDES["src"])
    r = route(r53)
    record = {**r._record(), **extra}
    r53.list_resource_record_sets = lambda **_: {"ResourceRecordSets": [record]}
    assert r.observe()["reason"] == "unsupported_record"
    assert r.get() is None
    with pytest.raises(ContractError, match="simple Route 53 A"):
        r.set("tgt")
    assert r53.batches == []


@pytest.mark.parametrize("truncated", [False, True])
def test_multiple_matching_records_never_change(truncated):
    r53 = R53(SIDES["src"], SIDES["src"])
    r = route(r53)
    record = r._record()
    second = {**record, "ResourceRecords": [{"Value": SIDES["tgt"]}]}
    page = {"ResourceRecordSets": [record, second]}
    if truncated:
        page = {"ResourceRecordSets": [record], "IsTruncated": True,
                "NextRecordName": record["Name"], "NextRecordType": "A",
                "NextRecordIdentifier": "weighted-tgt"}
    r53.list_resource_record_sets = lambda **_: page
    assert r.get() is None
    with pytest.raises(ContractError, match="Multiple Route 53"):
        r.set("tgt")
    assert r53.batches == []


@pytest.mark.parametrize("kwargs", [{"zone_id": "z!"}, {"name": "not a name"},
                                    {"sides": {"a": "1.1.1.1"}},
                                    {"sides": {"a": "1.1.1.1", "b": "1.1.1.1"}},
                                    {"sides": {"a": "1.1.1.1", "b": "::1"}}, {"ttl": 0}])
def test_unbounded_or_ambiguous_routes_are_refused(kwargs):
    args = {"zone_id": "Z0123456789", "name": "orders.example.test", "sides": SIDES, **kwargs}
    with pytest.raises(ContractError):
        Route53Route(R53(None, None), **args)
