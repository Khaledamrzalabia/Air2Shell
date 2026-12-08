#!/usr/bin/env bash
#
# wifi_stream.sh - Real-Time Wireless Event & Status Streaming
# Designed for Kali Linux controlled lab environments.
# Emits line-buffered JSON objects into outputs/wifi/wifi_events.jsonl
#

set -euo pipefail

# ------------------------------------------------------------------------------
# 0. Path Resolution & Parameters
# ------------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
OUTPUT_DIR="$LAB_ROOT/outputs/wifi"
STREAM_FILE="$OUTPUT_DIR/wifi_events.jsonl"

POLL_INTERVAL=5
TARGET_IFACE=""

# Parse optional command line flags
while [[ $# -gt 0 ]]; do
    case "$1" in
        -i|--interface)
            TARGET_IFACE="$2"
            shift 2
            ;;
        -t|--interval)
            POLL_INTERVAL="$2"
            shift 2
            ;;
        -h|--help)
            echo "Usage: $0 [-i <interface>] [-t <poll_interval_seconds>]"
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 1
            ;;
    esac
done

mkdir -p "$OUTPUT_DIR"

# ------------------------------------------------------------------------------
# 1. Environment & Privilege Verification
# ------------------------------------------------------------------------------
if [ "$(id -u)" -ne 0 ]; then
    echo "[ERROR] Root privileges required for raw wireless streaming. Exiting." >&2
    exit 1
fi

if ! command -v jq >/dev/null 2>&1; then
    echo "[ERROR] 'jq' is required for JSON event streaming. Run setup_check.sh first." >&2
    exit 1
fi

# ------------------------------------------------------------------------------
# 2. Event Emitters (Line-buffered JSONL)
# ------------------------------------------------------------------------------
emit_lifecycle_event() {
    local ev="$1"
    local status="$2"
    local msg="$3"
    local now
    now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

    jq -c -n --unbuffered \
        --arg event "$ev" \
        --arg timestamp "$now" \
        --arg status "$status" \
        --arg message "$msg" \
        --argjson pid "$$" \
        '{
            "event": $event,
            "timestamp": $timestamp,
            "pid": $pid,
            "status": $status,
            "message": $message
        }' >> "$STREAM_FILE"
}

emit_interface_event() {
    local iface="$1"
    local state="$2"
    local mode="$3"
    local mac="$4"
    local drv="$5"
    local phy="$6"
    local mon="$7"
    local now
    now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

    jq -c -n --unbuffered \
        --arg event "interface_state" \
        --arg timestamp "$now" \
        --arg interface "$iface" \
        --arg phy "$phy" \
        --arg operstate "$state" \
        --arg mode "$mode" \
        --arg mac "$mac" \
        --arg driver "$drv" \
        --argjson monitor_supported "$mon" \
        '{
            "event": $event,
            "timestamp": $timestamp,
            "interface": $interface,
            "phy": $phy,
            "operstate": $operstate,
            "mode": $mode,
            "mac_address": $mac,
            "driver": $driver,
            "monitor_mode_supported": $monitor_supported
        }' >> "$STREAM_FILE"
}

emit_nl80211_event() {
    local raw="$1"
    local now
    now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

    local iface=""
    local action="$raw"
    if [[ "$raw" =~ :[[:space:]]+([a-zA-Z0-9_\.\-]+):[[:space:]]+(.*) ]]; then
        iface="${BASH_REMATCH[1]}"
        action="${BASH_REMATCH[2]}"
    elif [[ "$raw" =~ ^([a-zA-Z0-9_\.\-]+):[[:space:]]+(.*) ]]; then
        iface="${BASH_REMATCH[1]}"
        action="${BASH_REMATCH[2]}"
    fi

    jq -c -n --unbuffered \
        --arg event "nl80211_event" \
        --arg timestamp "$now" \
        --arg interface "$iface" \
        --arg action "$action" \
        --arg raw "$raw" \
        '{
            "event": $event,
            "timestamp": $timestamp,
            "interface": $interface,
            "action": $action,
            "raw": $raw
        }' >> "$STREAM_FILE"
}

emit_link_event() {
    local iface="$1"
    command -v iw >/dev/null 2>&1 || return 0
    local link_out
    link_out="$(iw dev "$iface" link 2>/dev/null || true)"
    local now
    now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

    if echo "$link_out" | grep -qi "Not connected"; then
        jq -c -n --unbuffered \
            --arg event "link_status" \
            --arg timestamp "$now" \
            --arg interface "$iface" \
            --argjson connected false \
            '{
                "event": $event,
                "timestamp": $timestamp,
                "interface": $interface,
                "connected": $connected
            }' >> "$STREAM_FILE"
    elif echo "$link_out" | grep -qi "Connected to"; then
        local bssid ssid freq signal
        bssid="$(echo "$link_out" | grep -i "Connected to" | awk '{print $3}' || true)"
        ssid="$(echo "$link_out" | grep -i "SSID:" | sed 's/^[[:space:]]*SSID:[[:space:]]*//' || true)"
        freq="$(echo "$link_out" | grep -i "freq:" | awk '{print $2}' | tr -dc '0-9' || true)"
        signal="$(echo "$link_out" | grep -i "signal:" | awk '{print $2}' | grep -Eo '^-?[0-9]+' || true)"

        jq -c -n --unbuffered \
            --arg event "link_status" \
            --arg timestamp "$now" \
            --arg interface "$iface" \
            --argjson connected true \
            --arg bssid "$bssid" \
            --arg ssid "$ssid" \
            --argjson freq "${freq:-0}" \
            --argjson signal_dbm "${signal:-0}" \
            '{
                "event": $event,
                "timestamp": $timestamp,
                "interface": $interface,
                "connected": $connected,
                "bssid": $bssid,
                "ssid": $ssid,
                "freq_mhz": $freq,
                "signal_dbm": $signal_dbm
            }' >> "$STREAM_FILE"
    fi
}

emit_scan_dump() {
    local iface="$1"
    command -v iw >/dev/null 2>&1 || return 0
    local scan_out
    scan_out="$(iw dev "$iface" scan dump 2>/dev/null || true)"
    [ -z "$scan_out" ] && return 0

    local current_bssid=""
    local current_freq="0"
    local current_signal="0"
    local current_ssid=""
    local now

    record_bss() {
        if [ -n "$current_bssid" ]; then
            now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
            local safe_freq safe_sig
            safe_freq="$(echo "${current_freq:-0}" | grep -Eo '^[0-9]+' || echo "0")"
            safe_sig="$(echo "${current_signal:-0}" | grep -Eo '^-?[0-9]+' || echo "0")"
            jq -c -n --unbuffered \
                --arg event "scan_result" \
                --arg timestamp "$now" \
                --arg interface "$iface" \
                --arg bssid "$current_bssid" \
                --arg ssid "$current_ssid" \
                --argjson freq "${safe_freq:-0}" \
                --argjson signal_dbm "${safe_sig:-0}" \
                '{
                    "event": $event,
                    "timestamp": $timestamp,
                    "interface": $interface,
                    "bssid": $bssid,
                    "ssid": $ssid,
                    "freq_mhz": $freq,
                    "signal_dbm": $signal_dbm
                }' >> "$STREAM_FILE"
        fi
    }

    while IFS= read -r line; do
        if [[ "$line" =~ ^BSS[[:space:]]+([0-9a-fA-F:]{17}) ]]; then
            record_bss
            current_bssid="${BASH_REMATCH[1]}"
            current_freq="0"
            current_signal="0"
            current_ssid=""
        elif [[ "$line" =~ freq:[[:space:]]+([0-9]+) ]]; then
            current_freq="${BASH_REMATCH[1]}"
        elif [[ "$line" =~ signal:[[:space:]]+([-\.0-9]+)[[:space:]]*dBm ]]; then
            current_signal="${BASH_REMATCH[1]}"
        elif [[ "$line" =~ SSID:[[:space:]]*(.*) ]]; then
            current_ssid="${BASH_REMATCH[1]}"
        fi
    done <<< "$scan_out"
    record_bss
}

# ------------------------------------------------------------------------------
# 3. Process Management & Signal Traps
# ------------------------------------------------------------------------------
IW_SUB_PID=""
SLEEP_PID=""

cleanup() {
    local sig="${1:-EXIT}"
    trap - SIGINT SIGTERM SIGHUP EXIT

    if [ -n "$IW_SUB_PID" ] && kill -0 "$IW_SUB_PID" 2>/dev/null; then
        kill "$IW_SUB_PID" 2>/dev/null || true
        wait "$IW_SUB_PID" 2>/dev/null || true
    fi

    if [ -n "$SLEEP_PID" ] && kill -0 "$SLEEP_PID" 2>/dev/null; then
        kill "$SLEEP_PID" 2>/dev/null || true
    fi

    emit_lifecycle_event "stream_stopped" "clean_exit" "Wireless event stream stopped (received $sig)"
    exit 0
}

trap 'cleanup SIGINT' SIGINT
trap 'cleanup SIGTERM' SIGTERM
trap 'cleanup SIGHUP' SIGHUP
trap 'cleanup EXIT' EXIT

# ------------------------------------------------------------------------------
# 4. Background nl80211 Netlink Listene
# ------------------------------------------------------------------------------
emit_lifecycle_event "stream_started" "active" "Wireless event stream initialized. Output: $STREAM_FILE"

if command -v iw >/dev/null 2>&1; then
    stdbuf_cmd=""
    if command -v stdbuf >/dev/null 2>&1; then
        stdbuf_cmd="stdbuf -oL"
    fi

    (
        $stdbuf_cmd iw event -t 2>/dev/null || true
    ) | while IFS= read -r line; do
        [ -n "$line" ] && emit_nl80211_event "$line"
    done &
    IW_SUB_PID=$!
fi

# ------------------------------------------------------------------------------
# 5. Interface Discovery & Polling Loop
# ------------------------------------------------------------------------------
get_live_interfaces() {
    declare -A ifaces
    if [ -d /sys/class/net ]; then
        for p in /sys/class/net/*; do
            [ -e "$p" ] || continue
            local name
            name="$(basename "$p")"
            if [ -d "$p/wireless" ] || [ -d "$p/phy80211" ]; then
                ifaces["$name"]=1
            fi
        done
    fi
    if command -v iw >/dev/null 2>&1; then
        while read -r line; do
            if [[ "$line" =~ Interface[[:space:]]+([a-zA-Z0-9_\.\-]+) ]]; then
                ifaces["${BASH_REMATCH[1]}"]=1
            fi
        done < <(iw dev 2>/dev/null || true)
    fi
    echo "${!ifaces[@]}"
}

inspect_and_emit_interface() {
    local iface="$1"

    local mac="unknown"
    [ -f "/sys/class/net/$iface/address" ] && mac="$(cat "/sys/class/net/$iface/address" 2>/dev/null | tr -d '[:space:]' || echo "unknown")"

    local state="unknown"
    [ -f "/sys/class/net/$iface/operstate" ] && state="$(cat "/sys/class/net/$iface/operstate" 2>/dev/null | tr -d '[:space:]' || echo "unknown")"

    local mode="unknown"
    local m_val
    m_val="$(iw dev "$iface" info 2>/dev/null | awk '/type/ {print $2; exit}' || true)"
    if [ -n "$m_val" ]; then
        mode="$m_val"
    elif command -v iwconfig >/dev/null 2>&1; then
        local c_mode
        c_mode="$(iwconfig "$iface" 2>/dev/null | grep -o 'Mode:[^ ]*' | cut -d: -f2 || true)"
        [ -n "$c_mode" ] && mode="$(echo "$c_mode" | tr '[:upper:]' '[:lower:]')"
    fi

    local driver="unknown"
    if [ -e "/sys/class/net/$iface/device/driver" ]; then
        driver="$(basename "$(readlink -f "/sys/class/net/$iface/device/driver")")"
    elif command -v ethtool >/dev/null 2>&1; then
        local d_val
        d_val="$(ethtool -i "$iface" 2>/dev/null | awk -F': ' '/driver:/ {print $2; exit}' || true)"
        [ -n "$d_val" ] && driver="$d_val"
    fi

    local phy="unknown"
    if [ -e "/sys/class/net/$iface/phy80211" ]; then
        phy="$(basename "$(readlink -f "/sys/class/net/$iface/phy80211")")"
    fi
    if [ "$phy" = "unknown" ] || [ -z "$phy" ]; then
        local p_idx
        p_idx="$(iw dev "$iface" info 2>/dev/null | awk '/wiphy/ {print $2; exit}' || true)"
        [ -n "$p_idx" ] && phy="phy${p_idx}"
    fi

    local mon_supported=false
    if [ "$phy" != "unknown" ] && [ -n "$phy" ]; then
        local p_info
        p_info="$(iw phy "$phy" info 2>/dev/null || iw "$phy" info 2>/dev/null || true)"
        if echo "$p_info" | grep -A 25 "Supported interface modes:" | grep -q -E '^\s*\*\s*monitor'; then
            mon_supported=true
        fi
    fi

    emit_interface_event "$iface" "$state" "$mode" "$mac" "$driver" "$phy" "$mon_supported"
}

# Main polling loop
while true; do
    raw_ifaces="$(get_live_interfaces)"
    read -r -a iface_list <<< "$raw_ifaces"

    if [ ${#iface_list[@]} -eq 0 ]; then
        emit_lifecycle_event "interface_status" "idle" "No wireless interfaces detected on host system"
    else
        for dev in "${iface_list[@]}"; do
            if [ -n "$TARGET_IFACE" ] && [ "$dev" != "$TARGET_IFACE" ]; then
                continue
            fi
            inspect_and_emit_interface "$dev"
            emit_link_event "$dev"
            emit_scan_dump "$dev"
        done
    fi

    sleep "$POLL_INTERVAL" &
    SLEEP_PID=$!
    wait "$SLEEP_PID" 2>/dev/null || true
    SLEEP_PID=""
done
