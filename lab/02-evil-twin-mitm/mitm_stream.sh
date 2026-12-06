#!/usr/bin/env bash
#
# mitm_stream.sh - Real-Time Network & Neighbor Telemetry Streaming
# Streams packet summaries and ARP/neighbor events line-by-line as JSONL.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
[ -f "$CONFIG_FILE" ] && set -a && . "$CONFIG_FILE" && set +a

OUTPUT_DIR="$LAB_ROOT/outputs/mitm"
STREAM_FILE="$OUTPUT_DIR/traffic_stream.jsonl"
LOG_FILE="$OUTPUT_DIR/capture.log"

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

# 1. Root check
if [ "$(id -u)" -ne 0 ]; then
    log "ERROR" "Root privileges are required for packet capture and interface monitoring."
    exit 1
fi

# 2. Argument / Interface validation
LAB_IFACE="${LAB_IFACE:-${1:-}}"

if [ -z "$LAB_IFACE" ]; then
    echo "Usage: $0 <LAB_IFACE>" >&2
    exit 1
fi

if [ ! -d "/sys/class/net/$LAB_IFACE" ]; then
    log "ERROR" "Interface '$LAB_IFACE' does not exist."
    exit 1
fi

if ! command -v jq >/dev/null 2>&1 || ! command -v tcpdump >/dev/null 2>&1; then
    log "ERROR" "'jq' and 'tcpdump' must be installed to run this stream."
    exit 1
fi

# Interface-mode sanity: IP-level MITM capture needs a managed/AP interface. On a
# monitor interface tcpdump yields 802.11 radiotap frames, not IP packet summaries.
if command -v iw >/dev/null 2>&1; then
    IFACE_MODE="$(iw dev "$LAB_IFACE" info 2>/dev/null | awk '/type/ {print $2; exit}' || true)"
    if [ "$IFACE_MODE" = "monitor" ]; then
        log "WARN" "$LAB_IFACE is in monitor mode; tcpdump will show 802.11 frames, not IP. Use the AP/managed interface for IP-level MITM capture."
    fi
fi

log "INFO" "Starting live traffic and neighbor telemetry on $LAB_IFACE..."

TCPDUMP_PID=""
NEIGH_PID=""

cleanup() {
    log "INFO" "Stopping telemetry collection processes..."
    trap - EXIT SIGINT SIGTERM

    if [ -n "$TCPDUMP_PID" ] && kill -0 "$TCPDUMP_PID" 2>/dev/null; then
        kill "$TCPDUMP_PID" 2>/dev/null || true
    fi

    if [ -n "$NEIGH_PID" ] && kill -0 "$NEIGH_PID" 2>/dev/null; then
        kill "$NEIGH_PID" 2>/dev/null || true
    fi

    local now
    now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
    jq -c -n --unbuffered \
        --arg module "mitm" \
        --arg event "stream_stopped" \
        --arg timestamp "$now" \
        --arg iface "$LAB_IFACE" \
        '{
            "module": $module,
            "event": $event,
            "timestamp": $timestamp,
            "interface": $iface
        }' >> "$STREAM_FILE"

    log "INFO" "Telemetry stream closed cleanly."
    exit 0
}

trap cleanup EXIT SIGINT SIGTERM

# Initial stream started event
now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
jq -c -n --unbuffered \
    --arg module "mitm" \
    --arg event "stream_started" \
    --arg timestamp "$now" \
    --arg iface "$LAB_IFACE" \
    '{
        "module": $module,
        "event": $event,
        "timestamp": $timestamp,
        "interface": $iface
    }' >> "$STREAM_FILE"

# 3. Stream live packets using line-buffered tcpdump
(
    stdbuf -oL tcpdump -l -nn -tt -q -i "$LAB_IFACE" 2>>"$LOG_FILE" | while IFS= read -r line; do
        ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
        jq -c -n --unbuffered \
            --arg module "mitm" \
            --arg event "packet" \
            --arg timestamp "$ts" \
            --arg iface "$LAB_IFACE" \
            --arg raw "$line" \
            '{
                "module": $module,
                "event": $event,
                "timestamp": $timestamp,
                "interface": $iface,
                "summary": $raw
            }' >> "$STREAM_FILE"
    done
) &
TCPDUMP_PID=$!

# 4. Stream neighbor/ARP table updates
(
    while true; do
        while IFS= read -r line; do
            [ -z "$line" ] && continue
            ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
            jq -c -n --unbuffered \
                --arg module "mitm" \
                --arg event "neighbor_state" \
                --arg timestamp "$ts" \
                --arg iface "$LAB_IFACE" \
                --arg raw "$line" \
                '{
                    "module": $module,
                    "event": $event,
                    "timestamp": $timestamp,
                    "interface": $iface,
                    "neighbor_entry": $raw
                }' >> "$STREAM_FILE"
        done < <(ip neigh show dev "$LAB_IFACE" 2>/dev/null || true)

        sleep 5
    done
) &
NEIGH_PID=$!

log "INFO" "Capture active (PID $TCPDUMP_PID, $NEIGH_PID). Streaming to $STREAM_FILE..."

# Wait on background processes
wait "$TCPDUMP_PID" 2>/dev/null || true
