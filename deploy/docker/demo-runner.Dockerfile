# syntax=docker/dockerfile:1.7
# Keelgate Cloud's LOCAL demo runner (ADR-0008). For a developer's machine only: no chart or
# Terraform file deploys it. PROPRIETARY (ee/LICENSE): never push this image to a public registry.
# Build from the repository root:
#   docker build -f deploy/docker/demo-runner.Dockerfile -t keelgate-cloud/demo-runner:dev .

FROM ghcr.io/astral-sh/uv:0.12.23@sha256:61d393e44e249f2e4b526b6c7ddcecce245946826e608e11c93ad4f5bba55b21 AS uv

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
COPY policies ./policies
# The open-source harness alone: the demo agent needs nothing from the control plane.
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
LABEL org.opencontainers.image.title="keelgate-cloud-demo-runner" \
      org.opencontainers.image.licenses="LicenseRef-Keelgate-EE"
# The same hardening as the control plane image, for the same reasons.
RUN apt-get update \
 && apt-get upgrade --yes \
 && apt-get install --yes --no-install-recommends libatomic1 \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall --yes pip
RUN groupadd --system --gid 10001 keelgate \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin keelgate
COPY --from=build /opt/venv /opt/venv
COPY ee/LICENSE /licenses/LICENSE-ee
COPY LICENSE /licenses/LICENSE-apache-2.0
COPY ee/demo_runner/demo_runner.py examples/cloud_governed_agent.py /app/
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KEELGATE_DEMO_HOST=0.0.0.0
WORKDIR /app
USER 10001:10001
# Fail the build if the runner, the demo agent or the policy engine cannot load.
RUN ["python", "-c", "import pathlib, demo_runner; demo_runner.load_example(pathlib.Path('/app/cloud_governed_agent.py')); from keelgate.policy import RegoEngine; RegoEngine()"]
EXPOSE 8100
ENTRYPOINT ["python", "/app/demo_runner.py"]
