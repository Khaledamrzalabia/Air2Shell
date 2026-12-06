#!/usr/bin/env bash
#
# net_forward_setup.sh - Controlled Lab Network Forwarding & NAT Manage
# Configures scoped IP forwarding and NAT for lab telemetry environments.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
[ -f "$CONFIG_FILE" ] && set -a && . "$CONFIG_FILE" && set +a

# Shared reference-counted ip_forward guard (coordinates with arp_spoof so neither
# module clobbers the other's forwarding state regardless of start/stop order).
# shellcheck disable=SC1090
. "$LAB_ROOT/core/ip_forward_guard.sh"

OUTPUT_DIR="$LAB_ROOT/outputs/mitm"
LOG_FILE="$OUTPUT_DIR/forward_setup.log"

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
    log "ERROR" "Root privileges are required to configure network interfaces and packet routing."
    exit 1
fi

# 2. Argument / Environment Variable validation (auto-detect LAB_IFACE and WAN_IFACE if unset)
LAB_IFACE="${LAB_IFACE:-${1:-}}"
WAN_IFACE="${WAN_IFACE:-${2:-}}"

if [ -z "$LAB_IFACE" ] || [ ! -d "/sys/class/net/$LAB_IFACE" ]; then
    if [ -d "/sys/class/net/at0" ]; then
        LAB_IFACE="at0"
    elif [ -n "${MON_IFACE:-}" ] && [ -d "/sys/class/net/$MON_IFACE" ]; then
        LAB_IFACE="$MON_IFACE"
    elif [ -d /sys/class/net ]; then
        for p in /sys/class/net/*; do
            iname="$(basename "$p")"
            if [ "$iname" != "lo" ] && [[ "$iname" != mon* ]]; then
                LAB_IFACE="$iname"
                break
            fi
        done
    fi
fi

if [ -z "$WAN_IFACE" ] || [ ! -d "/sys/class/net/$WAN_IFACE" ]; then
    WAN_IFACE="$(ip -4 route show default 2>/dev/null | awk '{print $5; exit}' || true)"
    if [ -z "$WAN_IFACE" ] || [ ! -d "/sys/class/net/$WAN_IFACE" ]; then
        if [ -d /sys/class/net ]; then
            for p in /sys/class/net/*; do
                iname="$(basename "$p")"
                if [ "$iname" != "lo" ] && [ "$iname" != "$LAB_IFACE" ] && [[ "$iname" != mon* ]]; then
                    WAN_IFACE="$iname"
                    break
                fi
            done
        fi
    fi
fi

# LAB_IFACE is mandatory; WAN_IFACE is optional. A fully isolated awareness lab has no
# internet uplink / default route, so there is nothing to NAT to. In that case we run in
# ISOLATED mode: enable forwarding so client<->AP traffic still passes, with no MASQUERADE.
if [ -z "$LAB_IFACE" ] || [ ! -d "/sys/class/net/$LAB_IFACE" ]; then
    log "ERROR" "Failed to resolve a valid lab interface (LAB_IFACE='${LAB_IFACE}')."
    echo "Usage: $0 <LAB_IFACE> [WAN_IFACE]" >&2
    echo "Or set LAB_IFACE (and optionally WAN_IFACE) environment variables." >&2
    exit 1
fi

ISOLATED=0
if [ -z "$WAN_IFACE" ] || [ ! -d "/sys/class/net/$WAN_IFACE" ]; then
    ISOLATED=1
    WAN_IFACE=""
    log "INFO" "No WAN uplink detected — running in ISOLATED mode (intra-lab forwarding, no NAT)."
else
    log "INFO" "Initializing network forwarding between $LAB_IFACE (Lab) and $WAN_IFACE (WAN)..."
fi

# 3. Check required networking tools (fail fast without hanging on apt-get)
REQUIRED_CMDS=("ip" "iptables" "sysctl")
MISSING_CMDS=()

for c in "${REQUIRED_CMDS[@]}"; do
    if ! command -v "$c" >/dev/null 2>&1; then
        MISSING_CMDS+=("$c")
    fi
done

if [ ${#MISSING_CMDS[@]} -gt 0 ]; then
    log "ERROR" "Missing required networking tools: ${MISSING_CMDS[*]}. Please install iptables/iproute2 before starting net_forward."
    exit 127
fi

# 4. Initial IP forwarding state (for logging only; the shared guard owns save/restore)
ORIG_IP_FORWARD="$(sysctl -n net.ipv4.ip_forward 2>/dev/null || echo "0")"
log "INFO" "System net.ipv4.ip_forward at entry: $ORIG_IP_FORWARD (managed via shared refcount guard)"

# 5. Trap handler for cleanup
cleanup() {
    log "INFO" "Restoring original network and firewall state..."
    trap - EXIT SIGINT SIGTERM

    # Remove applied iptables rules cleanly
    iptables -D FORWARD -i "$LAB_IFACE" -o "$LAB_IFACE" -j ACCEPT 2>/dev/null || true
    if [ -n "$WAN_IFACE" ]; then
        iptables -D FORWARD -i "$LAB_IFACE" -o "$WAN_IFACE" -j ACCEPT 2>/dev/null || true
        iptables -D FORWARD -i "$WAN_IFACE" -o "$LAB_IFACE" -m state --state RELATED,ESTABLISHED -j ACCEPT 2>/dev/null || true
        iptables -t nat -D POSTROUTING -o "$WAN_IFACE" -j MASQUERADE 2>/dev/null || true
    fi

    # Release our ip_forward reference; the guard restores the original only when
    # the last holder (this module or arp_spoof) lets go.
    ipfwd_release
    log "INFO" "Restoration complete. Clean exit."
    exit 0
}

trap cleanup EXIT SIGINT SIGTERM

# 6. Apply scoped iptables rules and enable IP forwarding (via shared guard)
ipfwd_acquire

if [ "$ISOLATED" -eq 1 ]; then
    # Isolated lab: let lab clients reach each other / the AP gateway; no NAT uplink.
    iptables -A FORWARD -i "$LAB_IFACE" -o "$LAB_IFACE" -j ACCEPT
    log "INFO" "Forwarding enabled on $LAB_IFACE (ISOLATED, no NAT). Press Ctrl+C to terminate and restore."
else
    iptables -A FORWARD -i "$LAB_IFACE" -o "$WAN_IFACE" -j ACCEPT
    iptables -A FORWARD -i "$WAN_IFACE" -o "$LAB_IFACE" -m state --state RELATED,ESTABLISHED -j ACCEPT
    iptables -t nat -A POSTROUTING -o "$WAN_IFACE" -j MASQUERADE
    log "INFO" "Forwarding & NAT enabled ($LAB_IFACE -> $WAN_IFACE). Press Ctrl+C to terminate and restore."
fi

# Keep running until signaled
while true; do
    sleep 2 &
    wait $! 2>/dev/null || true
done
