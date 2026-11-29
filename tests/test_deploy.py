"""Guardrails on the deployment files in ``deploy/``.

The static checks always run. The chart checks need a ``helm`` binary (on PATH, or named by
``HELM``); they are skipped without one unless ``KEELGATE_REQUIRE_HELM=1``, which CI sets.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
CHART = DEPLOY / "helm" / "keelgate-cloud"
CONTROL_PLANE_SRC = ROOT / "ee" / "control_plane" / "src" / "keelgate_cloud"
# Environment switches that weaken a safety control. No deployment file may set them.
FORBIDDEN_ENV = ("KEELGATE_CP_ALLOW_LIVE_STRIPE", "KEELGATE_CP_OIDC_ALLOW_HTTP")

pytestmark = pytest.mark.skipif(not DEPLOY.is_dir(), reason="not a repository checkout")


def _text_files(directory: Path) -> list[Path]:
    return [
        p
        for p in directory.rglob("*")
        if p.is_file() and not {".terraform", "__pycache__"} & set(p.parts) and p.suffix != ".md"
    ]


# ----------------------------------------------------------------------------------- static


def test_no_deployment_file_weakens_a_safety_switch() -> None:
    for path in _text_files(DEPLOY):
        text = path.read_text(encoding="utf-8")
        for name in FORBIDDEN_ENV:
            assert name not in text, f"{path.relative_to(ROOT)} mentions {name}"
        assert not re.search(r"(sk|rk)_live_[A-Za-z0-9]", text), f"live Stripe key in {path.name}"


@pytest.mark.parametrize("dockerfile", sorted((DEPLOY / "docker").glob("*.Dockerfile")), ids=str)
def test_dockerfiles_pin_bases_and_drop_root(dockerfile: Path) -> None:
    lines = dockerfile.read_text(encoding="utf-8").splitlines()
    bases = [line.split()[1] for line in lines if line.startswith("FROM ")]
    assert bases
    for base in bases:
        assert re.search(r"@sha256:[0-9a-f]{64}$", base), f"{base} is not pinned by digest"
    final_stage = lines[max(i for i, line in enumerate(lines) if line.startswith("FROM ")) :]
    users = [line.split()[1] for line in final_stage if line.startswith("USER ")]
    assert users and users[-1].split(":")[0] not in ("0", "root")
    assert dockerfile.with_name(dockerfile.name + ".dockerignore").is_file()


def test_compose_has_no_default_secrets_and_stays_on_localhost() -> None:
    text = (DEPLOY / "docker" / "compose.cloud.yml").read_text(encoding="utf-8")
    for name in ("POSTGRES_ADMIN_PASSWORD", "KG_OWNER_PASSWORD", "KG_APP_PASSWORD"):
        for use in re.findall(r"\$\{" + name + r"([^}]*)\}", text):
            assert use.startswith(":?"), f"{name} must be required, not defaulted"
    assert re.search(r"\$\{KEELGATE_CP_SECRET_KEY:\?", text)
    for service in yaml.safe_load(text)["services"].values():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{port} is not bound to localhost"


def test_the_demo_runner_is_in_no_deployment() -> None:
    """ADR-0008: it runs an agent on request, so it exists only in the local overlay."""
    deployed = [DEPLOY / "docker" / "compose.cloud.yml", *_text_files(CHART)]
    deployed += _text_files(DEPLOY / "terraform")
    for path in deployed:
        text = path.read_text(encoding="utf-8").lower()
        for marker in ("demo-runner", "demo_runner", "keelgate_demo"):
            assert marker not in text, f"{path.relative_to(ROOT)} mentions {marker}"


def test_the_demo_runner_is_unreachable_from_outside_and_needs_a_token() -> None:
    overlay = yaml.safe_load((DEPLOY / "docker" / "compose.demo.yml").read_text(encoding="utf-8"))
    runner = overlay["services"]["demo-runner"]
    assert "ports" not in runner and "network_mode" not in runner
    assert runner["read_only"] is True and runner["cap_drop"] == ["ALL"]
    for service in ("demo-runner", "dashboard"):
        token = overlay["services"][service]["environment"]["KEELGATE_DEMO_TOKEN"]
        assert token.startswith("${KEELGATE_DEMO_TOKEN:?"), "the token must have no default"


def _local_script() -> Any:
    spec = importlib.util.spec_from_file_location(
        "keelgate_local_stack", DEPLOY / "docker" / "cloud" / "local.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_local_script_never_replaces_an_existing_secret(tmp_path: Path) -> None:
    local = _local_script()
    env_file = tmp_path / "local.env"
    # As Windows PowerShell may write it, from an earlier set-up that had no demo token.
    old = "keep-me"
    env_file.write_bytes(f"﻿KG_APP_PASSWORD={old}\r\nCUSTOM=1\r\n".encode())
    first = local.prepare_env(env_file, api_port=8001)
    assert first["KG_APP_PASSWORD"] == old and first["CUSTOM"] == "1"
    assert all(len(first[n]) == 64 for n in local.SECRET_NAMES if n != "KG_APP_PASSWORD")
    assert local.prepare_env(env_file) == first, "a second run changes nothing"


@pytest.mark.parametrize("action", ["up", "down"])
def test_the_local_script_cannot_delete_data(action: str, tmp_path: Path) -> None:
    command = _local_script().compose_command("docker", tmp_path / "e", action)
    assert not {"-v", "--volumes", "rm"} & set(command)


def test_terraform_tests_cannot_reach_aws() -> None:
    tests = list((DEPLOY / "terraform").rglob("*.tftest.hcl"))
    assert tests
    for path in tests:
        text = path.read_text(encoding="utf-8")
        assert 'mock_provider "aws"' in text
        runs = len(re.findall(r'^run "', text, re.MULTILINE))
        assert runs == len(re.findall(r"^\s*command\s*=\s*plan$", text, re.MULTILINE))


def test_no_automation_applies_terraform() -> None:
    automation = [ROOT / "Makefile", *(ROOT / ".github" / "workflows").glob("*.yml")]
    for path in [*automation, *(DEPLOY / "docker").rglob("*.sh")]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"terraform\b.*\b(apply|destroy|import)\b", text), path.name


def test_role_bootstrap_keeps_the_application_role_unprivileged() -> None:
    sql = (DEPLOY / "docker" / "cloud" / "bootstrap-roles.sql").read_text(encoding="utf-8")
    statements = "\n".join(line for line in sql.splitlines() if not line.startswith("--"))
    assert not re.search(
        r"(?<!NO)\b(SUPERUSER|BYPASSRLS)\b(?! PASSWORD)", statements.split("DO $$")[0]
    )
    assert "rolsuper OR rolbypassrls" in statements
    assert "PASSWORD '" not in statements, "passwords come from the environment"


# ------------------------------------------------------------------------------------ chart


def _helm() -> str:
    found = os.environ.get("HELM") or shutil.which("helm")
    if found:
        return found
    if os.environ.get("KEELGATE_REQUIRE_HELM") == "1":
        pytest.fail("helm is required (KEELGATE_REQUIRE_HELM=1) and was not found")
    pytest.skip("helm is not installed")


def _template(*overrides: str) -> subprocess.CompletedProcess[str]:
    args = [_helm(), "template", "kg", str(CHART), "-f", str(CHART / "ci" / "test-values.yaml")]
    for override in overrides:
        args += ["--set-string" if override.startswith("config.") else "--set", override]
    return subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603


def _render(*overrides: str) -> list[dict[str, Any]]:
    done = _template(*overrides)
    assert done.returncode == 0, done.stderr
    return [doc for doc in yaml.safe_load_all(done.stdout) if doc]


def _pods(docs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    pods: dict[str, dict[str, Any]] = {}
    for doc in docs:
        if doc["kind"] in ("Deployment", "Job"):
            pods[doc["metadata"]["name"]] = doc["spec"]["template"]["spec"]
        elif doc["kind"] == "CronJob":
            pods[doc["metadata"]["name"]] = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return pods


def _env(pod: dict[str, Any]) -> dict[str, Any]:
    return {e["name"]: e for c in pod["containers"] for e in c.get("env", [])}


def test_one_control_plane_replica_even_during_a_rollout() -> None:
    docs = _render()
    server = next(
        d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "kg-control-plane"
    )
    assert server["spec"]["replicas"] == 1
    assert server["spec"]["strategy"] == {"type": "Recreate"}


def test_every_pod_is_hardened() -> None:
    pods = _pods(_render("stripe.enabled=true"))
    assert set(pods) == {
        "kg-control-plane",
        "kg-dashboard",
        "kg-migrate",
        "kg-retention",
        "kg-usage-report",
    }
    for name, pod in pods.items():
        assert pod["automountServiceAccountToken"] is False, name
        assert pod["securityContext"]["runAsNonRoot"] is True, name
        assert pod["securityContext"]["runAsUser"] != 0, name
        for container in pod["containers"]:
            context = container["securityContext"]
            assert context["readOnlyRootFilesystem"] is True, name
            assert context["allowPrivilegeEscalation"] is False, name
            assert context["capabilities"] == {"drop": ["ALL"]}, name
            assert container["resources"]["limits"]["memory"], name


def test_secrets_are_referenced_never_rendered() -> None:
    docs = _render("stripe.enabled=true")
    assert not [d for d in docs if d["kind"] == "Secret"]
    for name, pod in _pods(docs).items():
        env = _env(pod)
        for key in env:
            if re.search(r"(DATABASE_URL|SECRET|API_KEY)", key):
                assert "secretKeyRef" in env[key]["valueFrom"], f"{name}: {key}"
        # Only the migration may hold the credential that can change the schema and its policies.
        assert ("KEELGATE_CP_OWNER_DATABASE_URL" in env) is (name == "kg-migrate"), name
        if name == "kg-dashboard":
            assert set(env) == {"CONTROL_PLANE_URL", "NEXT_PUBLIC_CONTROL_PLANE_PUBLIC_URL"}


def test_the_chart_sets_only_variables_the_server_reads() -> None:
    source = "\n".join(p.read_text(encoding="utf-8") for p in CONTROL_PLANE_SRC.rglob("*.py"))
    for pod in _pods(_render("stripe.enabled=true")).values():
        for key in _env(pod):
            if key.startswith("KEELGATE_CP_"):
                assert f'"{key}"' in source, f"{key} is not read by the control plane"


def test_stripe_is_off_by_default() -> None:
    pods = _pods(_render())
    assert "kg-usage-report" not in pods
    assert not [k for pod in pods.values() for k in _env(pod) if "STRIPE" in k]


def test_the_default_is_private_and_denies_by_default() -> None:
    docs = _render()
    assert not [d for d in docs if d["kind"] == "Ingress"]
    assert {d["spec"]["type"] for d in docs if d["kind"] == "Service"} == {"ClusterIP"}
    policies = {d["metadata"]["name"]: d["spec"] for d in docs if d["kind"] == "NetworkPolicy"}
    deny = policies["kg-default-deny"]
    assert deny["policyTypes"] == ["Ingress", "Egress"]
    assert "ingress" not in deny and "egress" not in deny
    https = [
        peer["ipBlock"]
        for spec in policies.values()
        for rule in spec.get("egress", [])
        if any(p["port"] == 443 for p in rule["ports"])
        for peer in rule["to"]
    ]
    assert https
    for block in https:
        assert "169.254.0.0/16" in block["except"], "the metadata service must be unreachable"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (("images.controlPlane.tag=latest",), "latest tag is refused"),
        (("images.dashboard.repository=",), "images.dashboard.repository is required"),
        (("networkPolicy.databaseCidrs=null",), "databaseCidrs is required"),
        (("config.forwardedAllowIps=*",), "forwardedAllowIps"),
        (("controlPlane.replicas=2",), "replicas"),
        (("stripe.allowLive=true",), "allowLive"),
        (
            (
                "ingress.enabled=true",
                "ingress.dashboardHost=app.keelgate.invalid",
                r"ingress.annotations.alb\.ingress\.kubernetes\.io/scheme=internet-facing",
            ),
            "internet-facing is refused",
        ),
    ],
    ids=["latest", "no-image", "no-db-cidr", "trust-all-proxies", "replicas", "live", "public"],
)
def test_unsafe_values_are_refused(overrides: tuple[str, ...], message: str) -> None:
    done = _template(*overrides)
    assert done.returncode != 0, "the chart rendered an unsafe configuration"
    assert message in done.stderr, done.stderr
