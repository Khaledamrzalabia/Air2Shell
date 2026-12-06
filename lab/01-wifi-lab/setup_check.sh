#!/usr/bin/env bash
#
# setup_check.sh - Wireless Lab Environment & Hardware Readiness Checke
# Designed for Kali Linux controlled lab environments.
#

set -euo pipefail

# ------------------------------------------------------------------------------
# 0. Path Resolution & Directory Initialization
# ------------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
OUTPUT_DIR="$LAB_ROOT/outputs/wifi"
LOG_FILE="$OUTPUT_DIR/setup_check.log"
JSON_FILE="$OUTPUT_DIR/interface_status.json"

mkdir -p "$OUTPUT_DIR"

# Logging helper: outputs to stdout and appends to setup_check.log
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

log "INFO" "Starting wireless environment setup check..."
log "INFO" "Lab root directory: $LAB_ROOT"
log "INFO" "Target output directory: $OUTPUT_DIR"

# ------------------------------------------------------------------------------
# 1. Root Privilege Verification
# ------------------------------------------------------------------------------
if [ "$(id -u)" -ne 0 ]; then
    log "ERROR" "Root privileges are required to inspect hardware devices and manage system packages. Exiting."
    exit 1
fi
log "INFO" "Privilege check passed (running as root / UID 0)."

# ------------------------------------------------------------------------------
# 2. Package Dependency Checks & Installation
# ------------------------------------------------------------------------------
REQUIRED_PACKAGES=(
    "iw"
    "wireless-tools"
    "aircrack-ng"
    "ethtool"
    "usbutils"
    "jq"
)

log "INFO" "Checking required utilities: ${REQUIRED_PACKAGES[*]}..."
MISSING_PACKAGES=()

for pkg in "${REQUIRED_PACKAGES[@]}"; do
    if ! dpkg -s "$pkg" >/dev/null 2>&1; then
        MISSING_PACKAGES+=("$pkg")
    fi
done

if [ ${#MISSING_PACKAGES[@]} -gt 0 ]; then
    log "WARN" "Missing packages detected: ${MISSING_PACKAGES[*]}"
    log "INFO" "Running apt-get update..."
    export DEBIAN_FRONTEND=noninteractive
    if ! apt-get update -y >> "$LOG_FILE" 2>&1; then
        log "ERROR" "Failed to update package repositories via apt-get update."
        exit 1
    fi

    log "INFO" "Installing missing packages: ${MISSING_PACKAGES[*]}..."
    if ! apt-get install -y "${MISSING_PACKAGES[@]}" >> "$LOG_FILE" 2>&1; then
        log "ERROR" "Failed to install required packages: ${MISSING_PACKAGES[*]}."
        exit 1
    fi
    log "INFO" "All missing packages were installed successfully."
else
    log "INFO" "All required utilities are already installed."
fi

# ------------------------------------------------------------------------------
# 3 & 4. Wireless Interface Query & Hardware Inspection
# ------------------------------------------------------------------------------
log "INFO" "Discovering live wireless interfaces from /sys/class/net and iw dev..."

declare -A WIRELESS_IFACES

# Scan /sys/class/net for 802.11 wireless devices
if [ -d /sys/class/net ]; then
    for iface_path in /sys/class/net/*; do
        [ -e "$iface_path" ] || continue
        iface_name="$(basename "$iface_path")"
        if [ -d "$iface_path/wireless" ] || [ -d "$iface_path/phy80211" ]; then
            WIRELESS_IFACES["$iface_name"]=1
        fi
    done
fi

# Query nl80211 devices via iw dev
if command -v iw >/dev/null 2>&1; then
    while read -r line; do
        if [[ "$line" =~ Interface[[:space:]]+([a-zA-Z0-9_\.\-]+) ]]; then
            WIRELESS_IFACES["${BASH_REMATCH[1]}"]=1
        fi
    done < <(iw dev 2>/dev/null || true)
fi

INTERFACE_NAMES=("${!WIRELESS_IFACES[@]}")
INTERFACE_COUNT=${#INTERFACE_NAMES[@]}
log "INFO" "Discovered $INTERFACE_COUNT wireless interface(s)."

TMP_ITEMS_FILE="$(mktemp)"
echo "[]" > "$TMP_ITEMS_FILE"

if [ "$INTERFACE_COUNT" -eq 0 ]; then
    log "WARN" "No wireless network interfaces detected on the host."
else
    mapfile -t SORTED_IFACES < <(printf '%s\n' "${INTERFACE_NAMES[@]}" | sort)

    for iface in "${SORTED_IFACES[@]}"; do
        log "INFO" "Inspecting interface: $iface"

        # MAC Address
        mac_addr="unknown"
        if [ -f "/sys/class/net/$iface/address" ]; then
            mac_addr="$(cat "/sys/class/net/$iface/address" 2>/dev/null | tr -d '[:space:]' || echo "unknown")"
        fi

        # Operational State
        operstate="unknown"
        if [ -f "/sys/class/net/$iface/operstate" ]; then
            operstate="$(cat "/sys/class/net/$iface/operstate" 2>/dev/null | tr -d '[:space:]' || echo "unknown")"
        fi

        # Current Operating Mode
        current_mode="unknown"
        mode_val="$(iw dev "$iface" info 2>/dev/null | awk '/type/ {print $2; exit}' || true)"
        if [ -n "$mode_val" ]; then
            current_mode="$mode_val"
        elif command -v iwconfig >/dev/null 2>&1; then
            iwconfig_mode="$(iwconfig "$iface" 2>/dev/null | grep -o 'Mode:[^ ]*' | cut -d: -f2 || true)"
            [ -n "$iwconfig_mode" ] && current_mode="$(echo "$iwconfig_mode" | tr '[:upper:]' '[:lower:]')"
        fi

        # Kernel Drive
        driver="unknown"
        if [ -e "/sys/class/net/$iface/device/driver" ]; then
            driver="$(basename "$(readlink -f "/sys/class/net/$iface/device/driver")")"
        elif command -v ethtool >/dev/null 2>&1; then
            ethtool_driver="$(ethtool -i "$iface" 2>/dev/null | awk -F': ' '/driver:/ {print $2; exit}' || true)"
            [ -n "$ethtool_driver" ] && driver="$ethtool_driver"
        fi

        # Physical Device Mapping
        phy_name="unknown"
        if [ -e "/sys/class/net/$iface/phy80211" ]; then
            phy_name="$(basename "$(readlink -f "/sys/class/net/$iface/phy80211")")"
        fi
        if [ "$phy_name" = "unknown" ] || [ -z "$phy_name" ]; then
            phy_idx="$(iw dev "$iface" info 2>/dev/null | awk '/wiphy/ {print $2; exit}' || true)"
            if [ -n "$phy_idx" ]; then
                phy_name="phy${phy_idx}"
            fi
        fi

        # Hardware Monitor Mode Support
        monitor_supported=false
        if [ "$phy_name" != "unknown" ] && [ -n "$phy_name" ]; then
            phy_info="$(iw phy "$phy_name" info 2>/dev/null || iw "$phy_name" info 2>/dev/null || true)"
            if echo "$phy_info" | grep -A 25 "Supported interface modes:" | grep -q -E '^\s*\*\s*monitor'; then
                monitor_supported=true
            fi
        fi

        log "INFO" "  - MAC Address: $mac_addr"
        log "INFO" "  - Operational State: $operstate"
        log "INFO" "  - Current Mode: $current_mode"
        log "INFO" "  - Kernel Driver: $driver"
        log "INFO" "  - Physical Device: $phy_name"
        log "INFO" "  - Monitor Mode Supported: $monitor_supported"

        # Append inspected interface record to the JSON collection
        jq --arg iface "$iface" \
           --arg phy "$phy_name" \
           --arg mac "$mac_addr" \
           --arg state "$operstate" \
           --arg mode "$current_mode" \
           --arg drv "$driver" \
           --argjson mon "$monitor_supported" \
           '. += [{
               "interface": $iface,
               "phy": $phy,
               "mac_address": $mac,
               "operstate": $state,
               "current_mode": $mode,
               "driver": $drv,
               "monitor_mode_supported": $mon
           }]' "$TMP_ITEMS_FILE" > "${TMP_ITEMS_FILE}.tmp" && mv "${TMP_ITEMS_FILE}.tmp" "$TMP_ITEMS_FILE"
    done
fi

# ------------------------------------------------------------------------------
# 5. Output Generation
# ------------------------------------------------------------------------------
CURRENT_TIMESTAMP="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
SYSTEM_HOSTNAME="$(hostname 2>/dev/null || uname -n)"

jq -n \
   --arg ts "$CURRENT_TIMESTAMP" \
   --arg host "$SYSTEM_HOSTNAME" \
   --argjson count "$INTERFACE_COUNT" \
   --slurpfile ifaces "$TMP_ITEMS_FILE" \
   '{
       "timestamp": $ts,
       "hostname": $host,
       "wireless_interface_count": $count,
       "interfaces": $ifaces[0]
   }' > "$JSON_FILE"

rm -f "$TMP_ITEMS_FILE"

log "INFO" "Wireless inspection status recorded to $JSON_FILE"
log "INFO" "Setup check completed successfully."
