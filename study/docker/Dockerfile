# Audit container for the MCP mislabel study.
#
# Third-party server code (fetched and built by `mcpgt prepare`, then run by
# `verify-reset` and `run --audit`) runs only inside this container. Inside a
# Linux container mcpgt's sandbox denies network (unshare --net) but does not
# confine file writes, so the container is the isolation boundary: the repo is
# mounted read-only, only runs/ is writable, and prepared sources live in a
# Docker volume, never on the host filesystem. See study/docker/run.sh.
FROM node:24-bookworm

# buildpack-deps base already has git, gcc (for the network observer),
# python3 and util-linux (unshare).
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /usr/local/bin/

USER node
# The harness venv lives outside the read-only repo mount.
ENV UV_PROJECT_ENVIRONMENT=/home/node/venv \
    UV_LINK_MODE=copy \
    UV_FROZEN=1
WORKDIR /work
