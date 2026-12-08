#!/usr/bin/env bash
# Air2Shell - Clean HUD Launcher Wrapper
# Handles paths with spaces safely and prevents terminal auto-exit
set -e

MOD_ID="${1:-lab_demo}"
LAB_ROOT="${2:-$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BROKER_URL="${3:-http://127.0.0.1:8080}"

# Set terminal window title immediately via OSC sequence
printf "\033]0;AIR2SHELL // %s\007" "$MOD_ID"

export PYTHONUNBUFFERED=1
python3 "$LAB_ROOT/core/pane_viewer.py" --module "$MOD_ID" --lab-root "$LAB_ROOT" --broker-url "$BROKER_URL"
