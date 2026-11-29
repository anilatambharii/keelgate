"""Start or stop Keelgate Cloud on this machine, with the one-click Demo page.

    uv run python deploy/docker/cloud/local.py up                  # build and start
    uv run python deploy/docker/cloud/local.py up --api-port 8001  # if port 8000 is taken
    uv run python deploy/docker/cloud/local.py down                # stop; the data is kept

The first ``up`` writes random secrets to ``~/keelgate-local.env``, outside the repository. Later
runs reuse them and add only what is missing. The database was created with those passwords, so
keep the file as long as you keep the data. Nothing here deletes data. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

DOCKER_DIR = Path(__file__).resolve().parents[1]
SECRET_NAMES = (
    "POSTGRES_ADMIN_PASSWORD",
    "KG_OWNER_PASSWORD",
    "KG_APP_PASSWORD",
    "KEELGATE_CP_SECRET_KEY",
    "KEELGATE_DEMO_TOKEN",
)
PORT_NAME = "KEELGATE_LOCAL_API_PORT"
WINDOWS_DOCKER = Path(r"C:\Program Files\Docker\Docker\resources\bin\docker.exe")


def read_env(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    pairs = (
        line.split("=", 1)
        for line in path.read_text(encoding="utf-8-sig").splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    return {name.strip(): value.strip() for name, value in pairs}


def prepare_env(path: Path, api_port: int | None = None) -> dict[str, str]:
    """Keep every value already there, generate the missing secrets, and remember the port."""
    values = read_env(path)
    wanted = dict(values)
    for name in SECRET_NAMES:
        if not wanted.get(name):
            wanted[name] = secrets.token_hex(32)  # hex: it goes into connection URLs unescaped
    if api_port is not None:
        wanted[PORT_NAME] = str(api_port)
    if wanted != values:
        path.write_text("".join(f"{k}={v}\n" for k, v in wanted.items()), encoding="utf-8")
        path.chmod(0o600)  # no effect on Windows, where the profile folder is already private
    return wanted


def find_docker() -> str:
    found = shutil.which("docker")
    if found:
        return found
    if WINDOWS_DOCKER.is_file():
        return str(WINDOWS_DOCKER)
    raise SystemExit("docker was not found: install Docker and start it")


def compose_command(docker: str, env_file: Path, action: str) -> list[str]:
    command = [docker, "compose", "--env-file", str(env_file)]
    for name in ("compose.cloud.yml", "compose.demo.yml"):
        command += ["-f", str(DOCKER_DIR / name)]
    if action == "up":
        return [*command, "up", "-d", "--build", "--wait", "control-plane", "dashboard"]
    return [*command, "down"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Keelgate Cloud on this machine.")
    parser.add_argument("action", choices=["up", "down"])
    parser.add_argument("--api-port", type=int, help="host port of the API (default 8000)")
    parser.add_argument("--env-file", type=Path, default=Path.home() / "keelgate-local.env")
    args = parser.parse_args(argv)

    values = prepare_env(args.env_file, args.api_port)
    docker = find_docker()
    # Docker's own helper programs sit beside it and must be findable too.
    env = {**os.environ, "PATH": f"{Path(docker).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
    command = compose_command(docker, args.env_file, args.action)
    code = subprocess.run(command, env=env, check=False).returncode  # noqa: S603
    if code == 0 and args.action == "up":
        print("\nDashboard: http://localhost:3000  (open Demo in the menu)")  # noqa: T201
        print(f"API:       http://localhost:{values.get(PORT_NAME, '8000')}")  # noqa: T201
    return code


if __name__ == "__main__":
    sys.exit(main())
