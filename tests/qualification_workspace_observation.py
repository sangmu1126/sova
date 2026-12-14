"""Publish an actual Linux target HTTPS measurement into the plan's read model."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from secrets import token_hex

import psycopg
from psycopg.conninfo import make_conninfo

from qualification_runtime import private_file

from sova.adapters.postgres_workload_telemetry import PostgresWorkloadTelemetry
from sova.domain.contracts import ResourceScope
from sova.domain.system_graph import Portability, ResourceKind, SystemResource
from sova.domain.telemetry import SpanObservation, WorkloadHealthEvent

LINUX_ORDER_LABEL = "Linux VM 주문 앱"
HEALTH_ROUTE = "/healthz"


class LinuxWorkloadObservation:
    def __init__(self, handoff, world, binding, telemetry_database):
        self.revision = binding["manifest_digest"].removeprefix("sha256:")
        self.scope = ResourceScope(handoff.tenant, handoff.app, world["target"].profile_id, "linux-target-orders")
        node = SystemResource("linux-target-orders", LINUX_ORDER_LABEL, self.scope, ResourceKind.SERVICE,
                              "Linux OCI", "local-linux-vm", self.revision, Portability.UNKNOWN)
        snapshot = world["snapshot"]
        deployment_uid = sha256((binding["network"] + ":linux-target-orders").encode()).hexdigest()
        world["snapshot"] = replace(snapshot, graph=replace(snapshot.graph, resources=(*snapshot.graph.resources, node)),
                                    resource_uids=(*snapshot.resource_uids, (node.node_id, deployment_uid)))

        dsn, ingest, reader = telemetry_database(handoff.tenant)
        self.writer = PostgresWorkloadTelemetry(lambda: psycopg.connect(dsn, user=ingest), tenant_id=handoff.tenant)
        read_dsn = private_file(handoff.directory / "workspace-observation-dsn", make_conninfo(dsn, user=reader))
        registration = private_file(handoff.directory / "workspace-observation.json", json.dumps({
            "version": 1, "applications": [{
                "tenant_id": self.scope.tenant_id, "application_id": self.scope.application_id,
                "health": None, "cost": None, "workload_health": [{
                    "environment_id": self.scope.environment_id, "resource_id": self.scope.resource_id,
                    "deployment_digest": self.revision, "health_route": HEALTH_ROUTE,
                    "valid_until": (handoff.clock() + timedelta(minutes=5)).isoformat(),
                }],
            }],
        }))
        handoff.environment.update(SOVA_OPERATIONAL_READ_MODELS_FILE=str(registration),
                                   SOVA_WORKLOAD_TELEMETRY_READ_DSN_FILE=str(read_dsn))

    def record(self, response, *, start_ns, end_ns):
        if (response.status_code, response.headers.get("x-sova-side"), response.headers.get("x-sova-deployment")) != (
                200, "target", "sha256:" + self.revision):
            raise ValueError("Expected actual HTTPS evidence for the registered destination image")
        trace, span = token_hex(16), token_hex(8)
        self.writer.record((
            SpanObservation(self.scope, self.revision, trace, span, start_ns, end_ns, response.status_code, HEALTH_ROUTE),
            WorkloadHealthEvent(self.scope, self.revision, trace, span, end_ns, "sova.workload.ready"),
        ))
