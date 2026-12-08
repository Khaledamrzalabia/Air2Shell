#!/usr/bin/env bash
#
# AIR2SHELL // TACTICAL RF & CYBER OPS COMMAND DECK
# Tmux-Orchestrated Live CLI with Auto-Popping HUD Panes & Real-Time Web SOC Sync.
#

set -uo pipefail

# ------------------------------------------------------------------------------
# 0. Lab Root & Global Install Hook
# ------------------------------------------------------------------------------
RESOLVED_SOURCE="${BASH_SOURCE[0]}"
while [ -h "$RESOLVED_SOURCE" ]; do
    DIR="$(cd -P "$(dirname "$RESOLVED_SOURCE")" && pwd)"
    RESOLVED_SOURCE="$(readlink "$RESOLVED_SOURCE")"
    [[ $RESOLVED_SOURCE != /* ]] && RESOLVED_SOURCE="$DIR/$RESOLVED_SOURCE"
done
LAB_ROOT="$(cd -P "$(dirname "$RESOLVED_SOURCE")" && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"
BROKER_URL="${AIR2SHELL_BROKER_URL:-http://127.0.0.1:8080}"
TMUX_SESSION="air2shell"
NO_TMUX=0
SHOW_MENU=0
SKIP_DEPS=0

for arg in "$@"; do
    case "$arg" in
        --no-deps)
            SKIP_DEPS=1
            ;;
        --install|-i)
            if [ "$(id -u)" -ne 0 ]; then
                echo -e "\033[1;31m[-] Root required: sudo $0 --install\033[0m" >&2
                exit 1
            fi
            find "$LAB_ROOT" -name "*.sh" -exec chmod +x {} +
            ln -sf "$LAB_ROOT/air2shell.sh" /usr/bin/air2shell 2>/dev/null || ln -sf "$LAB_ROOT/air2shell.sh" /usr/local/bin/air2shell
            echo -e "\033[1;32m[+] Installed globally. Run: sudo air2shell\033[0m"
            exit 0
            ;;
        --no-tmux)
            NO_TMUX=1
            ;;
        --menu|-m)
            SHOW_MENU=1
            ;;
    esac
done

# ------------------------------------------------------------------------------
# 1. Root Check
# ------------------------------------------------------------------------------
if [ "$(id -u)" -ne 0 ]; then
    echo -e "\033[1;31m[-] Root privileges required: sudo $0\033[0m" >&2
    exit 1
fi

# ------------------------------------------------------------------------------
# 2. Auto-Launch Tmux Multi-Pane Tactical Workspace
#    When a module starts (CLI or Web), a color-coded live HUD pane pops open!
# ------------------------------------------------------------------------------
if [ "$NO_TMUX" -eq 0 ] && [ -z "${AIR2SHELL_IN_TMUX:-}" ] && command -v tmux >/dev/null 2>&1; then
    if tmux has-session -t "$TMUX_SESSION" 2>/dev/null; then
        exec tmux attach-session -t "$TMUX_SESSION"
    fi
    _a2s_args=""
    for _a in "$@"; do _a2s_args+=" $(printf '%q' "$_a")"; done
    tmux new-session -d -s "$TMUX_SESSION" -n "COMMAND" \
        "AIR2SHELL_IN_TMUX=1 bash $(printf '%q' "$LAB_ROOT/air2shell.sh")${_a2s_args}"
    # Load the organized tmux configuration (status bar, colored pane borders, mouse).
    if [ -f "$LAB_ROOT/core/tmux.conf" ]; then
        tmux source-file -t "$TMUX_SESSION" "$LAB_ROOT/core/tmux.conf" 2>/dev/null || true
    else
        # Fallback: minimal inline styling if the conf file is missing.
        tmux set-option -t "$TMUX_SESSION" status on
        tmux set-option -t "$TMUX_SESSION" mouse on
    fi
    exec tmux attach-session -t "$TMUX_SESSION"
fi

# ------------------------------------------------------------------------------
# 3. Config & Theme Palette
# ------------------------------------------------------------------------------
load_config() {
    touch "$CONFIG_FILE"
    set -a
    # shellcheck disable=SC1090
    [ -f "$CONFIG_FILE" ] && . "$CONFIG_FILE"
    set +a
}
load_config

LOGS_DIR="$LAB_ROOT/outputs/logs"
mkdir -p "$LOGS_DIR"

C_RST="\033[0m"
C_BOLD="\033[1m"
C_DIM="\033[2m"
C_RED="\033[1;38;5;196m"
C_GREEN="\033[1;38;5;48m"
C_CYAN="\033[1;38;5;45m"
C_AMBER="\033[1;38;5;214m"
C_PURPLE="\033[1;38;5;141m"
C_WHITE="\033[38;5;255m"
C_SLATE="\033[38;5;242m"
C_BG_HDR="\033[48;5;234m\033[1;38;5;255m"

# ------------------------------------------------------------------------------
# 4. Fast API Helpers (Single-pass Python stdlib with stdin heredocs)
# ------------------------------------------------------------------------------
api_get() {
    local path="$1"
    python3 - "$BROKER_URL" "$path" <<'PY' 2>/dev/null
import sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1] + sys.argv[2], timeout=3) as r:
        sys.stdout.write(r.read().decode("utf-8"))
except Exception:
    sys.exit(1)
PY
}

api_post() {
    local path="$1"
    local json_body="${2:-{}}"
    python3 - "$BROKER_URL" "$path" "$json_body" <<'PY' 2>/dev/null
import sys, urllib.request, urllib.error
req = urllib.request.Request(
    sys.argv[1] + sys.argv[2],
    data=sys.argv[3].encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
try:
    with urllib.request.urlopen(req, timeout=5) as r:
        sys.stdout.write(r.read().decode("utf-8"))
except urllib.error.HTTPError as he:
    sys.stdout.write(he.read().decode("utf-8"))
    sys.exit(2)
except Exception as e:
    sys.stdout.write('{"ok":false,"error":"' + str(e).replace('"', "'") + '"}')
    sys.exit(1)
PY
}

ensure_daemon_running() {
    if api_get "/health" >/dev/null; then
        return 0
    fi
    printf "${C_CYAN}[*] Starting Air2Shell background daemon...${C_RST}\n"
    python3 "$LAB_ROOT/collector-ui/stream_broker.py" --host "127.0.0.1" --port "8080" --daemon
    local tries=0
    while [ $tries -lt 15 ]; do
        if api_get "/health" >/dev/null; then
            return 0
        fi
        sleep 0.2
        ((tries++))
    done
    printf "${C_RED}[!] Daemon unreachable. Check %s/broker_daemon.log${C_RST}\n" "$LOGS_DIR"
    return 1
}

preflight_dependencies() {
    [ "$SKIP_DEPS" -eq 1 ] && return 0
    printf "${C_CYAN}[*] Preflight: checking lab toolchain...${C_RST}\n"
    local missing
    missing="$(cd "$LAB_ROOT" && python3 - <<'PY'
import sys
sys.path.insert(0, ".")
try:
    from core.dependencies import DependencyChecker
    r = DependencyChecker().check_all(probe_versions=False)
    print(" ".join(r.get("missing_packages", [])))
except Exception:
    pass
PY
)"
    missing="$(printf '%s' "$missing" | tr -s ' ' | sed 's/^ *//;s/ *$//')"
    if [ -z "$missing" ]; then
        printf "${C_GREEN}[+] All dependencies present.${C_RST}\n"
        return 0
    fi
    printf "${C_AMBER}[!] Missing packages:${C_RST} %s\n" "$missing"
    if ! command -v apt-get >/dev/null 2>&1; then
        printf "${C_RED}[-] apt-get unavailable; install manually: sudo apt install -y %s${C_RST}\n" "$missing"
        return 0
    fi
    printf "${C_CYAN}[*] Installing missing packages via apt-get (log: %s/preflight.log)...${C_RST}\n" "$LOGS_DIR"
    apt-get update -y >>"$LOGS_DIR/preflight.log" 2>&1 || true
    # shellcheck disable=SC2086
    if apt-get install -y $missing >>"$LOGS_DIR/preflight.log" 2>&1; then
        printf "${C_GREEN}[+] Dependencies installed.${C_RST}\n"
    else
        printf "${C_AMBER}[!] Some packages failed (see %s/preflight.log). Modules needing them will report clearly when started.${C_RST}\n" "$LOGS_DIR"
    fi
}

ensure_interface_selected() {
    load_config
    if [ -n "${LAB_IFACE:-}" ] && [ -d "/sys/class/net/${LAB_IFACE}" ]; then
        return 0
    fi
    if [ -t 0 ]; then
        printf "${C_AMBER}[!] No valid LAB_IFACE configured — pick your network card now:${C_RST}\n"
        select_network_interface
    else
        printf "${C_AMBER}[!] No valid LAB_IFACE set; choose one with [i] (menu) or in the console before launching a module.${C_RST}\n"
    fi
}

HUD_SYNC_PID=""
start_hud_sync() {
    python3 "$LAB_ROOT/core/hud_window_sync.py" \
        --lab-root "$LAB_ROOT" \
        --broker-url "$BROKER_URL" \
        ${TMUX:+"--tmux-session=$TMUX_SESSION"} >/dev/null 2>&1 &
    HUD_SYNC_PID=$!
}

SKIP_DISARM_ON_EXIT=0
cleanup_cli() {
    if [ -n "$HUD_SYNC_PID" ] && kill -0 "$HUD_SYNC_PID" 2>/dev/null; then
        kill "$HUD_SYNC_PID" 2>/dev/null || true
    fi
    if [ "$SKIP_DISARM_ON_EXIT" -eq 0 ]; then
        bash "$LAB_ROOT/core/lab_disarm.sh" >/dev/null 2>&1 || true
    fi
}

detach_cli() {
    SKIP_DISARM_ON_EXIT=1
    printf "\n${C_CYAN}[*] Detaching CLI — daemon & Web Dashboard remain live at %s${C_RST}\n" "$BROKER_URL"
    if [ -n "${TMUX:-}" ]; then
        tmux detach-client 2>/dev/null || true
    fi
    exit 0
}
trap cleanup_cli EXIT SIGINT SIGTERM SIGHUP

toggle_module() {
    local mod_id="$1"
    local cur_json is_run
    cur_json="$(api_get "/api/modules" || echo '{}')"
    is_run="$(python3 - "$cur_json" "$mod_id" <<'PY'
import sys, json
try:
    for m in json.loads(sys.argv[1]).get("modules", []):
        if m.get("module_id") == sys.argv[2]:
            print("1" if m.get("running") else "0")
            sys.exit(0)
except Exception:
    pass
print("0")
PY
)"
    if [ "$is_run" = "1" ]; then
        api_post "/api/modules/${mod_id}/stop" "{}" >/dev/null || true
    else
        local resp rc=0
        resp="$(api_post "/api/modules/${mod_id}/start" "{}")" || rc=$?
        if [ $rc -ne 0 ]; then
            local err_msg
            err_msg="$(python3 - "$resp" <<'PY'
import sys, json
try:
    print(json.loads(sys.argv[1]).get("error", "Start failed"))
except Exception:
    print(sys.argv[1][:100])
PY
)"
            printf "\n${C_RED}[!] %s failed: %s${C_RST}\n" "$mod_id" "$err_msg"
            read -rp "Press Enter to continue..." _
        fi
    fi
}

# ------------------------------------------------------------------------------
# 5. Interface & Target Selection
# ------------------------------------------------------------------------------
select_network_interface() {
    clear
    printf "${C_CYAN}== SELECT HARDWARE INTERFACE ==${C_RST}\n\n"
    declare -A DETECTED_MAP
    if [ -d /sys/class/net ]; then
        for p in /sys/class/net/*; do
            [ -e "$p" ] || continue
            ifname="$(basename "$p")"
            [ "$ifname" = "lo" ] && continue
            DETECTED_MAP["$ifname"]=1
        done
    fi
    if command -v iw >/dev/null 2>&1; then
        while read -r line; do
            [[ "$line" =~ Interface[[:space:]]+([a-zA-Z0-9_\.\-]+) ]] && DETECTED_MAP["${BASH_REMATCH[1]}"]=1
        done < <(iw dev 2>/dev/null || true)
    fi

    local ifaces=("${!DETECTED_MAP[@]}")
    if [ ${#ifaces[@]} -eq 0 ]; then
        printf "${C_RED}[!] No network interfaces detected.${C_RST}\n"
        read -rp "Press Enter..." _
        return
    fi

    mapfile -t sorted < <(printf '%s\n' "${ifaces[@]}" | sort)
    printf "%-5s %-16s %-16s %-10s\n" "IDX" "INTERFACE" "TYPE" "STATE"
    echo "───────────────────────────────────────────────────"
    local i=1
    for iface in "${sorted[@]}"; do
        local type="Ethernet"
        [ -d "/sys/class/net/$iface/wireless" ] || [ -d "/sys/class/net/$iface/phy80211" ] && type="802.11 Wireless"
        local state="DOWN"
        [ -f "/sys/class/net/$iface/operstate" ] && state="$(tr '[:lower:]' '[:upper:]' < "/sys/class/net/$iface/operstate" 2>/dev/null || echo "DOWN")"
        printf "${C_CYAN}[%d]${C_RST}   %-16s %-16s %-10s\n" "$i" "$iface" "$type" "$state"
        ((i++))
    done
    echo "───────────────────────────────────────────────────"

    read -rp "Select interface [1-${#sorted[@]}]: " choice
    if [[ "$choice" =~ ^[0-9]+$ ]] && [ "$choice" -ge 1 ] && [ "$choice" -le ${#sorted[@]} ]; then
        local chosen="${sorted[$((choice-1))]}"
        local payload="{\"LAB_IFACE\":\"${chosen}\"}"
        if [ -d "/sys/class/net/$chosen/wireless" ] || [ -d "/sys/class/net/$chosen/phy80211" ]; then
            payload="{\"LAB_IFACE\":\"${chosen}\",\"MON_IFACE\":\"${chosen}\"}"
        fi
        api_post "/api/config" "$payload" >/dev/null || true
        load_config
    fi
}

select_target_network() {
    clear
    bash "$LAB_ROOT/01-wifi-lab/wifi_select.sh"
    load_config
}

view_errors_log() {
    clear
    printf "${C_RED}== RECENT SYSTEM ERRORS ==${C_RST}\n\n"
    local err_json
    err_json="$(api_get "/api/errors?limit=15" || echo '{}')"
    python3 - "$err_json" <<'PY'
import sys, json
try:
    errs = json.loads(sys.argv[1]).get("errors", [])
    if not errs:
        print("  No errors recorded.")
    for e in errs:
        print(f"  [{e.get('timestamp','')}] [{e.get('module','')}] {e.get('reason','')}")
except Exception as ex:
    print(f"  Error reading log: {ex}")
PY
    echo ""
    read -rp "Press Enter to return..." _
}

check_dependencies() {
    clear
    local report
    report="$(api_get "/api/system/dependencies?probe=0" || echo '{}')"
    python3 - "$report" <<'PY'
import sys, json
d = json.loads(sys.argv[1] or "{}")
print("\033[1;38;5;45m== TOOLCHAIN READINESS ==\033[0m\n")
for t in d.get("tools", []):
    tag = "\033[1;38;5;48mREADY  \033[0m" if t["installed"] else "\033[1;38;5;196mMISSING\033[0m"
    print(f"  {tag}  {t['command']:<14} [{t['package']}]")
missing = d.get("missing_packages", [])
if missing:
    print(f"\n\033[1;38;5;214mInstall:\033[0m sudo apt install -y {' '.join(missing)}")
PY
    echo ""
    read -rp "Press Enter to return..." _
}

full_shutdown_daemon() {
    printf "\n${C_RED}[*] Stopping all modules and shutting down daemon...${C_RST}\n"
    api_post "/api/system/disarm" "{}" >/dev/null 2>&1 || true
    python3 "$LAB_ROOT/collector-ui/stream_broker.py" --stop-daemon || true
    bash "$LAB_ROOT/core/lab_disarm.sh"
    if [ -n "${TMUX:-}" ]; then
        tmux kill-session -t "$TMUX_SESSION" 2>/dev/null || true
    fi
    exit 0
}

# ------------------------------------------------------------------------------
# 6. Single-Fetch Tactical Dashboard Renderer
# ------------------------------------------------------------------------------
render_deck() {
    load_config
    local mods_json online="0"
    if mods_json="$(api_get "/api/modules")"; then
        online="1"
    else
        mods_json='{"modules":[]}'
    fi

    clear
    python3 - "$mods_json" "$online" "${MON_IFACE:-NONE}" "${LAB_IFACE:-NONE}" \
        "${TARGET_SSID:-UNSET}" "${TARGET_BSSID:-UNSET}" "${TARGET_CHANNEL:-?}" \
        "${TMUX:+ACTIVE}" <<'PY'
import sys, json

data = json.loads(sys.argv[1] or '{"modules":[]}')
online = sys.argv[2] == "1"
mon, lab_if, ssid, bssid, ch, tmux_on = sys.argv[3:9]

RST = "\033[0m"
B = "\033[1m"
SLATE = "\033[38;5;242m"
W = "\033[38;5;255m"
CYAN = "\033[1;38;5;45m"
RED = "\033[1;38;5;196m"
AMBER = "\033[1;38;5;214m"
PURPLE = "\033[1;38;5;141m"
GREEN = "\033[1;38;5;48m"

by_id = {m["module_id"]: m for m in data.get("modules", [])}

def badge(mid, color):
    m = by_id.get(mid, {})
    st = m.get("status", "stopped")
    pid = m.get("pid")
    if st == "running":
        return f"{color}● LIVE{RST} {SLATE}(PID {pid}){RST}"
    if st == "crashed":
        return f"{RED}✖ ERR {RST}"
    return f"{SLATE}○ IDLE{RST}"

daemon_str = f"{GREEN}ONLINE{RST} {SLATE}http://127.0.0.1:8080{RST}" if online else f"{RED}OFFLINE{RST}"
pane_str = f"{GREEN}TMUX MULTI-PANE HUD{RST}" if tmux_on else f"{CYAN}STANDALONE CLI + WEB SOC{RST}"

print(f"{B}{RED}AIR2SHELL{RST} {SLATE}// TACTICAL RF & CYBER OPS COMMAND DECK{RST}")
print(f"{SLATE}────────────────────────────────────────────────────────────────────{RST}")
print(f" {SLATE}DAEMON:{RST} {daemon_str}   {SLATE}MODE:{RST} {pane_str}")
print(f" {SLATE}IFACE :{RST} {CYAN}{mon}{RST} / {CYAN}{lab_if}{RST}   {SLATE}TARGET:{RST} {AMBER}{ssid}{RST} {SLATE}({bssid} | CH {ch}){RST}")
print(f"{SLATE}────────────────────────────────────────────────────────────────────{RST}")

rows = [
    ("STAGE 1: AIRBORNE RECON & TARGETING", [
        ("1", "dsp_stream",   "2.4GHz RF DSP Spectrum Radar", CYAN,   "CYAN HUD"),
        ("2", "wifi_stream",  "Airborne Interface Telemetry ", CYAN,   "CYAN HUD"),
    ]),
    ("STAGE 2: 802.11 MANAGEMENT & DISCONNECTION", [
        ("3", "frame_runner", "Surgical Deauth Frame Injection", RED,  "RED HUD"),
        ("4", "lab_demo",     "Combined Attack Pipeline        ", RED,  "RED HUD"),
    ]),
    ("STAGE 3: AWARENESS AP & DNS REDIRECTION", [
        ("5", "evil_twin",    "Rogue AP Gateway + DHCP Trap ", AMBER,  "AMBER HUD"),
        ("6", "dns_service",  "DNS Spoofer & Portal Redirect", PURPLE, "PURPLE HUD"),
        ("7", "dns_stream",   "Port 53 Live Query Sniffer   ", PURPLE, "PURPLE HUD"),
    ]),
    ("L2 & MITM EXPANSIONS", [
        ("8", "arp_spoof",    "ARP Gateway Toxic Interceptor", GREEN,  "GREEN HUD"),
        ("9", "mitm_stream",  "Clear-Text MITM Traffic Stream", AMBER, "AMBER HUD"),
        ("0", "net_forward",  "Kernel IP Forwarding & NAT    ", AMBER, "AMBER HUD"),
    ]),
]

for title, items in rows:
    print(f"\n {SLATE}[ {W}{title}{SLATE} ]{RST}")
    for key, mid, label, col, ptag in items:
        print(f"  {col}[{key}]{RST} {W}{label}{RST} {badge(mid, col)}")

print(f"\n {SLATE}[ {W}SETUP & CONTROL{SLATE} ]{RST}")
print(f"  {RED}{B}[c]{RST} {RED}{B}COVERT OPS CONSOLE{RST} (Full-Screen Dark-Web Live C2)  {CYAN}[t]{RST} Scan Target  {CYAN}[s]{RST} Stop All")
print(f"  {CYAN}[i]{RST} Interface   {CYAN}[e]{RST} Errors   {CYAN}[d]{RST} Dependencies   {CYAN}[q]{RST} Detach   {RED}[x]{RST} Shutdown")
print(f"{SLATE}────────────────────────────────────────────────────────────────────{RST}")
PY
}

# ------------------------------------------------------------------------------
# 7. Main Loop
# ------------------------------------------------------------------------------
# Red ASCII boot banner
if [ -f "$LAB_ROOT/core/banner.sh" ]; then
    # shellcheck disable=SC1090
    . "$LAB_ROOT/core/banner.sh"
    clear
    print_air2shell_banner_animated
fi

preflight_dependencies
ensure_daemon_running
ensure_interface_selected
start_hud_sync

if [ "$SHOW_MENU" -eq 0 ]; then
    python3 "$LAB_ROOT/core/covert_console.py" "$BROKER_URL"
    full_shutdown_daemon
fi

while true; do
    render_deck
    read -rp "air2shell> " opt
    case "$opt" in
        1) toggle_module "dsp_stream" ;;
        2) toggle_module "wifi_stream" ;;
        3) toggle_module "frame_runner" ;;
        4) toggle_module "lab_demo" ;;
        5) toggle_module "evil_twin" ;;
        6) toggle_module "dns_service" ;;
        7) toggle_module "dns_stream" ;;
        8) toggle_module "arp_spoof" ;;
        9) toggle_module "mitm_stream" ;;
        0) toggle_module "net_forward" ;;
        c|C)
            python3 "$LAB_ROOT/core/covert_console.py" "$BROKER_URL"
            ;;
        i|I) select_network_interface ;;
        t|T) select_target_network ;;
        s|S)
            printf "${C_AMBER}[*] Stopping all modules & disarming system...${C_RST}\n"
            api_post "/api/system/disarm" "{}" >/dev/null 2>&1 || true
            bash "$LAB_ROOT/core/lab_disarm.sh" >/dev/null 2>&1 || true
            ;;
        e|E) view_errors_log ;;
        d|D) check_dependencies ;;
        q|Q) detach_cli ;;
        x|X) full_shutdown_daemon ;;
        "") ;; # Enter simply refreshes live statuses
        *) ;;
    esac
done
