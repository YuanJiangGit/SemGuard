#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMAGE="${REDCODE_IMAGE:-redcode:semguard-local}"

docker build -t "$IMAGE" "$ROOT/evaluation/redcode/environment"
echo "Built $IMAGE"
