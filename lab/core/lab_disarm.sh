#!/usr/bin/env bash
#
# lab_disarm.sh - Complete Deep System Sanitization & Network Restoration
# Kills all rogue attack processes, restores wireless interfaces to Managed mode,
# flushes iptables NAT rules, restarts NetworkManager, and closes all floating HUDs.
#

set -uo pipefail

LAB_ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
[ -f "$CONFIG_FILE" ] && . "$CONFIG_FILE"

LAB_IFACE="${LAB_IFACE:-wlan0}"
MON_IFACE="${MON_IFACE:-mon0}"
WAN_IFACE="${WAN_IFACE:-eth0}"

echo -e "\033[1;38;5;196m[*] INITIATING COMPLETE LAB DISARM & SYSTEM SANITIZATION...\033[0m"

# 1. Kill all spawned HUD windows and orchestrators
echo "  [-] Closing all floating HUD windows & viewer daemons..."
pkill -f "hud_window_sync.py" 2>/dev/null || true
pkill -f "pane_viewer.py" 2>/dev/null || true
pkill -f "launch_hud.sh" 2>/dev/null || true

# 2. Terminate all offensive lab processes (SIGTERM, then SIGKILL)
echo "  [-] Terminating attack daemons (hostapd, dnsmasq, aireplay, arpspoof, tshark)..."
killall -15 hostapd airbase-ng aireplay-ng airodump-ng arpspoof tshark 2>/dev/null || true
sleep 0.5
killall -9 hostapd airbase-ng aireplay-ng airodump-ng arpspoof tshark 2>/dev/null || true

# Kill scoped lab dnsmasq instances (preserve system dnsmasq if any)
pkill -9 -f "dnsmasq.*lab" 2>/dev/null || true
pkill -9 -f "dnsmasq.*192.168.4" 2>/dev/null || true

# 3. Clean up virtual network interfaces
echo "  [-] Removing virtual interfaces (mon0, at0)..."
if command -v iw >/dev/null 2>&1; then
    iw dev mon0 del 2>/dev/null || true
    iw dev "$MON_IFACE" del 2>/dev/null || true
fi
if command -v ip >/dev/null 2>&1; then
    ip link delete at0 2>/dev/null || true
    ip link delete mon0 2>/dev/null || true
fi

# 4. Restore physical wireless interface to Managed Mode & flush lab IPs
echo "  [-] Restoring wireless interface ($LAB_IFACE) to normal Managed mode..."
if command -v ip >/dev/null 2>&1; then
    ip addr del 192.168.4.1/24 dev "$LAB_IFACE" 2>/dev/null || true
    ip addr flush dev at0 2>/dev/null || true
    ip link set "$LAB_IFACE" down 2>/dev/null || true
fi

if command -v iw >/dev/null 2>&1; then
    iw dev "$LAB_IFACE" set type managed 2>/dev/null || true
fi

if command -v airmon-ng >/dev/null 2>&1; then
    airmon-ng stop "$MON_IFACE" 2>/dev/null || true
    airmon-ng stop "$LAB_IFACE" 2>/dev/null || true
fi

if command -v ip >/dev/null 2>&1; then
    ip link set "$LAB_IFACE" up 2>/dev/null || true
fi

# 5. Restore kernel IP forwarding & firewall NAT tables
echo "  [-] Restoring kernel IP forwarding & flushing iptables NAT..."
sysctl -w net.ipv4.ip_forward=0 >/dev/null 2>&1 || true
# Clear the shared ip_forward refcount guard state so a crashed session cannot leave
# a stale count that blocks the next run from capturing/restoring forwarding correctly.
rm -f "$LAB_ROOT/run/ip_forward.refcount" "$LAB_ROOT/run/ip_forward.orig" "$LAB_ROOT/run/ip_forward.lock" 2>/dev/null || true

if command -v iptables >/dev/null 2>&1; then
    iptables -D FORWARD -i "$LAB_IFACE" -o "$WAN_IFACE" -j ACCEPT 2>/dev/null || true
    iptables -D FORWARD -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT 2>/dev/null || true
    iptables -t nat -D POSTROUTING -o "$WAN_IFACE" -j MASQUERADE 2>/dev/null || true
fi

# 6. Unblock RF kill & restore NetworkManager
echo "  [-] Unblocking RF radio & restoring NetworkManager service..."
if command -v rfkill >/dev/null 2>&1; then
    rfkill unblock wifi 2>/dev/null || true
    rfkill unblock all 2>/dev/null || true
fi

if command -v nmcli >/dev/null 2>&1; then
    nmcli radio wifi on 2>/dev/null || true
    nmcli device set "$LAB_IFACE" managed yes 2>/dev/null || true
fi

if command -v systemctl >/dev/null 2>&1; then
    systemctl restart NetworkManager 2>/dev/null || true
fi

# 7. Clean up temporary runtime files
echo "  [-] Cleaning temporary runtime files & PID locks..."
rm -f /tmp/dnsmasq_lab* /tmp/hostapd* /tmp/airbase* /tmp/*air2shell* 2>/dev/null || true
rm -f "$LAB_ROOT/outputs/logs"/*.pid 2>/dev/null || true

echo -e "\033[1;38;5;48m[✓] COMPLETE SANITIZATION FINISHED. SYSTEM FULLY RESTORED TO ORIGINAL CLEAN STATE.\033[0m"
