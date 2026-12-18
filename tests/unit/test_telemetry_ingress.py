import asyncio
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from sova.adapters.otel_collector import TelemetryProducer
from sova.adapters.postgres_workload_telemetry import PostgresWorkloadTelemetry
from sova.domain.contracts import ResourceScope
from sova.service import telemetry_ingress


@pytest.mark.parametrize("signal", ["traces", "logs"])
def test_collector_use_is_revoked_before_a_streamed_batch_can_be_projected(monkeypatch, signal):
    initial = "Bearer " + "a" * 48
    current = initial
    producer = TelemetryProducer(
        "collector", ResourceScope("tenant", "orders", "source", "app"), "b" * 64, 4318,
        "/secrets/collector.token", ("/health",), datetime(2027, 1, 1, tzinfo=UTC),
    )

    def unexpected(*args, **kwargs):
        pytest.fail("The revoked Collector must reach neither projection nor the database")

    writer = PostgresWorkloadTelemetry(unexpected, tenant_id="tenant")
    monkeypatch.setattr(telemetry_ingress, "project_otlp", unexpected)
    monkeypatch.setattr(telemetry_ingress, "project_otlp_health_events", unexpected)
    app = telemetry_ingress.create_telemetry_ingress((producer,), lambda: current, writer)

    async def body():
        nonlocal current
        yield b"a"
        current = "Bearer " + "c" * 48
        yield b"b"

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://collector.local") as client:
            result = await client.post(f"/v1/{signal}", content=body(), headers={
                "Authorization": initial, "Content-Type": "application/x-protobuf", "Content-Length": "2",
            })
        assert result.status_code == 403 and result.content == b""

    asyncio.run(exercise())


@pytest.mark.parametrize("signal", ["traces", "logs"])
def test_streamed_batch_rechecks_the_registration_against_its_writer_tenant(monkeypatch, signal):
    credential = "Bearer " + "a" * 48
    producer = TelemetryProducer(
        "collector", ResourceScope("tenant", "orders", "source", "app"), "b" * 64, 4318,
        "/secrets/collector.token", ("/health",), datetime(2027, 1, 1, tzinfo=UTC),
    )
    active = (producer,)

    def unexpected(*args, **kwargs):
        pytest.fail("An unbound registration must reach neither projection nor the database")

    writer = PostgresWorkloadTelemetry(unexpected, tenant_id="tenant")
    monkeypatch.setattr(telemetry_ingress, "project_otlp", unexpected)
    monkeypatch.setattr(telemetry_ingress, "project_otlp_health_events", unexpected)
    app = telemetry_ingress.create_telemetry_ingress(active, credential, writer, load_producers=lambda: active)

    async def body():
        nonlocal active
        yield b"a"
        active = (replace(producer, scope=replace(producer.scope, tenant_id="other")),)
        yield b"b"

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://collector.local") as client:
            result = await client.post(f"/v1/{signal}", content=body(), headers={
                "Authorization": credential, "Content-Type": "application/x-protobuf", "Content-Length": "2",
            })
        assert result.status_code == 503 and result.content == b""

    asyncio.run(exercise())
