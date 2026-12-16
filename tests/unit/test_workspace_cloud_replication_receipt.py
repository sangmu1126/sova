import json

import pytest
from psycopg.conninfo import make_conninfo
from qualification_workspace_cloud import read_workspace_cloud_peer, require_workspace_cloud_pair


@pytest.mark.parametrize("provider", ["aws", "gcp"])
def test_cloud_replication_receipt_accepts_only_a_private_scoped_source(tmp_path, provider):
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
        "provider": provider, "tenant": "personal", "run": "workspace-" + "1" * 32,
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
    with pytest.raises(ValueError, match="run-owned cloud app peer"):
        read(config=peer | {"provider": "azure"})
    passfile.write_text(expected_passfile + "other.example:15432:postgres:postgres:extra\n")
    with pytest.raises(ValueError, match="only the registered"):
        read()


@pytest.mark.parametrize(("source_provider", "target_provider"), [("aws", "gcp"), ("gcp", "aws")])
def test_cloud_subscription_uses_only_the_other_peers_registered_loopback_relay(tmp_path, source_provider, target_provider):
    ca = tmp_path / "target-ca.pem"
    ca.write_text("fixture CA")
    config = {"provider": target_provider, "tenant": "personal", "run": "workspace-" + "1" * 32,
        "database": "target_orders", "role": "orders_user", "password": "a" * 40, "app_token": "b" * 40,
        "app_port": 18080, "app_name": "target.example", "app_ca": str(ca), "app_digest": "sha256:" + "1" * 64}
    source = config | {"provider": source_provider, "database": "source_orders", "password": "s" * 40,
        "app_port": 18081, "app_name": "source.example", "app_ca": str(tmp_path / "source-ca.pem"),
        "replication_dsn": make_conninfo(host="db.source.example", hostaddr="127.0.0.1", dbname="source_orders")}
    settings = {"host": "db.source.example", "hostaddr": "127.0.0.1", "port": 15443, "dbname": "source_orders",
        "user": "sova_trial_replica", "passfile": "/etc/sova-pg/replication.pgpass", "sslmode": "verify-full",
        "sslrootcert": "/etc/sova-pg/replication-ca.pem", "connect_timeout": 5}
    receipt = tmp_path / "cloud-target.json"
    receipt.touch(mode=0o600)

    def read(**params):
        receipt.write_text(json.dumps(config | {"subscription_dsn": make_conninfo(**(settings | params))}))
        return read_workspace_cloud_peer(receipt, "target")

    require_workspace_cloud_pair(source, read())
    with pytest.raises(ValueError, match="independent cloud peers"):
        require_workspace_cloud_pair(source | {"provider": target_provider}, read())
    with pytest.raises(ValueError, match="reach the enrolled publisher"):
        require_workspace_cloud_pair(source, read(host="other.example"))
    for changed in ({"hostaddr": "192.0.2.33"}, {"port": 5432}, {"password": "inline"}, {"sslmode": "require"},
                    {"dbname": "postgres"}, {"user": "postgres"}, {"passfile": "/tmp/other"}):
        with pytest.raises(ValueError, match="private TLS relay"):
            read(**changed)
