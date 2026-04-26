#!/usr/bin/env bash
# One-shot installer for the manhwa render pipeline (Linux/macOS).
#
# Usage:
#   ./install.sh
#
# What it does:
#   1) Checks for ffmpeg/ffprobe, installs if missing (apt/dnf/pacman/brew).
#   2) Checks for python3 (>= 3.9), prints a hint if too old or missing.
#   3) Creates ./.venv and installs requirements.
#   4) Detects the fastest available encoder and caches the result.
#
# Idempotent: safe to re-run.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

GREEN=$'\033[0;32m'
YELLOW=$'\033[0;33m'
RED=$'\033[0;31m'
RESET=$'\033[0m'

log() { printf '%s[install]%s %s\n' "$GREEN" "$RESET" "$*"; }
warn() { printf '%s[install]%s %s\n' "$YELLOW" "$RESET" "$*"; }
err() { printf '%s[install]%s %s\n' "$RED" "$RESET" "$*" >&2; }

# ---------------------------------------------------------------------------
# Detect OS / package manager
# ---------------------------------------------------------------------------
detect_pm() {
    if [[ "$OSTYPE" == "darwin"* ]]; then
        echo "brew"
    elif command -v apt-get >/dev/null 2>&1; then
        echo "apt"
    elif command -v dnf >/dev/null 2>&1; then
        echo "dnf"
    elif command -v pacman >/dev/null 2>&1; then
        echo "pacman"
    elif command -v zypper >/dev/null 2>&1; then
        echo "zypper"
    else
        echo "unknown"
    fi
}

PM=$(detect_pm)
log "Detected package manager: ${PM}"

# ---------------------------------------------------------------------------
# Install ffmpeg if missing
# ---------------------------------------------------------------------------
SUDO=""
if [[ "$EUID" -ne 0 ]] && command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
fi

install_pkg() {
    local pkg="$1"
    case "$PM" in
        apt)
            $SUDO apt-get update -qq
            $SUDO apt-get install -y "$pkg"
            ;;
        dnf)    $SUDO dnf install -y "$pkg" ;;
        pacman) $SUDO pacman -S --noconfirm "$pkg" ;;
        zypper) $SUDO zypper -n install "$pkg" ;;
        brew)
            if ! command -v brew >/dev/null 2>&1; then
                err "Homebrew not found. Install from https://brew.sh first, then re-run."
                exit 1
            fi
            brew install "$pkg"
            ;;
        unknown)
            err "Cannot install '${pkg}' automatically on this system."
            err "Please install it with your distro's package manager and re-run."
            exit 1
            ;;
    esac
}

if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
    log "ffmpeg/ffprobe missing -> installing"
    install_pkg ffmpeg
else
    log "ffmpeg present: $(ffmpeg -version 2>/dev/null | head -1)"
fi

# ---------------------------------------------------------------------------
# Check python
# ---------------------------------------------------------------------------
if ! command -v python3 >/dev/null 2>&1; then
    err "python3 not found."
    case "$PM" in
        brew)            err "Run: brew install python@3.12" ;;
        apt)             err "Run: $SUDO apt-get install python3 python3-venv python3-pip" ;;
        dnf)             err "Run: $SUDO dnf install python3 python3-pip" ;;
        pacman)          err "Run: $SUDO pacman -S python python-pip" ;;
        *)               err "Install Python 3.9+ manually and re-run." ;;
    esac
    exit 1
fi

PY_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
PY_MAJOR=$(python3 -c 'import sys; print(sys.version_info.major)')
PY_MINOR=$(python3 -c 'import sys; print(sys.version_info.minor)')
if (( PY_MAJOR < 3 || (PY_MAJOR == 3 && PY_MINOR < 9) )); then
    err "Python 3.9+ required (found ${PY_VERSION}). Upgrade and re-run."
    exit 1
fi
log "python3 ${PY_VERSION} OK"

# ---------------------------------------------------------------------------
# Tkinter for the GUI (stdlib but a separate apt/dnf package on Linux)
# ---------------------------------------------------------------------------
if ! python3 -c 'import tkinter' >/dev/null 2>&1; then
    log "Tkinter missing -> installing"
    case "$PM" in
        apt)             install_pkg python3-tk ;;
        dnf)             install_pkg python3-tkinter ;;
        pacman)          install_pkg tk ;;
        zypper)          install_pkg python3-tk ;;
        brew)            warn "macOS Tkinter usually ships with python.org installs. The CLI still works without it." ;;
        unknown)         warn "Could not auto-install Tkinter; the GUI (gui.py) won't launch but the CLI still works." ;;
    esac
fi

# ---------------------------------------------------------------------------
# Create venv + install requirements
# ---------------------------------------------------------------------------
if [[ ! -d .venv ]]; then
    log "Creating virtualenv at .venv"
    if ! python3 -m venv .venv 2>/tmp/venv_err; then
        err "Failed to create venv:"
        cat /tmp/venv_err >&2
        if [[ "$PM" == "apt" ]]; then
            err "On Debian/Ubuntu you may need: $SUDO apt-get install python3-venv"
        fi
        exit 1
    fi
fi

# shellcheck source=/dev/null
source .venv/bin/activate
log "Installing Python dependencies"
pip install --quiet --upgrade pip
pip install --quiet -r requirements.txt

# ---------------------------------------------------------------------------
# Auto-detect encoder
# ---------------------------------------------------------------------------
log "Auto-detecting fastest available encoder (one-time)"
python pipeline.py --detect-encoder || warn "Encoder detection had issues; libx264 will be used as fallback."

# ---------------------------------------------------------------------------
# Done
# ---------------------------------------------------------------------------
echo
log "Setup complete."
cat <<'EOF'

Next steps:
  1) Put your data into a project folder, e.g. ./my_project:
       my_project/images/0001.png, 0002.png, ...
       my_project/voices/0001.mp3, 0002.mp3, ...
  2) Launch the GUI:
       ./gui.sh
     or run the CLI directly:
       ./run.sh ./my_project

EOF
