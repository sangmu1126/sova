"""Receive only synthetic, authenticated notifications in the isolated alert qualification."""

from contextlib import closing
from datetime import datetime
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import sqlite3
import ssl
from time import time


DATABASE = Path("/proof/notifications.sqlite")
RESTART_ALERTS = ("SovaSampledHealthErrors", "SovaSampledAttachmentErrors")


def initialize_receipts():
    with closing(sqlite3.connect(DATABASE)) as database:
        database.executescript("""
            CREATE TABLE IF NOT EXISTS receipts (delivery_id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS attempts (
                sequence INTEGER PRIMARY KEY, delivery_id TEXT NOT NULL, incident_id TEXT NOT NULL, status TEXT NOT NULL,
                environment TEXT NOT NULL, alert TEXT NOT NULL, resource TEXT NOT NULL,
                observed_at REAL NOT NULL, http_status INTEGER NOT NULL, new_receipt INTEGER NOT NULL
            );
        """)
    DATABASE.chmod(0o600)


def commit_notification(row, *, reopened):
    with closing(sqlite3.connect(DATABASE)) as database, database:
        database.execute("PRAGMA synchronous=FULL")
        addition = database.execute("INSERT INTO receipts VALUES (?) ON CONFLICT DO NOTHING", (row["delivery_id"],))
        new_receipt = addition.rowcount == 1
        lost_reply = not reopened and row["status"] == "firing" and row["alert"] in RESTART_ALERTS
        http_status = 503 if lost_reply else 204
        database.execute("""INSERT INTO attempts (delivery_id,incident_id,status,environment,alert,resource,observed_at,http_status,new_receipt)
            VALUES (:delivery_id,:incident_id,:status,:environment,:alert,:resource,:observed_at,:http_status,:new_receipt)""",
            row | {"http_status": http_status, "new_receipt": new_receipt})
    return http_status


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path == "/v1/traces":
            cert = self.connection.getpeercert()
            if ((('commonName', 'collector'),) not in cert.get('subject', ())
                    or not self.headers.get("Authorization", "").startswith("Bearer ")):
                self.send_error(403)
                return
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 65536 or len(self.rfile.read(size)) != size:
                    raise ValueError()
            except (TypeError, ValueError):
                self.send_error(400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path != "/alerts":
            self.send_error(404)
            return
        if ("DNS", "alertmanager-client.sova.internal") not in self.connection.getpeercert().get("subjectAltName", ()):
            self.send_error(403)
            return
        try:
            size = int(self.headers["content-length"])
            if not 0 < size <= 8192:
                raise ValueError()
            body = json.loads(self.rfile.read(size))
            item, = body["alerts"]
            labels = item["labels"]
            status = item["status"]
            assert body["truncatedAlerts"] == 0 and body["status"] == status and status in ("firing", "resolved")
            assert labels["sova_tenant_id"] == "tenant-qualification"
            scope = [labels[name] for name in ("sova_tenant_id", "sova_application_id", "sova_environment_id",
                                                "sova_resource_id", "sova_deployment_digest", "alertname")]
            fingerprint, began = item["fingerprint"], item["startsAt"]
            assert all(isinstance(value, str) and 0 < len(value) <= 128 for value in scope)
            assert re.fullmatch(r"[0-9a-f]{16}", fingerprint) and len(began) <= 40
            assert datetime.fromisoformat(began).tzinfo is not None
            incident = sha256(json.dumps([*scope, fingerprint, began]).encode()).hexdigest()
            identity = sha256(f"{incident}:{status}".encode()).hexdigest()
            row = {"status": status, "environment": labels["sova_environment_id"], "alert": labels["alertname"],
                   "resource": labels["sova_resource_id"], "observed_at": time(), "delivery_id": identity,
                   "incident_id": incident}
        except (AssertionError, KeyError, TypeError, ValueError):
            self.send_error(400)
            return
        self.send_response(commit_notification(row, reopened=self.server.receipts_reopened))
        self.send_header("Content-Length", "0")
        self.end_headers()


if __name__ == "__main__":
    reopened = DATABASE.exists()
    initialize_receipts()
    server = HTTPServer(("0.0.0.0", 9443), Receiver)
    server.receipts_reopened = reopened
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain("/tls/receiver.pem", "/tls/receiver.key")
    context.load_verify_locations("/tls/ca.pem")
    context.verify_mode = ssl.CERT_REQUIRED
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
