#!/bin/bash
# Zenzlai - start (macOS, Apple Silicon)

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1

if [ ! -x "$DIR/.venv/bin/python" ]; then
    echo
    echo "  Zenzlai is not installed yet."
    echo "  Double-click Install.command first."
    echo
    read -r -p "  Press Return to close this window..." _
    exit 1
fi

echo
echo "  Zenzlai is starting. Your browser will open in a moment."
echo "  Keep this window open while you use Zenzlai."
echo "  To stop Zenzlai, close this window (or press Control-C here)."
echo

"$DIR/.venv/bin/python" "$DIR/app/server.py"
code=$?
if [ $code -ne 0 ] && [ $code -ne 130 ]; then
    echo
    echo "  Zenzlai stopped because of a problem (see the messages above)."
    echo "  You can try again by double-clicking Start.command."
    echo
    read -r -p "  Press Return to close this window..." _
fi
exit $code
