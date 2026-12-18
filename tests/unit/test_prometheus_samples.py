import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import hashlib
import json
import ssl

import httpx
import pytest
from qualification_postgres import certificates

from sova.domain.contracts import ContractError, ResourceScope
from sova.service.prometheus_samples import (
    ATTACHMENT_ALERT, ATTACHMENT_ROUTE, _TIME_LABEL, _alert_history_selector, _alerts_clear_over_window,
    _context, _counter_history, _observe, _query, _queue_values, _series,
    read_prometheus_samples,
    sampled_health_labels,
)


NOW = datetime(2026, 12, 7, tzinfo=UTC)
SCOPE = ResourceScope("tenant", "application", "source", "gateway")
REVISION = "a" * 64
LABELS = sampled_health_labels(SCOPE, REVISION)


def vector(*rows):
    return {"status": "success", "data": {"resultType": "vector", "result": list(rows)}}


def sample(status="200", count="1"):
    return {"metric": LABELS | {"__name__": "sova_sampled_http_calls_total",
                                "http_response_status_code": status}, "value": [NOW.timestamp(), count]}


def observed_vector(*rows, when=NOW):
    timestamps = []
    for row in rows:
        metric = dict(row["metric"])
        metric[_TIME_LABEL] = metric.pop("__name__")
        timestamps.append({"metric": metric, "value": [row["value"][0], str(when.timestamp())]})
    return vector(*rows, *timestamps)


def test_order_queue_cannot_project_old_mixed_or_duplicated_scrapes():
    labels = {"job": "sova-order-intake", "sova_tenant_id": "tenant", "sova_application_id": "orders",
              "sova_environment_id": "vm", "sova_order_run_id": "order-run"}
    observed = NOW - timedelta(seconds=3)
    metrics = {"sova_order_intake_" + name: value for name, value in {
        "accepted_orders": "2", "review_orders": "0", "confirmed_orders": "1", "oldest_accepted_seconds": "4.25",
        "observed_timestamp_seconds": str(observed.timestamp()),
    }.items()} | {"up": "1", "scrape_duration_seconds": "0.25"}
    rows = [{"metric": labels | {"__name__": name, "instance": "local"}, "value": [NOW.timestamp(), value]}
            for name, value in metrics.items()]
    scrape_start = observed - timedelta(milliseconds=200)
    result, sample_time, expiry = _queue_values(observed_vector(*rows, when=scrape_start), labels, NOW, 5)
    assert (result["accepted_orders"], result["oldest_accepted_seconds"], sample_time, expiry) == (
        2, 4.25, observed, NOW + timedelta(seconds=2))
    wrong = rows[-1] | {"metric": rows[-1]["metric"] | {"sova_order_run_id": "foreign"}}
    second = rows[-1] | {"metric": rows[-1]["metric"] | {"instance": "another"}}
    mixed = observed_vector(*rows, when=observed)
    mixed["data"]["result"][-1]["value"][1] = str((observed + timedelta(seconds=1)).timestamp())
    for invalid in (vector(*rows), observed_vector(*rows, rows[-1]), observed_vector(*rows[:-1], wrong),
                    observed_vector(*rows[:-1], second), observed_vector(*rows[:-1], when=observed),
                    observed_vector(*rows, when=NOW - timedelta(seconds=15)), mixed):
        with pytest.raises(ContractError):
            _queue_values(invalid, labels, NOW, 5)
    with pytest.raises(ContractError, match="sample is later than its scrape"):
        _queue_values(observed_vector(*rows, when=observed - timedelta(milliseconds=300)), labels, NOW, 5)


def test_prometheus_query_is_fixed_scope_and_projects_only_counts():
    query = _query(LABELS)
    assert query.count('sova_tenant_id="tenant"') == 24
    assert query.count('http_route="/health"') == 18
    assert query.count(f'http_route="{ATTACHMENT_ROUTE}"') == 6
    assert "time() - timestamp" in query and query.count(_TIME_LABEL) == 4
    assert _series(vector(sample(), sample("502")), LABELS, NOW.timestamp()) == [
        {"http_status": 200, "sampled_count": 1}, {"http_status": 502, "sampled_count": 1},
    ]
    assert _series(vector(), LABELS, NOW.timestamp()) == []


def test_counter_matrix_spans_the_baseline_and_preserves_midwindow_resets():
    moment = NOW.timestamp()
    row = {"metric": sample()["metric"], "values": [
        [moment - 3, "200"], [moment - 1, "4"], [moment, "210"],
    ]}

    def matrix(*series):
        return {"status": "success", "data": {"resultType": "matrix", "result": list(series)}}

    assert _counter_history(matrix(row), LABELS, moment - 2, moment) == ([
        {"http_status": 200, "sampled_counts": [200, 4, 210]},
    ], 2000)
    for bad in (
        matrix(row, row), matrix(row | {"metric": row["metric"] | {"sova_environment_id": "foreign"}}),
        matrix(row | {"values": row["values"][1:]}), matrix(row | {"values": row["values"][::-1]}),
        matrix(row | {"values": [[moment - 48, "4"], [moment, "210"]]}),
    ):
        with pytest.raises(ContractError):
            _counter_history(bad, LABELS, moment - 2, moment)


def test_alert_history_requires_current_evaluation_and_rejects_a_cleared_scoped_alert():
    moment = NOW.timestamp()
    evaluator = {"metric": LABELS | {"__name__": "sova_health_alert_evaluation"},
                 "values": [[moment - 3, "1"], [moment - 1, "1"], [moment, "1"]]}
    fired = {"metric": LABELS | {"__name__": "ALERTS", "alertname": "SovaSampledHealthErrors", "alertstate": "firing"},
             "values": [[moment - 1, "1"]]}

    def clear(*rows):
        matrix = {"status": "success", "data": {"resultType": "matrix", "result": list(rows)}}
        return _alerts_clear_over_window(matrix, LABELS, moment - 2, moment)

    assert "ALERTS" in _alert_history_selector(LABELS, 18) and _alert_history_selector(LABELS, 18).endswith("[18s]")
    assert clear(evaluator) == (True, 2000)
    assert clear(evaluator, fired) == (False, 2000)
    assert clear(evaluator, fired | {"values": [[moment - 2, "1"]]}) == (False, 2000)
    assert clear(evaluator, fired | {"values": [[moment - 4, "1"], [moment - 3, "0"]]}) == (True, 2000)
    assert clear(evaluator, fired | {"values": [[moment - 17, "1"]]}) == (True, 2000)
    assert clear(evaluator | {"values": [[moment - 3, "1"], [moment - 1, "0"], [moment, "1"]]}) == (False, 2000)
    assert clear(evaluator | {"values": [[moment - 1, "1"], [moment, "1"]]}) == (False, None)
    assert clear(fired) == (False, None)
    with pytest.raises(ContractError, match="ambiguous"):
        clear(evaluator, evaluator)


def test_health_alerts_cannot_be_reported_without_a_valid_evaluator_or_across_scope():
    evaluator = {"metric": LABELS | {"__name__": "sova_health_alert_evaluation"}, "value": [NOW.timestamp(), "1"]}
    firing = {"metric": LABELS | {"__name__": "ALERTS", "alertname": "SovaSampledHealthErrors", "alertstate": "firing"},
              "value": [NOW.timestamp(), "1"]}
    assert _observe(observed_vector(sample(), firing), LABELS, NOW.timestamp())[1] == {"evaluation": "unverified", "active": []}
    assert _observe(observed_vector(sample(), evaluator, firing), LABELS, NOW.timestamp())[1] == {
        "evaluation": "observed", "active": [{"name": "SovaSampledHealthErrors", "state": "firing"}],
    }
    assert _observe(observed_vector(evaluator), LABELS, NOW.timestamp())[1] == {"evaluation": "observed", "active": []}
    with pytest.raises(ContractError, match="scope"):
        _observe(observed_vector(evaluator, firing | {"metric": firing["metric"] | {"sova_resource_id": "foreign"}}),
                 LABELS, NOW.timestamp())


def test_attachment_alert_requires_exact_route_deployment_and_current_evaluation():
    evaluator = {"metric": LABELS | {"__name__": "sova_health_alert_evaluation"}, "value": [NOW.timestamp(), "1"]}
    firing = {"metric": LABELS | {"__name__": "ALERTS", "alertname": ATTACHMENT_ALERT, "alertstate": "firing",
                                 "http_route": ATTACHMENT_ROUTE}, "value": [NOW.timestamp(), "1"]}
    points, alerts, expiry = _observe(observed_vector(sample(), evaluator, firing), LABELS, NOW.timestamp())
    assert points == [{"http_status": 200, "sampled_count": 1}]
    assert alerts == {"evaluation": "observed", "active": [{"name": ATTACHMENT_ALERT, "state": "firing"}]}
    assert expiry == NOW + timedelta(seconds=15)
    assert _observe(observed_vector(firing), LABELS, NOW.timestamp())[1] == {"evaluation": "unverified", "active": []}
    for mismatch in ({"http_route": "/health"}, {"sova_deployment_digest": "b" * 64}):
        bad = firing | {"metric": firing["metric"] | mismatch}
        with pytest.raises(ContractError, match="scope"):
            _observe(observed_vector(evaluator, bad), LABELS, NOW.timestamp())


def test_observation_time_must_be_bound_to_the_value_and_inside_its_window():
    with pytest.raises(ContractError, match="sample times differ"):
        _observe(vector(sample()), LABELS, NOW.timestamp())
    changed = observed_vector(sample())
    changed["data"]["result"][1]["metric"]["http_response_status_code"] = "502"
    with pytest.raises(ContractError, match="sample times differ"):
        _observe(changed, LABELS, NOW.timestamp())
    for when in (NOW - timedelta(seconds=45), NOW + timedelta(seconds=1)):
        with pytest.raises(ContractError, match="freshness window"):
            _observe(observed_vector(sample(), when=when), LABELS, NOW.timestamp())


def test_scope_mismatch_and_duplicate_series_cannot_claim_counts():
    crossed = sample()
    crossed["metric"]["sova_tenant_id"] = "other"
    stale = sample()
    stale["value"][0] -= 5
    distant = sample()
    distant["value"][0] = 10 ** 320
    for raw in (vector(crossed), vector(sample(), sample()), vector(stale),
                vector(distant), vector(sample("200", "0.5")), vector(sample("000")), vector(sample("200", "inf"))):
        with pytest.raises(ContractError):
            _series(raw, LABELS, NOW.timestamp())


def test_expired_placement_is_not_used_when_backend_is_unavailable():
    report = read_prometheus_samples({}, {
        SCOPE: (REVISION, NOW + timedelta(minutes=1)),
        replace(SCOPE, environment_id="target"): (REVISION, NOW),
    }, clock=lambda: NOW)
    assert [row["status"] for row in report["workloads"]] == ["unavailable", "expired"]
    assert [row["counts"] for row in report["workloads"]] == [[], []]
    assert report["authorizes_execution"] is False


def test_metrics_transport_loads_private_certificate_and_key_from_verified_files(tmp_path):
    certificates(tmp_path)
    ca, certificate, key = (tmp_path / name for name in ("ca.pem", "client.pem", "client-key.pem"))
    for path in (ca, certificate, key):
        path.chmod(0o600)
    spec = {"ca_file": str(ca), "ca_sha256": hashlib.sha256(ca.read_bytes()).hexdigest(),
            "certificate_file": str(certificate), "key_file": str(key)}

    assert _context(spec).verify_mode == ssl.CERT_REQUIRED

    link = tmp_path / "link.pem"
    link.symlink_to(key)
    with pytest.raises(ContractError, match="Unreadable private operator file"):
        _context(spec | {"key_file": str(link)})
    certificate.chmod(0o644)
    with pytest.raises(ContractError, match="Private operator file permissions"):
        _context(spec)


@pytest.mark.parametrize(("primary", "expected", "fallback_called"), [
    (503, "observed", True), (403, "unavailable", False), ("empty", "empty", False),
    ("partial", "unavailable", False), ("tls-denied", "unavailable", False), ("connection", "observed", True),
])
def test_metrics_fallback_never_masks_rejected_or_incomplete_primary_evidence(monkeypatch, primary, expected, fallback_called):
    from sova.service import prometheus_samples

    monkeypatch.setattr(prometheus_samples, "_context", lambda _: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    def endpoint(port):
        return {"origin": f"https://127.0.0.1:{port}", "ca_sha256": "a" * 64,
                **dict.fromkeys(("ca_file", "certificate_file", "key_file"), "/private/pinned.pem")}

    calls = []

    async def backend(request):
        calls.append(request.url.port)
        if request.url.port == 9101:
            if primary == "connection":
                raise httpx.ConnectError("closed socket")
            if primary == "tls-denied":
                raise httpx.ConnectError("TLS verification failed") from ssl.SSLCertVerificationError("wrong host")
            if primary == "empty":
                return httpx.Response(200, stream=httpx.ByteStream(json.dumps(vector()).encode()))
            if primary == "partial":
                return httpx.Response(200, stream=httpx.ByteStream(json.dumps(vector(sample())).encode()))
            return httpx.Response(primary)
        assert request.url.params["time"] == str(NOW.timestamp())
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(observed_vector(sample())).encode()))

    report = read_prometheus_samples(endpoint(9101) | {"fallback": endpoint(9102)}, {
        SCOPE: (REVISION, NOW + timedelta(minutes=1)),
    }, clock=lambda: NOW, transport=httpx.MockTransport(backend))
    result, = report["workloads"]
    assert result["status"] == expected
    assert result.get("query_route") == ("fallback" if fallback_called else None)
    assert calls == ([9101, 9102] if fallback_called else [9101])


@pytest.mark.parametrize("annotation", [
    None,
    {"warnings": ["store timeout"]},
    {"infos": ["series skipped"]},
    {"warnings": None},
])
def test_both_environments_share_one_query_time_and_an_unverified_peer_cannot_hide_the_other(
    monkeypatch, annotation,
):
    from sova.service import prometheus_samples

    monkeypatch.setattr(prometheus_samples, "check_metrics_backend", lambda _: None)
    monkeypatch.setattr(prometheus_samples, "_context", lambda _: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    target = replace(SCOPE, environment_id="target")
    expired = replace(SCOPE, environment_id="old")
    requests = []
    ready = asyncio.Event()

    async def backend(request):
        assert request.url.path == "/api/v1/query"
        requests.append(float(request.url.params["time"]))
        query = request.url.params["query"]
        if 'sova_environment_id="source"' in query:
            await asyncio.wait_for(ready.wait(), .5)
            if annotation is None:
                return httpx.Response(503)
            # An evaluation marker and a successful counter can still arrive
            # with an incomplete alert vector.
            evaluator = {"metric": LABELS | {"__name__": "sova_health_alert_evaluation"},
                         "value": [NOW.timestamp(), "1"]}
            raw = observed_vector(sample(), evaluator) | annotation
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps(raw).encode()))
        assert 'sova_environment_id="target"' in query
        assert 'http_route="/healthz"' in query
        ready.set()
        row = sample() | {"metric": sample()["metric"] | {"sova_environment_id": "target", "http_route": "/healthz"}}
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(observed_vector(row)).encode()))

    report = read_prometheus_samples({"origin": "https://metrics.invalid"}, {
        SCOPE: (REVISION, NOW + timedelta(minutes=1)),
        target: (REVISION, NOW + timedelta(seconds=12), "/healthz"),
        expired: (REVISION, NOW),
    }, clock=lambda: NOW, transport=httpx.MockTransport(backend))
    assert ready.is_set() and requests == [NOW.timestamp()] * 2
    assert [row["status"] for row in report["workloads"]] == ["unavailable", "observed", "expired"]
    assert report["workloads"][0]["counts"] == []
    assert report["workloads"][0]["alerts"] == {"evaluation": "unverified", "active": []}
    assert report["workloads"][1]["counts"] == [{"http_status": 200, "sampled_count": 1}]
    assert report["valid_until"] == (NOW + timedelta(seconds=12)).isoformat()


def test_expiring_one_placement_during_the_peer_query_clears_only_its_metrics(monkeypatch):
    from sova.service import prometheus_samples

    monkeypatch.setattr(prometheus_samples, "check_metrics_backend", lambda _: None)
    monkeypatch.setattr(prometheus_samples, "_context", lambda _: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    target = replace(SCOPE, environment_id="target")
    now = [NOW]
    source_dispatched = asyncio.Event()

    async def backend(request):
        query = request.url.params["query"]
        row = sample()
        if 'sova_environment_id="source"' in query:
            source_dispatched.set()
        else:
            assert 'sova_environment_id="target"' in query
            await source_dispatched.wait()
            await asyncio.sleep(0)
            row["metric"]["sova_environment_id"] = "target"
            now[0] += timedelta(seconds=2)
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(observed_vector(row)).encode()))

    report = read_prometheus_samples({"origin": "https://metrics.invalid"}, {
        SCOPE: (REVISION, NOW + timedelta(seconds=1)), target: (REVISION, NOW + timedelta(seconds=12)),
    }, clock=lambda: now[0], transport=httpx.MockTransport(backend))
    source, destination = report["workloads"]
    assert source["status"] == "expired" and source["counts"] == []
    assert source["alerts"] == {"evaluation": "unverified", "active": []}
    assert destination["status"] == "observed" and destination["counts"] == [{"http_status": 200, "sampled_count": 1}]
    assert report["valid_until"] == (NOW + timedelta(seconds=12)).isoformat()


def test_view_expires_at_sample_window_even_with_newer_placement(monkeypatch):
    from sova.service import prometheus_samples

    monkeypatch.setattr(prometheus_samples, "check_metrics_backend", lambda _: None)
    monkeypatch.setattr(prometheus_samples, "_context", lambda _: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    raw = observed_vector(sample(), when=NOW - timedelta(seconds=44))
    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=httpx.ByteStream(json.dumps(raw).encode())))
    report = read_prometheus_samples({"origin": "https://metrics.invalid"}, {
        SCOPE: (REVISION, NOW + timedelta(minutes=1)),
    }, clock=lambda: NOW, transport=transport)
    assert report["workloads"][0]["status"] == "observed"
    assert report["valid_until"] == (NOW + timedelta(seconds=1)).isoformat()


def test_settled_evaluation_pins_query_time_but_cannot_extend_sample_expiry(monkeypatch):
    from sova.service import prometheus_samples

    monkeypatch.setattr(prometheus_samples, "check_metrics_backend", lambda _: None)
    monkeypatch.setattr(prometheus_samples, "_context", lambda _: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    evaluation_time = NOW - timedelta(seconds=1)
    requests = []

    def collect(scraped_at):
        point = sample() | {"value": [evaluation_time.timestamp(), "2"]}
        raw = observed_vector(point, when=scraped_at)

        def backend(request):
            requests.append(float(request.url.params["time"]))
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps(raw).encode()))

        return read_prometheus_samples({"origin": "https://metrics.invalid"}, {
            SCOPE: (REVISION, NOW + timedelta(minutes=1)),
        }, clock=lambda: NOW, transport=httpx.MockTransport(backend), evaluation_time=evaluation_time)

    fresh = collect(NOW - timedelta(seconds=44))
    assert fresh["observed_at"] == evaluation_time.isoformat()
    assert fresh["valid_until"] == (NOW + timedelta(seconds=1)).isoformat()
    assert fresh["workloads"][0]["counts"] == [{"http_status": 200, "sampled_count": 2}]
    expired = collect(NOW - timedelta(seconds=45))
    assert expired["workloads"][0]["status"] == "unavailable"
    assert expired["workloads"][0]["counts"] == []
    assert requests == [evaluation_time.timestamp()] * 2

    for invalid in (NOW - timedelta(seconds=3), NOW + timedelta(milliseconds=1)):
        with pytest.raises(ContractError, match="evaluation time"):
            read_prometheus_samples({}, {}, clock=lambda: NOW, evaluation_time=invalid)
