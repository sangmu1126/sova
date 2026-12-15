"""Private SQL tunnel bindings for the owned two-provider browser journey."""

import re

from psycopg.conninfo import conninfo_to_dict

from managed_postgres import managed_business
from sova.adapters.kubernetes.https import private_text
from sova.domain.json_documents import json_document


def managed_workspace_business(control_dsn, receipt_path):
    binding = json_document(private_text(receipt_path, limit=16384), 16384)
    if type(binding) is not dict or set(binding) != {"version", "source", "target", "sessions"} or binding["version"] != 1:
        raise ValueError("Exact owned private managed database binding required")
    source, target, sessions = binding["source"], binding["target"], binding["sessions"]
    if (type(source) is not str or type(target) is not str or {source, target} != {"aws", "gcp"}
            or type(sessions) is not dict or set(sessions) != {"aws", "gcp"}):
        raise ValueError("Two independent private managed database sessions required")
    hosts = {
        "aws": r"[a-z0-9-]+\.[a-z0-9]+\.ap-northeast-2\.rds\.amazonaws\.com",
        "gcp": r"(?:[a-z0-9-]+\.){2,5}sql\.goog\.?",
    }
    ports = set()
    for provider, session in sessions.items():
        parsed = conninfo_to_dict(session)
        if (set(parsed) != {"host", "hostaddr", "port", "user", "password", "dbname", "sslmode", "sslrootcert",
                           "connect_timeout", "gssencmode"}
                or (parsed["hostaddr"], parsed["sslmode"], parsed["dbname"], parsed["gssencmode"]) != (
                    "127.0.0.1", "verify-full", "postgres", "disable")
                or not re.fullmatch(hosts[provider], parsed["host"])
                or parsed["user"] != {"aws": "sova_owner", "gcp": "postgres"}[provider]
                or not parsed["password"] or not re.fullmatch(r"[0-9]{4,5}", parsed["port"])
                or not 1024 <= int(parsed["port"]) <= 65535 or not parsed["sslrootcert"].startswith("/")):
            raise ValueError("Managed database must use the registered provider name and owned private TLS tunnel")
        ports.add(parsed["port"])
    if len(ports) != 2:
        raise ValueError("Provider tunnels must have distinct loopback listeners")
    business = managed_business(control_dsn, sessions[source], None, target=sessions[target], separate_credentials=True)
    try:
        with business["connect"](business["names"]["src"]) as conn:
            # The adapter conformance fixture seeds explicit IDs. Its sequence
            # probe is independent; the HTTP canary allocates the next real ID.
            conn.execute("SELECT setval('order_number_seq', (SELECT max(id) FROM orders), true)")
    except BaseException:
        business["release"]()
        raise
    business["workspace_managed_providers"] = {"source": source, "target": target}
    return business
