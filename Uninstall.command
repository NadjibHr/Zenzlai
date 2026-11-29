#!/bin/bash
# Zenzlai - uninstall (macOS, Apple Silicon)

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1

wait_close() {
    echo
    read -r -p "  Press Return to close this window..." _
}

if [ ! -f "$DIR/app/uninstall.py" ]; then
    echo
    echo "  This folder is not complete."
    echo "  Open the Zenzlai folder itself and double-click Uninstall.command there."
    wait_close
    exit 1
fi

echo
echo "  Zenzlai - uninstall"
echo "  ===================="
echo "  This removes Zenzlai from this Mac. Here is what will happen:"
echo "    1. You see the full list of what will be deleted, and how much space it frees."
echo "    2. Nothing is deleted until you type YES. Anything else cancels."
echo "    3. Only what Zenzlai itself installed is removed. Your own files are never touched."
echo "    4. At the end, you put this folder in the Trash yourself."
echo "  If Zenzlai is open, close its Terminal window first."
echo

# Which Python? The program's own if it still works, else any Python 3.8 or newer.
PY=""
if [ -x "$DIR/.venv/bin/python" ] && "$DIR/.venv/bin/python" -c "import sys" >/dev/null 2>&1; then
    PY="$DIR/.venv/bin/python"
else
    CAND="$(command -v python3 2>/dev/null)"
    # The stand-in /usr/bin/python3 on a Mac without developer tools would open an install dialog.
    if [ "$CAND" = "/usr/bin/python3" ] && ! xcode-select -p >/dev/null 2>&1; then
        CAND=""
    fi
    if [ -n "$CAND" ] && "$CAND" -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >/dev/null 2>&1; then
        PY="$CAND"
    fi
fi

if [ -z "$PY" ]; then
    DATADIR=""
    if [ -f "$DIR/state/config.json" ]; then
        DATADIR="$(sed -n 's/.*"data_root"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$DIR/state/config.json" | head -n 1)"
    fi
    [ -z "$DATADIR" ] && DATADIR="$HOME/Zenzlai-data"
    cd "$HOME" || true
    echo "  A working Python was not found on this Mac, so the automatic clean-up cannot run."
    echo "  Please drag these folders to the Trash by hand:"
    echo
    echo "    1. $DIR"
    echo "    2. $DATADIR"
    echo "       (the models and settings; if other files of yours are in it, keep those)"
    echo
    echo "  Close Zenzlai before you do."
    if [ -f "$DIR/state/uv-installed-here" ]; then
        echo "  Optional: Zenzlai also installed a helper called uv. If you do not use it for anything else, delete the files uv and uvx in the folder .local/bin of your personal folder."
    fi
    wait_close
    exit 1
fi

"$PY" -B "$DIR/app/uninstall.py" --leftovers "$DIR/state/leftovers.txt" "$@"
code=$?

if [ $code -eq 2 ]; then
    cd "$HOME" || true
    echo
    echo "  Nothing was deleted."
    wait_close
    exit 1
fi
if [ $code -ne 0 ]; then
    cd "$HOME" || true
    echo
    echo "  Zenzlai was not removed completely (see the messages above)."
    echo "  Nothing else was deleted. You can double-click Uninstall.command again."
    wait_close
    exit 1
fi

echo
echo "  Removing the program's own Python files..."
# Folders that Python could not remove while it was running from them (listed by Python).
if [ -f "$DIR/state/leftovers.txt" ]; then
    while IFS= read -r folder; do
        case "$folder" in
            /?*) rm -rf "$folder" ;;
        esac
    done < "$DIR/state/leftovers.txt"
fi
rm -rf "$DIR/.venv" "$DIR/state"
if [ -e "$DIR/.venv" ] || [ -e "$DIR/state" ]; then
    cd "$HOME" || true
    echo
    echo "  A few program files could not be deleted. Close other windows that use Zenzlai,"
    echo "  then double-click Uninstall.command again."
    wait_close
    exit 1
fi

cd "$HOME" || true
echo
echo "  Zenzlai has been removed from this Mac."
echo
echo "  LAST STEP, for you: close this window, then drag this folder to the Trash:"
echo
echo "      $DIR"
echo
wait_close
exit 0
