#!/usr/bin/env bash
#
# dns_lab_setup.sh - Scoped Lab DNS Service Manage
# Runs a scoped dnsmasq instance bound strictly to the lab interface.
# Resolves DNS_TARGET_DOMAIN locally to DNS_LOCAL_IP while forwarding others.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
# Loaded via a2s_load_config below so API env_overrides are preserved

OUTPUT_DIR="$LAB_ROOT/outputs/dns"
LOG_FILE="$OUTPUT_DIR/dns_lab.log"
DNSMASQ_CONF="$OUTPUT_DIR/dnsmasq_lab.conf"
QUERY_LOG="$OUTPUT_DIR/dnsmasq_queries.log"
STREAM_FILE="$OUTPUT_DIR/dns_stream.jsonl"

mkdir -p "$OUTPUT_DIR"

# Shared helpers: log, a2s_now, a2s_require_root, a2s_require_cmds, a2s_load_config.
. "$LAB_ROOT/core/lib.sh"
a2s_load_config

# 1. Root privilege check
if [ "$(id -u)" -ne 0 ]; then
    log "ERROR" "Root privileges are required to configure and bind network services."
    exit 1
fi

# 2. Interface resolution
LAB_IFACE="${LAB_IFACE:-${1:-}}"
if [ -z "$LAB_IFACE" ] || [ ! -d "/sys/class/net/$LAB_IFACE" ]; then
    [ -n "$LAB_IFACE" ] && log "WARN" "Configured LAB_IFACE '$LAB_IFACE' not found; auto-detecting active interface..."
    LAB_IFACE=""
    if [ -d /sys/class/net ]; then
        for iface in /sys/class/net/*; do
            iname="$(basename "$iface")"
            if [ "$iname" != "lo" ] && [ "$iname" != "${MON_IFACE:-}" ] && [[ "$iname" != mon* ]]; then
                LAB_IFACE="$iname"
                break
            fi
        done
        # Fallback for single-adapter setups: allow MON_IFACE or any non-lo interface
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
    log "ERROR" "Valid lab interface not found or not specified (LAB_IFACE)."
    exit 1
fi

# 3. IP and domain configuration resolution
# Auto-detect interface IPv4 if DNS_LOCAL_IP or LAB_DNS_IP is unset
DETECTED_IP="$(ip -4 addr show dev "$LAB_IFACE" 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 | head -n 1 || true)"
DNS_LOCAL_IP="${DNS_LOCAL_IP:-${LAB_DNS_IP:-${DETECTED_IP:-192.168.4.1}}}"
# Default to the neutral lab awareness domain so the DNS redirect works every run
# without pinning anything in config.env. Override per-run with DNS_TARGET_DOMAIN.
DNS_TARGET_DOMAIN="${DNS_TARGET_DOMAIN:-${2:-portal.lab}}"
RECORDS_FILE="${DNS_RECORDS_FILE:-${3:-}}"
if [ -z "$RECORDS_FILE" ] && [ -f "$OUTPUT_DIR/cloned_hosts.conf" ]; then
    RECORDS_FILE="$OUTPUT_DIR/cloned_hosts.conf"
fi

log "INFO" "Initializing Scoped Lab DNS Service on $LAB_IFACE..."
log "INFO" "  - Bind IP:       $DNS_LOCAL_IP"
[ -n "$DNS_TARGET_DOMAIN" ] && log "INFO" "  - Target Domain: $DNS_TARGET_DOMAIN -> $DNS_LOCAL_IP"

# 4. Dependency verification (fail fast with clear error, no silent apt-get)
for cmd in dnsmasq jq ip; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        log "ERROR" "Missing required dependency '$cmd'. Install required package before starting DNS service."
        exit 127
    fi
done

# Ensure the bind IP actually exists on the lab interface. dnsmasq uses
# listen-address + bind-interfaces, so if DNS_LOCAL_IP is absent (e.g. the Evil
# Twin AP has not assigned 192.168.4.1 yet) the bind fails and the module crashes.
# Add it ourselves so DNS can start in any order; remove it on exit only if we added
# it (if the AP owns the IP, we leave it in place).
ADDED_DNS_IP=0
if ! ip -4 addr show dev "$LAB_IFACE" 2>/dev/null | grep -qw "$DNS_LOCAL_IP"; then
    log "WARN" "Bind IP $DNS_LOCAL_IP not present on $LAB_IFACE; adding it so dnsmasq can bind (start the AP for a real client subnet)."
    ip link set "$LAB_IFACE" up 2>/dev/null || true
    if ip addr add "$DNS_LOCAL_IP/24" dev "$LAB_IFACE" 2>/dev/null; then
        ADDED_DNS_IP=1
    else
        log "WARN" "Could not add $DNS_LOCAL_IP to $LAB_IFACE; dnsmasq bind may still fail."
    fi
fi

# Check if port 53 is already bound on DNS_LOCAL_IP or 0.0.0.0
STOPPED_RESOLVED=0
if command -v ss >/dev/null 2>&1; then
    # dnsmasq binds ONLY $DNS_LOCAL_IP:53 (listen-address + bind-interfaces). The host's
    # systemd-resolved stub on 127.0.0.53 does NOT conflict and MUST stay up — stopping it
    # would cut the host's own internet DNS. Only act on a REAL clash: our bind IP, or a
    # wildcard 0.0.0.0 listener that would swallow our port.
    if ss -lun 2>/dev/null | grep -qE "(^|[[:space:]])(${DNS_LOCAL_IP}|0\.0\.0\.0):53([[:space:]]|\$)"; then
        log "WARN" "Port 53 occupied on $DNS_LOCAL_IP/0.0.0.0; stopping the conflicting listener (host resolver on 127.0.0.53 is left untouched)..."
        if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet systemd-resolved 2>/dev/null; then
            systemctl stop systemd-resolved 2>/dev/null || true
            STOPPED_RESOLVED=1
            sleep 0.5
        fi
        pkill -f "dnsmasq_lab.conf" 2>/dev/null || true
        sleep 0.5
        if ss -lun 2>/dev/null | grep -qE "${DNS_LOCAL_IP}:53[[:space:]]|0\.0\.0\.0:53[[:space:]]"; then
            log "ERROR" "Port 53 on ${DNS_LOCAL_IP} is still in use by another service. Please stop conflicting DNS services first."
            exit 1
        fi
        log "INFO" "Port 53 cleared successfully for Scoped Lab DNS Service."
    fi
fi

# 5. Generate scoped dnsmasq configuration
# If DNS_TARGET_DOMAIN is set, redirect matching domain queries locally to DNS_LOCAL_IP
# while forwarding other external queries via upstream servers (e.g. 8.8.8.8, 1.1.1.1)
log "INFO" "Generating scoped configuration for interface $LAB_IFACE..."

cat <<EOF > "$DNSMASQ_CONF"
# Isolated Lab DNS Configuration
interface=$LAB_IFACE
listen-address=$DNS_LOCAL_IP
bind-interfaces
port=53
domain-needed
bogus-priv
log-queries
log-facility=$QUERY_LOG
server=8.8.8.8
server=1.1.1.1
EOF

if [ -n "$DNS_TARGET_DOMAIN" ]; then
    if [[ "$DNS_TARGET_DOMAIN" =~ ^[a-zA-Z0-9._-]+$ ]]; then
        log "INFO" "Configuring local DNS override: /${DNS_TARGET_DOMAIN}/${DNS_LOCAL_IP}"
        echo "address=/${DNS_TARGET_DOMAIN}/${DNS_LOCAL_IP}" >> "$DNSMASQ_CONF"
    else
        log "ERROR" "Invalid DNS_TARGET_DOMAIN format: '$DNS_TARGET_DOMAIN'"
        exit 1
    fi
fi

# Optional full captive-portal mode (fluxion / airgeddon style): a wildcard that
# resolves EVERY domain to the lab portal IP, so any site the client opens lands on
# the local awareness page. Opt-in via DNS_CAPTIVE_ALL=1 (default off) so the
# defense demo — which forwards other domains to show DoH/DoT bypass — still works.
# This only redirects name resolution to the neutral awareness page; it performs no
# credential harvesting and clones no real brand, per the lab's awareness scope.
if [ "${DNS_CAPTIVE_ALL:-0}" = "1" ]; then
    log "INFO" "Captive-portal mode ON: wildcard address=/#/${DNS_LOCAL_IP} (all domains -> lab awareness portal)"
    echo "address=/#/${DNS_LOCAL_IP}" >> "$DNSMASQ_CONF"
fi

if [ -n "$RECORDS_FILE" ] && [ -f "$RECORDS_FILE" ]; then
    log "INFO" "Applying custom lab hosts records from $RECORDS_FILE"
    echo "addn-hosts=$RECORDS_FILE" >> "$DNSMASQ_CONF"
fi

touch "$QUERY_LOG"

DNSMASQ_PID=""
LOG_WATCHER_PID=""

# 6. Trap handler for clean exit
cleanup() {
    log "INFO" "Stopping lab DNS service and cleaning up..."
    trap - EXIT SIGINT SIGTERM

    for pid in "$DNSMASQ_PID" "$LOG_WATCHER_PID"; do
        if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null || true
        fi
    done

    pkill -f "dnsmasq --conf-file=$DNSMASQ_CONF" 2>/dev/null || true
    rm -f "$DNSMASQ_CONF"
    if [ "${STOPPED_RESOLVED:-0}" -eq 1 ] && command -v systemctl >/dev/null 2>&1; then
        systemctl start systemd-resolved 2>/dev/null || true
    fi
    # Remove the bind IP only if we added it (leave it if the AP owns it).
    if [ "${ADDED_DNS_IP:-0}" -eq 1 ]; then
        ip addr del "$DNS_LOCAL_IP/24" dev "$LAB_IFACE" 2>/dev/null || true
    fi

    local now
    now="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"
    jq -c -n --unbuffered \
        --arg module "dns" \
        --arg event "dns_service_stopped" \
        --arg timestamp "$now" \
        --arg iface "$LAB_IFACE" \
        '{
            "module": $module,
            "event": $event,
            "timestamp": $timestamp,
            "interface": $iface
        }' >> "$STREAM_FILE"

    log "INFO" "Lab DNS service stopped cleanly."
    exit 0
}

trap cleanup EXIT SIGINT SIGTERM

# 7. Start dnsmasq daemon instance
dnsmasq --no-daemon --conf-file="$DNSMASQ_CONF" >> "$LOG_FILE" 2>&1 &
DNSMASQ_PID=$!

# 8. Real-time query log watcher to stream queries to dns_stream.jsonl
(
    while [ ! -f "$QUERY_LOG" ]; do sleep 0.2; done
    tail -n 0 -F "$QUERY_LOG" 2>/dev/null | while IFS= read -r line; do
        # Sample dnsmasq line: dnsmasq[123]: query[A] example.com from 192.168.4.50
        # or: reply example.com is 192.168.4.1
        if [[ "$line" =~ query\[([A-Z0-9]+)\][[:space:]]+([^[:space:]]+)[[:space:]]+from[[:space:]]+([^[:space:]]+) ]]; then
            qtype="${BASH_REMATCH[1]}"
            qname="${BASH_REMATCH[2]}"
            client_ip="${BASH_REMATCH[3]}"
            ts="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

            is_target=false
            resolved_ip="forwarded"
            if [ "${DNS_CAPTIVE_ALL:-0}" = "1" ]; then
                is_target=true
                resolved_ip="$DNS_LOCAL_IP"
            elif [ -n "$DNS_TARGET_DOMAIN" ] && [[ "$qname" == *"$DNS_TARGET_DOMAIN"* ]]; then
                is_target=true
                resolved_ip="$DNS_LOCAL_IP"
            fi

            jq -c -n --unbuffered \
                --arg module "dns" \
                --arg event "dns_query" \
                --arg timestamp "$ts" \
                --arg iface "$LAB_IFACE" \
                --arg direction "query" \
                --arg client_ip "$client_ip" \
                --arg qname "$qname" \
                --arg record_type "$qtype" \
                --arg resolved_ip "$resolved_ip" \
                --argjson target_matched "$is_target" \
                '{
                    "module": $module,
                    "event": $event,
                    "timestamp": $timestamp,
                    "interface": $iface,
                    "direction": $direction,
                    "client_ip": $client_ip,
                    "qname": $qname,
                    "record_type": $record_type,
                    "resolved_ip": $resolved_ip,
                    "target_matched": $target_matched
                }' >> "$STREAM_FILE"
        fi
    done
) &
LOG_WATCHER_PID=$!

log "INFO" "Lab DNS active on $LAB_IFACE ($DNS_LOCAL_IP:53), PID: $DNSMASQ_PID. Press Ctrl+C to terminate."

wait "$DNSMASQ_PID" 2>/dev/null || true
