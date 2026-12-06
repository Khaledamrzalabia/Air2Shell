#!/usr/bin/env bash
#
# ip_forward_guard.sh - Shared reference-counted guard for net.ipv4.ip_forward.
#
# Several lab modules (net_forward, arp_spoof) need IP forwarding enabled at the
# same time. Each one previously saved and restored net.ipv4.ip_forward on its
# own, which races: whichever module is stopped FIRST restores the value it saw,
# and if forwarding was already on when it started it "restores" 1 — or, worse,
# a module that started second saves the already-enabled 1 as the original and
# the first module's stop drops forwarding to 0 while the second still needs it,
# silently blackholing the victim mid-MITM.
#
# This guard replaces per-module save/restore with a cross-process reference
# count. The ORIGINAL system value is captured exactly once (on the first
# acquire) and forwarding is only restored to it when the LAST holder releases,
# so start/stop order no longer matters.
#
# Usage (source it, then bracket the forwarding-dependent section):
#   source "$LAB_ROOT/core/ip_forward_guard.sh"
#   ipfwd_acquire          # enables ip_forward=1, bumps the count
#   trap 'ipfwd_release' EXIT SIGINT SIGTERM
#   ... run while forwarding must stay on ...
#
# Safe to call acquire/release once per process. Release is idempotent.

# Resolve the run/ state directory. Prefer an explicit LAB_ROOT from the caller;
# otherwise derive it from this file's location (core/ -> lab root).
if [ -n "${LAB_ROOT:-}" ]; then
    _IPFWD_RUN_DIR="$LAB_ROOT/run"
else
    _IPFWD_SELF="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    _IPFWD_RUN_DIR="$(cd "$_IPFWD_SELF/.." && pwd)/run"
fi
_IPFWD_COUNT_FILE="$_IPFWD_RUN_DIR/ip_forward.refcount"
_IPFWD_ORIG_FILE="$_IPFWD_RUN_DIR/ip_forward.orig"
_IPFWD_LOCK_FILE="$_IPFWD_RUN_DIR/ip_forward.lock"
# Tracks whether THIS process currently holds a reference, so release is idempotent
# and a stray release never decrements another process's count.
_IPFWD_HELD=0

# Run a command body while holding an exclusive cross-process lock. Falls back to
# a best-effort unlocked run when flock is unavailable.
_ipfwd_with_lock() {
    mkdir -p "$_IPFWD_RUN_DIR" 2>/dev/null || true
    if command -v flock >/dev/null 2>&1; then
        (
            flock -w 5 9 || exit 0
            "$@"
        ) 9>"$_IPFWD_LOCK_FILE"
    else
        "$@"
    fi
}

_ipfwd_do_acquire() {
    local count=0
    [ -f "$_IPFWD_COUNT_FILE" ] && count="$(cat "$_IPFWD_COUNT_FILE" 2>/dev/null || echo 0)"
    [[ "$count" =~ ^[0-9]+$ ]] || count=0

    if [ "$count" -eq 0 ]; then
        # First holder: capture the true original value exactly once.
        local orig
        orig="$(sysctl -n net.ipv4.ip_forward 2>/dev/null || echo 0)"
        [[ "$orig" =~ ^[01]$ ]] || orig=0
        printf '%s\n' "$orig" > "$_IPFWD_ORIG_FILE"
        sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1 || true
    fi

    count=$((count + 1))
    printf '%s\n' "$count" > "$_IPFWD_COUNT_FILE"
}

_ipfwd_do_release() {
    local count=0
    [ -f "$_IPFWD_COUNT_FILE" ] && count="$(cat "$_IPFWD_COUNT_FILE" 2>/dev/null || echo 0)"
    [[ "$count" =~ ^[0-9]+$ ]] || count=0

    count=$((count - 1))
    if [ "$count" -le 0 ]; then
        count=0
        # Last holder: restore the original captured on the first acquire.
        local orig=0
        [ -f "$_IPFWD_ORIG_FILE" ] && orig="$(cat "$_IPFWD_ORIG_FILE" 2>/dev/null || echo 0)"
        [[ "$orig" =~ ^[01]$ ]] || orig=0
        sysctl -w "net.ipv4.ip_forward=$orig" >/dev/null 2>&1 || true
        rm -f "$_IPFWD_COUNT_FILE" "$_IPFWD_ORIG_FILE" 2>/dev/null || true
    else
        printf '%s\n' "$count" > "$_IPFWD_COUNT_FILE"
    fi
}

ipfwd_acquire() {
    [ "$_IPFWD_HELD" -eq 1 ] && return 0
    _ipfwd_with_lock _ipfwd_do_acquire
    _IPFWD_HELD=1
}

ipfwd_release() {
    [ "$_IPFWD_HELD" -eq 0 ] && return 0
    _IPFWD_HELD=0
    _ipfwd_with_lock _ipfwd_do_release
}
