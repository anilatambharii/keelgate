# syntax=docker/dockerfile:1.7
# Keelgate Cloud control plane. PROPRIETARY (ee/LICENSE): never push this image to a public registry.
# Build from the repository root:
#   docker build -f deploy/docker/control-plane.Dockerfile -t keelgate-cloud/control-plane:dev .

FROM ghcr.io/astral-sh/uv:0.12.23@sha256:61d393e44e249f2e4b526b6c7ddcecce245946826e608e11c93ad4f5bba55b21 AS uv

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
WORKDIR /src
# The open-source harness, which the control plane depends on by path.
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY policies ./policies
COPY ee/control_plane/pyproject.toml ee/control_plane/uv.lock ./ee/control_plane/
COPY ee/control_plane/src ./ee/control_plane/src
WORKDIR /src/ee/control_plane
# --frozen: exactly the locked versions. --no-editable: the runtime stage needs no source tree.
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
LABEL org.opencontainers.image.title="keelgate-cloud-control-plane" \
      org.opencontainers.image.licenses="LicenseRef-Keelgate-EE"
# upgrade: security fixes Debian has released since the pinned base image was built.
# libatomic1: regopy, the in-process policy engine, loads a native library that needs it.
# pip: the app runs from /opt/venv and installs nothing at run time.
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
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KEELGATE_CP_HOST=0.0.0.0 \
    KEELGATE_CP_PORT=8000 \
    KEELGATE_CP_DOCS=0
# Not the source directory: the server reads a .env from the working directory if one exists.
WORKDIR /
USER 10001:10001
# Fail the build, not the deployment, if a native library or packaged file is missing.
RUN ["python", "-c", "import keelgate_cloud.app; from keelgate.policy import RegoEngine; RegoEngine()"]
EXPOSE 8000
ENTRYPOINT ["python", "-m", "keelgate_cloud"]
CMD ["serve"]
