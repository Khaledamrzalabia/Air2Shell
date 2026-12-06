#!/usr/bin/env bash
#
# device_link.sh - Android Lab Device Screen Mirroring & Link Manage
# Launches scrcpy for live test device viewing with clean signal handling.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
[ -f "$CONFIG_FILE" ] && set -a && . "$CONFIG_FILE" && set +a

OUTPUT_DIR="$LAB_ROOT/outputs/device"
LOG_FILE="$OUTPUT_DIR/device_link.log"

mkdir -p "$OUTPUT_DIR"

log() {
    local level="$1"
    shift
    local msg="$*"
    local timestamp
    timestamp="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
    local formatted="[$timestamp] [$level] $msg"
    printf "%s\n" "$formatted"
    printf "%s\n" "$formatted" >> "$LOG_FILE"
}

# 1. Check required tools (fail fast without hanging on apt-get)
REQUIRED_CMDS=("adb" "scrcpy" "jq")
MISSING_CMDS=()

for cmd in "${REQUIRED_CMDS[@]}"; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        MISSING_CMDS+=("$cmd")
    fi
done

if [ ${#MISSING_CMDS[@]} -gt 0 ]; then
    log "ERROR" "Missing required tools for device link: ${MISSING_CMDS[*]}. Please install adb and scrcpy."
    exit 127
fi

# Ensure adb server is running
adb start-server >> "$LOG_FILE" 2>&1 || true

# 2. Argument / Serial parsing
TARGET_SERIAL="${TARGET_SERIAL:-${1:-}}"

# Discover connected devices
CONNECTED_DEVICES=()
while IFS= read -r line; do
    [ -z "$line" ] && continue
    if [[ "$line" =~ ^([a-zA-Z0-9_.:-]+)[[:space:]]+device$ ]]; then
        CONNECTED_DEVICES+=("${BASH_REMATCH[1]}")
    fi
done < <(adb devices 2>/dev/null | tail -n +2 || true)

if [ ${#CONNECTED_DEVICES[@]} -eq 0 ]; then
    log "WARN" "No authorized Android test devices detected via adb."
    log "INFO" "Connect an Android device with USB debugging enabled and re-run."
    exit 0
fi

SELECTED_DEVICE=""
if [ -n "$TARGET_SERIAL" ]; then
    SELECTED_DEVICE="$TARGET_SERIAL"
else
    SELECTED_DEVICE="${CONNECTED_DEVICES[0]}"
fi

log "INFO" "Selected target device: $SELECTED_DEVICE"

# 3. Check for GUI display
if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
    log "WARN" "No graphical display detected (DISPLAY/WAYLAND_DISPLAY unset)."
    log "INFO" "scrcpy requires an active X11/Wayland display for GUI screen mirroring."
    log "INFO" "Device link confirmed via adb state: $(adb -s "$SELECTED_DEVICE" get-state 2>/dev/null || echo 'unknown')."
    exit 0
fi

SCRCPY_PID=""

cleanup() {
    log "INFO" "Terminating device link session..."
    trap - EXIT SIGINT SIGTERM

    if [ -n "$SCRCPY_PID" ] && kill -0 "$SCRCPY_PID" 2>/dev/null; then
        kill "$SCRCPY_PID" 2>/dev/null || true
        wait "$SCRCPY_PID" 2>/dev/null || true
    fi

    log "INFO" "Device link session closed cleanly."
    exit 0
}

trap cleanup EXIT SIGINT SIGTERM

log "INFO" "Launching scrcpy for device: $SELECTED_DEVICE..."
scrcpy --serial "$SELECTED_DEVICE" --window-title "Lab Test Device ($SELECTED_DEVICE)" >> "$LOG_FILE" 2>&1 &
SCRCPY_PID=$!

wait "$SCRCPY_PID" 2>/dev/null || true
