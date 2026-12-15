"""Seal an application audit snapshot and verify its previously observed records."""

from datetime import datetime, timedelta
from hashlib import file_digest, sha256
from pathlib import Path
import re
import subprocess

from sova.adapters.kubernetes.https import private_text
from sova.adapters.local_output import new_owned_output
from sova.domain.contracts import ContractError, canonical_json, digest, identifier, utc
from sova.domain.json_documents import json_document
from sova.interfaces.cloud_audit import connection_factory


MAX_SNAPSHOT_BYTES = 8 * 1024**2
_MAX_ROWS = 4096
_MAX_INTEGER = 2**53 - 1
_SCOPE = {"tenant_id", "application_id", "stream_id", "window_start", "window_end"}
_REGISTRATION = {*_SCOPE, "max_rows", "recipient_file_sha256"}
_EVENT = {"event_id", "record_id", "action", "actor_id", "revision", "recorded_at"}
_AGE_RECIPIENT = re.compile(r"(?:age1[023456789acdefghjklmnpqrstuvwxyz]{58}|age1pq1[023456789acdefghjklmnpqrstuvwxyz]{1952})")


def _time(value):
    if type(value) is not str or not 1 <= len(value) <= 40:
        raise ContractError("Bounded lifecycle audit timestamp required")
    try:
        return utc(datetime.fromisoformat(value))
    except ValueError:
        raise ContractError("Invalid lifecycle audit timestamp") from None


def _scope(document):
    if type(document) is not dict or set(document) != _SCOPE:
        raise ContractError("Exact lifecycle audit export scope required")
    for field in ("tenant_id", "application_id", "stream_id"):
        identifier(document[field], field)
    start, end = (_time(document[field]) for field in ("window_start", "window_end"))
    if not start < end <= start + timedelta(days=1):
        raise ContractError("Lifecycle audit window must be positive and span at most one day")
    return document | {"window_start": start.isoformat(), "window_end": end.isoformat()}


def _pinned_text(path, expected, *, limit):
    raw = private_text(path, limit=limit)
    exact = sha256(raw.encode()).hexdigest()
    if exact != digest(expected):
        raise ContractError("Pinned lifecycle audit input differs from its registration")
    return raw, exact


def capture_snapshot(connect, scope, *, max_rows):
    scope = _scope(scope)
    if type(max_rows) is not int or not 1 <= max_rows <= _MAX_ROWS:
        raise ContractError("Bounded lifecycle audit page size required")
    with connect() as conn:
        rows = conn.execute("SELECT * FROM sova_audit_export.capture(%s,%s,%s::timestamptz,%s::timestamptz,%s)",
            (scope["tenant_id"], scope["application_id"], scope["window_start"], scope["window_end"], max_rows)).fetchall()
        checkpoint, = conn.execute("SELECT clock_timestamp()").fetchone()
    if len(rows) > max_rows:
        raise ContractError("Lifecycle audit window exceeds its row bound")
    events = [{"event_id": event_id, "record_id": record, "action": action,
               "actor_id": actor, "revision": revision, "recorded_at": utc(when).isoformat()}
              for event_id, record, action, actor, revision, when in rows]
    snapshot = {"version": 1, "scope": scope, "observed_at": utc(checkpoint).isoformat(), "events": events}
    _checked_snapshot(snapshot)
    return snapshot


def _checked_snapshot(document):
    if (type(document) is not dict or set(document) != {"version", "scope", "observed_at", "events"}
            or type(document["version"]) is not int or document["version"] != 1
            or type(document["events"]) is not list or len(document["events"]) > _MAX_ROWS):
        raise ContractError("Exact bounded lifecycle audit snapshot required")
    scope = _scope(document["scope"])
    start, end = (_time(scope[field]) for field in ("window_start", "window_end"))
    if _time(document["observed_at"]) < end:
        raise ContractError("Audit snapshot must follow its closed observation window")
    events = {}
    previous = (start, 0)
    for row in document["events"]:
        if type(row) is not dict or set(row) != _EVENT:
            raise ContractError("Unexpected lifecycle audit record fields")
        recorded = _time(row["recorded_at"])
        event, revision = row["event_id"], row["revision"]
        if (type(event) is not int or not 1 <= event <= _MAX_INTEGER or event in events
                or type(revision) is not int or not 1 <= revision <= _MAX_INTEGER
                or not start <= recorded < end or (recorded, event) <= previous):
            raise ContractError("Invalid, duplicated or unsorted lifecycle audit record")
        for field in ("record_id", "action", "actor_id"):
            identifier(row[field], field, limit=1024)
        events[event] = row | {"recorded_at": recorded.isoformat()}
        previous = recorded, event
    return scope, events


def compare_snapshots(former, latter):
    before_scope, before = _checked_snapshot(former)
    after_scope, after = _checked_snapshot(latter)
    if before_scope != after_scope or _time(former["observed_at"]) >= _time(latter["observed_at"]):
        raise ContractError("Lifecycle audit verification requires a separately captured, later snapshot of the same scope")
    missing = len(before.keys() - after.keys())
    changed = sum(before[key] != after[key] for key in before.keys() & after.keys())
    return {"state": "changed" if missing or changed else "verified" if before else "empty",
            "matched_records": len(before) - missing - changed, "missing_records": missing, "changed_records": changed,
            "new_records": len(after.keys() - before.keys()),
            "provider_coverage": "UNKNOWN", "authorizes_execution": False}


def compare_archives(baseline_path, baseline_pin, candidate_path, candidate_pin):
    baseline, first = _pinned_text(baseline_path, baseline_pin, limit=MAX_SNAPSHOT_BYTES)
    candidate, second = _pinned_text(candidate_path, candidate_pin, limit=MAX_SNAPSHOT_BYTES)
    former, latter = (json_document(raw, MAX_SNAPSHOT_BYTES) for raw in (baseline, candidate))
    return compare_snapshots(former, latter) | {"baseline_sha256": first, "candidate_sha256": second}


def _tool_sha256(tool):
    with tool.open("rb") as executable:
        return file_digest(executable, "sha256").hexdigest()


def seal_snapshot(registration_path, registration_pin, dsn_path, recipient_path, age_tool, age_pin, output):
    raw, _ = _pinned_text(registration_path, registration_pin, limit=8192)
    config = json_document(raw, 8192)
    if type(config) is not dict or set(config) != _REGISTRATION:
        raise ContractError("Exact lifecycle audit seal registration required")
    scope = _scope({key: config[key] for key in _SCOPE})
    public_key_text, _ = _pinned_text(recipient_path, config["recipient_file_sha256"], limit=16_384)
    recipients = public_key_text.splitlines()
    if (not 1 <= len(recipients) <= 8 or len(set(recipients)) != len(recipients)
            or any(not _AGE_RECIPIENT.fullmatch(value) for value in recipients)):
        raise ContractError("One to eight explicit age encryption recipients required")
    tool = Path(age_tool)
    if not tool.is_absolute() or tool.resolve(strict=True) != tool or _tool_sha256(tool) != digest(age_pin):
        raise ContractError("Pinned absolute age binary required")
    captured = capture_snapshot(connection_factory(dsn_path), scope, max_rows=config["max_rows"])
    private = canonical_json(captured, limit=MAX_SNAPSHOT_BYTES).encode()
    command = [str(tool), "--encrypt"]
    for recipient in recipients:
        command.extend(("--recipient", recipient))
    try:
        result = subprocess.run(command, input=private, capture_output=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                                timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ContractError("The registered encryption tool could not seal the lifecycle audit snapshot") from None
    sealed = result.stdout
    if (result.returncode or not sealed.startswith(b"age-encryption.org/v1\n") or len(sealed) > MAX_SNAPSHOT_BYTES + 65536
            or _tool_sha256(tool) != age_pin):
        raise ContractError("The lifecycle audit snapshot was not sealed by the pinned encryption tool")
    with new_owned_output(output, label="Lifecycle audit") as target:
        target.write(sealed)
    return {"state": "sealed" if captured["events"] else "empty", "event_count": len(captured["events"]),
            "sealed_sha256": sha256(sealed).hexdigest(), "snapshot_sha256": sha256(private).hexdigest(),
            "observed_at": captured["observed_at"], "provider_coverage": "UNKNOWN", "authorizes_execution": False}
