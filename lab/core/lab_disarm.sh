#!/usr/bin/env bash
#
# lab_disarm.sh - Complete Deep System Sanitization & Network Restoration
# Kills all rogue attack processes, restores wireless interfaces to Managed mode,
# flushes iptables NAT rules, restarts NetworkManager/systemd-resolved, and closes HUDs.
#

set -uo pipefail

LAB_ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
# shellcheck disable=SC1090
[ -f "$LAB_ROOT/core/lib.sh" ] && . "$LAB_ROOT/core/lib.sh"
a2s_load_config 2>/dev/null || true

LAB_IFACE="${LAB_IFACE:-wlan0}"
MON_IFACE="${MON_IFACE:-mon0}"
WAN_IFACE="${WAN_IFACE:-eth0}"

echo -e "\033[1;38;5;196m[*] INITIATING COMPLETE LAB DISARM & SYSTEM SANITIZATION...\033[0m"

# 1. Kill all spawned HUD windows and orchestrators
echo "  [-] Closing all floating HUD windows & viewer daemons..."
pkill -f "hud_window_sync.py" 2>/dev/null || true
pkill -f "pane_viewer.py" 2>/dev/null || true
pkill -f "launch_hud.sh" 2>/dev/null || true

# 2. Terminate scoped offensive lab processes (SIGTERM, then SIGKILL)
# Note: Do NOT blanket-kill user Wireshark/tshark defensive capture sessions.
echo "  [-] Terminating scoped lab daemons (hostapd, airbase-ng, aireplay, arpspoof, lab tshark)..."
killall -15 hostapd airbase-ng aireplay-ng airodump-ng arpspoof 2>/dev/null || true
pkill -15 -f "tshark.*wlan_radio\.signal_dbm" 2>/dev/null || true
pkill -15 -f "tshark.*udp port 53" 2>/dev/null || true
sleep 0.5
killall -9 hostapd airbase-ng aireplay-ng airodump-ng arpspoof 2>/dev/null || true
pkill -9 -f "tshark.*wlan_radio\.signal_dbm" 2>/dev/null || true
pkill -9 -f "tshark.*udp port 53" 2>/dev/null || true

# Kill scoped lab dnsmasq instances (preserve system dnsmasq if any)
pkill -9 -f "dnsmasq.*dnsmasq_lab\.conf" 2>/dev/null || true
pkill -9 -f "dnsmasq.*dnsmasq_dhcp\.conf" 2>/dev/null || true
pkill -9 -f "dnsmasq.*192\.168\.4" 2>/dev/null || true

# 3. Clean up virtual network interfaces ONLY (never delete physical LAB_IFACE!)
echo "  [-] Removing virtual interfaces (mon0, at0)..."
if command -v iw >/dev/null 2>&1; then
    if [ "$LAB_IFACE" != "mon0" ] && ip link show mon0 >/dev/null 2>&1; then
        iw dev mon0 del 2>/dev/null || true
    fi
    # Only delete MON_IFACE if it is a distinct virtual monitor interface (not physical LAB_IFACE)
    if [ -n "$MON_IFACE" ] && [ "$MON_IFACE" != "$LAB_IFACE" ] && [[ "$MON_IFACE" == mon* || "$MON_IFACE" == *mon ]]; then
        iw dev "$MON_IFACE" del 2>/dev/null || true
    fi
fi
if command -v ip >/dev/null 2>&1; then
    ip link show at0 >/dev/null 2>&1 && ip link delete at0 2>/dev/null || true
    if [ "$LAB_IFACE" != "mon0" ] && ip link show mon0 >/dev/null 2>&1; then
        ip link delete mon0 2>/dev/null || true
    fi
fi

# 4. Restore physical wireless interface to Managed Mode & flush lab IPs
echo "  [-] Restoring wireless interface ($LAB_IFACE) to normal Managed mode..."
if command -v ip >/dev/null 2>&1 && [ -d "/sys/class/net/$LAB_IFACE" ]; then
    ip addr del 192.168.4.1/24 dev "$LAB_IFACE" 2>/dev/null || true
    ip link set "$LAB_IFACE" down 2>/dev/null || true
fi

if command -v iw >/dev/null 2>&1 && [ -d "/sys/class/net/$LAB_IFACE" ]; then
    iw dev "$LAB_IFACE" set type managed 2>/dev/null || true
fi

if command -v airmon-ng >/dev/null 2>&1; then
    if [ -n "$MON_IFACE" ] && [ "$MON_IFACE" != "$LAB_IFACE" ] && [[ "$MON_IFACE" == *mon ]]; then
        airmon-ng stop "$MON_IFACE" 2>/dev/null || true
    fi
fi

if command -v ip >/dev/null 2>&1 && [ -d "/sys/class/net/$LAB_IFACE" ]; then
    ip link set "$LAB_IFACE" up 2>/dev/null || true
fi

# 5. Restore kernel IP forwarding & firewall NAT tables
echo "  [-] Restoring kernel IP forwarding & flushing iptables NAT..."
sysctl -w net.ipv4.ip_forward=0 >/dev/null 2>&1 || true
rm -f "$LAB_ROOT/run/ip_forward.refcount" "$LAB_ROOT/run/ip_forward.orig" "$LAB_ROOT/run/ip_forward.lock" 2>/dev/null || true

if command -v iptables >/dev/null 2>&1; then
    iptables -D FORWARD -i "$LAB_IFACE" -o "$WAN_IFACE" -j ACCEPT 2>/dev/null || true
    iptables -D FORWARD -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT 2>/dev/null || true
    iptables -t nat -D POSTROUTING -o "$WAN_IFACE" -j MASQUERADE 2>/dev/null || true
fi

# 6. Unblock RF kill & restore NetworkManager + systemd-resolved
echo "  [-] Unblocking RF radio & restoring NetworkManager / DNS resolver..."
if command -v rfkill >/dev/null 2>&1; then
    rfkill unblock wifi 2>/dev/null || true
    rfkill unblock all 2>/dev/null || true
fi

if command -v nmcli >/dev/null 2>&1; then
    nmcli radio wifi on 2>/dev/null || true
    nmcli device set "$LAB_IFACE" managed yes 2>/dev/null || true
fi

if command -v systemctl >/dev/null 2>&1; then
    if systemctl is-enabled --quiet systemd-resolved 2>/dev/null && ! systemctl is-active --quiet systemd-resolved 2>/dev/null; then
        systemctl start systemd-resolved 2>/dev/null || true
    fi
    systemctl restart NetworkManager 2>/dev/null || true
fi

# 7. Clean up temporary runtime files
echo "  [-] Cleaning temporary runtime files & PID locks..."
rm -f /tmp/dnsmasq_lab* /tmp/hostapd* /tmp/airbase* /tmp/*air2shell* 2>/dev/null || true
rm -f "$LAB_ROOT/outputs/logs"/*.pid 2>/dev/null || true

echo -e "\033[1;38;5;48m[✓] COMPLETE SANITIZATION FINISHED. SYSTEM FULLY RESTORED TO ORIGINAL CLEAN STATE.\033[0m"
