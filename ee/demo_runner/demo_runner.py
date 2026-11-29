# Copyright 2026 The Keelgate Authors. Proprietary: see ee/LICENSE.
"""The local demo runner: it runs ONE fixed paper-trade agent when the dashboard asks.

For a developer's machine only (ADR-0008). It is not part of the control plane, because agents run
outside it (ADR-0006), and no deployment file includes it.

What a caller can influence is deliberately tiny: which organisation's temporary API key the fixed
script uses. There is no command, code, URL or argument from the request. The control plane
address comes from this process's environment.

The key stays in memory for one run. The runner makes the key revoke itself when the run ends,
however it ends, and when the process is asked to stop. A killed process cannot do that: the
dashboard revokes leftovers before the next run, and the key expires after a day.

    GET  /healthz
    GET  /runs/latest?org_id=...    the organisation's latest run, and whether the runner is busy
    POST /runs                      {"org_id", "key_id", "api_key"}; one run at a time

Both ``/runs`` routes need ``Authorization: Bearer $KEELGATE_DEMO_TOKEN``. Standard library only.
"""

from __future__ import annotations

import asyncio
import hmac
import importlib.util
import json
import logging
import os
import signal
import sys
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import parse_qs, urlsplit

from keelgate.cloud import CloudAuthError, CloudClient

if TYPE_CHECKING:
    from types import FrameType, ModuleType

log = logging.getLogger("keelgate.demo_runner")

MIN_TOKEN_LENGTH: Final = 32
MAX_BODY_BYTES: Final = 4096
# How much of a refused request is still read, so that the refusal reaches the caller: closing a
# socket with unread data resets the connection instead.
MAX_DRAIN_BYTES: Final = 64 * 1024
MAX_FIELD_LENGTH: Final = 256
MAX_EVENTS: Final = 50
MAX_ERROR_LENGTH: Final = 300
DEFAULT_WAIT_S: Final = 600.0
# The control plane keeps an approval request open for 30 minutes.
MAX_WAIT_S: Final = 1500.0

Report = Callable[[dict[str, Any]], None]
# (control plane URL, API key, seconds to wait for a person, report) -> the example's exit code
Agent = Callable[[str, str, float, Report], int]
Revoke = Callable[[str, str], None]


class BusyError(Exception):
    """A run is already in progress."""


def load_example(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("cloud_governed_agent", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the demo agent from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def example_agent(example: ModuleType) -> Agent:
    def run(url: str, api_key: str, wait_s: float, report: Report) -> int:
        code: int = asyncio.run(
            example.run_agent(url, api_key, wait_s=wait_s, announce=lambda *_: None, report=report)
        )
        return code

    return run


def revoke_key(url: str, api_key: str) -> None:
    """Make the key revoke itself. A key that is already refused needs nothing more."""
    client = CloudClient(url, api_key)
    try:
        client.request("POST", "/v1/keys/self/revoke")
    except CloudAuthError as exc:
        if exc.code != "invalid_api_key":
            raise
    finally:
        client.close()


@dataclass
class Run:
    org_id: str
    key_id: str
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    state: str = "running"  # running | finished
    outcome: str | None = None  # completed | rejected | not_decided | expired | failed
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    key_revoked: bool = False
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def view(self) -> dict[str, Any]:
        """What the dashboard may see. The API key is not a field of a run."""
        return {
            "run_id": self.run_id,
            "key_id": self.key_id,
            "state": self.state,
            "outcome": self.outcome,
            "error": self.error,
            "events": list(self.events),
            "key_revoked": self.key_revoked,
            "started_at": self.started_at,
        }


# The example's exit codes.
EXIT_COMPLETED: Final = 0
EXIT_NOT_APPROVED: Final = 2
_UNAPPROVED: Final = {"REJECTED": "rejected", "PENDING": "not_decided", "EXPIRED": "expired"}


def _outcome(code: int, events: list[dict[str, Any]]) -> str:
    if code == EXIT_COMPLETED:
        return "completed"
    decisions = [e.get("decision") for e in events if e.get("type") == "decision"]
    if code != EXIT_NOT_APPROVED or not decisions:
        return "failed"
    return _UNAPPROVED.get(str(decisions[-1]), "failed")


class Runner:
    """Runs one demo at a time and remembers each organisation's latest run, in memory."""

    def __init__(
        self,
        control_plane_url: str,
        agent: Agent,
        *,
        wait_s: float = DEFAULT_WAIT_S,
        revoke: Revoke = revoke_key,
    ) -> None:
        self._url = control_plane_url
        self._agent = agent
        self._wait_s = min(max(wait_s, 1.0), MAX_WAIT_S)
        self._revoke = revoke
        self._lock = threading.Lock()
        self._latest: dict[str, Run] = {}
        self._active: tuple[Run, str] | None = None
        self._thread: threading.Thread | None = None

    def status(self, org_id: str) -> dict[str, Any]:
        with self._lock:
            run = self._latest.get(org_id)
            return {
                "run": None if run is None else run.view(),
                "busy": self._active is not None,
            }

    def start(self, *, org_id: str, key_id: str, api_key: str) -> dict[str, Any]:
        with self._lock:
            if self._active is not None:
                raise BusyError
            run = Run(org_id=org_id, key_id=key_id)
            self._active = (run, api_key)
            self._latest[org_id] = run
            view = run.view()
            self._thread = threading.Thread(
                target=self._execute, args=(run, api_key), name="demo-run", daemon=True
            )
            self._thread.start()
        return view

    def join(self, timeout: float) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _execute(self, run: Run, api_key: str) -> None:
        def report(event: dict[str, Any]) -> None:
            with self._lock:
                if len(run.events) < MAX_EVENTS:
                    run.events.append(dict(event))

        outcome, error = "failed", None
        try:
            code = self._agent(self._url, api_key, self._wait_s, report)
            outcome = _outcome(code, run.events)
        except Exception as exc:  # whatever happened, the key below must still be revoked
            error = f"{type(exc).__name__}: {exc}".replace(api_key, "[key]")[:MAX_ERROR_LENGTH]
            log.warning("demo run %s failed: %s", run.run_id, type(exc).__name__)
        finally:
            revoked = self._try_revoke(api_key)
            with self._lock:
                run.outcome, run.error, run.key_revoked = outcome, error, revoked
                run.state = "finished"
                self._active = None

    def _try_revoke(self, api_key: str) -> bool:
        try:
            self._revoke(self._url, api_key)
        except Exception as exc:
            log.warning("could not revoke the demo key: %s", type(exc).__name__)
            return False
        return True

    def shutdown(self) -> None:
        """Revoke the key of a run that is still going, before the process exits."""
        with self._lock:
            active = self._active
        if active is not None:
            self._try_revoke(active[1])


def _fields(body: bytes | None) -> dict[str, str] | None:
    """Exactly ``org_id``, ``key_id`` and ``api_key``, each a short string; otherwise ``None``."""
    try:
        parsed = None if body is None else json.loads(body)
    except ValueError:
        return None
    if not isinstance(parsed, dict) or set(parsed) != {"org_id", "key_id", "api_key"}:
        return None
    if not all(isinstance(v, str) and 0 < len(v) <= MAX_FIELD_LENGTH for v in parsed.values()):
        return None
    return parsed


def _handler(runner: Runner, token: str) -> type[BaseHTTPRequestHandler]:
    expected = f"Bearer {token}".encode()

    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # a client that stalls cannot hold a thread for ever

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            log.debug(format, *args)

        def _send(self, status: int, body: dict[str, Any]) -> None:
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def _error(self, status: int, code: str, message: str) -> None:
            self._send(status, {"error": {"code": code, "message": message}})

        def _authorised(self) -> bool:
            given = self.headers.get("Authorization", "").encode("utf-8", "replace")
            if hmac.compare_digest(given, expected):
                return True
            self._error(401, "unauthenticated", "the runner token is missing or wrong")
            return False

        def do_GET(self) -> None:
            parts = urlsplit(self.path)
            if parts.path == "/healthz":
                self._send(200, {"status": "ok"})
                return
            if not self._authorised():
                return
            org_ids = parse_qs(parts.query).get("org_id", [])
            if parts.path != "/runs/latest" or len(org_ids) != 1:
                self._error(404, "not_found", "not found")
                return
            self._send(200, runner.status(org_ids[0]))

        def do_POST(self) -> None:
            body = self._read_body()  # before any reply, including a refusal
            if not self._authorised():
                return
            if urlsplit(self.path).path != "/runs":
                self._error(404, "not_found", "not found")
                return
            fields = _fields(body)
            if fields is None:
                self._error(422, "invalid_input", "send exactly org_id, key_id and api_key")
                return
            try:
                view = runner.start(**fields)
            except BusyError:
                self._error(409, "demo_busy", "a demo run is already in progress")
                return
            self._send(201, {"run": view})

        def _read_body(self) -> bytes | None:
            """The request body, or ``None`` if it is missing, too large or unreadable."""
            try:
                length = int(self.headers.get("Content-Length", ""))
                if not 0 < length <= MAX_DRAIN_BYTES:
                    return None
                data = self.rfile.read(length)
            except (ValueError, OSError):
                return None
            return data if len(data) <= MAX_BODY_BYTES else None

    return Handler


def make_server(runner: Runner, token: str, host: str, port: int) -> ThreadingHTTPServer:
    if len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(f"KEELGATE_DEMO_TOKEN needs at least {MIN_TOKEN_LENGTH} characters")
    return ThreadingHTTPServer((host, port), _handler(runner, token))


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is noise
    here = Path(__file__).resolve().parent
    example = Path(os.environ.get("KEELGATE_DEMO_EXAMPLE", here / "cloud_governed_agent.py"))
    runner = Runner(
        os.environ["KEELGATE_DEMO_CONTROL_PLANE_URL"],
        example_agent(load_example(example)),
        wait_s=float(os.environ.get("KEELGATE_DEMO_WAIT_SECONDS", DEFAULT_WAIT_S)),
    )
    # Inside its container the runner listens on every interface; Compose publishes no port.
    server = make_server(
        runner,
        os.environ.get("KEELGATE_DEMO_TOKEN", ""),
        os.environ.get("KEELGATE_DEMO_HOST", "127.0.0.1"),
        int(os.environ.get("KEELGATE_DEMO_PORT", "8100")),
    )

    def stop(_signum: int, _frame: FrameType | None) -> None:
        runner.shutdown()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    log.info("demo runner ready")
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
