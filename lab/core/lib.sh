#!/usr/bin/env bash
# core/lib.sh - Shared helpers for Air2Shell lab scripts.
#
# Source this AFTER LAB_ROOT (and ideally CONFIG_FILE) are set:
#   . "$LAB_ROOT/core/lib.sh"
#
# It only defines functions (no side effects) and is safe under
# `set -euo pipefail`. Scripts keep their own trap-based cleanup; this file
# centralises the boilerplate that was previously copy-pasted across modules.

# UTC timestamp in the project's canonical ISO-8601 "Z" form.
a2s_now() {
    date -u +"%Y-%m-%dT%H:%M:%SZ"
}

# Structured logger: `log LEVEL message...`
# Prints to stdout and appends to $LOG_FILE when set (/dev/null otherwise, so it
# never fails under `set -u` if a caller logs before defining LOG_FILE).
log() {
    local level="$1"; shift
    local msg="$*"
    local formatted="[$(a2s_now)] [$level] $msg"
    printf "%s\n" "$formatted"
    printf "%s\n" "$formatted" >> "${LOG_FILE:-/dev/null}"
}

# Abort unless running as root. Optional custom message as $1.
a2s_require_root() {
    if [ "$(id -u)" -ne 0 ]; then
        echo "[ERROR] ${1:-Root privileges (sudo) are required.}" >&2
        exit 1
    fi
}

# Safely load lab/config.env as defaults WITHOUT overwriting non-empty
# environment variables (so API/ProcessManager env_overrides always take precedence).
# Parses KEY="VALUE" without executing arbitrary shell code.
a2s_load_config() {
    local cfg="${CONFIG_FILE:-${LAB_ROOT:-.}/config.env}"
    [ -f "$cfg" ] || return 0
    local line key val
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%$'\r'}"
        [[ -z "$line" || "$line" =~ ^[[:space:]]*# || "$line" != *=* ]] && continue
        key="${line%%=*}"
        val="${line#*=}"
        key="${key#"${key%%[![:space:]]*}"}"
        key="${key%"${key##*[![:space:]]}"}"
        [[ "$key" =~ ^[A-Z][A-Z0-9_]*$ ]] || continue
        if [[ "$val" =~ ^\"(.*)\"$ ]]; then
            val="${BASH_REMATCH[1]}"
            val="${val//\\\"/\"}"
            val="${val//\\\\/\\}"
        elif [[ "$val" =~ ^\'(.*)\'$ ]]; then
            val="${BASH_REMATCH[1]}"
        fi
        if [ -z "${!key:-}" ]; then
            export "$key=$val"
        fi
    done < "$cfg"
}

# Force-reload lab/config.env (used by interactive menus after editing config).
a2s_reload_config() {
    local cfg="${CONFIG_FILE:-${LAB_ROOT:-.}/config.env}"
    [ -f "$cfg" ] || return 0
    local line key val
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%$'\r'}"
        [[ -z "$line" || "$line" =~ ^[[:space:]]*# || "$line" != *=* ]] && continue
        key="${line%%=*}"
        val="${line#*=}"
        key="${key#"${key%%[![:space:]]*}"}"
        key="${key%"${key##*[![:space:]]}"}"
        [[ "$key" =~ ^[A-Z][A-Z0-9_]*$ ]] || continue
        if [[ "$val" =~ ^\"(.*)\"$ ]]; then
            val="${BASH_REMATCH[1]}"
            val="${val//\\\"/\"}"
            val="${val//\\\\/\\}"
        elif [[ "$val" =~ ^\'(.*)\'$ ]]; then
            val="${BASH_REMATCH[1]}"
        fi
        export "$key=$val"
    done < "$cfg"
}

# Fail fast (exit 127) if any required command is missing.
# Usage: a2s_require_cmds ip jq tshark
a2s_require_cmds() {
    local missing=() c
    for c in "$@"; do
        command -v "$c" >/dev/null 2>&1 || missing+=("$c")
    done
    if [ "${#missing[@]}" -gt 0 ]; then
        log "ERROR" "Missing required tools: ${missing[*]}"
        exit 127
    fi
}

# Echo the first usable lab interface: a non-loopback, non-monitor NIC that is
# not the configured MON_IFACE; falls back to MON_IFACE, then any non-lo iface.
a2s_autodetect_iface() {
    local iface="" iname
    if [ -d /sys/class/net ]; then
        for iname in $(ls /sys/class/net 2>/dev/null); do
            if [ "$iname" != "lo" ] && [ "$iname" != "${MON_IFACE:-}" ] && [[ "$iname" != mon* ]]; then
                iface="$iname"; break
            fi
        done
        if [ -z "$iface" ] && [ -n "${MON_IFACE:-}" ] && [ -d "/sys/class/net/${MON_IFACE}" ]; then
            iface="$MON_IFACE"
        fi
        if [ -z "$iface" ]; then
            for iname in $(ls /sys/class/net 2>/dev/null); do
                [ "$iname" != "lo" ] && { iface="$iname"; break; }
            done
        fi
    fi
    printf '%s' "$iface"
}
