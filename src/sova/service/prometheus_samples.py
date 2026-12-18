"""Read bounded, currently registered sampled metrics over dedicated mTLS."""

import asyncio
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import hashlib
from itertools import pairwise
import json
from math import ceil
import os
from pathlib import Path
import re
import ssl

from sova.adapters.kubernetes.https import private_file, private_text
from sova.adapters.otel_collector import _require_backend
from sova.adapters.private_https import address_origin, checked_private_address
from sova.domain.contracts import ContractError, digest, identifier, utc
from sova.domain.json_documents import json_document
from sova.domain.telemetry import DEFAULT_HEALTH_ROUTE, registered_health_route


_LABELS = ("sova_tenant_id", "sova_application_id", "sova_environment_id", "sova_resource_id", "sova_deployment_digest")
SAMPLED_HEALTH_METRIC = "sova_sampled_http_calls_total"
ALERT_EVALUATION_METRIC = "sova_health_alert_evaluation"
HEALTH_ALERTS = ("SovaSampledHealthErrors", "SovaHealthTelemetryAbsent")
ATTACHMENT_ALERT = "SovaSampledAttachmentErrors"
ATTACHMENT_ROUTE = "/api/rooms/{room_id}/attachments/{attachment_id}"
_WINDOW_SECONDS = 45
_ALERT_WINDOW_SECONDS = 15
_LIMIT = 32768
_TIME_LABEL = "sova_observation_timestamp_for"
_SAMPLE_WINDOWS = {SAMPLED_HEALTH_METRIC: _WINDOW_SECONDS,
                   ALERT_EVALUATION_METRIC: _ALERT_WINDOW_SECONDS, "ALERTS": _ALERT_WINDOW_SECONDS}
_QUEUE_VALUES = {"sova_order_intake_" + name: name for name in (
    "observed_timestamp_seconds", "accepted_orders", "review_orders", "confirmed_orders", "oldest_accepted_seconds",
)}
_QUEUE_SCRAPE_DURATION = "scrape_duration_seconds"
_QUEUE_METRICS = {"up", _QUEUE_SCRAPE_DURATION, *_QUEUE_VALUES}
_QUEUE_SCRAPE_SECONDS = 15


class _MetricsUnavailable(ContractError):
    """Transport failure that allows a read from a separately pinned endpoint."""


def _check_metrics_endpoint(spec):
    paths = ("ca_file", "certificate_file", "key_file")
    if type(spec) is not dict or set(spec) - {"network_address"} != {"origin", "ca_sha256", *paths}:
        raise ContractError("Exact operator-registered metrics backend required")
    origin = _require_backend(spec["origin"])
    if origin.path != "" or any(type(spec[name]) is not str or not Path(spec[name]).is_absolute() for name in paths):
        raise ContractError("Registered HTTPS origin and private credential paths required")
    digest(spec["ca_sha256"])
    if "network_address" in spec:
        if not origin.netloc.isascii() or "%" in origin.hostname or type(spec["network_address"]) is not str:
            raise ContractError("Exact private metrics server identity required")
        checked_private_address(origin.hostname, spec["network_address"])


def check_metrics_backend(spec):
    if type(spec) is not dict:
        raise ContractError("Exact operator-registered metrics backend required")
    _check_metrics_endpoint({key: value for key, value in spec.items() if key != "fallback"})
    if "fallback" in spec:
        fallback = spec["fallback"]
        _check_metrics_endpoint(fallback)
        primary_name = _require_backend(spec["origin"])
        fallback_name = _require_backend(fallback["origin"])
        if (primary_name.hostname, primary_name.port or 443) == (fallback_name.hostname, fallback_name.port or 443):
            raise ContractError("Metrics fallback must name another registered HTTPS endpoint")
        if "network_address" not in fallback:
            checked_private_address(fallback_name.hostname, None)


def _context(spec):
    ca = private_text(spec["ca_file"])
    if hashlib.sha256(ca.encode()).hexdigest() != spec["ca_sha256"]:
        raise ContractError("Registered metric observer CA differs")
    context = ssl.create_default_context(cadata=ca)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with private_file(spec["certificate_file"]) as certificate, private_file(spec["key_file"]) as key:
        certificate_fd, key_fd = certificate.fileno(), key.fileno()
        if not all(0 < os.fstat(fd).st_size <= 65536 for fd in (certificate_fd, key_fd)):
            raise ContractError("Invalid registered metrics client certificate or key length")
        context.load_cert_chain(f"/dev/fd/{certificate_fd}", f"/dev/fd/{key_fd}", password=lambda: "")
    return context


def _endpoint(spec):
    origin = spec["origin"]
    if "network_address" in spec:
        registered = _require_backend(origin)
        address = checked_private_address(registered.hostname, spec["network_address"])
        return address_origin(registered, address), registered.netloc, registered.hostname
    return origin, None, None


def sampled_health_labels(scope, revision, health_route=DEFAULT_HEALTH_ROUTE):
    return dict(zip(_LABELS, (scope.tenant_id, scope.application_id, scope.environment_id, scope.resource_id, revision),
                    strict=True)) | {"http_route": registered_health_route(health_route)}


def label_matchers(labels):
    return ",".join(key + "=" + json.dumps(value, ensure_ascii=False) for key, value in labels.items())


def _currently_sampled(selected, metric, window):
    timestamp = f"timestamp({selected})"
    age_allowed = f"((time() - {timestamp} < {window}) and ({timestamp} <= time()))"
    sample = f"({selected} and {age_allowed})"
    observation = f'label_replace(({timestamp} and {age_allowed}), "{_TIME_LABEL}", "{metric}", "__name__", ".*")'
    return f"({sample} or {observation})"


def _query(labels):
    scoped = label_matchers(labels)
    alerts = 'ALERTS{' + scoped + ',alertname=~"' + "|".join(HEALTH_ALERTS) + '"}'
    attachment = labels | {"http_route": ATTACHMENT_ROUTE}
    attachment_alert = 'ALERTS{' + label_matchers(attachment) + ',alertname="' + ATTACHMENT_ALERT + '"}'
    return " or ".join(_currently_sampled(selector, name, _SAMPLE_WINDOWS[name]) for selector, name in (
        (SAMPLED_HEALTH_METRIC + "{" + scoped + "}", SAMPLED_HEALTH_METRIC),
        (ALERT_EVALUATION_METRIC + "{" + scoped + "}", ALERT_EVALUATION_METRIC),
        (alerts, "ALERTS"), (attachment_alert, "ALERTS"),
    ))


async def _read(client, url, query, timestamp, timeout, *, host=None, tls_name=None):
    headers = {"accept": "application/json", "accept-encoding": "identity"}
    if host is not None:
        headers["host"] = host
    extensions = {"sni_hostname": tls_name} if tls_name is not None else None
    async with asyncio.timeout(timeout):
        async with client.stream("GET", url, params={"query": query, "time": str(timestamp)},
                                 headers=headers, extensions=extensions) as response:
            if response.status_code in (502, 503, 504):
                raise _MetricsUnavailable("Registered endpoint cannot serve this metrics query")
            if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                raise ContractError("Metrics response unavailable")
            body = bytearray()
            async for chunk in response.aiter_raw(chunk_size=4096):
                body.extend(chunk)
                if len(body) > _LIMIT:
                    raise ContractError("Metrics response exceeds its bound")
    return json_document(body.decode(), _LIMIT)


def _connection_failure(error):
    while error is not None:
        if isinstance(error, ssl.SSLError):
            return False
        error = error.__cause__
    return True


async def _read_current_route(routes, query, timestamp, *, cutoff, clock):
    import httpx

    for route, client, address in routes:
        origin, host, tls_name = address
        remaining = (cutoff - utc(clock())).total_seconds()
        if remaining <= 0:
            break
        try:
            return await _read(client, origin + "/api/v1/query", query, timestamp, min(4, remaining),
                               host=host, tls_name=tls_name), route
        except (_MetricsUnavailable, TimeoutError, httpx.TimeoutException):
            continue
        except httpx.ConnectError as error:
            if not _connection_failure(error):
                raise
    raise _MetricsUnavailable("No registered metrics endpoint responded within the active window")


async def _open_routes(stack, spec, context, transport):
    import httpx

    routes = []
    for name, endpoint in (("primary", spec), ("fallback", spec.get("fallback"))):
        if endpoint is None:
            continue
        try:
            tls = context if name == "primary" else _context(endpoint)
        except (ContractError, ValueError, OSError):
            continue
        client = await stack.enter_async_context(httpx.AsyncClient(verify=tls, transport=transport, trust_env=False,
            follow_redirects=False, limits=httpx.Limits(max_connections=4, max_keepalive_connections=4)))
        routes.append((name, client, _endpoint(endpoint)))
    return routes


def _rows(document):
    data = document.get("data") if type(document) is dict and document.get("status") == "success" else None
    if type(data) is not dict or data.get("resultType") != "vector":
        raise ContractError("Expected a bounded metrics vector")
    if document.get("warnings", []) != [] or document.get("infos", []) != []:
        raise ContractError("Annotated metrics response cannot establish a complete observation")
    series = data.get("result")
    if type(series) is not list or len(series) > 2 * (16 + len(HEALTH_ALERTS) + 2):
        raise ContractError("Metrics vector exceeds per-workload limit")
    if any(type(row) is not dict or type(row.get("metric")) is not dict for row in series):
        raise ContractError("Invalid sampled metric row")
    return series


def _row_sample(row, labels, requested_at):
    metric, value = row["metric"], row.get("value")
    if any(metric.get(key) != expected for key, expected in labels.items()):
        raise ContractError("Metric scope or deployment differs")
    if (type(value) is not list or len(value) != 2 or type(value[0]) not in (int, float)
            or not requested_at - 0.01 <= value[0] <= requested_at + 0.01 or type(value[1]) is not str):
        raise ContractError("Invalid sampled metric value")
    return metric, value[1]


def _series(document, labels, requested_at):
    series = _rows(document)
    if len(series) > 16:
        raise ContractError("Too many status counter series")
    statuses = {}
    for row in series:
        metric, value = _row_sample(row, labels, requested_at)
        if metric.get("__name__") != SAMPLED_HEALTH_METRIC:
            raise ContractError("Metric scope or deployment differs")
        status = metric.get("http_response_status_code")
        if (not re.fullmatch(r"[0-9]{1,12}", value)
                or type(status) is not str or not re.fullmatch(r"[1-5][0-9]{2}", status) or status in statuses):
            raise ContractError("Ambiguous or invalid sampled counter")
        statuses[status] = int(value)
    return [{"http_status": int(key), "sampled_count": count} for key, count in sorted(statuses.items())]


def _observe(document, labels, requested_at):
    active = {}
    evaluated = False
    counters = []
    values, timestamps = set(), {}
    for row in _rows(document):
        tagged = _TIME_LABEL in row["metric"]
        metric_name = row["metric"].get(_TIME_LABEL if tagged else "__name__")
        if type(metric_name) is not str or metric_name not in _SAMPLE_WINDOWS:
            raise ContractError("Unknown workload metric")
        alert = row["metric"].get("alertname")
        expected = labels | {"http_route": ATTACHMENT_ROUTE} if metric_name == "ALERTS" and alert == ATTACHMENT_ALERT else labels
        metric, value = _row_sample(row, expected, requested_at)
        fields = {key: label for key, label in metric.items() if key not in ("__name__", _TIME_LABEL)}
        if len(fields) > 32 or any(type(label) is not str or len(label) > 512 for label in fields.values()):
            raise ContractError("Invalid metric series labels")
        key = metric_name, tuple(sorted(fields.items()))
        if tagged:
            if "__name__" in metric or key in timestamps or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,9})?", value):
                raise ContractError("Unknown or ambiguous metric sample time")
            when = Decimal(value)
            expires = when + _SAMPLE_WINDOWS[metric_name]
            query_at = Decimal(str(requested_at))
            if not when <= query_at < expires:
                raise ContractError("Metric sample lies outside its freshness window")
            seconds, micros = divmod(int(expires * 1_000_000), 1_000_000)
            timestamps[key] = datetime.fromtimestamp(seconds, UTC) + timedelta(microseconds=micros)
            continue
        if key in values:
            raise ContractError("Duplicate metric sample")
        values.add(key)
        if metric_name == SAMPLED_HEALTH_METRIC:
            counters.append(row)
            continue
        if metric_name == ALERT_EVALUATION_METRIC and value == "1" and not evaluated:
            evaluated = True
            continue
        name, state = metric.get("alertname"), metric.get("alertstate")
        if (metric_name != "ALERTS" or value != "1" or name not in (*HEALTH_ALERTS, ATTACHMENT_ALERT)
                or state not in ("pending", "firing") or name in active):
            raise ContractError("Unknown or ambiguous workload alert observation")
        active[name] = state
    points = _series({"status": "success", "data": {"resultType": "vector", "result": counters}}, labels, requested_at)
    if values != timestamps.keys():
        raise ContractError("Metric values and sample times differ")
    alerts = {"evaluation": "observed" if evaluated else "unverified",
              "active": [{"name": name, "state": state} for name, state in sorted(active.items())] if evaluated else []}
    return points, alerts, min(timestamps.values(), default=None)


def _sampled_matrix(document, *, maximum):
    data = document.get("data") if type(document) is dict and document.get("status") == "success" else None
    if (type(data) is not dict or data.get("resultType") != "matrix"
            or document.get("warnings", []) != [] or document.get("infos", []) != []):
        raise ContractError("Expected unannotated sampled metric history")
    series = data.get("result")
    if type(series) is not list or not 1 <= len(series) <= maximum:
        raise ContractError("Sampled history exceeds its series limit")
    return series


def _counter_history(document, labels, baseline_at, requested_at):
    series = _sampled_matrix(document, maximum=16)
    first_query, last_query = Decimal(str(baseline_at)), Decimal(str(requested_at))
    history, gaps = {}, []
    for row in series:
        if type(row) is not dict or set(row) != {"metric", "values"} or type(row["metric"]) is not dict:
            raise ContractError("Invalid counter history row")
        metric, points = row["metric"], row["values"]
        status = metric.get("http_response_status_code")
        if (metric.get("__name__") != SAMPLED_HEALTH_METRIC or type(status) is not str
                or not re.fullmatch(r"[1-5][0-9]{2}", status) or int(status) in history
                or any(metric.get(key) != value for key, value in labels.items())
                or type(points) is not list or not 2 <= len(points) <= 256):
            raise ContractError("Counter history is missing, ambiguous, or outside the registered scope")
        previous_at = first_query - _WINDOW_SECONDS - 2
        baseline = None
        values = []
        times = []
        for point in points:
            if (type(point) is not list or len(point) != 2 or type(point[0]) not in (int, float)
                    or type(point[1]) is not str or not re.fullmatch(r"[0-9]{1,12}", point[1])):
                raise ContractError("Invalid counter history sample")
            when, count = Decimal(str(point[0])), int(point[1])
            if not when.is_finite() or not previous_at < when <= last_query:
                raise ContractError("Counter history times are outside the ordered query range")
            previous_at = when
            if when <= first_query:
                baseline = (when, count)
            else:
                values.append(count)
                times.append(when)
        if baseline is None or baseline[0] <= first_query - _WINDOW_SECONDS or not values:
            raise ContractError("Counter history must span both observation frames")
        history[int(status)] = [baseline[1], *values]
        gaps.append(_maximum_gap_ms(baseline[0], times, last_query))
    return [{"http_status": status, "sampled_counts": counts} for status, counts in sorted(history.items())], max(gaps)


def _maximum_gap_ms(baseline, observations, end):
    points = (baseline, *observations, end)
    return ceil(max(later - earlier for earlier, later in pairwise(points)) * 1000)


def _alert_history_selector(labels, length):
    scope = {key: value for key, value in labels.items() if key != "http_route"}
    routes = "|".join(re.escape(route) for route in (labels["http_route"], ATTACHMENT_ROUTE))
    return ("{" + label_matchers(scope) + f',http_route=~{json.dumps(routes)},'
            f'__name__=~"{ALERT_EVALUATION_METRIC}|ALERTS"}}[{length}s]')


def _alerts_clear_over_window(document, labels, baseline_at, requested_at):
    first, last = Decimal(str(baseline_at)), Decimal(str(requested_at))
    evaluated = clear = False
    active = False
    gap = None
    for row in _sampled_matrix(document, maximum=12):
        if type(row) is not dict or set(row) != {"metric", "values"} or type(row["metric"]) is not dict:
            raise ContractError("Invalid alert history row")
        metric, points = row["metric"], row["values"]
        name, alert, route = metric.get("__name__"), metric.get("alertname"), metric.get("http_route")
        if (any(metric.get(key) != value for key, value in labels.items() if key != "http_route")
                or route not in (labels["http_route"], ATTACHMENT_ROUTE)
                or type(points) is not list or not 1 <= len(points) <= 256):
            raise ContractError("Alert history does not match the registered workload")
        if name == "ALERTS":
            if not ((alert in HEALTH_ALERTS and route == labels["http_route"])
                    or (alert == ATTACHMENT_ALERT and route == ATTACHMENT_ROUTE)):
                continue
            if metric.get("alertstate") not in ("pending", "firing"):
                raise ContractError("Invalid registered alert history state")
        elif name != ALERT_EVALUATION_METRIC:
            raise ContractError("Unexpected metric in the registered alert history")
        elif route != labels["http_route"]:
            continue
        elif evaluated:
            raise ContractError("Registered alert evaluation series is ambiguous")
        baseline = None
        latest = []
        times = []
        previous_at = first - _ALERT_WINDOW_SECONDS - 2
        for point in points:
            if (type(point) is not list or len(point) != 2 or type(point[0]) not in (int, float)
                    or type(point[1]) is not str or point[1] not in ("0", "1")):
                raise ContractError("Invalid alert history sample")
            when = Decimal(str(point[0]))
            if not when.is_finite() or not previous_at < when <= last:
                raise ContractError("Alert samples must be ordered in the requested window")
            previous_at = when
            if when <= first:
                baseline = when, point[1]
            else:
                latest.append(point[1])
                times.append(when)
        if name == ALERT_EVALUATION_METRIC:
            evaluated = True
            clear = (baseline is not None and baseline[0] > first - _ALERT_WINDOW_SECONDS and baseline[1] == "1"
                     and bool(latest) and all(value == "1" for value in latest))
            if baseline is not None and times:
                gap = _maximum_gap_ms(baseline[0], times, last)
        else:
            # The history read independently rechecks the opening boundary.
            # A recent alert that was still active at the baseline cannot be
            # treated as a clear window just because later scrapes omit it.
            active_at_start = (baseline is not None and baseline[0] > first - _ALERT_WINDOW_SECONDS
                               and baseline[1] == "1")
            active |= active_at_start or "1" in latest
    return evaluated and clear and not active, gap


async def _collect(spec, context, bindings, started, evaluation_time, clock, transport, history_since):
    import httpx

    budget = started + timedelta(seconds=8)
    timestamp = evaluation_time.timestamp()
    slots = asyncio.Semaphore(4)
    async def inspect(routes, scope, revision, deadline, health_route=DEFAULT_HEALTH_ROUTE):
        row = {"environment_id": scope.environment_id, "resource_id": scope.resource_id,
               "deployment_digest": revision, "status": "unavailable", "counts": [],
               "alerts": {"evaluation": "unverified", "active": []}}
        async with slots:
            now = utc(clock())
            if now >= deadline:
                return dict(row, status="expired"), None, None
            cutoff = min(deadline, budget)
            if not routes or not started <= now < cutoff:
                return row, None, None
            try:
                labels = sampled_health_labels(scope, revision, health_route)
                raw, route = await _read_current_route(routes, _query(labels), timestamp, cutoff=cutoff, clock=clock)
                rows, alerts, sample_expiry = _observe(raw, labels, timestamp)
                history = None
                if history_since is not None and rows:
                    seconds = ceil((evaluation_time - history_since).total_seconds()) + _WINDOW_SECONDS + 1
                    selector = SAMPLED_HEALTH_METRIC + "{" + label_matchers(labels) + "}"
                    registered_route = tuple(endpoint for endpoint in routes if endpoint[0] == route)
                    raw_history, _ = await _read_current_route(registered_route, f"{selector}[{seconds}s]", timestamp,
                                                               cutoff=cutoff, clock=clock)
                    history, counter_gap = _counter_history(raw_history, labels, history_since.timestamp(), timestamp)
                    alert_seconds = ceil((evaluation_time - history_since).total_seconds()) + _ALERT_WINDOW_SECONDS + 1
                    alerts_raw, _ = await _read_current_route(registered_route, _alert_history_selector(labels, alert_seconds),
                        timestamp, cutoff=cutoff, clock=clock)
                    alerts_clear, alert_gap = _alerts_clear_over_window(alerts_raw, labels, history_since.timestamp(), timestamp)
                finish = utc(clock())
                fresh_until = min(deadline, sample_expiry) if sample_expiry is not None else deadline
                if now <= finish < min(cutoff, fresh_until) and fresh_until - started >= timedelta(milliseconds=1):
                    output = dict(row, status="observed" if rows else "empty", counts=rows, alerts=alerts)
                    if route == "fallback":
                        output["query_route"] = route
                    if history is not None:
                        output["counter_history"] = history
                        output["alerts_clear_during_window"] = alerts_clear
                        output["history_gaps_ms"] = {"counter": counter_gap, "alert": alert_gap}
                    return output, deadline, fresh_until
            except (ContractError, httpx.HTTPError, ValueError, OSError):
                pass
            return row, None, None

    if context is None:
        return [await inspect((), scope, *binding) for scope, binding in bindings.items()]
    async with AsyncExitStack() as stack:
        routes = await _open_routes(stack, spec, context, transport)
        return await asyncio.gather(*(inspect(routes, scope, *binding) for scope, binding in bindings.items()))


def read_prometheus_samples(spec, bindings, *, clock, transport=None, history_since=None, evaluation_time=None):
    started = utc(clock())
    evaluation_time = started if evaluation_time is None else utc(evaluation_time)
    if not started - timedelta(seconds=2) <= evaluation_time <= started:
        raise ContractError("Prometheus evaluation time must be recent and cannot be ahead of collection")
    if history_since is not None and not timedelta(seconds=2) <= evaluation_time - utc(history_since) <= timedelta(seconds=30):
        raise ContractError("Counter history requires a bounded earlier observation")
    try:
        check_metrics_backend(spec)
        context = _context(spec)
    except (ContractError, ValueError, OSError):
        context = None
    collected = asyncio.run(_collect(spec, context, bindings, started, evaluation_time, clock, transport, history_since))
    finished = utc(clock())
    latest_view = evaluation_time + timedelta(seconds=20)
    expires, workloads = latest_view, []
    for row, deadline, sample_expiry in collected:
        if sample_expiry is not None and not started <= finished < min(sample_expiry, latest_view):
            row.pop("query_route", None)
            row.pop("counter_history", None)
            row.pop("history_gaps_ms", None)
            row.pop("alerts_clear_during_window", None)
            row = row | {"status": "expired" if finished >= deadline else "unavailable", "counts": [],
                         "alerts": {"evaluation": "unverified", "active": []}}
        elif sample_expiry is not None:
            expires = min(expires, sample_expiry)
        workloads.append(row)
    return {"source": "prometheus_sampled_http", "authorizes_execution": False,
            "observed_at": evaluation_time.isoformat(), "valid_until": expires.isoformat(),
            "workloads": workloads}


def check_order_queue(spec):
    if type(spec) is not dict or set(spec) != {"environment_id", "run_id", "valid_until", "max_age_seconds"}:
        raise ContractError("Exact queue observability registration required")
    for field in ("environment_id", "run_id"):
        identifier(spec[field], field, limit=128)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", spec[field]):
            raise ContractError("Exact order observability label required")
    if type(spec["valid_until"]) is not str or type(spec["max_age_seconds"]) is not int or not 2 <= spec["max_age_seconds"] <= 120:
        raise ContractError("Expected a valid queue observation time bound")
    return utc(datetime.fromisoformat(spec["valid_until"]))


def _queue_query(labels):
    scoped = "{" + label_matchers(labels) + "}"
    identity = ",".join(("__name__", _TIME_LABEL, "instance", *labels))
    return f" or on ({identity}) ".join(
        _currently_sampled(name + scoped, name, _QUEUE_SCRAPE_SECONDS) for name in sorted(_QUEUE_METRICS)
    )


def _queue_values(raw, labels, started, max_age):
    values, scrape_times, instances = {}, {}, set()
    for row in _rows(raw):
        metric, value = _row_sample(row, labels, started.timestamp())
        name_field = _TIME_LABEL if _TIME_LABEL in metric else "__name__"
        name, instance = metric.get(name_field), metric.get("instance")
        entries = scrape_times if name_field == _TIME_LABEL else values
        if (type(name) is not str or name not in _QUEUE_METRICS or name in entries
                or type(instance) is not str or not 1 <= len(instance) <= 256
                or set(metric) != {*labels, "instance", name_field}
                or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,9})?", value)):
            raise ContractError("Unexpected or ambiguous queue metric")
        entries[name] = Decimal(value)
        instances.add(instance)
    if (set(values) != _QUEUE_METRICS or set(scrape_times) != _QUEUE_METRICS or len(instances) != 1
            or len(set(scrape_times.values())) != 1 or values["up"] != 1):
        raise ContractError("Fresh metrics from one available registered queue required")
    scope = {field: values[name] for name, field in _QUEUE_VALUES.items()}
    sample_seconds = scope.pop("observed_timestamp_seconds")
    scrape_start, duration = scrape_times["up"], values[_QUEUE_SCRAPE_DURATION]
    # Prometheus assigns the scrape start to exporter metrics. The database can
    # sample later within that scrape. Allow one millisecond of timestamp rounding.
    if duration > _QUEUE_SCRAPE_SECONDS or sample_seconds > scrape_start + duration + Decimal("0.001"):
        raise ContractError("Queue database sample is later than its scrape")
    sampled_at = datetime.fromtimestamp(float(sample_seconds), UTC)
    scraped_at = datetime.fromtimestamp(float(scrape_start), UTC)
    expiry = min(sampled_at + timedelta(seconds=max_age), scraped_at + timedelta(seconds=_QUEUE_SCRAPE_SECONDS))
    if not scraped_at <= started < expiry or not sampled_at <= started:
        raise ContractError("Current queue database sample is unavailable")
    counts = {key: scope[key] for key in ("accepted_orders", "review_orders", "confirmed_orders")}
    oldest = scope["oldest_accepted_seconds"]
    if (any(value != value.to_integral_value() for value in counts.values()) or sum(counts.values()) > 4096
            or oldest > 3600 or (counts["accepted_orders"] == 0 and oldest != 0)):
        raise ContractError("Invalid queue sample population")
    return {**{key: int(value) for key, value in counts.items()}, "oldest_accepted_seconds": float(oldest)}, sampled_at, expiry


def read_order_queue(spec, queue, key, *, clock, transport=None):
    import httpx

    started = utc(clock())
    cutoff = check_order_queue(queue)
    basic = {"source": "prometheus_order_intake", "environment_id": queue["environment_id"], "authorizes_execution": False}
    if started >= cutoff:
        return basic | {"state": "expired"}
    labels = {"job": "sova-order-intake", "sova_tenant_id": key[0], "sova_application_id": key[1],
              "sova_environment_id": queue["environment_id"], "sova_order_run_id": queue["run_id"]}
    query = _queue_query(labels)

    async def collect():
        check_metrics_backend(spec)
        context = _context(spec)
        if "network_address" not in spec:
            checked_private_address(_require_backend(spec["origin"]).hostname, None)
        duration = 8 if "fallback" in spec else 4
        async with AsyncExitStack() as stack:
            routes = await _open_routes(stack, spec, context, transport)
            return await _read_current_route(routes, query, started.timestamp(),
                                             cutoff=min(cutoff, started + timedelta(seconds=duration)), clock=clock)

    try:
        raw, route = asyncio.run(collect())
        data, measured, sample_expiry = _queue_values(raw, labels, started, queue["max_age_seconds"])
        finished = utc(clock())
        valid = min(cutoff, sample_expiry, started + timedelta(seconds=20))
        if started <= finished < valid:
            if route == "fallback":
                basic["query_route"] = route
            return basic | {"state": "observed", "observed_at": measured.isoformat(), "valid_until": valid.isoformat(), **data}
    except (ContractError, httpx.HTTPError, OverflowError, OSError, ValueError):
        pass
    return basic | {"state": "unavailable"}
