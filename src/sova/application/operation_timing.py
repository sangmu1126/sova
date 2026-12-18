"""Record optional, non-authorizing timings from the worker's monotonic clock."""

from contextlib import contextmanager
import logging
from time import monotonic_ns

log = logging.getLogger(__name__)


@contextmanager
def observe_duration(observer, action, phase):
    """Observe one call without changing its result or exception."""
    if observer is None:
        yield
        return
    start = monotonic_ns()
    try:
        yield
    finally:
        try:
            observer(action, phase, start, monotonic_ns() - start)
        except Exception:  # noqa: BLE001 - diagnostics must never change an effect's outcome
            log.warning("An operation timing could not be recorded")
