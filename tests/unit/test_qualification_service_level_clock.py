import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import httpx
import pytest

from sova.domain.contracts import ContractError, ResourceScope
from sova.domain.migration_program import MigrationProgramReference
from sova.qualification import service_level
from sova.qualification.service_level_https import _get_and_verify


@pytest.mark.parametrize("wall_lag,pass_expected", [(.015, True), (1.5, False), (-1.5, False)])
def test_both_clocks_must_reach_the_window_end_with_bounded_disagreement(monkeypatch, wall_lag, pass_expected):
    start = datetime(2026, 12, 16, tzinfo=UTC)
    ticks = 0

    class WallClock:
        fromisoformat = staticmethod(datetime.fromisoformat)

        @staticmethod
        def now(_timezone):
            elapsed = ticks / 1_000_000_000
            return start + timedelta(seconds=elapsed - (wall_lag if elapsed >= 10 else 0))

    def sleep(seconds):
        nonlocal ticks
        ticks += round(seconds * 1_000_000_000)

    monkeypatch.setattr(service_level, "datetime", WallClock)
    monkeypatch.setattr(service_level, "sleep", sleep)
    monkeypatch.setattr(service_level, "monotonic_ns", lambda: ticks)
    policy = {"probe_sha256": "a" * 64, "window_seconds": 10, "minimum_requests": 2, "latency_ms": 500,
              "maximum_error_ppm": 0, "minimum_within_latency_ppm": 1_000_000, "maximum_traffic_drop_ppm": 0}
    reference = MigrationProgramReference("b" * 64, "run", "cutover", "postcheck")
    scope = ResourceScope("tenant", "app", "onprem", "orders")
    if pass_expected:
        observed, _ = service_level.measure_request_window(reference, scope, policy, requests=2, probe=lambda: True)
        assert (observed["requests"], observed["ended_at"], ticks) == (2, (start + timedelta(seconds=10)).isoformat(), 10_015_000_000)
    else:
        with pytest.raises(ContractError, match="clock differs"):
            service_level.measure_request_window(reference, scope, policy, requests=2, probe=lambda: True)


@pytest.mark.parametrize("elapsed,expected", [(0.49, True), (0.5, False), (0.51, False)])
def test_https_probe_checks_deadline_after_response_cleanup(monkeypatch, elapsed, expected):
    body = b"expected order readback"
    clock = 100.0

    class Response:
        status_code = 200
        headers = httpx.Headers({"x-sova-environment": "target"})

        async def aiter_raw(self, *, chunk_size):
            yield body

    class Client:
        @asynccontextmanager
        async def stream(self, method, url, *, headers, timeout):
            nonlocal clock
            yield Response()
            clock += elapsed

    async def run():
        loop = asyncio.get_running_loop()
        with monkeypatch.context() as patch:
            patch.setattr(loop, "time", lambda: clock)
            return await _get_and_verify(
                Client(), "https://orders.example.test/observed-order", headers={},
                expected_environment="target", expected_digest=sha256(body).hexdigest(), timeout=0.5,
            )

    assert asyncio.run(run()) is expected
