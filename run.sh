#!/usr/bin/env bash
# Convenience wrapper: activates the venv and runs the pipeline.
# Forwards all arguments to pipeline.py.
#
# Examples:
#   ./run.sh ./my_project
#   ./run.sh ./my_project --clean
#   ./run.sh --detect-encoder
#   ./run.sh ./my_project --probe-only

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

if [[ ! -d .venv ]]; then
    echo "[run] .venv missing. Run ./install.sh first." >&2
    exit 1
fi

# shellcheck source=/dev/null
source .venv/bin/activate
exec python pipeline.py "$@"
