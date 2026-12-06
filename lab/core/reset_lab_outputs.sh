#!/usr/bin/env bash
#
# reset_lab_outputs.sh - Safely archive then clear stale lab telemetry before a demo.
#
# Why: the web dashboard replays whatever is in outputs/**/*.jsonl on load. Leftover
# data from a previous session (old SSIDs, old DNS queries, old cloned portals) can be
# mistaken for live data in front of an audience. This archives everything first, then
# truncates the runtime streams/logs while KEEPING the directory structure intact.
#
# Usage:
#   bash core/reset_lab_outputs.sh            # archive + clear (asks for confirmation)
#   bash core/reset_lab_outputs.sh --yes      # archive + clear without prompting
#   bash core/reset_lab_outputs.sh --no-archive # clear without archiving (not recommended)
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
OUTPUTS_DIR="$LAB_ROOT/outputs"
ARCHIVE_DIR="$LAB_ROOT/outputs/_archive"

ASSUME_YES=0
DO_ARCHIVE=1
for arg in "$@"; do
    case "$arg" in
        --yes|-y) ASSUME_YES=1 ;;
        --no-archive) DO_ARCHIVE=0 ;;
    esac
done

C_RED="\033[1;31m"; C_GRN="\033[1;32m"; C_CYN="\033[1;36m"; C_YLW="\033[1;33m"; C_RST="\033[0m"

if [ ! -d "$OUTPUTS_DIR" ]; then
    echo -e "${C_YLW}[!] No outputs/ directory found at $OUTPUTS_DIR — nothing to reset.${C_RST}"
    exit 0
fi

echo -e "${C_CYN}[*] Lab outputs reset — target: $OUTPUTS_DIR${C_RST}"

if [ "$ASSUME_YES" -ne 1 ]; then
    printf "%b" "${C_YLW}[?] This will archive and clear all live telemetry/logs. Continue? [y/N]: ${C_RST}"
    read -r reply
    case "$reply" in
        y|Y|yes|YES) ;;
        *) echo -e "${C_YLW}[!] Cancelled.${C_RST}"; exit 0 ;;
    esac
fi

# 1. Archive everything (except the archive dir itself) into a timestamped tarball.
if [ "$DO_ARCHIVE" -eq 1 ]; then
    mkdir -p "$ARCHIVE_DIR"
    stamp="$(date +%Y%m%d_%H%M%S)"
    archive_file="$ARCHIVE_DIR/outputs_$stamp.tar.gz"
    # Archive from LAB_ROOT so paths are relative; exclude the archive dir to avoid recursion.
    tar -czf "$archive_file" \
        --exclude="outputs/_archive" \
        -C "$LAB_ROOT" outputs 2>/dev/null || true
    echo -e "${C_GRN}[+] Archived previous session to: $archive_file${C_RST}"
fi

# 2. Truncate runtime stream/log files but keep the directory tree and structure.
#    (truncate, not delete, so open file handles and the dashboard keep working.)
cleared=0
while IFS= read -r -d '' f; do
    : > "$f"
    cleared=$((cleared + 1))
done < <(find "$OUTPUTS_DIR" -path "$ARCHIVE_DIR" -prune -o \
             -type f \( -name "*.jsonl" -o -name "*.log" \) -print0 2>/dev/null)

# 3. Remove generated per-session artifacts that should NOT persist between demos.
rm -f "$OUTPUTS_DIR/dns/cloned_portal.html" \
      "$OUTPUTS_DIR/dns/cloned_hosts.conf" \
      "$OUTPUTS_DIR/mitm/dhcp_leases.log" \
      "$OUTPUTS_DIR/mitm/hostapd_lab.conf" \
      "$OUTPUTS_DIR/mitm/dnsmasq_dhcp.conf" 2>/dev/null || true

echo -e "${C_GRN}[+] Cleared $cleared stream/log files. Directory structure preserved.${C_RST}"
echo -e "${C_CYN}[*] Lab is clean and ready for a fresh demo. Start with: sudo ./air2shell.sh${C_RST}"
