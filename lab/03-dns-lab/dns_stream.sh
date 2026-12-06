#!/usr/bin/env bash
#
# dns_stream.sh - Real-Time DNS Telemetry Streame
# Captures live DNS queries/responses on port 53 and outputs line-buffered JSONL.
# Matches against DNS_TARGET_DOMAIN and DNS_LOCAL_IP when present.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
[ -f "$CONFIG_FILE" ] && set -a && . "$CONFIG_FILE" && set +a

OUTPUT_DIR="$LAB_ROOT/outputs/dns"
STREAM_FILE="$OUTPUT_DIR/dns_stream.jsonl"
LOG_FILE="$OUTPUT_DIR/dns_lab.log"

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
    log "ERROR" "Root privileges are required for raw packet inspection."
    exit 1
fi

# 2. Argument / Interface check
LAB_IFACE="${LAB_IFACE:-${1:-}}"
if [ -z "$LAB_IFACE" ] || [ ! -d "/sys/class/net/$LAB_IFACE" ]; then
    LAB_IFACE=""
    if [ -d /sys/class/net ]; then
        for iface in /sys/class/net/*; do
            iname="$(basename "$iface")"
            if [ "$iname" != "lo" ] && [ "$iname" != "${MON_IFACE:-}" ] && [[ "$iname" != mon* ]]; then
                LAB_IFACE="$iname"
                break
            fi
        done
        # Fallback for single-adapter setups
        if [ -z "$LAB_IFACE" ] && [ -n "${MON_IFACE:-}" ] && [ -d "/sys/class/net/$MON_IFACE" ]; then
            LAB_IFACE="$MON_IFACE"
        fi
        if [ -z "$LAB_IFACE" ]; then
            for iface in /sys/class/net/*; do
                iname="$(basename "$iface")"
                if [ "$iname" != "lo" ]; then
                    LAB_IFACE="$iname"
                    break
                fi
            done
        fi
    fi
fi

if [ -z "$LAB_IFACE" ] || [ ! -d "/sys/class/net/$LAB_IFACE" ]; then
    log "ERROR" "Interface '$LAB_IFACE' does not exist."
    exit 1
fi

if ! command -v jq >/dev/null 2>&1; then
    log "ERROR" "'jq' is required for JSON stream formatting."
    exit 1
fi

DNS_TARGET_DOMAIN="${DNS_TARGET_DOMAIN:-}"
DNS_LOCAL_IP="${DNS_LOCAL_IP:-${LAB_DNS_IP:-}}"

log "INFO" "Starting DNS stream capture on interface $LAB_IFACE..."
[ -n "$DNS_TARGET_DOMAIN" ] && log "INFO" "  - Filter Target Domain: $DNS_TARGET_DOMAIN"

CAPTURE_PID=""

cleanup() {
    log "INFO" "Stopping DNS capture stream..."
    trap - EXIT SIGINT SIGTERM

    if [ -n "$CAPTURE_PID" ] && kill -0 "$CAPTURE_PID" 2>/dev/null; then
        kill "$CAPTURE_PID" 2>/dev/null || true
    fi

    local now
    now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
    jq -c -n --unbuffered \
        --arg module "dns" \
        --arg event "stream_stopped" \
        --arg timestamp "$now" \
        --arg iface "$LAB_IFACE" \
        '{
            "module": $module,
            "event": $event,
            "timestamp": $timestamp,
            "interface": $iface
        }' >> "$STREAM_FILE"

    log "INFO" "DNS stream stopped cleanly."
    exit 0
}

trap cleanup EXIT SIGINT SIGTERM

# Initial stream started event
now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
jq -c -n --unbuffered \
    --arg module "dns" \
    --arg event "stream_started" \
    --arg timestamp "$now" \
    --arg iface "$LAB_IFACE" \
    --arg target_domain "$DNS_TARGET_DOMAIN" \
    '{
        "module": $module,
        "event": $event,
        "timestamp": $timestamp,
        "interface": $iface,
        "target_domain": $target_domain
    }' >> "$STREAM_FILE"

# 3. Choose inspection engine: tshark preferred for structured fields, fallback to tcpdump
if command -v tshark >/dev/null 2>&1; then
    log "INFO" "Using tshark for DNS telemetry extraction on port 53..."
    (
        stdbuf -oL tshark -i "$LAB_IFACE" -l -n -f "port 53" \
            -T fields \
            -e frame.time_epoch \
            -e ip.src \
            -e ip.dst \
            -e dns.flags.response \
            -e dns.qry.name \
            -e dns.qry.type \
            -e dns.a \
            -E separator=$'\t' 2>>"$LOG_FILE" | while IFS=$'\t' read -r epoch src dst is_resp qname qtype resolved; do
                [ -z "$qname" ] && continue
                ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
                direction="query"
                [ "$is_resp" = "1" ] && direction="response"

                is_target=false
                if [ -n "$DNS_TARGET_DOMAIN" ] && [[ "$qname" == *"$DNS_TARGET_DOMAIN"* ]]; then
                    is_target=true
                fi

                jq -c -n --unbuffered \
                    --arg module "dns" \
                    --arg event "dns_packet" \
                    --arg timestamp "$ts" \
                    --arg iface "$LAB_IFACE" \
                    --arg direction "$direction" \
                    --arg client_ip "$src" \
                    --arg target_ip "$dst" \
                    --arg qname "$qname" \
                    --arg qtype "$qtype" \
                    --arg resolved_ip "$resolved" \
                    --argjson target_matched "$is_target" \
                    '{
                        "module": $module,
                        "event": $event,
                        "timestamp": $timestamp,
                        "interface": $iface,
                        "direction": $direction,
                        "client_ip": $client_ip,
                        "target_ip": $target_ip,
                        "qname": $qname,
                        "record_type": $qtype,
                        "resolved_ip": $resolved_ip,
                        "target_matched": $target_matched
                    }' >> "$STREAM_FILE"
            done
    ) &
    CAPTURE_PID=$!
else
    log "INFO" "Using tcpdump fallback for DNS telemetry extraction..."
    (
        stdbuf -oL tcpdump -l -nn -tt -i "$LAB_IFACE" "port 53" 2>>"$LOG_FILE" | while IFS= read -r line; do
            ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
            jq -c -n --unbuffered \
                --arg module "dns" \
                --arg event "dns_packet" \
                --arg timestamp "$ts" \
                --arg iface "$LAB_IFACE" \
                --arg raw "$line" \
                '{
                    "module": $module,
                    "event": $event,
                    "timestamp": $timestamp,
                    "interface": $iface,
                    "summary": $raw
                }' >> "$STREAM_FILE"
        done
    ) &
    CAPTURE_PID=$!
fi

log "INFO" "DNS telemetry capture active (PID: $CAPTURE_PID). Streaming to $STREAM_FILE..."

wait "$CAPTURE_PID" 2>/dev/null || true
