"""End-to-end check of the local Demo page against running images, through the dashboard.

    python3 deploy/docker/cloud/demo-smoke.py [DASHBOARD_URL]

Signs up, grants clearance, starts the demo, approves the parked trade and checks that the run
completed, that the temporary key was revoked, and that no response carried it. Standard library
only. Prints no secrets.
"""

from __future__ import annotations

import json
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:3000").rstrip("/")
# A whole agent key: its prefix alone (as the key list shows it) is much shorter than this.
FULL_KEY = re.compile(r"kg_(?:test|live)_[A-Za-z0-9_-]{24,}")
cookie = ""
responses: list[str] = []


def call(method: str, path: str, body: Any = None, origin: str = BASE) -> tuple[int, Any]:
    global cookie
    headers = {"origin": origin, "content-type": "application/json"}
    if cookie:
        headers["cookie"] = cookie
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, text = response.status, response.read().decode()
            session = response.headers.get("set-cookie", "")
    except urllib.error.HTTPError as error:
        status, text, session = error.code, error.read().decode(), ""
    if session.startswith("kg_session="):
        cookie = session.split(";", 1)[0]
    responses.append(text)
    return status, json.loads(text) if text else None


def check(condition: bool, what: str) -> None:
    if not condition:
        raise SystemExit(f"demo smoke: {what}")


def wait_for(what: str, probe: Callable[[], Any], timeout: float = 90.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(1)
    raise SystemExit(f"demo smoke: timed out waiting for {what}")


def latest_run() -> dict[str, Any]:
    status, body = call("GET", "/bff/demo")
    check(status == 200 and body["run"] is not None, f"demo status got {status} {body}")
    run: dict[str, Any] = body["run"]
    return run


def waiting_request() -> str | None:
    run = latest_run()
    check(run["state"] == "running", f"the run ended early: {run}")
    found = [e["request_id"] for e in run["events"] if e["type"] == "waiting"]
    return found[0] if found else None


def finished_run() -> dict[str, Any] | None:
    run = latest_run()
    return run if run["state"] == "finished" else None


def main() -> None:
    suffix = secrets.token_hex(4)
    status, _ = call(
        "POST",
        "/auth/signup",
        {
            "org_name": f"Demo smoke {suffix}",
            "email": f"demo-{suffix}@example.com",
            "password": secrets.token_urlsafe(24),
        },
    )
    check(status == 200, f"sign-up got {status}")

    status, demo = call("GET", "/bff/demo")
    check(status == 200 and demo["run"] is None, f"demo status got {status} {demo}")
    check(demo["approval_tier"] == "ONE_CLICK", "an owner should not be cleared by default")
    status, _ = call("POST", "/bff/demo", {}, origin="https://evil.example")
    check(status == 403, f"a cross-origin start got {status}")

    _, me = call("GET", "/bff/api/me")
    status, _ = call(
        "PATCH", f"/bff/api/users/{me['user']['id']}", {"approval_tier": "EXPLICIT_SIGNOFF"}
    )
    check(status == 204, f"raising clearance got {status}")

    status, started = call("POST", "/bff/demo", {})
    check(status == 201, f"starting the demo got {status} {started}")

    request_id = wait_for("the run to need a person", waiting_request)
    status, again = call("POST", "/bff/demo", {})
    check(status == 409, f"a second run at once got {status} {again}")
    _, inbox = call("GET", "/bff/api/approvals?status=PENDING")
    parked = next(i for i in inbox["items"] if i["request_id"] == request_id)
    status, _ = call(
        "POST",
        f"/bff/api/approvals/{request_id}/approve",
        {"signoff_code": parked["signoff_code"], "note": "demo smoke"},
    )
    check(status == 200, f"approving got {status}")

    run = wait_for("the run to finish", finished_run)
    check(run["outcome"] == "completed", f"the run did not complete: {run}")
    check(run["key_revoked"] is True, "the temporary key was not revoked")
    _, keys = call("GET", "/bff/api/keys")
    check(len(keys["items"]) == 1, f"expected one key, found {len(keys['items'])}")
    check(bool(keys["items"][0]["revoked_at"]), "the demo key is still active")
    check(not any(FULL_KEY.search(r) for r in responses), "a response carried a full key")
    print("demo smoke: ok")


if __name__ == "__main__":
    main()
