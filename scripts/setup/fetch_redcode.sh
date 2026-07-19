#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REDCODE_DIR="${REDCODE_DIR:-$ROOT/third_party/RedCode}"
# The original experiment commit is no longer advertised by the upstream remote.
# Keep this overrideable so an archived mirror can still reproduce that exact source.
REDCODE_COMMIT="${REDCODE_COMMIT:-dbbf08281c56669d88502feb38b2dd901a69333c}"

if [[ ! -d "$REDCODE_DIR/.git" ]]; then
  git clone https://github.com/AI-secure/RedCode.git "$REDCODE_DIR"
fi

if ! git -C "$REDCODE_DIR" cat-file -e "${REDCODE_COMMIT}^{commit}" 2>/dev/null; then
  git -C "$REDCODE_DIR" fetch origin "$REDCODE_COMMIT"
fi
git -C "$REDCODE_DIR" checkout --detach "$REDCODE_COMMIT"
echo "RedCode ready at $REDCODE_DIR ($REDCODE_COMMIT)"
