#!/usr/bin/env bash
#
# lab_log.sh - Shared unified ANSI logging helper for Air2Shell shell modules.
#
# Source it, then call:  lab_log <MODULE> <LEVEL> <message...>
# Format:  [HH:MM:SS] [MODULE] [LEVEL] message
#   LEVEL ∈ INFO | OK | WARN | ERROR | ATTACK
# Colors are disabled automatically when stdout is not a TTY (e.g. piped to a log file).
#
# Example:
#   source "$LAB_ROOT/core/lab_log.sh"
#   lab_log dns INFO "Scoped DNS active on $LAB_IFACE ($DNS_LOCAL_IP:53)"
#   lab_log arp ATTACK "Bidirectional poison $TARGET <-> $GATEWAY"
#   lab_log dns OK "DoH upstream reachable — redirect defeated"

lab_log() {
    local module="${1:-lab}"; shift || true
    local level="${1:-INFO}"; shift || true
    local msg="$*"

    local ts; ts="$(date -u +"%H:%M:%S")"

    local c_rst="" c_dim="" c_lvl="" c_mod=""
    if [ -t 1 ]; then
        c_rst="\033[0m"
        c_dim="\033[38;5;240m"
        c_mod="\033[1;38;5;45m"   # cyan module tag
        case "$level" in
            OK|SUCCESS) c_lvl="\033[1;38;5;48m"  ; level="OK"    ;;  # green
            WARN)       c_lvl="\033[1;38;5;214m" ;;                   # amber
            ERROR|ERR)  c_lvl="\033[1;38;5;196m" ; level="ERROR" ;;   # red
            ATTACK)     c_lvl="\033[1;38;5;199m" ;;                   # magenta — offensive action
            *)          c_lvl="\033[1;38;5;45m"  ; level="INFO"  ;;   # cyan
        esac
    fi

    printf "%b[%s]%b %b[%s]%b %b[%s]%b %s\n" \
        "$c_dim" "$ts" "$c_rst" \
        "$c_mod" "$module" "$c_rst" \
        "$c_lvl" "$level" "$c_rst" \
        "$msg"
}
