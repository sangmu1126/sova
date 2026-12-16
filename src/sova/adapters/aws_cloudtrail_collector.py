"""Partial change observations; never an environment-completeness barrier.

CloudTrail management-event lookup has delayed delivery and limited registered-resource coverage. A delay allowance is not a delivery-completeness guarantee.
This collector records observed events, but never advances a change-feed
watermark. Admission needs a separately qualified, authenticated coverage
barrier for every relevant change channel. Late events remain useful for
invalidation; absent events never mean that the environment was unchanged.
"""

from datetime import timedelta
import hashlib
import json

from sova.domain.change_impact import ChangeEvent, ChangeKind
from sova.domain.contracts import ContractError, identifier, utc

POLICY_CALLS = frozenset({
    "PutBucketPolicy", "DeleteBucketPolicy", "PutBucketAcl", "PutPublicAccessBlock",
    "DeletePublicAccessBlock", "PutBucketOwnershipControls", "DeleteBucketOwnershipControls",
    "AuthorizeSecurityGroupIngress", "RevokeSecurityGroupIngress",
    "AuthorizeSecurityGroupEgress", "RevokeSecurityGroupEgress",
    "ModifySecurityGroupRules", "AddRoleToDBInstance", "RemoveRoleFromDBInstance",
})
RESOURCE_CALLS = frozenset({
    "CreateBucket", "DeleteBucket", "PutBucketVersioning", "PutBucketEncryption",
    "DeleteBucketEncryption", "PutObjectLockConfiguration", "PutBucketLifecycle",
    "PutBucketLifecycleConfiguration", "DeleteBucketLifecycle", "PutBucketReplication",
    "DeleteBucketReplication", "CreateDBInstance", "DeleteDBInstance", "RebootDBInstance",
    "StartDBInstance", "StopDBInstance", "RestoreDBInstanceFromDBSnapshot",
    "RestoreDBInstanceToPointInTime", "PromoteReadReplica",
    "RunInstances", "TerminateInstances", "StartInstances", "StopInstances", "RebootInstances",
    "CreateVolume", "DeleteVolume",
})
_MAX_PAGES = 200
_MAX_EVENTS = 10_000


def classify(event_name):
    if event_name in POLICY_CALLS:
        return ChangeKind.POLICY
    if event_name in RESOURCE_CALLS:
        return ChangeKind.RESOURCE
    return ChangeKind.UNCLASSIFIED  # e.g. ModifyDBInstance: class, network or roles alike


class AwsCloudTrailCollector:
    def __init__(self, feed, *, cloudtrail, clock, tenant_id, application_id, collector_id,
                 resources, delivery_lag=timedelta(minutes=15), lookback=timedelta(hours=1)):
        """``resources`` maps a CloudTrail resource name (bucket name, DB
        instance identifier) to its (environment, resource UID)."""
        if not all(callable(getattr(feed, n, None)) for n in ("record",)):
            raise ContractError("Change feed required")
        if not callable(getattr(cloudtrail, "get_paginator", None)) or not callable(clock):
            raise ContractError("CloudTrail client and trusted clock required")
        if type(resources) is not dict or not resources:
            raise ContractError("Resources mapped to (environment, resource UID) required")
        for name, (environment, uid) in resources.items():
            identifier(name, "resource name", limit=2048)
            identifier(environment, "environment_id")
            identifier(uid, "resource UID")
        if not isinstance(delivery_lag, timedelta) or not timedelta(0) < delivery_lag <= timedelta(hours=24):
            raise ContractError("Bounded positive delivery lag required")
        if not isinstance(lookback, timedelta) or not timedelta(0) < lookback <= timedelta(hours=24):
            raise ContractError("Bounded positive audit lookback required")
        self.feed, self.cloudtrail, self.clock = feed, cloudtrail, clock
        self.tenant_id = identifier(tenant_id, "tenant_id")
        self.application_id = identifier(application_id)
        self.collector_id = identifier(collector_id, "collector_id")
        self.resources = dict(resources)
        self.lookback = lookback
        # One provider event may affect multiple registered resources, even in
        # different environments. Dedupe the binding, never the provider ID alone.
        self.seen = {}

    def _events(self, name, since, now):
        pages = self.cloudtrail.get_paginator("lookup_events").paginate(
            LookupAttributes=[{"AttributeKey": "ResourceName", "AttributeValue": name}],
            StartTime=since, EndTime=now)
        entries = []
        unfinished = False
        for count, page in enumerate(pages, 1):
            if count > _MAX_PAGES:
                raise ContractError("CloudTrail inventory has too many pages")
            rows = page.get("Events", []) if type(page) is dict else None
            if type(rows) is not list or len(rows) > 50 or any(type(row) is not dict for row in rows):
                raise ContractError("Malformed CloudTrail inventory page")
            if type(page.get("NextToken", "")) is not str:
                raise ContractError("Malformed CloudTrail continuation")
            unfinished = bool(page.get("NextToken"))
            entries.extend(rows)
        if unfinished:
            raise ContractError("CloudTrail inventory stopped before its final page")
        return entries

    @staticmethod
    def _write_metadata(event, name):
        read_only = event.get("ReadOnly")
        if read_only not in ("true", "false"):
            raise ContractError("CloudTrail event access classification is missing")
        if read_only == "true":
            return None
        resources = event.get("Resources")
        if type(resources) is not list or any(type(resource) is not dict for resource in resources):
            raise ContractError("Malformed CloudTrail resource binding")
        if not any(resource.get("ResourceName") == name for resource in resources):
            return None
        raw = event.get("CloudTrailEvent")
        if type(raw) is not str or not 1 <= len(raw.encode()) <= 256 * 1024:
            raise ContractError("Malformed CloudTrail event document")
        try:
            payload = json.loads(raw)
        except ValueError:
            raise ContractError("Malformed CloudTrail event document") from None
        if type(payload) is not dict:
            raise ContractError("Malformed CloudTrail event document")
        if payload.get("errorCode") or payload.get("readOnly") is True:
            return None
        event_id = identifier(event.get("EventId"), "CloudTrail event ID")
        event_name = identifier(event.get("EventName"), "CloudTrail event name")
        if payload.get("eventID", event_id) != event_id or payload.get("eventName", event_name) != event_name:
            raise ContractError("CloudTrail event identity conflicts with its envelope")
        return event_id, event_name, utc(event.get("EventTime"))

    def poll(self, *, cause=None):
        """Record observed writes; do not certify coverage or advance a barrier."""
        now = utc(self.clock())
        cutoff = now - self.lookback
        self.seen = {binding: prior for binding, prior in self.seen.items() if prior.observed_at >= cutoff}
        recorded = []
        for name, (environment, uid) in sorted(self.resources.items()):
            for event in self._events(name, cutoff, now):
                write = self._write_metadata(event, name)
                if write is None:
                    continue
                event_id, event_name, observed_at = write
                if not cutoff <= observed_at <= now:
                    continue
                binding = (event_id, environment, uid)
                binding_digest = hashlib.sha256(json.dumps(
                    binding, separators=(",", ":"), ensure_ascii=True,
                ).encode()).hexdigest()
                change = ChangeEvent(
                    f"{self.collector_id}:cloudtrail-v2:{binding_digest}", self.tenant_id,
                    self.application_id, classify(event_name), environment, uid, None, observed_at, cause)
                if binding in self.seen:
                    if self.seen[binding] != change:
                        raise ContractError("CloudTrail event binding changed on replay")
                    continue
                if len(self.seen) >= _MAX_EVENTS:
                    raise ContractError("Partial observation history exceeds its bound; coverage remains unknown")
                inserted = self.feed.record(change, collector_id=self.collector_id)
                self.seen[binding] = change
                if inserted is not False:
                    recorded.append(change)
        # Observation progress cannot certify that every earlier change arrived.
        return tuple(recorded)
