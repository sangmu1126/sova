import asyncio
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from sova.adapters.otel_collector import TelemetryProducer
from sova.adapters.postgres_workload_telemetry import PostgresWorkloadTelemetry
from sova.domain.contracts import ResourceScope
from sova.service import telemetry_ingress


@pytest.fixture
def collector_producer():
    return TelemetryProducer(
        "collector", ResourceScope("tenant", "orders", "source", "app"), "b" * 64, 4318,
        "/secrets/collector.token", ("/health",), datetime(2027, 1, 1, tzinfo=UTC),
    )


@pytest.mark.parametrize("signal", ["traces", "logs"])
def test_collector_use_is_revoked_before_a_streamed_batch_can_be_projected(monkeypatch, signal, collector_producer):
    initial = "Bearer " + "a" * 48
    current = initial

    def unexpected(*args, **kwargs):
        pytest.fail("The revoked Collector must reach neither projection nor the database")

    writer = PostgresWorkloadTelemetry(unexpected, tenant_id="tenant")
    monkeypatch.setattr(telemetry_ingress, "project_otlp", unexpected)
    monkeypatch.setattr(telemetry_ingress, "project_otlp_health_events", unexpected)
    app = telemetry_ingress.create_telemetry_ingress((collector_producer,), lambda: current, writer)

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
def test_streamed_batch_rechecks_the_registration_against_its_writer_tenant(monkeypatch, signal, collector_producer):
    credential = "Bearer " + "a" * 48
    producer = collector_producer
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


@pytest.mark.parametrize("signal", ["traces", "logs"])
@pytest.mark.parametrize("chunk_delay, status", [(0.1, 200), (2.6, 408)])
def test_collector_rechecks_the_deadline_on_chunk_delivery(monkeypatch, signal, chunk_delay, status, collector_producer):
    credential = "Bearer " + "a" * 48
    projected = []

    def project(raw, *_args, **_kwargs):
        projected.append(raw)
        return ()

    def unexpected_db():
        pytest.fail("An empty projection must not reach the database")

    writer = PostgresWorkloadTelemetry(unexpected_db, tenant_id="tenant")
    monkeypatch.setattr(telemetry_ingress, "project_otlp", project)
    monkeypatch.setattr(telemetry_ingress, "project_otlp_health_events", project)
    app = telemetry_ingress.create_telemetry_ingress((collector_producer,), credential, writer)

    async def exercise():
        loop = asyncio.get_running_loop()
        real_time = loop.time
        elapsed = 0.0
        monkeypatch.setattr(loop, "time", lambda: real_time() + elapsed)

        async def body():
            yield b"a"
            delivered = loop.create_future()

            def finish():
                nonlocal elapsed
                elapsed += chunk_delay
                delivered.set_result(b"b")

            loop.call_soon(finish)
            yield await delivered

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://collector.local") as client:
            result = await client.post(f"/v1/{signal}", content=body(), headers={
                "Authorization": credential, "Content-Type": "application/x-protobuf", "Content-Length": "2",
            })
        assert result.status_code == status and result.content == b""

    asyncio.run(exercise())
    assert projected == ([b"ab"] if status == 200 else [])
