"""The approved image-only repair of a real order app and its separate TLS database."""

from contextlib import contextmanager
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from secrets import token_urlsafe
import subprocess
from time import monotonic, sleep

import httpx
from psycopg.conninfo import make_conninfo

from qualification_kind_harbor import REPOSITORY
from qualification_kind_scanner import LiveScannedDeployment, _sha
from qualification_postgres import certificates
from sova.adapters.sandbox.trivy_image import project_alpine_python_scan
from sova.domain.contracts import ContractError
from sova.qualification.order_schema import SCHEMA
from sova_security.adapters.vulnerability_reports import cyclone_inventory
from sova_security.domain.assessment import ScannerProfile, Severity


class LiveScannedOrderDeployment(LiveScannedDeployment):
    health_path = "healthz"

    def __init__(self, *, tenant, real_harbor=False, **kwargs):
        self.tenant = tenant
        self.real_harbor = real_harbor
        super().__init__(tenant=tenant, **kwargs)

    def _require_clean_images(self):
        self.scan_root = self.assets / "trivy-current"
        self.pins = json.loads((self.scan_root / "pins.json").read_text())
        self.database = self.scan_root / "cache/db/trivy.db"
        if _sha(self.scanner) != self.pins["scanner"] or _sha(self.database) != self.pins["database_content"]:
            raise ContractError("Offline scanner or database bytes differ")
        self.reports, reviews, versions = {}, {}, set()
        for side, manifest in (("current", self.old_digest), ("candidate", self.new_digest)):
            report = self.scan_root / f"{side}.json"
            if _sha(report) != self.pins[side]:
                raise ContractError("Initial scan differs from its pinned report")
            document = json.loads(report.read_bytes())
            versions.add(document["Trivy"]["Version"])
            counts = dict.fromkeys((severity.name for severity in Severity), 0)
            for entry in document["Results"]:
                for finding in entry.get("Vulnerabilities", ()):
                    counts[finding["Severity"]] += 1
            observed = datetime.fromisoformat(document["CreatedAt"])
            database_deadline = datetime.fromisoformat(json.loads((self.scan_root / "db-metadata.json").read_bytes())["NextUpdate"])
            valid_until = min(database_deadline, observed + timedelta(minutes=15))
            if valid_until <= self.clock():
                raise ContractError("The order scan registration is stale")
            reviews[side] = {"manifest_digest": "sha256:" + manifest, "counts": counts,
                             "valid_until": valid_until.isoformat(),
                             "report_sha256": self.pins[side], "result": "fail" if any(counts.values()) else "pass"}
            self.reports[side] = report
        if len(versions) != 1 or reviews["current"]["counts"]["HIGH"] < 1 or reviews["candidate"]["result"] != "pass":
            raise ContractError("Expected matching scanner versions, a tracked baseline finding and a clean candidate")
        self.profile = ScannerProfile("local-offline-trivy", versions.pop(), self.pins["database_content"],
                                      True, False, False, tuple(Severity))
        return reviews

    def source_identity(self, side):
        image = json.loads((self.assets / side / "image.json").read_bytes())
        manifest = self.old_digest if side == "current" else self.new_digest
        recipe_sha = _sha(self.assets / side / "Dockerfile")
        if (image["manifest_digest"] != "sha256:" + manifest
                or image["sources_sha256"]["examples/order-canary/Dockerfile"] != recipe_sha):
            raise ContractError("Dockerfile binding differs from the measured order image")
        common = {path: value for path, value in image["sources_sha256"].items()
                  if path != "examples/order-canary/Dockerfile"}
        if side == "current":
            self.common_sources = common
        if common != self.common_sources:
            raise ContractError("Only the Dockerfile may differ between order app builds")
        return sha256(json.dumps(image["sources_sha256"], sort_keys=True).encode()).hexdigest()

    def verify_base_response(self):
        if json.loads(self.base_body) != {"application_id": self.application_id, "side": "target"}:
            raise ContractError("Unexpected baseline order app response")
        self.expected_body = self.base_body.encode()

    def load_rehearsal(self, _unused):
        self.changed_path = "Dockerfile"
        self.before_patch_bytes = (self.assets / "current/Dockerfile").read_bytes()
        self.patch_bytes = (self.assets / "candidate/Dockerfile").read_bytes()
        self.tests_digest = _sha(Path(__file__))
        self.egress_digest = sha256(b"local kind workload and offline scanner qualification").hexdigest()
        self.runner_digest = self.verifier_digest = self.pins["scanner"]
        self.proof_digests = {phase: self.pins[side] for phase, side in (("before", "current"), ("after", "candidate"))}
        if not self.real_harbor:
            return
        folder = self.assets / "order-harbor"
        binding = json.loads((self.assets / "order-harbor-binding.json").read_bytes())
        files = {name: folder / name for name in ("result.json", "Dockerfile", "test.sh", "task.toml", "selection.json")}
        if any(_sha(path) != binding["files_sha256"][name] for name, path in files.items()):
            raise ContractError("The local order Harbor output differs from the registered evidence")
        if files["Dockerfile"].read_bytes() != self.patch_bytes:
            raise ContractError("The runtime image recipe differs from the verified Harbor export")
        selection = json.loads(files["selection.json"].read_bytes())
        if (selection.get("decision") != "upgrade" or selection.get("candidate_sha256") != _sha(files["Dockerfile"])
                or selection.get("authorizes_execution") is not False):
            raise ContractError("The package selection does not bind the candidate source")
        self.tests_digest = _sha(files["test.sh"])
        self.egress_digest = _sha(files["task.toml"])
        self.runner_digest, self.verifier_digest = (binding[name] for name in ("runner_digest", "verifier_digest"))
        self.trial_bytes = files["result.json"].read_bytes()
        self.trial_digest = _sha(files["result.json"])
        self.task_checksum = binding["task_checksum"]
        self.registered_at = datetime.fromisoformat(binding["registered_at"])

    def scanner_input(self, inventory, side, report, earliest):
        raw = report.read_bytes()
        doc = json.loads(raw)
        observed = datetime.fromisoformat(doc["CreatedAt"])
        if observed < earliest or _sha(self.database) != self.pins["database_content"]:
            raise ContractError("Scan is from an older observation or another vulnerability database")
        inventory_path = self.assets / side / "installed-sbom.json"
        if _sha(inventory_path) != self.pins[side + "_sbom"]:
            raise ContractError("Independent installed-package inventory differs from its pin")
        inventory = cyclone_inventory(inventory_path.read_bytes(), scope=inventory.scope,
            resource_revision=inventory.resource_revision, source_digest=inventory.source_digest,
            image_digest=inventory.image_digest, configuration_digest=inventory.configuration_digest,
            collector_id="owned-offline-installed-packages", coverage=inventory.coverage,
            observed_at=observed, valid_until=inventory.valid_until)
        scan = project_alpine_python_scan(self.assets / (side + "-layout"), inventory=inventory,
            profile=self.profile, database_content_sha256=self.pins["database_content"], alpine_version="3.24.4",
            architecture="arm64", manifest_digest="sha256:" + inventory.image_digest, report=raw,
            report_digest=sha256(raw).hexdigest(), database_metadata=(self.scan_root / "db-metadata.json").read_bytes(),
            database_digest=self.pins["database"], now=self.clock() + timedelta(seconds=1))
        if side == "current":
            self.baseline_inventory = inventory
        return inventory, scan

    def review_previous_image(self):
        _, scan = self.scanner_input(self.baseline_inventory, "current",
            self.refresh("current", "restore-attempt"), self.clock() - timedelta(minutes=1))
        return {"result": "fail" if scan.findings else "pass"}

    def configure_workload(self, pod, application):
        super().configure_workload(pod, application)
        self.application_id = application
        self.token = token_urlsafe(40)
        ca_material = self.assets / "trial-pki"
        ca_material.mkdir(mode=0o700)
        host = f"orders-db.{self.namespace}.svc.cluster.local"
        certificates(ca_material, peer_hostname=host)
        db = self.import_image(self.assets / "postgres-layout", "postgres")
        if db != self.pins["postgres_manifest"]:
            raise ContractError("The owned PostgreSQL image differs from its pinned manifest")
        admin, password = token_urlsafe(40), token_urlsafe(40)
        initial = SCHEMA + (
            f"CREATE ROLE orders_runtime LOGIN PASSWORD '{password}';\n"
            "GRANT SELECT, INSERT ON orders, idempotency_results, work_items TO orders_runtime;\n"
            "GRANT USAGE ON SEQUENCE order_number_seq TO orders_runtime;"
        )
        self._secret("db-config", {
            "server.pem": (ca_material / "server/server.pem").read_text(),
            "server-key.pem": (ca_material / "server/server-key.pem").read_text(),
            "pg_hba.conf": "local all postgres peer\nlocal all all reject\nhostssl all all all scram-sha-256 clientcert=verify-ca\n",
            "ca.pem": (ca_material / "ca.pem").read_text(), "admin": admin,
        })
        self._secret("db-bootstrap", {"initialize.sql": initial})
        db_label = {"app.kubernetes.io/name": "orders-db"}
        db_pod = {
            "metadata": {"name": "orders-db", "labels": db_label}, "kind": "Pod", "apiVersion": "v1",
            "spec": {"automountServiceAccountToken": False,
                     "securityContext": {"fsGroup": 70, "runAsUser": 70, "runAsGroup": 70, "runAsNonRoot": True,
                                         "seccompProfile": {"type": "RuntimeDefault"}},
                     "containers": [{
                         "name": "postgres", "image": REPOSITORY + "@sha256:" + db, "imagePullPolicy": "Never",
                         "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                             "capabilities": {"drop": ["ALL"]}},
                         "env": [{"name": key, "value": value} for key, value in {
                             "POSTGRES_PASSWORD_FILE": "/run/identity/admin",
                             "POSTGRES_INITDB_ARGS": "--auth-local=peer --auth-host=scram-sha-256 --data-checksums",
                             "PGDATA": "/var/lib/postgresql/data/pgdata",
                         }.items()],
                         "args": ["postgres", "-c", "ssl=on", "-c", "ssl_cert_file=/run/identity/server.pem",
                                  "-c", "ssl_key_file=/run/identity/server-key.pem", "-c", "ssl_ca_file=/run/identity/ca.pem",
                                  "-c", "hba_file=/run/identity/pg_hba.conf", "-c", "max_connections=24"],
                         "volumeMounts": [dict(name=name, mountPath=mount, readOnly=name.startswith("db-"))
                             for name, mount in (("db-config", "/run/identity"), ("db-bootstrap", "/docker-entrypoint-initdb.d"),
                                                 ("data", "/var/lib/postgresql/data"), ("socket", "/var/run/postgresql"),
                                                 ("tmp", "/tmp"))],
                         "readinessProbe": {"tcpSocket": {"port": 5432}},
                     }],
                     "volumes": [self._volume("db-config"), self._volume("db-bootstrap"),
                                 *({"name": name, "emptyDir": {"sizeLimit": size}}
                                   for name, size in (("data", "128Mi"), ("socket", "2Mi"), ("tmp", "8Mi")))]},
        }
        service = {"metadata": {"name": "orders-db"}, "kind": "Service", "apiVersion": "v1",
                   "spec": {"selector": db_label, "ports": [{"port": 5432, "targetPort": 5432}]}}
        self.kube("-n", self.namespace, "create", "-f", "-", data=json.dumps(
            {"apiVersion": "v1", "kind": "List", "items": [service, db_pod]}))
        self.kube("-n", self.namespace, "wait", "pod/orders-db", "--for=condition=Ready", "--timeout=60s")
        dsn = make_conninfo(host=host, dbname="postgres", user="orders_runtime", password=password, connect_timeout=3,
                            sslmode="verify-full", sslrootcert="/run/sova/database-ca.pem", sslcert="/run/sova/database-client.pem",
                            sslkey="/run/sova/database-client-key.pem")
        self._secret("app-config", {
            "database-ca.pem": (ca_material / "ca.pem").read_text(),
            "database-client.pem": (ca_material / "client.pem").read_text(),
            "database-client-key.pem": (ca_material / "client-key.pem").read_text(), "client.token": self.token,
            "database.dsn": dsn, "config.json": json.dumps({
                "version": 1, "tenant_id": self.tenant, "application_id": application, "run_id": self.namespace,
                "side": "target", "deployment_digest": "sha256:" + self.old_digest,
                "expires_at": (self.clock() + timedelta(minutes=30)).isoformat(),
            }),
        })
        spec = pod["spec"]
        spec["securityContext"] = {"fsGroup": 10001, "seccompProfile": {"type": "RuntimeDefault"}}
        spec["volumes"] = [self._volume("app-config")]
        container = spec["containers"][0]
        container["volumeMounts"] = [{"name": "app-config", "mountPath": "/run/sova", "readOnly": True}]
        container["resources"] = {"requests": {"cpu": "75m", "memory": "64Mi"}, "limits": {"cpu": "500m", "memory": "192Mi"}}

    def _secret(self, name, fields):
        self.kube("-n", self.namespace, "create", "-f", "-", data=json.dumps({
            "apiVersion": "v1", "kind": "Secret", "metadata": {"name": name}, "immutable": True, "stringData": fields,
        }))

    @staticmethod
    def _volume(name):
        return {"name": name, "secret": {"secretName": name, "defaultMode": 0o440}}

    @contextmanager
    def business_client(self):
        # This disposable forward is used only to drive orders. The rollout
        # reader has a separate restricted credential and obtains the image ID.
        with (self.assets / "business-forward.log").open("w+") as output:
            process = subprocess.Popen(["kubectl", "--kubeconfig", self.kubeconfig, "--context", self.context,
                "-n", self.namespace, "port-forward", "--address", "127.0.0.1", "service/health", ":8080"],
                stdout=output, stderr=subprocess.STDOUT)
            try:
                deadline = monotonic() + 7
                while monotonic() < deadline:
                    log = (self.assets / "business-forward.log").read_text()
                    address = re.search(r"Forwarding from 127\.0\.0\.1:([0-9]+) -> 8080", log)
                    if address:
                        with httpx.Client(base_url="http://127.0.0.1:" + address[1], trust_env=False, timeout=3,
                                headers={"Authorization": "Bearer " + self.token, "X-Qualification-Tenant": self.tenant,
                                         "X-Qualification-Run": self.namespace}) as client:
                            yield client
                        return
                    if process.poll() is not None:
                        break
                    sleep(.1)
                raise RuntimeError("Local owned business forwarding did not become ready")
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)

    def verify_business_counts(self):
        query = ("SELECT (SELECT count(*) FROM orders), (SELECT count(*) FROM work_items), "
                 "(SELECT count(*) FROM idempotency_results)")
        count = self.kube("-n", self.namespace, "exec", "orders-db", "--", "psql", "-XAt", "-U", "postgres", "-c", query)
        if count.strip() != "2|2|2":
            raise ContractError("The two order keys must each match one order, work item and receipt")
