"""Export one registered durable queue's aggregate health in Prometheus text format."""

import argparse
from contextlib import closing
import sys

from psycopg import Error as PostgresError

from sova.adapters.kubernetes.https import private_text
from sova.domain.json_documents import json_document
from sova.qualification.order_intake import open_intake


_METRICS = (
    ("observed_timestamp_seconds", "PostgreSQL time of the last scoped primary observation."),
    ("accepted_orders", "Unconfirmed orders still eligible for processing."),
    ("review_orders", "Orders requiring review, including expired or exhausted work."),
    ("confirmed_orders", "Confirmed orders currently retained by this run."),
    ("oldest_accepted_seconds", "Age of the oldest eligible unconfirmed order."),
)


def collect(config):
    if type(config) is not dict or set(config) != {"tenant", "run", "intake"}:
        raise ValueError("Exact queue observer configuration required")
    with closing(open_intake(config["intake"], tenant=config["tenant"], run=config["run"])) as store:
        observation = store.queue_observation()
    lines = []
    for (suffix, help_text), value in zip(_METRICS, observation, strict=True):
        name = f"sova_order_intake_{suffix}"
        lines.extend((f"# HELP {name} {help_text}", f"# TYPE {name} gauge", f"{name} {value:f}"))
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    try:
        report = collect(json_document(private_text(args.config, limit=8192), 8192))
    except (OSError, ValueError, PostgresError):
        parser.exit(1, "Registered order queue observation unavailable\n")
    sys.stdout.write(report)


if __name__ == "__main__":
    main()
