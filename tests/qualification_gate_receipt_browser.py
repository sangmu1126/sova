"""Open a gate receipt from the actual admitted plan using Keycloak and Chromium."""

import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

from fastapi import FastAPI
import httpx

from qualification_orders import serve
from qualification_private_files import private_file
from qualification_workspace_oidc import CLIENT, identity_provider

from sova.service.api import create_app
from sova.service.auth import BearerAuthenticator
from sova.service.web import mount_workspace


def check_gate_receipt_in_browser(handoff, receipt, observations):
    evidence_root = Path(os.environ["SOVA_TEST_QUALIFICATION_ARTIFACTS"])
    directory = evidence_root / "gate-history-browser"
    directory.mkdir(mode=0o700)
    front = FastAPI()
    with serve(front) as origin:
        context = SimpleNamespace(origin=origin, tenant=handoff["tenant"], directory=directory, environment={},
                                  case_name="gate-history-browser")
        with identity_provider(context, startup_seconds=600) as idp:
            def jwks():
                response = httpx.get(context.environment["SOVA_OIDC_JWKS_URL"], timeout=3, trust_env=False)
                response.raise_for_status()
                return response.json()

            audience = "sova-control-plane"
            authenticate = BearerAuthenticator(issuer=idp["issuer"], audience=audience, fetch_jwks=jwks)
            api = create_app(handoff["plane"], authenticate, operational_reads=observations)
            mount_workspace(api, root=context.environment["SOVA_CONSOLE_ROOT"], origin=origin, issuer=idp["issuer"],
                            client_id=CLIENT, tenant_id=handoff["tenant"], audience=audience)
            front.mount("/", api)
            program, _, reference = handoff["program_gate"]
            config = {"origin": origin, "identityOrigin": idp["origin"], "user": idp["users"]["approver"],
                      "application": handoff["app"], "plan": handoff["plan"].plan_id, "receipt": receipt["receipt_sha256"],
                      "program": program.fingerprint, "run": reference.run_id,
                      "tools": os.environ["SOVA_TEST_RECOVERY_BROWSER_TOOLS"], "directory": str(directory),
                      "executable": os.environ["SOVA_TEST_RECOVERY_BROWSER_EXECUTABLE"]}
            completed = subprocess.run([os.environ["SOVA_TEST_RECOVERY_BROWSER_NODE"],
                str(Path(__file__).with_suffix(".mjs"))], input=json.dumps(config), capture_output=True, text=True, timeout=100)
            if completed.returncode:
                raise AssertionError("Gate history browser failed; inspect only its safe phase artifact")
            report = json.loads(completed.stdout)
            assert report["receipt_visible"] is True and report["evidence_count"] == receipt["evidence_count"]
            private_file(directory / "browser.json", json.dumps(report))
