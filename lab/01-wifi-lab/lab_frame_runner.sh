#!/usr/bin/env bash
#
# lab_frame_runner.sh - Automated 802.11 Frame Analysis & Telemetry Runne
# Orchestrates monitor mode validation, live DSP stream capture, and SSE telemetry.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
OUTPUT_DIR="$LAB_ROOT/outputs/wifi"
DSP_LOG="$OUTPUT_DIR/dsp_stream.log"
DSP_STREAM="$OUTPUT_DIR/dsp_stream.jsonl"

mkdir -p "$OUTPUT_DIR"

# 1. Load configuration if present
if [ -f "$CONFIG_FILE" ]; then
    set -a
    . "$CONFIG_FILE"
    set +a
fi

C_RESET="\033[0m"
C_BOLD="\033[1m"
C_CYAN="\033[1;36m"
C_GREEN="\033[1;32m"
C_YELLOW="\033[1;33m"
C_RED="\033[1;31m"
C_DIM="\033[2m"

echo -e "${C_CYAN}${C_BOLD}=== Air2Shell: Lab 802.11 Frame Telemetry Runner ===${C_RESET}"

# 2. Root check
if [ "$(id -u)" -ne 0 ]; then
    echo -e "${C_RED}[ERROR] Root privileges required for raw wireless frame inspection.${C_RESET}" >&2
    exit 1
fi

# 3. Determine and validate interface
IFACE="${MON_IFACE:-${LAB_WIFI_IFACE:-${1:-}}}"

# If IFACE is empty or points to a non-existent interface (e.g. mon0 was deleted), auto-detect
if [ -z "$IFACE" ] || [ ! -d "/sys/class/net/$IFACE" ]; then
    IFACE=""
    # 1) Try detecting active monitor interface from iw dev
    if command -v iw >/dev/null 2>&1; then
        auto_mon="$(iw dev 2>/dev/null | awk '$1=="Interface"{iface=$2} $1=="type" && $2=="monitor"{print iface; exit}' || true)"
        [ -n "$auto_mon" ] && [ -d "/sys/class/net/$auto_mon" ] && IFACE="$auto_mon"
    fi
    # 2) If still none, check any physical wireless adapter in /sys/class/net
    if [ -z "$IFACE" ] && [ -d /sys/class/net ]; then
        for p in /sys/class/net/*; do
            [ -e "$p" ] || continue
            iname="$(basename "$p")"
            if [ -d "$p/wireless" ] || [ -d "$p/phy80211" ]; then
                IFACE="$iname"
                break
            fi
        done
    fi
fi

if [ -z "$IFACE" ]; then
    echo -e "${C_YELLOW}[!] No valid wireless interface specified or detected.${C_RESET}"
    if [ -t 0 ]; then
        echo -e "${C_CYAN}[*] Launching wifi_select.sh to configure monitor interface...${C_RESET}"
        bash "$SCRIPT_DIR/wifi_select.sh"
        if [ -f "$CONFIG_FILE" ]; then
            set -a
            . "$CONFIG_FILE"
            set +a
        fi
        IFACE="${MON_IFACE:-}"
    fi
fi

if [ -z "$IFACE" ] || [ ! -d "/sys/class/net/$IFACE" ]; then
    echo -e "${C_RED}[ERROR] Valid wireless interface not found: '${IFACE}'.${C_RESET}" >&2
    exit 1
fi

# Ensure the interface is in monitor mode if not already
if command -v iw >/dev/null 2>&1; then
    cur_type="$(iw dev "$IFACE" info 2>/dev/null | awk '/type/ {print $2; exit}' || true)"
    if [ "$cur_type" != "monitor" ]; then
        echo -e "${C_DIM}[*] Switching $IFACE to monitor mode...${C_RESET}"
        ip link set "$IFACE" down 2>/dev/null || true
        if ! iw dev "$IFACE" set type monitor 2>/dev/null; then
            if command -v airmon-ng >/dev/null 2>&1; then
                airmon-ng start "$IFACE" >/dev/null 2>&1 || true
                if ip link show "${IFACE}mon" >/dev/null 2>&1; then
                    IFACE="${IFACE}mon"
                fi
            fi
        fi
    fi
fi

# Ensure monitor interface is UP
ip link set "$IFACE" up 2>/dev/null || true

# Tune channel if TARGET_CHANNEL is set
if [ -n "${TARGET_CHANNEL:-}" ] && [[ "$TARGET_CHANNEL" =~ ^[0-9]+$ ]] && [ "$TARGET_CHANNEL" -gt 0 ]; then
    echo -e "${C_DIM}[*] Tuning $IFACE to channel $TARGET_CHANNEL...${C_RESET}"
    iw dev "$IFACE" set channel "$TARGET_CHANNEL" 2>/dev/null || iwconfig "$IFACE" channel "$TARGET_CHANNEL" 2>/dev/null || true
fi

echo -e "${C_GREEN}[✓] Active Monitor Interface:${C_RESET} ${C_BOLD}$IFACE${C_RESET}"
[ -n "${TARGET_SSID:-}" ] && echo -e "${C_DIM}    - Target SSID:    ${TARGET_SSID}${C_RESET}"
[ -n "${TARGET_BSSID:-}" ] && echo -e "${C_DIM}    - Target BSSID:   ${TARGET_BSSID}${C_RESET}"
[ -n "${TARGET_CHANNEL:-}" ] && echo -e "${C_DIM}    - Target Channel: ${TARGET_CHANNEL}${C_RESET}"
echo -e "${C_DIM}    - Telemetry Stream: $DSP_STREAM${C_RESET}"
echo -e "${C_DIM}    - Session Log:      $DSP_LOG${C_RESET}"

# 4. Clean exit handling
DSP_PID=""

cleanup() {
    echo -e "\n${C_YELLOW}[*] Stopping 802.11 frame telemetry runner...${C_RESET}"
    trap - EXIT SIGINT SIGTERM

    if [ -n "$DSP_PID" ] && kill -0 "$DSP_PID" 2>/dev/null; then
        kill -TERM "$DSP_PID" 2>/dev/null || true
        wait "$DSP_PID" 2>/dev/null || true
    fi

    echo -e "${C_GREEN}[+] Frame telemetry stopped cleanly.${C_RESET}"
    exit 0
}

trap cleanup EXIT SIGINT SIGTERM

# 5. Launch Python DSP Airborne Frame Streame
echo -e "\n${C_CYAN}[*] Starting dsp_air_stream.py in foreground (Press Ctrl+C to stop)...${C_RESET}\n"

python3 "$SCRIPT_DIR/dsp_air_stream.py" -i "$IFACE" >> "$DSP_LOG" 2>&1 &
DSP_PID=$!

# Monitor line additions in real-time
if [ -f "$DSP_STREAM" ]; then
    tail -n 10 -f "$DSP_STREAM" &
    TAIL_PID=$!
    wait "$DSP_PID" 2>/dev/null || true
    kill "$TAIL_PID" 2>/dev/null || true
else
    wait "$DSP_PID" 2>/dev/null || true
fi
