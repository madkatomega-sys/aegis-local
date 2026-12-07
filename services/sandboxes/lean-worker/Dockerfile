# The Lean 4 toolchain, pinned by version and by the SHA-256 GitHub publishes for each release asset.
ARG LEAN_VERSION=4.36.0

FROM python:3.15-slim AS fetch-base
RUN apt-get update && apt-get install -y --no-install-recommends zstd && rm -rf /var/lib/apt/lists/*

FROM fetch-base AS fetch-amd64
ARG LEAN_VERSION
ADD --checksum=sha256:2b7ab1ed8b92d2e6abfaf41344823b510064dbc9c0260cac73eb496ab2dea6eb \
    https://github.com/leanprover/lean4/releases/download/v${LEAN_VERSION}/lean-${LEAN_VERSION}-linux.tar.zst /lean.tar.zst

FROM fetch-base AS fetch-arm64
ARG LEAN_VERSION
ADD --checksum=sha256:35471998152191ef809418ce5bf61f8fc5f209e5e3be05b48bdc4949fdb3e726 \
    https://github.com/leanprover/lean4/releases/download/v${LEAN_VERSION}/lean-${LEAN_VERSION}-linux_aarch64.tar.zst /lean.tar.zst

FROM fetch-${TARGETARCH} AS fetch
RUN mkdir /opt/lean && tar --zstd -xf /lean.tar.zst -C /opt/lean --strip-components=1 && rm /lean.tar.zst

FROM python:3.15-slim
ARG LEAN_VERSION
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/opt/lean/bin:$PATH AEGIS_LEAN_VERSION=${LEAN_VERSION}

# git and curl are for fetching Mathlib (`lean-prepare`, which has a network); the worker has none.
RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --create-home --shell /usr/sbin/nologin aegis \
 && mkdir -p /mathlib && chown 10001:10001 /mathlib
COPY --from=fetch /opt/lean /opt/lean
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY leancore.py server.py prepare.py ./

USER 10001
EXPOSE 8000
CMD ["python", "server.py"]
