#!/usr/bin/env bash
#
# rogue_ap_dhcp.sh - Controlled Lab Awareness AP & DHCP Serve
# Broadcasts an open test AP with DHCP and logs client leases for awareness display.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
OUTPUT_DIR="$LAB_ROOT/outputs/mitm"
AP_CONF="$OUTPUT_DIR/hostapd_lab.conf"
DHCP_CONF="$OUTPUT_DIR/dnsmasq_dhcp.conf"
LEASE_FILE="$OUTPUT_DIR/dhcp_leases.log"
LOG_FILE="$OUTPUT_DIR/rogue_ap.log"
STREAM_FILE="$OUTPUT_DIR/traffic_stream.jsonl"

mkdir -p "$OUTPUT_DIR"

# shellcheck disable=SC1090
. "$LAB_ROOT/core/lib.sh"
a2s_load_config

if [ "$(id -u)" -ne 0 ]; then
    echo "[!] Root privileges required to start AP and DHCP service." >&2
    exit 1
fi

AP_IFACE="${AP_IFACE:-${LAB_IFACE:-wlan0}}"
AP_SSID="${TARGET_SSID:-Lab-Awareness-Test}"
AP_CHANNEL="${TARGET_CHANNEL:-6}"
if ! [[ "${AP_CHANNEL}" =~ ^[0-9]+$ ]] || [ "${AP_CHANNEL}" -lt 1 ] || [ "${AP_CHANNEL}" -gt 14 ]; then
    AP_CHANNEL="6"
fi
AP_IP="192.168.4.1"

# Avoid conflicts if AP_IFACE equals monitor interface or doesn't exist
if [ "${AP_IFACE}" = "${MON_IFACE:-}" ] || [ ! -d "/sys/class/net/${AP_IFACE}" ]; then
    FOUND_ALT=""
    for iface in /sys/class/net/*; do
        iname="$(basename "$iface")"
        if [ "$iname" != "${MON_IFACE:-}" ] && [[ "$iname" != mon* ]] && { [ -d "$iface/wireless" ] || [ -d "$iface/phy80211" ]; }; then
            FOUND_ALT="$iname"
            break
        fi
    done
    if [ -n "$FOUND_ALT" ]; then
        AP_IFACE="$FOUND_ALT"
    elif [ ! -d "/sys/class/net/${AP_IFACE}" ]; then
        # Last resort: pick any existing wireless interface (even mon* / wlan*mon)
        for iface in /sys/class/net/*; do
            iname="$(basename "$iface")"
            if [ -d "$iface/wireless" ] || [ -d "$iface/phy80211" ]; then
                AP_IFACE="$iname"
                break
            fi
        done
    fi
fi

if [ ! -d "/sys/class/net/${AP_IFACE}" ]; then
    echo "[ERROR] No valid wireless interface found for Evil Twin AP (tried '${AP_IFACE}')." >&2
    exit 1
fi

# Tell NetworkManager not to interfere with AP_IFACE if nmcli is present
if command -v nmcli >/dev/null 2>&1; then
    nmcli dev set "$AP_IFACE" managed no 2>/dev/null || true
fi

echo "[*] Setting up Awareness AP on $AP_IFACE (SSID: $AP_SSID, Ch: $AP_CHANNEL)..."

# Ensure required tools are installed (fail fast with clear error, never silent apt-get)
for cmd in hostapd dnsmasq jq ip; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "[ERROR] Missing required dependency '$cmd'. Install it before launching Evil Twin." >&2
        exit 127
    fi
done

# Remove conflicting virtual monitor interface (mon0) if present so ath9k_htc allows AP mode
if [ "$AP_IFACE" != "mon0" ] && ip link show mon0 >/dev/null 2>&1; then
    iw dev mon0 del 2>/dev/null || true
fi

# Ensure AP_IFACE is in managed mode (not monitor mode) before hostapd
if command -v iw >/dev/null 2>&1; then
    cur_type="$(iw dev "$AP_IFACE" info 2>/dev/null | awk '/type/ {print $2; exit}' || true)"
    if [ "$cur_type" = "monitor" ]; then
        echo "[*] Switching $AP_IFACE from monitor to managed mode for hostapd..."
        ip link set "$AP_IFACE" down 2>/dev/null || true
        iw dev "$AP_IFACE" set type managed 2>/dev/null || true
    fi
fi

# Configure IP on interface
ip link set "$AP_IFACE" down 2>/dev/null || true
ip addr flush dev "$AP_IFACE" 2>/dev/null || true
ip link set "$AP_IFACE" up 2>/dev/null || true
ip addr add "$AP_IP/24" dev "$AP_IFACE" 2>/dev/null || true

# Generate hostapd config (Open network)
cat <<EOF > "$AP_CONF"
interface=$AP_IFACE
driver=nl80211
ssid=$AP_SSID
hw_mode=g
channel=$AP_CHANNEL
auth_algs=1
wmm_enabled=0
EOF

# Generate dnsmasq DHCP-only config (port=0 avoids colliding with dns_lab_setup on port 53)
cat <<EOF > "$DHCP_CONF"
interface=$AP_IFACE
bind-interfaces
port=0
dhcp-range=192.168.4.50,192.168.4.150,12h
dhcp-option=3,$AP_IP
dhcp-option=6,$AP_IP
dhcp-leasefile=$LEASE_FILE
log-facility=$LOG_FILE
log-dhcp
EOF

HOSTAPD_PID=""
AIRBASE_PID=""
DNSMASQ_PID=""
LEASE_WATCHER_PID=""
DHCP_IFACE="$AP_IFACE"

cleanup() {
    echo "[*] Stopping Awareness AP and DHCP services..."
    trap - EXIT SIGINT SIGTERM

    for pid in "$LEASE_WATCHER_PID" "$HOSTAPD_PID" "$AIRBASE_PID" "$DNSMASQ_PID"; do
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null || true
        fi
    done

    pkill -f "hostapd $AP_CONF" 2>/dev/null || true
    pkill -f "airbase-ng -e" 2>/dev/null || true
    pkill -f "dnsmasq --conf-file=$DHCP_CONF" 2>/dev/null || true

    ip addr flush dev "$AP_IFACE" 2>/dev/null || true
    ip addr flush dev at0 2>/dev/null || true
    if command -v iw >/dev/null 2>&1 && [ -d "/sys/class/net/$AP_IFACE" ]; then
        ip link set "$AP_IFACE" down 2>/dev/null || true
        iw dev "$AP_IFACE" set type managed 2>/dev/null || true
        ip link set "$AP_IFACE" up 2>/dev/null || true
    fi
    if command -v nmcli >/dev/null 2>&1; then
        nmcli dev set "$AP_IFACE" managed yes 2>/dev/null || true
    fi
    rm -f "$AP_CONF" "$DHCP_CONF"
    echo "[+] Awareness AP stopped."
    exit 0
}

trap cleanup EXIT SIGINT SIGTERM

# Start hostapd and verify it stays alive; fallback to airbase-ng on monitor mode if hostapd fails
hostapd "$AP_CONF" >> "$LOG_FILE" 2>&1 &
HOSTAPD_PID=$!
sleep 1.2
if ! kill -0 "$HOSTAPD_PID" 2>/dev/null; then
    echo "[WARN] hostapd failed/segfaulted on $AP_IFACE; falling back to airbase-ng soft-AP..."
    HOSTAPD_PID=""
    if command -v airbase-ng >/dev/null 2>&1; then
        ip link set "$AP_IFACE" down 2>/dev/null || true
        iw dev "$AP_IFACE" set type monitor 2>/dev/null || true
        ip link set "$AP_IFACE" up 2>/dev/null || true
        airbase-ng -e "$AP_SSID" -c "$AP_CHANNEL" "$AP_IFACE" >> "$LOG_FILE" 2>&1 &
        AIRBASE_PID=$!
        sleep 2
        if ! kill -0 "$AIRBASE_PID" 2>/dev/null || ! ip link show at0 >/dev/null 2>&1; then
            echo "[ERROR] Both hostapd and airbase-ng failed on $AP_IFACE (SSID=$AP_SSID, Ch=$AP_CHANNEL). Check $LOG_FILE." >&2
            tail -n 10 "$LOG_FILE" >&2 || true
            exit 1
        fi
        DHCP_IFACE="at0"
        ip link set at0 up 2>/dev/null || true
        ip addr flush dev at0 2>/dev/null || true
        ip addr add "$AP_IP/24" dev at0 2>/dev/null || true
        sed -i "s|^interface=.*|interface=at0|" "$DHCP_CONF"
        echo "[+] airbase-ng soft-AP active on at0 ($AP_SSID / Ch: $AP_CHANNEL)."
    else
        echo "[ERROR] hostapd failed on $AP_IFACE and airbase-ng is not installed. Check $LOG_FILE." >&2
        tail -n 10 "$LOG_FILE" >&2 || true
        exit 1
    fi
fi

# Start dnsmasq DHCP and verify it stays alive
dnsmasq --conf-file="$DHCP_CONF" --no-daemon >> "$LOG_FILE" 2>&1 &
DNSMASQ_PID=$!
sleep 0.5
if ! kill -0 "$DNSMASQ_PID" 2>/dev/null; then
    echo "[ERROR] dnsmasq DHCP failed to start on $AP_IFACE ($AP_IP). Port 53/67 may already be in use." >&2
    tail -n 10 "$LOG_FILE" >&2 || true
    exit 1
fi

touch "$LEASE_FILE"

# Watch leases in real-time and stream to traffic_stream.jsonl
(
    declare -A SEEN_LEASES
    while true; do
        if [ -f "$LEASE_FILE" ]; then
            while IFS=' ' read -r epoch mac ip hostname clientid; do
                [ -z "${mac:-}" ] || [ -z "${ip:-}" ] && continue
                key="$mac|$ip"
                if [ -z "${SEEN_LEASES[$key]:-}" ]; then
                    SEEN_LEASES["$key"]=1
                    ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
                    jq -c -n --unbuffered \
                        --arg module "mitm" \
                        --arg event "awareness_client_connected" \
                        --arg timestamp "$ts" \
                        --arg interface "$DHCP_IFACE" \
                        --arg mac "$mac" \
                        --arg ip "$ip" \
                        --arg hostname "${hostname:-unknown}" \
                        --arg warning "Device connected to open network. IP, MAC, and device presence exposed." \
                        '{
                            "module": $module,
                            "event": $event,
                            "timestamp": $timestamp,
                            "interface": $interface,
                            "client_mac": $mac,
                            "client_ip": $ip,
                            "hostname": $hostname,
                            "security_alert": $warning
                        }' >> "$STREAM_FILE"
                fi
            done < "$LEASE_FILE"
        fi
        sleep 2
    done
) &
LEASE_WATCHER_PID=$!

echo "[+] Awareness AP active on $DHCP_IFACE ($AP_SSID / Ch: $AP_CHANNEL)."
ACTIVE_AP_PID="${HOSTAPD_PID:-${AIRBASE_PID:-}}"
if [ -n "$ACTIVE_AP_PID" ]; then
    wait "$ACTIVE_AP_PID" 2>/dev/null || true
fi
