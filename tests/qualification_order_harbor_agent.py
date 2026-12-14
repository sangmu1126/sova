"""Apply one pre-authorized package edit to the public order canary in Harbor."""

import hashlib
import json
import os
from pathlib import Path

from harbor.agents.base import BaseAgent

from sova.adapters.kubernetes.https import private_text


class OrderPackageAgent(BaseAgent):
    @staticmethod
    def name():
        return "sova-order-package-update"

    def version(self):
        return "1"

    async def setup(self, environment):
        result = await environment.exec(
            """set -eu
            test "$(id -u)" = 10001
            grep -Eq '^CapEff:[[:space:]]+0+$' /proc/self/status
            grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/self/status
            test ! -e /var/run/docker.sock
            test -z "${AWS_ACCESS_KEY_ID:-}${AZURE_OPENAI_API_KEY:-}${OPENAI_API_KEY:-}${VLLM_API_KEY:-}"
            test -z "$(ip -4 route)"
            if nc -w 1 192.0.2.1 443 </dev/null; then exit 1; fi""",
            timeout_sec=12, user="10001:10001",
        )
        if result.return_code != 0:
            raise RuntimeError("Owned order patch guest failed its isolation controls")

    async def run(self, instruction, environment, context):
        plan = Path(os.environ["SOVA_ORDER_HARBOR_INPUT"])
        raw = private_text(plan / "selection.json", limit=2048)
        decision = json.loads(raw)
        observed = hashlib.sha256(raw.encode()).hexdigest()
        if (observed != os.environ["SOVA_ORDER_SELECTION_SHA256"]
                or decision.get("decision") != "upgrade" or decision.get("public_fixture") != "order-canary"
                or decision.get("authorizes_execution") is not False):
            raise RuntimeError("The local decision does not select the registered package update")
        await environment.upload_file(plan / "before.Dockerfile", "/tmp/sova-order-before")
        await environment.upload_file(plan / "edit.json", "/tmp/sova-order-edit")
        result = await environment.exec(
            """set -eu
            umask 022
            python - <<'PY'
from hashlib import sha256
import json
from pathlib import Path

source = Path('/tmp/sova-order-before').read_bytes()
edit = json.loads(Path('/tmp/sova-order-edit').read_bytes())
before, after = edit['before'].encode(), edit['after'].encode()
assert len(source) <= 8192 and len(before) <= 768 and len(after) <= 768
assert sha256(source).hexdigest() == edit['before_sha256'] and source.count(before) == 1
updated = source.replace(before, after, 1)
assert sha256(updated).hexdigest() == edit['candidate_sha256']
with Path('/workspace/Dockerfile').open('xb') as output:
    output.write(updated)
PY""",
            timeout_sec=12, user="10001:10001",
        )
        if result.return_code != 0:
            raise RuntimeError("The approved package edit could not be generated in the guest")
        context.metadata = {"selection_sha256": observed, "operator_authorized_production": False}
