"""Export one registered durable queue's aggregate health in Prometheus text format."""

import argparse
from contextlib import closing
from ipaddress import ip_address
import ssl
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


def open_observation(config):
    if type(config) is not dict or set(config) - {"require_metrics_projection"} != {"tenant", "run", "intake"}:
        raise ValueError("Exact queue observer configuration required")
    # Each scrape and readiness check performs one short read on a single connection.
    return closing(open_intake(config["intake"], tenant=config["tenant"], run=config["run"], use_pool=False))


def collect(config):
    with open_observation(config) as store:
        observation = store.queue_observation(require_projection=config.get("require_metrics_projection", False))
    lines = []
    for (suffix, help_text), value in zip(_METRICS, observation, strict=True):
        name = f"sova_order_intake_{suffix}"
        lines.extend((f"# HELP {name} {help_text}", f"# TYPE {name} gauge", f"{name} {value:f}"))
    return "\n".join(lines) + "\n"


def scrape_application(config):
    from fastapi import FastAPI, Request, Response

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)

    @app.get("/metrics")
    def scrape(request: Request):
        headers = {"cache-control": "no-store", "x-content-type-options": "nosniff"}
        if request.url.query:
            return Response(status_code=400, headers=headers)
        try:
            report = collect(config)
        except (OSError, ValueError, PostgresError):
            return Response(status_code=503, headers=headers)
        headers["content-type"] = "text/plain; version=0.0.4; charset=utf-8"
        return Response(content=report, headers=headers)

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--serve", action="store_true", help="Serve fresh scrapes over mutually authenticated TLS")
    mode.add_argument("--check", action="store_true", help="Check the scoped metrics login without counting orders")
    parser.add_argument("--require-metrics-projection", action="store_true",
                        help="Require an explicit metrics-only PostgreSQL login configuration")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=9444, type=int)
    for option in ("cert-file", "key-file", "client-ca-file"):
        parser.add_argument("--" + option)
    args = parser.parse_args()
    try:
        config = json_document(private_text(args.config, limit=8192), 8192)
        if (args.require_metrics_projection or args.check) and (
            type(config) is not dict or config.get("require_metrics_projection") is not True
        ):
            parser.error("The order observer requires require_metrics_projection=true")
        if args.serve:
            import uvicorn

            if not (args.cert_file and args.key_file and args.client_ca_file and 1 <= args.port <= 65535):
                parser.error("A server certificate, key, dedicated collector CA and valid port are required")
            uvicorn.run(scrape_application(config), host=str(ip_address(args.host)), port=args.port,
                        ssl_certfile=args.cert_file, ssl_keyfile=args.key_file, ssl_ca_certs=args.client_ca_file,
                        ssl_cert_reqs=ssl.CERT_REQUIRED, proxy_headers=False, server_header=False,
                        access_log=False, log_config=None, limit_concurrency=8, timeout_keep_alive=2,
                        timeout_graceful_shutdown=6)
            return
        if args.cert_file or args.key_file or args.client_ca_file:
            parser.error("TLS arguments require --serve")
        if args.check:
            with open_observation(config) as store:
                if not store.queue_observation_ready():
                    raise ValueError("Registered metrics-only order observation required")
            return
        report = collect(config)
    except (OSError, ValueError, PostgresError):
        parser.exit(1, "Registered order queue observation unavailable\n")
    sys.stdout.write(report)


if __name__ == "__main__":
    main()
