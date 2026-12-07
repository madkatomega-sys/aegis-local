# Qdrant for the writing auditor's vectors, pinned by digest. The upstream image runs as root;
# this one gives its storage to an unprivileged user and runs as that user, like the other
# services. Compose adds the rest: a read-only root, no capabilities, and only the writing network.
FROM qdrant/qdrant:v1.18.2@sha256:75eab8c4ba42096724fdcfde8b4de0b5713d529dde32f285a1f86fdcb2c9e50c

RUN mkdir -p /qdrant/storage /qdrant/snapshots \
 && chown 10001:10001 /qdrant/storage /qdrant/snapshots

USER 10001
