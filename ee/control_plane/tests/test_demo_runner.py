"""The local demo runner (ADR-0008) against a real control plane, and the key it gives up."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from keelgate_cloud.db import Database
from tests.harness import PASSWORD, live_server, unique_email
from tests.test_billing_support import billing_app

ROOT = Path(__file__).resolve().parents[3]
TOKEN = "t" * 48


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


demo = _load("demo_runner_under_test", ROOT / "ee" / "demo_runner" / "demo_runner.py")


@pytest.fixture(scope="module")
def stack(db: Database) -> Iterator[str]:
    with live_server(billing_app(db, public_url="http://127.0.0.1:0")) as base:
        yield base


class Org:
    """A signed-up organisation whose owner is cleared for explicit sign-off."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.http = httpx.Client(base_url=base, timeout=20)
        signup = self.http.post(
            "/api/signup",
            json={"org_name": "Demo Org", "email": unique_email("demo"), "password": PASSWORD},
        )
        assert signup.status_code == 201, signup.text
        self.org_id = signup.json()["org"]["id"]
        self.http.headers["Authorization"] = f"Bearer {signup.json()['token']}"
        me = self.http.get("/api/me").json()["user"]
        assert me["approval_tier"] == "ONE_CLICK", "an owner is not cleared by default"
        raised = self.http.patch(
            f"/api/users/{me['id']}", json={"approval_tier": "EXPLICIT_SIGNOFF"}
        )
        assert raised.status_code == 204

    def new_key(self) -> tuple[str, str]:
        created = self.http.post("/api/keys", json={"name": "demo", "expires_in_days": 1})
        assert created.status_code == 201, created.text
        return created.json()["id"], created.json()["key"]

    def whoami(self, key: str) -> int:
        return httpx.get(
            f"{self.base}/v1/whoami", headers={"Authorization": f"Bearer {key}"}
        ).status_code

    def pending(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = self.http.get("/api/approvals").json()["items"]
        return items

    def decide(self, action: str, request: dict[str, Any]) -> None:
        body: dict[str, Any] = {"note": "test"}
        if action == "approve":
            body["signoff_code"] = request["signoff_code"]
        done = self.http.post(f"/api/approvals/{request['request_id']}/{action}", json=body)
        assert done.status_code == 200, done.text


def wait_until(condition: Callable[[], Any], what: str, timeout: float = 40.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


def runner_for(base: str, wait_s: float = 40.0) -> Any:
    example = demo.load_example(ROOT / "examples" / "cloud_governed_agent.py")
    return demo.Runner(base, demo.example_agent(example), wait_s=wait_s)


def finished(runner: Any, org_id: str) -> dict[str, Any]:
    def done() -> dict[str, Any] | None:
        run = runner.status(org_id)["run"]
        return run if run["state"] == "finished" else None

    result: dict[str, Any] = wait_until(done, "the run to finish")
    return result


def actions(run: dict[str, Any]) -> list[str]:
    return [e["status"] for e in run["events"] if e["type"] == "action"]


# ------------------------------------------------------------------------------ self-revoke


def test_a_key_can_revoke_itself_and_only_itself(stack: str) -> None:
    org = Org(stack)
    _, first = org.new_key()
    _, second = org.new_key()
    done = httpx.post(f"{stack}/v1/keys/self/revoke", headers={"Authorization": f"Bearer {first}"})
    assert done.status_code == 200 and done.json() == {"revoked": True}
    assert org.whoami(first) == 401
    assert org.whoami(second) == 200


@pytest.mark.parametrize("header", [{}, {"Authorization": "Bearer kg_test_nope"}])
def test_self_revoke_needs_a_valid_key(stack: str, header: dict[str, str]) -> None:
    assert httpx.post(f"{stack}/v1/keys/self/revoke", headers=header).status_code == 401


def test_a_session_token_cannot_use_self_revoke(stack: str) -> None:
    org = Org(stack)
    assert org.http.post("/v1/keys/self/revoke").status_code == 401
    assert org.http.get("/api/me").status_code == 200


# ------------------------------------------------------------------------------ the runs


@pytest.mark.parametrize(
    ("action", "outcome", "last_actions"),
    [
        ("approve", "completed", ["APPROVAL_REQUIRED", "OK"]),
        ("reject", "rejected", ["DENIED", "APPROVAL_REQUIRED"]),
    ],
)
def test_a_person_decides_and_the_key_is_revoked(
    stack: str, action: str, outcome: str, last_actions: list[str]
) -> None:
    org = Org(stack)
    key_id, key = org.new_key()
    runner = runner_for(stack)
    runner.start(org_id=org.org_id, key_id=key_id, api_key=key)
    request = wait_until(org.pending, "the approval request")[0]
    assert runner.status(org.org_id)["busy"] is True
    org.decide(action, request)

    run = finished(runner, org.org_id)
    assert run["outcome"] == outcome, run
    assert actions(run)[-2:] == last_actions
    assert run["key_revoked"] is True
    assert org.whoami(key) == 401

    shown = json.dumps(runner.status(org.org_id))
    assert key not in shown
    assert request["signoff_code"] not in shown


def test_with_no_decision_the_trade_does_not_run_and_the_key_is_revoked(stack: str) -> None:
    org = Org(stack)
    key_id, key = org.new_key()
    runner = runner_for(stack, wait_s=1.0)
    runner.start(org_id=org.org_id, key_id=key_id, api_key=key)
    run = finished(runner, org.org_id)
    assert run["outcome"] == "not_decided", run
    assert actions(run) == ["OK", "OK", "DENIED", "APPROVAL_REQUIRED"]
    assert org.whoami(key) == 401


def test_a_crashing_agent_still_gives_up_its_key_and_hides_it(stack: str) -> None:
    org = Org(stack)
    key_id, key = org.new_key()

    def boom(url: str, api_key: str, wait_s: float, report: Any) -> int:
        raise RuntimeError(f"failed while using {api_key}")

    runner = demo.Runner(stack, boom)
    runner.start(org_id=org.org_id, key_id=key_id, api_key=key)
    run = finished(runner, org.org_id)
    assert run["outcome"] == "failed"
    assert key not in run["error"] and "[key]" in run["error"]
    assert run["key_revoked"] is True and org.whoami(key) == 401


def test_a_failed_revocation_is_reported_not_hidden() -> None:
    def refuse(url: str, api_key: str) -> None:
        raise ConnectionError

    runner = demo.Runner("http://nowhere.invalid", lambda *_: 0, revoke=refuse)
    runner.start(org_id="o", key_id="k", api_key="secret-key-value")
    run = finished(runner, "o")
    assert run["key_revoked"] is False


def test_one_run_at_a_time_and_each_org_sees_only_its_own() -> None:
    release = threading.Event()
    revoked: list[str] = []

    def slow(*_: Any) -> int:
        release.wait(10)
        return 0

    runner = demo.Runner("http://cp", slow, revoke=lambda _u, k: revoked.append(k))
    runner.start(org_id="org-a", key_id="ka", api_key="key-a")
    with pytest.raises(demo.BusyError):
        runner.start(org_id="org-b", key_id="kb", api_key="key-b")
    assert runner.status("org-b") == {"run": None, "busy": True}

    runner.shutdown()  # what SIGTERM does while a run is waiting
    assert revoked == ["key-a"]
    release.set()
    runner.join(10)
    assert runner.status("org-a")["busy"] is False


def test_the_wait_is_bounded() -> None:
    seen: list[float] = []

    def record(_u: str, _k: str, wait_s: float, _r: Any) -> int:
        seen.append(wait_s)
        return 0

    runner = demo.Runner("http://cp", record, wait_s=10**9, revoke=lambda *_: None)
    runner.start(org_id="o", key_id="k", api_key="key")
    runner.join(10)
    assert seen == [demo.MAX_WAIT_S]


# ------------------------------------------------------------------------------ the HTTP door


@pytest.fixture
def door() -> Iterator[tuple[str, list[str]]]:
    started: list[str] = []

    def agent(_u: str, api_key: str, *_: Any) -> int:
        started.append(api_key)
        return 0

    runner = demo.Runner("http://cp", agent, revoke=lambda *_: None)
    server = demo.make_server(runner, TOKEN, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", started
    finally:
        server.shutdown()
        server.server_close()


GOOD = {"org_id": "o", "key_id": "k", "api_key": "the-secret-key"}
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": TOKEN}]
)
def test_the_runner_refuses_a_caller_without_its_token(
    door: tuple[str, list[str]], headers: dict[str, str]
) -> None:
    base, started = door
    assert httpx.post(f"{base}/runs", json=GOOD, headers=headers).status_code == 401
    assert httpx.get(f"{base}/runs/latest?org_id=o", headers=headers).status_code == 401
    assert started == []


@pytest.mark.parametrize(
    "body",
    [
        {**GOOD, "command": "rm -rf /"},
        {**GOOD, "url": "http://evil.example"},
        {"org_id": "o", "key_id": "k"},
        {**GOOD, "api_key": ""},
        {**GOOD, "api_key": 5},
        {**GOOD, "api_key": "x" * 300},
        ["not", "an", "object"],
    ],
)
def test_the_runner_accepts_only_its_three_fields(door: tuple[str, list[str]], body: Any) -> None:
    base, started = door
    assert httpx.post(f"{base}/runs", json=body, headers=AUTH).status_code == 422
    assert started == []


def test_the_runner_refuses_an_oversized_or_malformed_body(door: tuple[str, list[str]]) -> None:
    base, started = door
    for content in (b"{" * 10_000, b"not json"):
        assert httpx.post(f"{base}/runs", content=content, headers=AUTH).status_code == 422
    assert started == []


def test_a_started_run_never_echoes_the_key(door: tuple[str, list[str]]) -> None:
    base, started = door
    created = httpx.post(f"{base}/runs", json=GOOD, headers=AUTH)
    assert created.status_code == 201
    latest = wait_until(
        lambda: httpx.get(f"{base}/runs/latest?org_id=o", headers=AUTH).json(), "status"
    )
    assert GOOD["api_key"] not in created.text + json.dumps(latest)
    wait_until(lambda: started, "the agent to start")
    assert httpx.get(f"{base}/healthz").json() == {"status": "ok"}
    assert httpx.get(f"{base}/elsewhere", headers=AUTH).status_code == 404


def test_the_runner_needs_a_long_token() -> None:
    with pytest.raises(ValueError, match="at least 32"):
        demo.make_server(demo.Runner("http://cp", lambda *_: 0), "short", "127.0.0.1", 0)
