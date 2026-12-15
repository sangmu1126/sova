import json

import pytest
from psycopg.conninfo import make_conninfo
from qualification_workspace_cloud import read_workspace_cloud_peer


def test_cloud_replication_receipt_accepts_only_a_private_scoped_source(tmp_path):
    ca = tmp_path / "cloud-source-ca.pem"
    ca.write_text("fixture CA")
    passfile = tmp_path / "cloud-source-replication.pgpass"
    expected_passfile = "db.example:15432:source_orders:sova_trial_replica:" + "c" * 40 + "\n"
    passfile.write_text(expected_passfile)
    passfile.chmod(0o600)
    settings = {
        "host": "db.example", "hostaddr": "127.0.0.1", "port": 15432, "dbname": "source_orders",
        "user": "sova_trial_replica", "sslmode": "verify-full", "sslrootcert": str(ca),
        "passfile": str(passfile), "connect_timeout": 5, "options": "-c row_security=off",
    }
    peer = {
        "provider": "aws", "tenant": "personal", "run": "workspace-" + "1" * 32,
        "database": "source_orders", "role": "orders_user", "password": "a" * 40, "app_token": "b" * 40,
        "app_port": 18080, "app_name": "app.example", "app_ca": str(ca), "app_digest": "sha256:" + "1" * 64,
    }
    receipt = tmp_path / "cloud-source.json"
    receipt.touch(mode=0o600)

    def read(config=peer, parameters=settings):
        receipt.write_text(json.dumps(config | {"replication_dsn": make_conninfo(**parameters)}))
        return read_workspace_cloud_peer(receipt, "source")

    assert read()["replication_dsn"] == make_conninfo(**settings)
    for overrides in ({"sslmode": "require"}, {"hostaddr": "192.0.2.1"}, {"user": "postgres"},
                      {"password": "inline"}, {"passfile": str(tmp_path / "other")}, {"dbname": "postgres"}):
        with pytest.raises(ValueError, match="scoped loopback TLS"):
            read(parameters=settings | overrides)
    with pytest.raises(ValueError, match="scoped loopback TLS"):
        read(config=peer | {"provider": "gcp"})
    passfile.write_text(expected_passfile + "other.example:15432:postgres:postgres:extra\n")
    with pytest.raises(ValueError, match="only the registered"):
        read()
