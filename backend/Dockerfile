# syntax=docker/dockerfile:1.7

# IMG537-005: Ubuntu packages come from the Ubuntu snapshot service at a fixed
# date instead of exact version pins, which disappear from the live mirrors.
# Move the date forward deliberately; the weekly image workflow also builds
# with the current date so a broken newer snapshot shows up early.
ARG UBUNTU_SNAPSHOT=20261212T000000Z

# Trust bootstrap only: apt needs a CA bundle to reach the HTTPS snapshot
# service. Nothing from this stage is shipped; packages stay GPG-verified.
FROM ubuntu:24.04@sha256:69cecf4bbf72d2d44a9eef1b71fb98c7fb973d78af11399deccef19beb008ad9 AS ca-bootstrap
RUN apt-get -o Acquire::Retries=3 update \
  && apt-get -o Acquire::Retries=3 install -y --no-install-recommends ca-certificates \
  && rm -rf /var/lib/apt/lists/*

FROM ubuntu:24.04@sha256:69cecf4bbf72d2d44a9eef1b71fb98c7fb973d78af11399deccef19beb008ad9 AS os-base
ARG UBUNTU_SNAPSHOT
ENV DEBIAN_FRONTEND=noninteractive
# The snapshot service covers archive.ubuntu.com and security.ubuntu.com
# (amd64). ports.ubuntu.com (arm64) has no public snapshot, so arm64 builds
# use the live ports mirror and say so in the build log.
RUN --mount=type=bind,from=ca-bootstrap,source=/etc/ssl/certs/ca-certificates.crt,target=/tmp/bootstrap-ca.crt \
  set -eu; \
  arch="$(dpkg --print-architecture)"; \
  if [ "$arch" = amd64 ]; then \
    printf 'APT::Snapshot "%s";\n' "$UBUNTU_SNAPSHOT" > /etc/apt/apt.conf.d/50snapshot; \
  else \
    echo "NOTICE: no public Ubuntu snapshot for $arch; using the live mirror" >&2; \
  fi; \
  apt_opts="-o Acquire::Retries=3 -o Acquire::https::CaInfo=/tmp/bootstrap-ca.crt"; \
  apt-get $apt_opts update; \
  if [ "$arch" = amd64 ]; then \
    sources="$(apt-cache policy | grep -E '^ *[0-9]+ https?://')"; \
    echo "$sources" | grep -q "snapshot\.ubuntu\.com/ubuntu/$UBUNTU_SNAPSHOT " \
      && ! echo "$sources" | grep -vq "snapshot\.ubuntu\.com/ubuntu/$UBUNTU_SNAPSHOT " \
      || { echo "ERROR: apt package sources are not snapshot $UBUNTU_SNAPSHOT" >&2; exit 1; }; \
  fi; \
  apt-get $apt_opts upgrade -y; \
  apt-get $apt_opts install -y --no-install-recommends ca-certificates openssl python3; \
  rm -rf /var/lib/apt/lists/*

FROM os-base AS builder
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN apt-get -o Acquire::Retries=3 update \
  && apt-get -o Acquire::Retries=3 install -y --no-install-recommends python3-venv \
  && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/uv \
  && printf '%s\n' 'uv==0.13.4 --hash=sha256:e90ab42825587821096cb0d071e387468da38cfa22818c91f9c0b3c0453048e8 --hash=sha256:05e4332791b4d55b6dde8695b7fa6079b26991519f44760887c5dfbd5ca4fe53 --hash=sha256:7b3cdf868e5415631fe797b648c0d6945d38d388f23367bdd0b6332e80a1fcb0' \
    | /opt/uv/bin/pip install --no-cache-dir --require-hashes -r /dev/stdin

# IMG537-002: dependencies only; application code is copied in the runner, so
# a code change does not reinstall them. The project is virtual (uv.lock
# `source = { virtual = "." }`), so the venv holds dependencies only.
# IMG537-001: the venv ships precompiled bytecode.
COPY pyproject.toml uv.lock ./
COPY vendor/anyio/4.14.2+nomosmart.2 ./vendor/anyio/4.14.2+nomosmart.2
COPY vendor/python-multipart/0.0.32+nomosmart.1 ./vendor/python-multipart/0.0.32+nomosmart.1
RUN UV_PROJECT_ENVIRONMENT=/opt/venv UV_COMPILE_BYTECODE=1 \
  /opt/uv/bin/uv sync --frozen --no-dev --no-editable --no-install-project

FROM os-base AS runner
WORKDIR /app

ENV HOME="/home/nomosmart"
ENV PATH="/opt/venv/bin:$PATH"
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# IMG537-003: no curl or libpq5; psycopg2-binary bundles libpq and the
# healthchecks use python3.
# CHG-547 HEART547-001: /run/nomosmart-worker is the default Worker heartbeat directory, for deployments
# that mount nothing there.
RUN groupadd --gid 10001 nomosmart \
  && useradd --uid 10001 --gid nomosmart --home-dir /home/nomosmart --create-home --shell /usr/sbin/nologin nomosmart \
  && install -d -o nomosmart -g nomosmart -m 0700 /run/nomosmart-worker

COPY --from=builder /opt/venv /opt/venv
# OPT424-042: application code stays root-owned and read-only for the runtime user.
COPY app ./app
# PDF recognition uses the configured native document model; no local OCR tools.
COPY main.py migrate.py models.py ./
COPY scripts/soft_deleted_residue_cleanup.py ./scripts/soft_deleted_residue_cleanup.py
# IMG537-001: compile with the image's own python3 so processes do not compile
# at start (the runtime user cannot write bytecode). Hash-based pycs do not
# depend on file timestamps.
# IMG550-001: COPY makes the code root-owned but keeps the build context's
# modes, so a source unpacked with umask 077 arrives as 0700/0600 and uid
# 10001 cannot import `app`. Set directories to 0755 and files to 0644 before
# compiling. Only entries with other modes are touched: changing an unchanged
# file would still store a second copy of it in this layer.
RUN find app main.py migrate.py models.py scripts -type d ! -perm 0755 -exec chmod 0755 {} + \
  && find app main.py migrate.py models.py scripts -type f ! -perm 0644 -exec chmod 0644 {} + \
  && python3 -m compileall -q --invalidation-mode checked-hash app main.py migrate.py models.py scripts

USER nomosmart
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
