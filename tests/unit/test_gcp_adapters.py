"""GCP adapters on recorded REST answers: the rules that do not need a cloud."""

import base64
import json

import pytest

from sova.adapters.gcp_rest import GcpApiError, GcpRest
from sova.adapters.gcp_secret_manager import GcpSecretManagerSource, crc32c
from sova.domain.contracts import ContractError


class Response:
    def __init__(self, status, body=None):
        self.status_code = status
        self.content = b"" if body is None else json.dumps(body).encode()
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class Session:
    """Answers by (method, URL prefix); records every request."""

    def __init__(self, routes):
        self.routes, self.requests = routes, []

    def request(self, method, url, json=None, params=None, timeout=None, *, allow_redirects):
        assert allow_redirects is False
        self.requests.append((method, url, json, params))
        for (m, prefix), answer in self.routes.items():
            if m == method and url.startswith(prefix):
                return answer(url, json, params) if callable(answer) else answer
        return Response(404, {"error": {"status": "NOT_FOUND", "message": "x"}})


PROJECT = "sova-test-project"


def rest(routes):
    return GcpRest(Session(routes), PROJECT)


def test_errors_carry_status_and_reason_never_the_body():
    r = rest({("GET", "https://x/"): Response(403, {"error": {
        "status": "PERMISSION_DENIED", "message": "secret value hunter2 quoted"}})})
    with pytest.raises(GcpApiError) as caught:
        r.get("https://x/a?token=abc")
    assert caught.value.status == 403 and caught.value.reason == "PERMISSION_DENIED"
    assert "hunter2" not in str(caught.value) and "token=abc" not in str(caught.value)


def test_a_redirect_cannot_replay_an_authenticated_mutation():
    url = "https://secretmanager.googleapis.com/v1/projects/sova-test-project/secrets/fixture:addVersion"
    payload = {"payload": {"data": "c3ludGhldGlj"}}
    client = rest({("POST", url): Response(307, {"location": "https://foreign.example.test/another-api"})})
    with pytest.raises(GcpApiError) as caught:
        client.post(url, payload)
    assert caught.value.status == 307
    assert client.session.requests == [("POST", url, payload, None)]
    assert "foreign.example.test" not in str(caught.value)


def test_missing_is_none_only_when_asked():
    r = rest({})
    assert r.get("https://x/y", missing_ok=True) is None
    with pytest.raises(GcpApiError):
        r.get("https://x/y")


@pytest.mark.parametrize("payload", [[], {"error": []}, "provider request body"])
def test_malformed_errors_are_still_sanitized(payload):
    client = rest({("GET", "https://x/list"): Response(502, payload)})
    with pytest.raises(GcpApiError, match=r"502 UNKNOWN$"):
        client.get("https://x/list?value=private")


def test_pages_follow_the_token_and_are_bounded():
    def page(url, body, params):
        token = (params or {}).get("pageToken")
        return Response(200, {"items": [token or "first"],
                              **({} if token == "2" else {"nextPageToken": str(int(token or 0) + 1)})})

    r = rest({("GET", "https://x/list"): page})
    assert r.pages("https://x/list", "items") == ["first", "1", "2"]
    with pytest.raises(ContractError):
        r.pages("https://x/list", "items", limit=1)


@pytest.mark.parametrize("payload", [[], {"items": "not-list"}, {"nextPageToken": 9},
                                     {"nextPageToken": "no\nlinebreak"}])
def test_malformed_pages_fail_without_partial_results(payload):
    client = rest({("GET", "https://x/list"): Response(200, payload)})
    with pytest.raises(ContractError, match="Invalid"):
        client.pages("https://x/list", "items")
    assert len(client.session.requests) == 1


def test_repeated_empty_page_token_terminates_immediately():
    client = rest({("GET", "https://x/list"): Response(200, {"nextPageToken": "repeat"})})
    with pytest.raises(ContractError, match="repeated"):
        client.pages("https://x/list", "items")
    assert len(client.session.requests) == 2


def test_a_project_id_is_required():
    with pytest.raises(ContractError):
        GcpRest(Session({}), "Not A Project")


SECRET = "https://secretmanager.googleapis.com/v1/projects/sova-test-project/secrets/"


def secret_answer(value, version="7", checksum=True):
    payload = {"data": base64.b64encode(value).decode()}
    if checksum is True:
        payload["dataCrc32c"] = str(crc32c(value))
    elif checksum is not None:
        payload["dataCrc32c"] = str(checksum)
    return Response(200, {"name": f"projects/123/secrets/db/versions/{version}",
                          "payload": payload})


def test_the_latest_version_is_read_and_checked():
    source = GcpSecretManagerSource(rest({("GET", SECRET + "db/versions/latest:access"):
                                          secret_answer(b"pw-1")}))
    assert source.current("db") == ("7", b"pw-1")


def test_a_corrupted_read_never_reaches_the_target():
    source = GcpSecretManagerSource(rest({("GET", SECRET + "db/"): secret_answer(
        b"pw-1", checksum=crc32c(b"pw-2"))}))
    with pytest.raises(ContractError, match="checksum") as caught:
        source.current("db")
    assert "pw-1" not in str(caught.value)


@pytest.mark.parametrize("override", [
    {"name": "projects/123/secrets/other/versions/7"},
    {"name": "projects/another-project/secrets/db/versions/7"},
    {"name": "projects/123/secrets/db/versions/latest"},
    {"payload": {"data": "invalid,sensitive=", "dataCrc32c": "0"}},
    {"payload": {"data": "cHctMQ==", "dataCrc32c": "sensitive"}},
])
def test_secret_response_has_exact_resource_version_and_sanitized_payload_errors(override):
    answer = secret_answer(b"pw-1").json() | override
    source = GcpSecretManagerSource(rest({("GET", SECRET + "db/versions/latest:access"): Response(200, answer)}))
    with pytest.raises(ContractError) as caught:
        source.current("db")
    assert "sensitive" not in str(caught.value) and "pw-1" not in str(caught.value)


def test_an_unreadable_source_says_so_without_the_providers_message():
    source = GcpSecretManagerSource(rest({("GET", SECRET): Response(403, {"error": {
        "status": "PERMISSION_DENIED", "message": "caller lacks access to db"}})}))
    with pytest.raises(ContractError, match="Source secret unavailable: db") as caught:
        source.current("db")
    assert "caller lacks" not in str(caught.value)


@pytest.mark.parametrize("secret_id", ["", "a/b", "x" * 256, "db?x=1"])
def test_only_secret_ids_are_accepted(secret_id):
    with pytest.raises(ContractError):
        GcpSecretManagerSource(rest({})).current(secret_id)


# -- DNS: the query, and the Cloud DNS route store ---------------------------------------

import struct  # noqa: E402

from sova.adapters import dns_query  # noqa: E402
from sova.adapters.dns_query import _encode, parse_reply, query_a  # noqa: E402
from sova.adapters.gcp_cloud_dns_route import CloudDnsRoute  # noqa: E402


def reply(query_id, name, addresses, *, flags=0x8400, rcode=0, owner=None):
    question = _encode(name) + struct.pack("!HH", 1, 1)
    answers = b""
    for address in addresses:
        answers += (b"\xc0\x0c" if owner is None else _encode(owner)) + struct.pack(
            "!HHIH", 1, 1, 60, 4) + bytes(int(p) for p in address.split("."))
    return struct.pack("!6H", query_id, flags | rcode, 1, len(addresses), 0, 0) + question + answers


def test_a_reply_gives_the_owner_names_a_records():
    assert parse_reply(reply(7, "app.example.test.", ["192.0.2.2", "192.0.2.1"]), 7,
                       "app.example.test.") == ("NOERROR", True, ["192.0.2.1", "192.0.2.2"])


def test_replies_to_other_queries_or_names_are_rejected():
    with pytest.raises(ValueError):
        parse_reply(reply(8, "app.example.test.", ["192.0.2.1"]), 7, "app.example.test.")
    with pytest.raises(ValueError):
        parse_reply(reply(7, "other.example.test.", ["192.0.2.1"]), 7, "app.example.test.")
    # A record for another owner in the answer section is not this name's address.
    assert parse_reply(reply(7, "app.example.test.", ["192.0.2.9"], owner="x.example.test."),
                       7, "app.example.test.")[2] == []


def test_a_truncated_or_refused_reply_has_no_addresses():
    assert parse_reply(reply(7, "a.example.test.", ["192.0.2.1"], flags=0x8600), 7,
                       "a.example.test.") == ("TRUNCATED", True, [])
    assert parse_reply(reply(7, "a.example.test.", [], rcode=5), 7,
                       "a.example.test.")[0] == "REFUSED"


def test_only_the_complete_address_question_and_answer_are_accepted():
    name = "a.example.test."
    raw = reply(7, name, ["192.0.2.1"])
    end = 12 + len(_encode(name))
    for malformed in (raw[:4] + b"\0\0" + raw[6:],
                      raw[:end] + b"\0\x1c" + raw[end + 2:], raw[:-1]):
        with pytest.raises(ValueError):
            parse_reply(malformed, 7, name)
    cname = raw[:end + 6] + struct.pack("!HHIH", 5, 1, 60, 2) + b"\xc0\x0c"
    assert parse_reply(cname, 7, name) == ("CNAME", True, [])


def test_unmatched_replies_cannot_extend_the_dns_deadline(monkeypatch):
    name = "a.example.test."
    peer = ("127.0.0.1", 1053)
    ticks = iter([100, 101, 102, 103])
    sent = []
    receives = []

    class DatagramSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, timeout):
            assert timeout > 0

        def connect(self, address):
            assert address == peer

        def send(self, request):
            sent.append(request)

        def recv(self, _):
            receives.append(True)
            return reply(8, name, ["192.0.2.1"])

    monkeypatch.setattr(dns_query.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(dns_query.secrets, "randbits", lambda _: 7)
    monkeypatch.setattr(dns_query.socket, "getaddrinfo", lambda *_a, **_kw: [(2, 2, 17, "", peer)])
    monkeypatch.setattr(dns_query.socket, "socket", lambda *_: DatagramSocket())
    with pytest.raises(TimeoutError, match="deadline"):
        query_a(peer[0], name, port=peer[1])
    assert len(sent) == 1 and len(receives) == 2


ZONE = "https://dns.googleapis.com/dns/v1/projects/sova-test-project/managedZones/z1"
SIDES = {"src": "192.0.2.10", "tgt": "192.0.2.20"}


class DnsWorld:
    def __init__(self, record="192.0.2.10", answers=None):
        self.record = record
        self.answers = answers or {}
        self.changes = []

    def routes(self):
        def rrset(url, body, params):
            if self.record is None:
                return Response(404, {"error": {"status": "NOT_FOUND"}})
            return Response(200, {"name": "app.example.test.", "type": "A", "ttl": 60,
                                  "rrdatas": [self.record], "kind": "dns#resourceRecordSet"})

        def change(url, body, params):
            deleted = (body.get("deletions") or [{}])[0].get("rrdatas")
            if self.record is not None and deleted != [self.record]:
                return Response(412, {"error": {"status": "FAILED_PRECONDITION"}})
            self.changes.append(body)
            self.record = body["additions"][0]["rrdatas"][0]
            return Response(200, {"id": str(len(self.changes)), "status": "pending"})

        return {("GET", ZONE + "/rrsets/"): rrset, ("POST", ZONE + "/changes"): change,
                ("GET", ZONE + "/changes/"): Response(200, {"status": "done"}),
                ("GET", ZONE): Response(200, {"dnsName": "example.test.", "nameServers": [
                    "ns-1.example.net.", "ns-2.example.net."]})}

    def resolver(self, server, name):
        default = ("NOERROR", True, [self.record]) if self.record else ("NXDOMAIN", True, [])
        return self.answers.get(server, default)


def dns_route(world):
    return CloudDnsRoute(rest(world.routes()), zone="z1", name="app.example.test", sides=SIDES,
                         resolver=world.resolver, sync_wait_seconds=1)


def test_a_side_only_when_record_and_every_server_agree():
    world = DnsWorld()
    route = dns_route(world)
    assert route.get() == "src"
    world.answers = {"ns-2.example.net.": ("NOERROR", True, ["192.0.2.99"])}
    assert route.get() is None  # one server still answers something else
    world.answers = {"ns-1.example.net.": ("SERVFAIL", False, [])}
    assert route.get() is None


def test_set_swaps_atomically_and_refuses_a_record_changed_in_between():
    world = DnsWorld()
    route = dns_route(world)
    route.set("tgt")
    assert world.changes[-1]["deletions"][0]["rrdatas"] == ["192.0.2.10"]
    assert route.get() == "tgt"
    route.set("tgt")  # already there: no change
    assert len(world.changes) == 1

    class Racing(DnsWorld):
        def resolver(self, server, name):
            return "NOERROR", True, [SIDES["src"]]

        def routes(self):
            routes = super().routes()
            read = routes[("GET", ZONE + "/rrsets/")]

            def stale(url, body, params):
                answer = read(url, body, params)
                self.record = "192.0.2.77"  # someone else edits right after our read
                return answer

            routes[("GET", ZONE + "/rrsets/")] = stale
            return routes

    with pytest.raises(ContractError, match="changed in between"):
        dns_route(Racing()).set("tgt")


def test_cloud_dns_can_register_an_authoritatively_empty_name():
    world = DnsWorld(None)
    route = dns_route(world)
    route.set("src")
    assert set(world.changes[0]) == {"additions"}
    assert route.get() == "src"


def test_cloud_dns_cannot_switch_and_shorten_the_cache_duration_together():
    world = DnsWorld()
    route = CloudDnsRoute(rest(world.routes()), zone="z1", name="app.example.test", sides=SIDES,
                          resolver=world.resolver, ttl=30)
    observation = route.observe()
    assert (observation["route"], observation["ttl"], observation["reason"]) == (
        None, 60, "ttl_differs_from_registration")
    with pytest.raises(ContractError, match="registered cache duration"):
        route.set("tgt")
    assert world.changes == []


@pytest.mark.parametrize("record,answer", [
    (SIDES["src"], ("NOERROR", True, [SIDES["tgt"]])),
    (SIDES["src"], ("SERVFAIL", False, [])),
    (None, ("NXDOMAIN", False, [])),
    (None, ("NOERROR", True, [SIDES["src"]])),
    ("192.0.2.99", ("NOERROR", True, ["192.0.2.99"])),
])
def test_cloud_dns_never_replaces_an_unconfirmed_route(record, answer):
    world = DnsWorld(record, {"ns-2.example.net.": answer})
    route = dns_route(world)
    assert route.get() is None
    with pytest.raises(ContractError, match="precondition"):
        route.set("tgt")
    assert world.changes == []


@pytest.mark.parametrize("extra", [
    {"routingPolicy": {"wrr": {"items": []}}},
    {"routingPolicy": {"geo": {"items": []}}},
    {"rrdatas": [SIDES["src"], SIDES["tgt"]]},
    {"name": "other.example.test."},
])
def test_unsupported_cloud_dns_record_is_neither_a_qualified_route_nor_replaced(extra):
    class Unsupported(DnsWorld):
        def routes(self):
            return {**super().routes(), ("GET", ZONE + "/rrsets/"): Response(200, {
                "name": "app.example.test.", "type": "A", "ttl": 60,
                "rrdatas": [self.record], **extra})}

    world = Unsupported()
    route = dns_route(world)
    assert route.observe()["reason"] == "unsupported_record"
    with pytest.raises(ContractError, match="simple Cloud DNS A"):
        route.set("tgt")
    assert world.changes == []


# -- Application load balancer URL map -----------------------------------------------------

from sova.adapters.gcp_url_map_route import API as COMPUTE_API, UrlMapRoute  # noqa: E402


MAP_SCOPE = f"{COMPUTE_API}/projects/{PROJECT}/global"
MAP = MAP_SCOPE + "/urlMaps/orders-map"
MAP_OPERATION = MAP_SCOPE + "/operations/operation-orders"
MAP_BACKENDS = {side: MAP_SCOPE + "/backendServices/" + side for side in ("source", "target")}


class MapWorld:
    def __init__(self, update=None, operation=None):
        self.map = {"name": "orders-map", "selfLink": MAP, "defaultService": MAP_BACKENDS["source"],
                    "fingerprint": "revision-1", **(update or {})}
        self.operation = {"name": "operation-orders", "selfLink": MAP_OPERATION, "targetLink": MAP,
                          "status": "DONE", **(operation or {})}

        def read(*_):
            return Response(200, self.map)

        def switch(url, body, params):
            assert body["fingerprint"] == self.map["fingerprint"]
            self.map.update(defaultService=body["defaultService"], fingerprint="revision-2")
            return Response(200, self.operation)

        self.transport = rest({("GET", MAP): read, ("PATCH", MAP): switch,
                               ("GET", MAP_OPERATION): Response(200, self.operation | {"status": "DONE"})})

    def route(self):
        return UrlMapRoute(self.transport, url_map="orders-map", sides={"source": "source", "target": "target"},
                           observe=lambda: next(side for side, url in MAP_BACKENDS.items()
                                                if url == self.map["defaultService"]), sync_wait_seconds=0)


def test_registered_url_map_switch_polls_its_own_operation(monkeypatch):
    monkeypatch.setattr("sova.adapters.gcp_url_map_route.time.sleep", lambda _: None)
    legacy_link = MAP_OPERATION.replace("https://compute.googleapis.com", "https://www.googleapis.com")
    world = MapWorld(operation={"status": "RUNNING", "selfLink": legacy_link})
    route = world.route()
    assert route.get() == "source"
    route.set("target")
    assert route.get() == "target"
    assert [url for method, url, _, _ in world.transport.session.requests if method == "GET"] == [
        MAP, MAP, MAP, MAP_OPERATION, MAP, MAP]


def test_consistent_http_responses_do_not_verify_a_url_map_that_changed_during_sampling():
    world = MapWorld()

    def sample():
        world.map["fingerprint"] = "revision-2"
        return "source"

    route = world.route()
    route.observe_one = sample
    assert route.get() is None
    assert all(method == "GET" for method, *_ in world.transport.session.requests)


@pytest.mark.parametrize("update", [
    {"fingerprint": None},
    {"defaultService": MAP_BACKENDS["source"].replace(PROJECT, "other-project")},
    {"defaultService": MAP_BACKENDS["source"].replace("/global/", "/regions/us-central1/")},
    {"defaultService": MAP_SCOPE + "/backendBuckets/source"},
    {"defaultUrlRedirect": {"httpsRedirect": True}},
    {"defaultCustomErrorResponsePolicy": {"errorResponseRules": [{"matchResponseCodes": ["4xx"]}]}},
    {"headerAction": {"requestHeadersToRemove": ["x-forwarded-for"]}},
    {"selfLink": MAP.replace(PROJECT, "other-project")},
])
def test_unregistered_url_map_never_changes(update):
    world = MapWorld(update=update)
    with pytest.raises(ContractError, match="URL map"):
        world.route().set("target")
    assert all(method == "GET" for method, *_ in world.transport.session.requests)


@pytest.mark.parametrize("operation", [
    {"selfLink": MAP_OPERATION.replace(PROJECT, "other-project"), "status": "RUNNING"},
    {"targetLink": MAP.replace("orders-map", "other-map"), "status": "RUNNING"},
    {"status": "UNKNOWN"},
])
def test_unconfirmed_url_map_change_does_not_follow_an_unregistered_operation(operation):
    world = MapWorld(operation=operation)
    with pytest.raises(ContractError, match="URL map"):
        world.route().set("target")
    assert [url for _, url, _, _ in world.transport.session.requests] == [MAP, MAP]


# -- Identity Platform directory ------------------------------------------------------------

from sova.adapters.gcp_identity_platform_directory import IdentityPlatformDirectory  # noqa: E402
from sova.adapters.keycloak_identity import AccountBoundExceeded  # noqa: E402

ACCOUNTS = "https://identitytoolkit.googleapis.com/v1/projects/sova-test-project"


def users_page(users, token=None):
    return Response(200, {"users": users, **({"nextPageToken": token} if token else {})})


def test_accounts_drop_hashes_and_keep_uid_groups_and_federation():
    users = [
        {"localId": "uid-a", "email": "Alice@Example.test", "emailVerified": True,
         "displayName": "Alice Tester", "passwordHash": "c2VjcmV0", "salt": "c2FsdA==",
         "customAttributes": json.dumps({"groups": ["finance"]}),
         "providerUserInfo": [{"providerId": "password"}]},
        {"localId": "uid-g", "email": "gina@example.test", "disabled": True,
         "providerUserInfo": [{"providerId": "google.com"}]},
    ]
    session = Session({("GET", ACCOUNTS + "/tenants/sova-test-x1-abcde/accounts:batchGet"):
                       users_page(users)})
    found = IdentityPlatformDirectory(GcpRest(session, "sova-test-project"),
                                      tenant="sova-test-x1-abcde").accounts(10)
    assert found[0] == {"subject": "uid-a", "username": "alice@example.test",
                        "email": "alice@example.test", "firstName": "Alice",
                        "lastName": "Tester", "enabled": True, "emailVerified": True,
                        "groups": ["/finance"], "federated": False}
    assert found[1]["federated"] is True and found[1]["enabled"] is False
    assert "c2VjcmV0" not in json.dumps(found) and users[0]["passwordHash"] is None


def test_accounts_follow_pages_and_respect_the_bound():
    def page(url, body, params):
        if params.get("nextPageToken") == "2":
            return users_page([{"localId": "u2", "email": "b@example.test"}])
        return users_page([{"localId": "u1", "email": "a@example.test"}], token="2")

    directory = IdentityPlatformDirectory(GcpRest(Session(
        {("GET", ACCOUNTS + "/accounts:batchGet"): page}), "sova-test-project"))
    assert [a["subject"] for a in directory.accounts(10)] == ["u1", "u2"]
    with pytest.raises(AccountBoundExceeded):
        directory.accounts(1)
    assert directory.issuer == "https://securetoken.google.com/sova-test-project"


def test_a_malformed_groups_claim_is_an_error_not_no_groups():
    directory = IdentityPlatformDirectory(GcpRest(Session({("GET", ACCOUNTS): users_page([
        {"localId": "u1", "email": "a@example.test",
         "customAttributes": json.dumps({"groups": "finance"})}])}), "sova-test-project"))
    with pytest.raises(ContractError, match="groups"):
        directory.accounts(10)


# -- Cloud Run compute -----------------------------------------------------------------------

from datetime import UTC, datetime, timedelta  # noqa: E402

from sova.adapters.gcp_cloud_run_compute import CloudRunServiceCompute  # noqa: E402
from sova.domain.contracts import EffectCommand, EffectStatus, ResourceScope  # noqa: E402

RUN_URL = ("https://run.googleapis.com/v2/projects/sova-test-project/locations/"
           "asia-northeast3/services/orders")
RUN_NAME = RUN_URL.split("/v2/", 1)[1]
RUN_UID = "26c4428a-d79c-41c0-9e89-ff9bbbed3274"


def compute_command(adapter):
    return EffectCommand(
        ResourceScope("tenant-a", "orders", "gcp-source", "unit-a"), "operation-a",
        "stop", adapter.adapter_id, "stop_source_compute", "operation-a:stop", "d" * 64,
        "revision-1", 1, datetime.now(UTC) + timedelta(minutes=5), json.dumps({}))


class RunService:
    def __init__(self):
        self.state = {"name": RUN_NAME, "uid": RUN_UID, "generation": "3", "observedGeneration": "3",
                      "scaling": {"minInstanceCount": 1}, "etag": "e3",
                      "terminalCondition": {"state": "CONDITION_SUCCEEDED"},
                      "uri": "https://orders-x.a.run.app", "urls": ["https://orders-x.a.run.app"]}
        self.patches = []

    def routes(self):
        def patch(url, body, params):
            if body.get("etag") != self.state["etag"]:
                return Response(409, {"error": {"status": "ABORTED"}})
            self.patches.append((body, params))
            generation = str(int(self.state["generation"]) + 1)
            self.state.update(scaling=body["scaling"], generation=generation,
                              observedGeneration=generation, etag="e" + generation)
            return Response(200, {"name": "operations/1"})

        return {("GET", RUN_URL): lambda u, b, p: Response(200, dict(self.state)),
                ("PATCH", RUN_URL): patch}


def test_stopping_means_manual_scaling_to_zero_read_back_from_cloud_run():
    service = RunService()
    adapter = CloudRunServiceCompute("run-src", rest=rest(service.routes()),
                                     region="asia-northeast3", service="orders", service_uid=RUN_UID,
                                     stop_wait_seconds=1)
    assert adapter.readback(compute_command(adapter), datetime.now(UTC)).status == \
        EffectStatus.UNKNOWN
    adapter.apply(compute_command(adapter))
    body, params = service.patches[0]
    assert body["scaling"] == {"scalingMode": "MANUAL", "manualInstanceCount": 0}
    assert body["etag"] == "e3" and params == {"updateMask": "scaling"}
    assert adapter.readback(compute_command(adapter), datetime.now(UTC)).status == \
        EffectStatus.APPLIED
    adapter.apply(compute_command(adapter))  # idempotent: no second change
    assert len(service.patches) == 1
    assert adapter.endpoints() == ["https://orders-x.a.run.app"]


def test_a_change_not_yet_reconciled_or_failed_is_not_stopped():
    service = RunService()
    service.state.update(scaling={"scalingMode": "MANUAL", "manualInstanceCount": 0})
    adapter = CloudRunServiceCompute("run-src", rest=rest(service.routes()),
                                     region="asia-northeast3", service="orders", service_uid=RUN_UID)
    for change in ({"observedGeneration": "2"}, {"reconciling": True},
                   {"terminalCondition": {"state": "CONDITION_FAILED"}},
                   {"generation": None, "observedGeneration": None},
                   {"reconciling": "false"},
                   {"scaling": {"scalingMode": "MANUAL"}},
                   {"scaling": {"scalingMode": "MANUAL", "manualInstanceCount": False}}):
        saved = dict(service.state)
        service.state.update(change)
        assert adapter.observe()[0] is False, change
        service.state = saved
    assert adapter.observe()[0] is True


@pytest.mark.parametrize("routing", [
    {"traffic": [{"tag": "old-revision"}]},
    {"trafficStatuses": [{"tag": "retained-revision"}]},
    {"trafficStatuses": [None]},
])
def test_cloud_run_tagged_or_unknown_routes_block_stop(routing):
    service = RunService()
    service.state.update(routing)
    adapter = CloudRunServiceCompute("run-src", rest=rest(service.routes()),
                                     region="asia-northeast3", service="orders", service_uid=RUN_UID)
    with pytest.raises(ContractError, match="tagged Cloud Run routes"):
        adapter.apply(compute_command(adapter))
    assert service.patches == []
    service.state.update(scaling={"scalingMode": "MANUAL", "manualInstanceCount": 0})
    assert adapter.readback(compute_command(adapter), datetime.now(UTC)).status == EffectStatus.UNKNOWN


def test_cloud_run_never_patches_without_an_etag():
    service = RunService()
    del service.state["etag"]
    adapter = CloudRunServiceCompute("run-src", rest=rest(service.routes()),
                                     region="asia-northeast3", service="orders", service_uid=RUN_UID)
    with pytest.raises(ContractError, match="ETag"):
        adapter.apply(compute_command(adapter))
    assert service.patches == []


@pytest.mark.parametrize("change", [
    {"uid": None}, {"uid": "a-recreated-service"}, {"name": "orders"},
    {"name": RUN_NAME.replace("asia-northeast3", "asia-east1")},
    {"name": RUN_NAME.replace("sova-test-project", "123456789012")},
    {"multiRegionSettings": {"regions": ["asia-northeast3", "asia-east1"]}},
])
def test_cloud_run_unconfirmed_scope_prevents_writes_and_readback(change):
    service = RunService()
    service.state.update(change)
    adapter = CloudRunServiceCompute("run-src", rest=rest(service.routes()),
                                     region="asia-northeast3", service="orders", service_uid=RUN_UID)
    with pytest.raises(ContractError, match="identity unconfirmed|single-region"):
        adapter.apply(compute_command(adapter))
    assert service.patches == []
    service.state.update(scaling={"scalingMode": "MANUAL", "manualInstanceCount": 0})
    with pytest.raises(ContractError, match="identity unconfirmed|single-region"):
        adapter.readback(compute_command(adapter), datetime.now(UTC))


def test_cloud_run_accepts_only_the_registered_project_number_alias():
    service = RunService()
    service.state["name"] = RUN_NAME.replace("sova-test-project", "123456789012")
    adapter = CloudRunServiceCompute("run-src", rest=rest(service.routes()),
                                     region="asia-northeast3", service="orders", service_uid=RUN_UID,
                                     project_number="123456789012")
    adapter.apply(compute_command(adapter))
    assert adapter.readback(compute_command(adapter), datetime.now(UTC)).status == EffectStatus.APPLIED
    service.state["name"] = RUN_NAME.replace("sova-test-project", "123456789013")
    with pytest.raises(ContractError, match="identity unconfirmed"):
        adapter.readback(compute_command(adapter), datetime.now(UTC))


# -- Audit log collector ------------------------------------------------------------------------

from sova.adapters.gcp_audit_log_collector import API, GcpAuditLogCollector, classify, parse_time  # noqa: E402
from sova.domain.change_impact import ChangeKind, FeedWatermark  # noqa: E402


class Feed:
    def __init__(self):
        self.records, self.advances = [], []

    def record(self, change, *, collector_id):
        self.records.append(change)

    def advance(self, environment, *, collector_id, observed_through):
        self.advances.append((environment, observed_through))


def audit_entry(resource, timestamp, method, *, insert_id="record", **payload):
    return {"logName": f"projects/{PROJECT}/logs/cloudaudit.googleapis.com%2Factivity",
            "insertId": insert_id, "timestamp": timestamp,
            "protoPayload": {"resourceName": resource, "methodName": method, **payload}}


def test_methods_are_classified_never_dropped():
    assert classify("storage.setIamPermissions") == ChangeKind.POLICY
    assert classify("google.iam.v1.IAMPolicy.SetIamPolicy") == ChangeKind.POLICY
    assert classify("cloudsql.instances.restoreBackup") == ChangeKind.RESOURCE
    assert classify("cloudsql.instances.update") == ChangeKind.UNCLASSIFIED
    assert classify("v1.compute.instances.insert") == ChangeKind.RESOURCE
    assert classify("v1.compute.instances.delete") == ChangeKind.RESOURCE
    assert classify("v1.compute.disks.resize") == ChangeKind.RESOURCE
    assert classify("v1.compute.instances.update") == ChangeKind.UNCLASSIFIED
    assert classify("v1.compute.instances.deleteAccessConfig") == ChangeKind.UNCLASSIFIED
    assert classify(None) == ChangeKind.UNCLASSIFIED


def test_nanosecond_timestamps_are_read():
    assert parse_time("2026-11-15T07:00:01.123456789Z") == datetime(
        2026, 11, 15, 7, 0, 1, 123456, tzinfo=UTC)
    with pytest.raises(ContractError):
        parse_time("yesterday")
    with pytest.raises(ContractError):
        parse_time("2026-11-15T07:00:01+00:61")


def test_successful_calls_are_observed_once_without_certifying_coverage():
    now = datetime(2026, 11, 15, 8, 0, tzinfo=UTC)
    entries = [
        audit_entry("projects/_/buckets/orders", "2026-11-15T07:58:00.5Z", "storage.setIamPermissions", insert_id="a1"),
        audit_entry("projects/_/buckets/orders", "2026-11-15T07:58:30Z", "storage.buckets.update",
                    insert_id="a2", status={"code": 7}),
    ]
    bodies = []

    def entries_list(url, body, params):
        bodies.append(dict(body))
        return Response(200, {"entries": entries})

    feed = Feed()
    collector = GcpAuditLogCollector(
        feed, rest=rest({("POST", "https://logging.googleapis.com/v2/entries:list"):
                         entries_list}), clock=lambda: now, tenant_id="tenant-a",
        application_id="orders", collector_id="gcp-audit",
        resources={"projects/_/buckets/orders": ("gcp-source", "bucket-orders")})
    assert [c.kind for c in collector.poll()] == [ChangeKind.POLICY]
    assert collector.poll() == ()  # read again, recorded once
    assert len(feed.records) == 1 and feed.records[0].subject == "bucket-orders"
    assert feed.advances == []  # delivery delay is not a completeness guarantee
    assert 'protoPayload.resourceName:"projects/_/buckets/orders"' in bodies[0]["filter"]
    assert "cloudaudit.googleapis.com%2Factivity" in bodies[0]["filter"]


def test_entries_below_a_registered_resource_count_for_it_and_look_alikes_do_not():
    now = datetime(2026, 11, 15, 8, 0, tzinfo=UTC)
    secret = "projects/123/secrets/orders-db"
    entries = [
        audit_entry(secret + "/versions/2", "2026-11-15T07:58:00Z",
                    "google.cloud.secretmanager.v1.SecretManagerService.AddSecretVersion", insert_id="v1"),
        audit_entry(secret + "-old", "2026-11-15T07:58:01Z",
                    "google.cloud.secretmanager.v1.SecretManagerService.DeleteSecret", insert_id="x1"),
    ]
    feed = Feed()
    collector = GcpAuditLogCollector(
        feed, rest=rest({("POST", "https://logging.googleapis.com/v2/entries:list"):
                         Response(200, {"entries": entries})}), clock=lambda: now,
        tenant_id="tenant-a", application_id="orders", collector_id="gcp-audit",
        resources={secret: ("gcp-source", "secret-orders-db")})
    recorded = collector.poll()
    assert [(c.subject, c.kind) for c in recorded] == [("secret-orders-db", ChangeKind.RESOURCE)]


def test_empty_pages_are_followed_and_a_repeated_cursor_records_nothing():
    received = []
    now = datetime(2026, 11, 15, 8, 0, tzinfo=UTC)
    resource = "projects/_/buckets/orders"
    event = audit_entry(resource, "2026-11-15T07:58:01Z", "storage.buckets.update")

    def fetch(_url, body, _params):
        received.append(body.get("pageToken"))
        return Response(200, {"nextPageToken": "cursor", "entries": [event] if body.get("pageToken") else []})

    feed = Feed()
    collector = GcpAuditLogCollector(feed, rest=rest({("POST", API): fetch}), clock=lambda: now,
                                     tenant_id="tenant-a", application_id="orders", collector_id="gcp-audit",
                                     resources={resource: ("gcp-source", "orders")})
    with pytest.raises(ContractError, match="cursor could not advance"):
        collector.poll()
    assert received == [None, "cursor"] and feed.records == []


def test_audit_events_with_same_identifier_at_distinct_nanoseconds_keep_distinct_bindings():
    now = datetime(2026, 11, 15, 8, 0, tzinfo=UTC)
    resource = "projects/_/buckets/orders"
    first = audit_entry(resource, "2026-11-15T07:58:00.123456700Z", "storage.setIamPermissions")
    same_in_another_zone = audit_entry(resource, "2026-11-15T16:58:00.1234567+09:00", "storage.setIamPermissions")
    second = audit_entry(resource, "2026-11-15T07:58:00.123456701Z", "storage.buckets.update")
    feed = Feed()
    collector = GcpAuditLogCollector(feed, rest=rest({("POST", API): Response(200, {"entries": [
        first, same_in_another_zone, second,
        {**first, "logName": "projects/other/logs/cloudaudit.googleapis.com%2Factivity"},
    ]})}), clock=lambda: now, tenant_id="tenant-a", application_id="orders", collector_id="gcp-audit",
        resources={resource: ("gcp-source", "orders")})
    observed = collector.poll()
    assert [event.kind for event in observed] == [ChangeKind.POLICY, ChangeKind.RESOURCE]
    assert observed[0].event_id != observed[1].event_id and collector.poll() == ()
    assert feed.advances == []


def test_late_audit_event_is_read_even_when_another_source_has_a_watermark():
    now = datetime(2026, 11, 15, 8, 0, tzinfo=UTC)
    resource = "projects/_/buckets/orders"
    late = audit_entry(resource, "2026-11-15T07:10:00Z", "storage.buckets.update")

    class FeedWithBarrier(Feed):
        def watermarks(self, _):
            return (FeedWatermark("gcp-source", now - timedelta(minutes=5)),)

    feed = FeedWithBarrier()
    collector = GcpAuditLogCollector(feed, rest=rest({("POST", API): Response(200, {"entries": [late]})}),
                                     clock=lambda: now, tenant_id="tenant-a", application_id="orders",
                                     collector_id="gcp-audit", resources={resource: ("gcp-source", "orders")})
    assert [event.kind for event in collector.poll()] == [ChangeKind.RESOURCE]
    assert feed.advances == []


# -- the transport probe judges this session's channel -----------------------------------

from sova.adapters.postgres_handoff_probes import PostgresHandoffProbes  # noqa: E402


class _Conn:
    def __init__(self, row, params):
        self.row, self.info = row, type("Info", (), {"get_parameters": lambda _: params})()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query):
        assert "pg_stat_ssl" in query and "pg_backend_pid()" in query
        return type("Cursor", (), {"fetchone": lambda _: self.row})()


@pytest.mark.parametrize("row, params, passed", [
    ((True, "TLSv1.3"), {"sslmode": "verify-full"}, True),
    ((True, "TLSv1.3"), {"sslmode": "require"}, False),  # encrypted, nothing verified
    ((True, "TLSv1.3"), {"sslmode": "verify-ca"}, False),  # no host-name check
    ((False, None), {"sslmode": "verify-full"}, False),
    ((False, None), {}, False),  # a TLS-enabled server, this session in plaintext
])
def test_transport_is_judged_per_session_not_per_server(row, params, passed):
    probes = PostgresHandoffProbes(
        connect_as=lambda db, role: None, admin_connect=lambda db: _Conn(row, params), source_db="s",
        target_db="t", app_role="app", tables=(("orders", "id"),), probe_insert="")
    verdict, observation = probes.transport_encrypted("target")
    assert verdict is passed and observation["encrypted"] is row[0]
