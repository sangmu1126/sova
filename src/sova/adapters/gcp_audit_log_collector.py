"""Partial change observations; never an environment-completeness barrier.

Cloud Audit Logs lookup has delayed delivery and limited registered-resource coverage. A delay allowance is not a delivery-completeness guarantee.
This collector records observed events, but never advances a change-feed
watermark. Admission needs a separately qualified, authenticated coverage
barrier for every relevant change channel. Late events remain useful for
invalidation; absent events never mean that the environment was unchanged.
"""

from datetime import UTC, datetime, timedelta
import hashlib
import re

from sova.adapters.gcp_rest import GcpRest
from sova.domain.change_impact import ChangeEvent, ChangeKind
from sova.domain.contracts import ContractError, canonical_json, identifier, utc

API = "https://logging.googleapis.com/v2/entries:list"
_POLICY = re.compile(
    r"(?:^|\.)(?:SetIamPolicy|setIamPolicy|setIamPermissions|SetIAMPolicy)$"
    r"|^v1\.compute\.firewalls\.(?:insert|patch|update|delete)$"
    r"|^v1\.compute\.(?:securityPolicies)\.")
_RESOURCE = re.compile(
    r"^storage\.buckets\.(?:create|delete|update)$"
    r"|^cloudsql\.instances\.(?:create|delete|restoreBackup|clone|restart|promoteReplica"
    r"|failover|import|stop|start)$"
    r"|^cloudsql\.backupRuns\.(?:create|delete)$"
    r"|^google\.cloud\.secretmanager\.v1\.SecretManagerService\.(?:CreateSecret|DeleteSecret"
    r"|AddSecretVersion|DisableSecretVersion|EnableSecretVersion|DestroySecretVersion)$"
    r"|^google\.cloud\.run\.v[12]\.Services\.(?:CreateService|DeleteService|ReplaceService)$"
    r"|^v1\.compute\.instances\.(?:insert|delete|start|stop|reset)$"
    r"|^v1\.compute\.disks\.(?:insert|delete|resize)$"
    r"|^dns\.(?:managedZones\.(?:create|delete)|changes\.create)$")
_TIMESTAMP = re.compile(
    r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)")
_MAX_PAGES = 128
_MAX_ENTRIES = 10_000


def classify(method):
    if _POLICY.search(method or ""):
        return ChangeKind.POLICY
    if _RESOURCE.search(method or ""):
        return ChangeKind.RESOURCE
    return ChangeKind.UNCLASSIFIED  # e.g. cloudsql.instances.update: tier, network and flags alike


def _time_parts(text):
    match = _TIMESTAMP.fullmatch(text) if isinstance(text, str) else None
    if not match:
        raise ContractError("Audit entry without a readable timestamp")
    base, fraction, zone = match.groups()
    precision = (fraction or "").ljust(9, "0")
    try:
        value = datetime.fromisoformat(base + "." + precision[:6] + ("+00:00" if zone == "Z" else zone))
    except ValueError:
        raise ContractError("Audit entry without a readable timestamp") from None
    return value.astimezone(UTC), precision[6:]


def parse_time(text):
    """RFC 3339 with up to nanoseconds, to an aware datetime (microseconds)."""
    return _time_parts(text)[0]


def _stamp(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class GcpAuditLogCollector:
    def __init__(self, feed, *, rest, clock, tenant_id, application_id, collector_id,
                 resources, delivery_lag=timedelta(minutes=10), lookback=timedelta(hours=1)):
        """``resources`` maps an audit ``resourceName`` to its (environment, resource UID)."""
        if not all(callable(getattr(feed, n, None)) for n in ("record",)):
            raise ContractError("Change feed required")
        if not isinstance(rest, GcpRest) or not callable(clock):
            raise ContractError("GCP REST access and trusted clock required")
        if type(resources) is not dict or not resources:
            raise ContractError("Resources mapped to (environment, resource UID) required")
        for name, (environment, uid) in resources.items():
            identifier(name, "resource name", limit=2048)
            if '"' in name or "\\" in name:
                raise ContractError("Resource name required")
            identifier(environment, "environment_id")
            identifier(uid, "resource UID")
        if not isinstance(delivery_lag, timedelta) or not timedelta(0) < delivery_lag <= timedelta(hours=24):
            raise ContractError("Bounded positive delivery lag required")
        if not isinstance(lookback, timedelta) or not timedelta(0) < lookback <= timedelta(hours=24):
            raise ContractError("Bounded positive audit lookback required")
        self.feed, self.rest, self.clock = feed, rest, clock
        self.tenant_id = identifier(tenant_id, "tenant_id")
        self.application_id = identifier(application_id)
        self.collector_id = identifier(collector_id, "collector_id")
        self.resources = dict(resources)
        self.lookback = lookback
        self.seen = {}

    @property
    def log_name(self):
        return f"projects/{self.rest.project}/logs/cloudaudit.googleapis.com%2Factivity"

    def _entries(self, names, since, until):
        wanted = " OR ".join(f'protoPayload.resourceName:"{n}"' for n in names)
        body = {"resourceNames": [f"projects/{self.rest.project}"], "orderBy": "timestamp asc",
                "pageSize": 1000,
                "filter": f'logName="{self.log_name}" AND timestamp>="{_stamp(since)}" AND '
                          f'timestamp<="{_stamp(until)}" AND ({wanted})'}
        if len(body["filter"].encode()) > 20_000:
            raise ContractError("Audit resource filter exceeds its bound")
        entries, cursors = [], set()
        for _ in range(_MAX_PAGES):
            page = self.rest.post(API, body)
            rows = page.get("entries", []) if type(page) is dict else None
            if type(rows) is not list or len(rows) > body["pageSize"] or any(type(row) is not dict for row in rows):
                raise ContractError("Malformed audit inventory page")
            entries.extend(rows)
            if len(entries) > _MAX_ENTRIES:
                raise ContractError("More audit entries than the bound")
            if "nextPageToken" not in page:
                return entries
            token = page["nextPageToken"]
            if (type(token) is not str or not 1 <= len(token) <= 8192
                    or not token.isascii() or not token.isprintable() or token in cursors):
                raise ContractError("Audit inventory cursor could not advance")
            cursors.add(token)
            body = {**body, "pageToken": token}
        raise ContractError("Audit inventory has too many pages")

    @staticmethod
    def _owner(name, names):
        """The registered resource ``name`` is, or lies below."""
        found = [n for n in names if name == n or name.startswith(n + "/")]
        return max(found, key=len) if found else None

    def poll(self, *, cause=None):
        """Record observed writes; do not certify coverage or advance a barrier."""
        now = utc(self.clock())
        cutoff = now - self.lookback
        self.seen = {key: prior for key, prior in self.seen.items() if prior[0].observed_at >= cutoff}
        recorded = []
        by_environment = {}
        for name, (environment, uid) in sorted(self.resources.items()):
            by_environment.setdefault(environment, []).append(name)
        for environment, names in sorted(by_environment.items()):
            for entry in self._entries(names, cutoff, now):
                if entry.get("logName") != self.log_name:
                    continue
                payload = entry.get("protoPayload")
                if type(payload) is not dict or type(payload.get("resourceName")) is not str:
                    raise ContractError("Malformed registered audit payload")
                status = payload.get("status", {})
                if type(status) is not dict or type(status.get("code", 0)) is not int:
                    raise ContractError("Malformed registered audit status")
                if status.get("code", 0):
                    continue  # Google refused the call: nothing changed
                owner = self._owner(payload["resourceName"], self.resources)
                if owner not in names:
                    continue
                timestamp, nanos = _time_parts(entry.get("timestamp"))
                if not cutoff <= timestamp <= now or (timestamp == now and nanos != "000"):
                    continue
                insert_id = entry.get("insertId")
                if type(insert_id) is not str or not 1 <= len(insert_id) <= 1024 or not insert_id.isprintable():
                    raise ContractError("Registered audit event identity required")
                method = payload.get("methodName")
                if method is not None and (type(method) is not str or not 1 <= len(method) <= 1024):
                    raise ContractError("Malformed registered audit operation")
                _, uid = self.resources[owner]
                identity = [self.log_name, _stamp(timestamp), nanos, insert_id, environment, uid]
                key = hashlib.sha256(canonical_json({"event": identity}, limit=8192).encode()).hexdigest()
                change = ChangeEvent(
                    f"{self.collector_id}:gcp-audit-v2:{key}", self.tenant_id,
                    self.application_id, classify(method), environment, uid, None, timestamp, cause)
                observed = (change, payload["resourceName"], method)
                if key in self.seen:
                    if self.seen[key] != observed:
                        raise ContractError("Registered audit event changed on replay")
                    continue
                if len(self.seen) >= _MAX_ENTRIES:
                    raise ContractError("Partial observation history exceeds its bound; coverage remains unknown")
                inserted = self.feed.record(change, collector_id=self.collector_id)
                self.seen[key] = observed
                if inserted is not False:
                    recorded.append(change)
        # Observation progress cannot certify that every earlier change arrived.
        return tuple(recorded)
