# syntax=docker/dockerfile:1

# Oops Radar image.
#
#   docker build -t oops-radar .                        the app image
#   docker build --target test -t oops-radar:test .     run the tests on Linux
#
# Base image: Debian slim, not Alpine. relate-db ships only glibc (manylinux)
# wheels, so Alpine would force a Rust build from source.
# The tag is for people to read. The digest is what Docker uses.
# Change the tag and the digest together.
ARG PYTHON_IMAGE=python:3.14.11-slim-trixie@sha256:4f5e968fa5626f4e8cd05b669f930d985d25643c98017d71e4a013f42c5debe0


# --- builder: install the runtime dependencies into a virtualenv -------------
FROM ${PYTHON_IMAGE} AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

# No pip inside the venv. The final image does not need a package installer.
# The base image pip installs into the venv with --python.
RUN python -m venv --without-pip /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /build
COPY requirements.txt ./
# --only-binary makes the build fail, not compile from source, if a wheel is missing.
# The slim image has no compiler on purpose.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip --python /opt/venv/bin/python install --only-binary=:all: -r requirements.txt


# --- test: `docker build --target test .` runs the test suite ----------------
# The app image below does not depend on this stage, so a normal build skips it.
FROM builder AS test

WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip --python /opt/venv/bin/python install --only-binary=:all: -r requirements-dev.txt
COPY oops_radar ./oops_radar
COPY static ./static
COPY examples ./examples
COPY tests ./tests
RUN python -m pytest -q


# --- runtime: the image that you ship ----------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

LABEL org.opencontainers.image.title="Oops Radar" \
      org.opencontainers.image.description="Change a prompt, see what breaks. Before your users do." \
      org.opencontainers.image.licenses="MIT"

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OOPS_RADAR_DB=/app/data/oops_radar.rl

# A fixed UID and GID keep file ownership the same across rebuilds and hosts.
# --no-log-init stops useradd from writing a large sparse lastlog file for a high UID.
RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid app --no-create-home --no-log-init \
            --home-dir /nonexistent --shell /usr/sbin/nologin app

# The app does not install packages at run time, so remove pip from the base image.
# This also removes the old setuptools copy that pip bundles, which scanners flag.
# The full path is needed: the venv python on PATH has no pip.
RUN /usr/local/bin/python -m pip uninstall --yes pip

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv

# Root owns the code and the data, and nobody can write to them.
# --chmod also fixes a store file that has mode 600 on the build host.
COPY --chmod=a=rX LICENSE ./
COPY --chmod=a=rX oops_radar ./oops_radar
COPY --chmod=a=rX static ./static
COPY --chmod=a=rX data/oops_radar.rl ./data/oops_radar.rl

# A numeric user lets Kubernetes check runAsNonRoot.
USER 10001:10001

EXPOSE 8000

# The slim image has no curl, so the check uses Python.
# /api/components reads the store, so it proves more than a static page.
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/components', timeout=2)"]

# Exec form, so SIGTERM from `docker stop` reaches uvicorn.
# One process for each container. Run more containers to scale.
CMD ["uvicorn", "oops_radar.api:app", "--host", "0.0.0.0", "--port", "8000"]
