#!/bin/sh
# Run an mcpgt command inside the audit container.
#   study/docker/run.sh prepare spec-workflow
#   study/docker/run.sh verify-reset spec-workflow
#   study/docker/run.sh run spec-workflow --audit
# Set MCPGT_NET=none for steps that need no network (verify-reset, run).
set -eu
repo=$(cd "$(dirname "$0")/../.." && pwd)
image=mcpgt-audit:study
docker image inspect "$image" >/dev/null 2>&1 || docker build -t "$image" "$repo/study/docker"
mkdir -p "$repo/runs"
# New named volumes are root-owned; hand them to the node user once.
docker run --rm -u 0 -v mcpgt-study-sources:/s -v mcpgt-study-home:/h "$image" chown node:node /s /h
# seccomp=unconfined: Docker's default profile blocks unshare(CLONE_NEWUSER|
# CLONE_NEWNET), which mcpgt's Linux sandbox needs. All capabilities are still
# dropped and the process runs as the unprivileged node user.
exec docker run --rm -i \
    --cap-drop ALL --security-opt no-new-privileges --security-opt seccomp=unconfined \
    --network "${MCPGT_NET:-bridge}" \
    -v "$repo":/work:ro \
    -v "$repo/runs":/work/runs \
    -v mcpgt-study-sources:/work/.mcpgt \
    -v mcpgt-study-home:/home/node \
    "$image" sh -c 'uv sync -q && exec uv run --no-sync mcpgt "$@"' mcpgt "$@"
