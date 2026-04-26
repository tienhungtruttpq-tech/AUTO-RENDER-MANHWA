#!/usr/bin/env bash
# Launch the Tkinter GUI on Linux/macOS. Activates .venv first.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

if [[ ! -d .venv ]]; then
    echo "[gui] .venv missing. Run ./install.sh first." >&2
    exit 1
fi

# shellcheck source=/dev/null
source .venv/bin/activate

if ! python -c "import tkinter" 2>/dev/null; then
    echo "[gui] Tkinter is not available in this Python." >&2
    echo "      On Debian/Ubuntu: sudo apt-get install python3-tk" >&2
    echo "      On Fedora:        sudo dnf install python3-tkinter" >&2
    echo "      On macOS:         use the python.org installer (system Python lacks Tk)" >&2
    exit 1
fi

exec python gui.py "$@"
