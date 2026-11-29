#!/bin/bash
# Zenzlai - installation (macOS, Apple Silicon)

set -o pipefail

# The version of the "uv" helper that is installed when this Mac does not have uv yet.
# To move to a newer uv, replace the number below by another release number from
# https://github.com/astral-sh/uv/releases (the download address further down is built from it).
UV_VERSION="0.13.10"

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1

fail() {
    echo
    echo "  $1"
    echo
    read -r -p "  Press Return to close this window..." _
    exit 1
}

if [ ! -f "$DIR/app/server.py" ]; then
    fail "This folder is not complete. Double-click the zip file to extract it, then open the extracted folder and double-click Install.command again."
fi

# Apple Silicon only: there is no engine for Intel Macs. (hw.optional.arm64 is 1 on
# Apple chips even when this shell runs translated.)
if [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" != "1" ]; then
    fail "This Mac has an Intel processor. Zenzlai needs a Mac with an Apple chip (M1 or newer), so it cannot be installed here."
fi
OS_MAJOR="$(sw_vers -productVersion 2>/dev/null | cut -d. -f1)"
if [ -n "$OS_MAJOR" ] && [ "$OS_MAJOR" -lt 13 ] 2>/dev/null; then
    fail "This Mac runs macOS $OS_MAJOR. Zenzlai needs macOS 13 or later. Update macOS in System Settings, then try again."
fi

echo
echo "  Zenzlai - installation"
echo "  ======================="
echo "  This window sets up Zenzlai. It needs an internet connection the first time."
echo

# Files received through a browser or AirDrop are flagged by macOS; clear the flag
# on this folder only, so Start.command opens without another warning.
xattr -dr com.apple.quarantine "$DIR" 2>/dev/null || true
chmod +x "$DIR/Install.command" "$DIR/Start.command" 2>/dev/null || true

UV=""
if command -v uv >/dev/null 2>&1; then
    UV="$(command -v uv)"
elif [ -x "$HOME/.local/bin/uv" ]; then
    UV="$HOME/.local/bin/uv"
elif [ -x "$HOME/.cargo/bin/uv" ]; then
    UV="$HOME/.cargo/bin/uv"
fi

if [ -n "$UV" ]; then
    echo "  [1/3] The \"uv\" helper is already installed."
else
    echo "  [1/3] Installing the \"uv\" helper (one time only, no administrator password needed)..."
    if ! curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" | env UV_NO_MODIFY_PATH=1 sh; then
        fail "The \"uv\" helper could not be installed. Check that this Mac is connected to the internet, then double-click Install.command again."
    fi
    if [ -n "$XDG_BIN_HOME" ] && [ -x "$XDG_BIN_HOME/uv" ]; then
        UV="$XDG_BIN_HOME/uv"
    elif [ -x "$HOME/.local/bin/uv" ]; then
        UV="$HOME/.local/bin/uv"
    else
        fail "The \"uv\" helper could not be installed. Check the internet connection, then double-click Install.command again."
    fi
    # Remember that this installer put uv here, so Uninstall can remove it again.
    mkdir -p "$DIR/state" && : > "$DIR/state/uv-installed-here"
fi

# An existing Python is used only if it really starts (its base Python may have been removed).
if [ -x "$DIR/.venv/bin/python" ] && "$DIR/.venv/bin/python" -c "import sys" >/dev/null 2>&1; then
    echo "  [2/3] Python is already prepared."
else
    if [ -e "$DIR/.venv" ]; then
        echo "  [2/3] The prepared Python does not work any more. Preparing it again (this can take a minute)..."
    else
        echo "  [2/3] Preparing Python 3.12 (this can take a minute)..."
    fi
    rm -rf "$DIR/.venv"
    if ! "$UV" venv --python 3.12 "$DIR/.venv"; then
        fail "Python 3.12 could not be prepared. Check the internet connection and the free disk space, then double-click Install.command again."
    fi
fi

echo "  [3/3] Installing the components..."
if ! "$UV" pip install --python "$DIR/.venv/bin/python" -r "$DIR/requirements.txt"; then
    fail "The components could not be installed. Check the internet connection, then double-click Install.command again. Running it again is safe: it continues where it stopped."
fi

echo
echo "  Installation finished. Starting Zenzlai..."
echo
exec /bin/bash "$DIR/Start.command"
