#!/usr/bin/env bash
#
# device_stream.sh - Live Android ADB Device & Wi-Fi Link State Streame
# Tracks connected test device state and active Wi-Fi link status (SSID, BSSID, IP).
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
[ -f "$CONFIG_FILE" ] && set -a && . "$CONFIG_FILE" && set +a

OUTPUT_DIR="$LAB_ROOT/outputs/device"
STREAM_FILE="$OUTPUT_DIR/device_stream.jsonl"
LOG_FILE="$OUTPUT_DIR/device_link.log"

POLL_INTERVAL=2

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

if ! command -v adb >/dev/null 2>&1 || ! command -v jq >/dev/null 2>&1; then
    log "ERROR" "'adb' and 'jq' are required for device telemetry monitoring."
    exit 1
fi

adb start-server >> "$LOG_FILE" 2>&1 || true

log "INFO" "Starting live Android test device and Wi-Fi link state stream..."

SLEEP_PID=""

cleanup() {
    log "INFO" "Stopping device telemetry stream..."
    trap - EXIT SIGINT SIGTERM

    if [ -n "$SLEEP_PID" ] && kill -0 "$SLEEP_PID" 2>/dev/null; then
        kill "$SLEEP_PID" 2>/dev/null || true
    fi

    local now
    now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
    jq -c -n --unbuffered \
        --arg module "device" \
        --arg event "stream_stopped" \
        --arg timestamp "$now" \
        '{
            "module": $module,
            "event": $event,
            "timestamp": $timestamp
        }' >> "$STREAM_FILE"

    log "INFO" "Device stream stopped cleanly."
    exit 0
}

trap cleanup EXIT SIGINT SIGTERM

# Initial stream started event
now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
jq -c -n --unbuffered \
    --arg module "device" \
    --arg event "stream_started" \
    --arg timestamp "$now" \
    '{
        "module": $module,
        "event": $event,
        "timestamp": $timestamp
    }' >> "$STREAM_FILE"

declare -A KNOWN_DEVICES
declare -A LAST_WIFI_STATE

while true; do
    raw_devices="$(adb devices -l 2>/dev/null | tail -n +2 || true)"
    # Reset per-cycle seen map: `declare -A` does NOT clear an existing
    # associative array, so stale serials would otherwise persist across
    # poll cycles and break disconnect detection (inflating device count).
    unset CURRENT_SEEN
    declare -A CURRENT_SEEN

    while IFS= read -r line; do
        [ -z "$line" ] && continue
        serial="$(awk '{print $1}' <<< "$line")"
        state="$(awk '{print $2}' <<< "$line")"
        [ -z "$serial" ] && continue

        model=""
        if [[ "$line" =~ model:([^[:space:]]+) ]]; then
            model="${BASH_REMATCH[1]}"
        fi

        CURRENT_SEEN["$serial"]="$state"

        # Check device level connection change
        prev_state="${KNOWN_DEVICES[$serial]:-none}"
        if [ "$prev_state" != "$state" ]; then
            event_type="device_connected"
            [ "$prev_state" != "none" ] && event_type="device_state_changed"

            ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
            jq -c -n --unbuffered \
                --arg module "device" \
                --arg event "$event_type" \
                --arg timestamp "$ts" \
                --arg serial "$serial" \
                --arg state "$state" \
                --arg prev_state "$prev_state" \
                --arg model "$model" \
                '{
                    "module": $module,
                    "event": $event,
                    "timestamp": $timestamp,
                    "serial": $serial,
                    "state": $state,
                    "previous_state": $prev_state,
                    "model": $model
                }' >> "$STREAM_FILE"

            KNOWN_DEVICES["$serial"]="$state"
        fi

        # If device is authorized, query its live Wi-Fi connection status
        if [ "$state" = "device" ]; then
            wifi_info="$(adb -s "$serial" shell dumpsys wifi 2>/dev/null | grep -E "mNetworkInfo|mWifiInfo" | head -n 3 || true)"
            wifi_ssid="$(grep -o 'SSID: "[^"]*"' <<< "$wifi_info" | head -n 1 | cut -d'"' -f2 || echo "")"
            wifi_bssid="$(grep -Eo 'BSSID: [0-9a-fA-F:]{17}' <<< "$wifi_info" | head -n 1 | awk '{print $2}' || echo "")"
            wifi_ip="$(adb -s "$serial" shell ip -4 addr show wlan0 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 || echo "")"
            
            link_status="DISCONNECTED"
            if [ -n "$wifi_ssid" ] && [ "$wifi_ssid" != "<unknown ssid>" ]; then
                link_status="CONNECTED"
            fi

            prev_link="${LAST_WIFI_STATE[$serial]:-none}"
            if [ "$prev_link" != "$link_status" ]; then
                ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
                jq -c -n --unbuffered \
                    --arg module "device" \
                    --arg event "wifi_link_state_changed" \
                    --arg timestamp "$ts" \
                    --arg serial "$serial" \
                    --arg link_status "$link_status" \
                    --arg prev_link "$prev_link" \
                    --arg ssid "$wifi_ssid" \
                    --arg bssid "$wifi_bssid" \
                    --arg ip "$wifi_ip" \
                    '{
                        "module": $module,
                        "event": $event,
                        "timestamp": $timestamp,
                        "serial": $serial,
                        "wifi_link_status": $link_status,
                        "previous_link": $prev_link,
                        "ssid": $ssid,
                        "bssid": $bssid,
                        "ip_address": $ip
                    }' >> "$STREAM_FILE"
                
                LAST_WIFI_STATE["$serial"]="$link_status"
            fi
        fi
    done <<< "$raw_devices"

    # Detect disconnected devices
    for known_serial in "${!KNOWN_DEVICES[@]}"; do
        if [ -z "${CURRENT_SEEN[$known_serial]:-}" ]; then
            ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
            jq -c -n --unbuffered \
                --arg module "device" \
                --arg event "device_disconnected" \
                --arg timestamp "$ts" \
                --arg serial "$known_serial" \
                '{
                    "module": $module,
                    "event": $event,
                    "timestamp": $timestamp,
                    "serial": $serial
                }' >> "$STREAM_FILE"

            unset "KNOWN_DEVICES[$known_serial]"
            unset "LAST_WIFI_STATE[$known_serial]"
        fi
    done

    sleep "$POLL_INTERVAL" &
    SLEEP_PID=$!
    wait "$SLEEP_PID" 2>/dev/null || true
    SLEEP_PID=""
done
