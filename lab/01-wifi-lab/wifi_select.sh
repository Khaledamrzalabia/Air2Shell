#!/usr/bin/env bash
#
# wifi_select.sh - Wi-Fi Scan, Auto-Resolve & Target Network Selecto
# Discovers wireless interfaces, switches selected adapter to monitor mode,
# automatically resolves missing radio parameters (SSID, BSSID, Channel HT20),
# and writes results to lab/config.env.
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CONFIG_FILE="$LAB_ROOT/config.env"

C_RESET="\033[0m"
C_BOLD="\033[1m"
C_CYAN="\033[1;36m"
C_BCYAN="\033[1;36m"
C_GREEN="\033[1;32m"
C_YELLOW="\033[1;33m"
C_RED="\033[1;31m"
C_DIM="\033[2m"

touch "$CONFIG_FILE"

# 1. Root check
if [ "$(id -u)" -ne 0 ]; then
    echo -e "${C_RED}[ERROR] Root privileges required for wireless mode switching and scanning.${C_RESET}" >&2
    exit 1
fi

get_config_val() {
    local key="$1"
    grep -E "^${key}=" "$CONFIG_FILE" 2>/dev/null | head -n 1 | cut -d'=' -f2- | tr -d '"' || true
}

set_config_val() {
    local key="$1"
    local val="$2"
    python3 -c '
import sys
sys.path.insert(0, sys.argv[1])
from core.config_store import ConfigStore
ConfigStore(sys.argv[1]).update_config({sys.argv[2]: sys.argv[3]})
' "$LAB_ROOT" "$key" "$val"
}

# 2. Check for Non-Interactive / Auto-Resolve Mode
# Can be supplied via arguments: wifi_select.sh [--ssid <name>] [--bssid <mac>] [--auto]
AUTO_MODE=false
CLI_SSID=""
CLI_BSSID=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --ssid)
            CLI_SSID="$2"
            AUTO_MODE=true
            shift 2
            ;;
        --bssid)
            CLI_BSSID="$2"
            AUTO_MODE=true
            shift 2
            ;;
        --auto)
            AUTO_MODE=true
            shift
            ;;
        *)
            shift
            ;;
    esac
done

TARGET_LOOKUP_SSID="${CLI_SSID:-}"
TARGET_LOOKUP_BSSID="${CLI_BSSID:-}"

if [ -n "$TARGET_LOOKUP_SSID" ] || [ -n "$TARGET_LOOKUP_BSSID" ]; then
    AUTO_MODE=true
fi

# 3. Discover wireless interfaces
declare -A DETECTED_MAP

if [ -d /sys/class/net ]; then
    for p in /sys/class/net/*; do
        [ -e "$p" ] || continue
        ifname="$(basename "$p")"
        if [ -d "$p/wireless" ] || [ -d "$p/phy80211" ]; then
            DETECTED_MAP["$ifname"]=1
        fi
    done
fi

if command -v iw >/dev/null 2>&1; then
    while read -r line; do
        if [[ "$line" =~ Interface[[:space:]]+([a-zA-Z0-9_\.\-]+) ]]; then
            DETECTED_MAP["${BASH_REMATCH[1]}"]=1
        fi
    done < <(iw dev 2>/dev/null || true)
fi

IFACE_LIST=("${!DETECTED_MAP[@]}")
if [ ${#IFACE_LIST[@]} -eq 0 ]; then
    echo -e "${C_RED}[ERROR] No wireless network adapters detected on this system.${C_RESET}" >&2
    exit 1
fi

mapfile -t SORTED_IFACES < <(printf '%s\n' "${IFACE_LIST[@]}" | sort)

# Pick adapter: auto-select if AUTO_MODE=true, otherwise interactive table
SELECTED_BASE_IFACE=""

if [ "$AUTO_MODE" = true ]; then
    prev_mon="$(get_config_val "MON_IFACE")"
    if [ -n "$prev_mon" ] && [ -d "/sys/class/net/$prev_mon" ]; then
        SELECTED_BASE_IFACE="$prev_mon"
    else
        for iface in "${SORTED_IFACES[@]}"; do
            m_val="$(iw dev "$iface" info 2>/dev/null | awk '/type/ {print $2; exit}' || true)"
            if [ "$m_val" = "monitor" ]; then
                SELECTED_BASE_IFACE="$iface"
                break
            fi
        done
        [ -z "$SELECTED_BASE_IFACE" ] && SELECTED_BASE_IFACE="${SORTED_IFACES[0]}"
    fi
    echo -e "${C_CYAN}[Auto-Resolve] Selected wireless adapter:${C_RESET} ${C_BOLD}$SELECTED_BASE_IFACE${C_RESET}"
else
    echo -e "${C_BOLD}#    Interface        Mode         Driver           PHY${C_RESET}"
    echo "─────────────────────────────────────────────────────────────────────────"

    idx=1
    for iface in "${SORTED_IFACES[@]}"; do
        mode="unknown"
        m_val="$(iw dev "$iface" info 2>/dev/null | awk '/type/ {print $2; exit}' || true)"
        if [ -n "$m_val" ]; then
            mode="$m_val"
        elif command -v iwconfig >/dev/null 2>&1; then
            c_mode="$(iwconfig "$iface" 2>/dev/null | grep -o 'Mode:[^ ]*' | cut -d: -f2 || true)"
            [ -n "$c_mode" ] && mode="$(echo "$c_mode" | tr '[:upper:]' '[:lower:]')"
        fi

        driver="unknown"
        if [ -e "/sys/class/net/$iface/device/driver" ]; then
            driver="$(basename "$(readlink -f "/sys/class/net/$iface/device/driver")")"
        fi

        phy="unknown"
        if [ -e "/sys/class/net/$iface/phy80211" ]; then
            phy="$(basename "$(readlink -f "/sys/class/net/$iface/phy80211")")"
        fi

        printf "[%-2d] %-16s %-12s %-16s %-10s\n" "$idx" "$iface" "$mode" "$driver" "$phy"
        ((idx++))
    done
    echo "─────────────────────────────────────────────────────────────────────────"

    while true; do
        read -rp "Select wireless adapter [1-${#SORTED_IFACES[@]}]: " if_choice
        if [[ "$if_choice" =~ ^[0-9]+$ ]] && [ "$if_choice" -ge 1 ] && [ "$if_choice" -le ${#SORTED_IFACES[@]} ]; then
            SELECTED_BASE_IFACE="${SORTED_IFACES[$((if_choice - 1))]}"
            break
        else
            echo -e "${C_RED}[!] Invalid selection. Please enter a valid number.${C_RESET}"
        fi
    done
fi

# 4. Switch to Monitor Mode Cleanly
ACTIVE_MON_IFACE="$SELECTED_BASE_IFACE"
current_type="$(iw dev "$SELECTED_BASE_IFACE" info 2>/dev/null | awk '/type/ {print $2; exit}' || true)"

if [ "$current_type" != "monitor" ]; then
    echo -e "${C_DIM}[*] Switching $SELECTED_BASE_IFACE to monitor mode...${C_RESET}"
    ip link set "$SELECTED_BASE_IFACE" down 2>/dev/null || true
    
    if ! iw dev "$SELECTED_BASE_IFACE" set type monitor 2>/dev/null; then
        if command -v airmon-ng >/dev/null 2>&1; then
            airmon_out="$(airmon-ng start "$SELECTED_BASE_IFACE" 2>&1 || true)"
            if [[ "$airmon_out" =~ (monitor[[:space:]]+mode[[:space:]]+(enabled|vif[[:space:]]+enabled)[[:space:]]+(on|for)?[[:space:]]*\[?([a-zA-Z0-9_\.\-]+)\]?) ]]; then
                new_if="${BASH_REMATCH[4]}"
                [ -d "/sys/class/net/$new_if" ] && ACTIVE_MON_IFACE="$new_if"
            fi
        fi
    fi
    ip link set "$ACTIVE_MON_IFACE" up 2>/dev/null || true
fi

# 5. Live Interactive Radio Spectrum Scanning
SCAN_RESULTS=()

if command -v airodump-ng >/dev/null 2>&1; then
    tmp_prefix="/tmp/air2shell_scan_$$"
    rm -f "${tmp_prefix}"*

    if [ "$AUTO_MODE" = true ]; then
        echo -e "${C_CYAN}[Auto-Resolve] Running 4-second spectrum sweep on $ACTIVE_MON_IFACE...${C_RESET}"
        timeout 4 airodump-ng --band abg --output-format csv -w "$tmp_prefix" "$ACTIVE_MON_IFACE" >/dev/null 2>&1 || \
            timeout 4 airodump-ng --band bg --output-format csv -w "$tmp_prefix" "$ACTIVE_MON_IFACE" >/dev/null 2>&1 || true
    else
        echo -e "\n${C_BOLD}${C_RED}[☠️ AIRBORNE SPECTRUM SCANNER ACTIVE]${C_RESET}"
        echo -e "${C_YELLOW}[!] Scanning live channels on $ACTIVE_MON_IFACE...${C_RESET}"
        echo -e "${C_BCYAN}[i] When you see your target network, press [Ctrl+C] to STOP scanning and choose it.${C_RESET}\n"
        sleep 2

        # Launch live interactive airodump-ng directly in terminal so user watches it in real time
        airodump-ng --band abg --output-format csv -w "$tmp_prefix" "$ACTIVE_MON_IFACE" 2>/dev/null || \
            airodump-ng --band bg --output-format csv -w "$tmp_prefix" "$ACTIVE_MON_IFACE" || true
    fi

    csv_file="${tmp_prefix}-01.csv"
    if [ -f "$csv_file" ]; then
        declare -A SEEN_BSSID
        # In airodump CSV, the header line has: BSSID, First time seen, Last time seen, channel, Speed, Privacy, Cipher, Authentication, Power, # beacons, # IV, LAN IP, ID-length, ESSID, Key
        # ESSID is the 14th field (1-based), BSSID is 1st, Channel is 4th, Power is 9th.
        while IFS=, read -r c1 c2 c3 c4 c5 c6 c7 c8 c9 c10 c11 c12 c13 c14 rest; do
            bssid="$(echo "${c1:-}" | tr -d ' ')"
            chan="$(echo "${c4:-}" | tr -d ' ')"
            pwr="$(echo "${c9:-}" | tr -d ' ')"
            essid="$(echo "${c14:-}" | sed 's/^[ \t]*//;s/[ \t]*$//')"

            # Validate BSSID MAC format
            if [[ "$bssid" =~ ^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$ ]]; then
                [ -z "$essid" ] && essid="<Hidden>"
                if [ -z "${SEEN_BSSID[$bssid]:-}" ]; then
                    SEEN_BSSID["$bssid"]=1
                    SCAN_RESULTS+=("$essid|$bssid|${chan:-6}|${pwr:-N/A} dBm")
                fi
            fi
        done < "$csv_file"
        rm -f "${tmp_prefix}"*
    fi
fi

# Fallback to iw ONLY if adapter is not in monitor mode
mon_state_now="$(iw dev "$ACTIVE_MON_IFACE" info 2>/dev/null | awk '/type/ {print $2; exit}' || true)"
if [ ${#SCAN_RESULTS[@]} -eq 0 ] && [ "$mon_state_now" != "monitor" ] && command -v iw >/dev/null 2>&1; then
    echo -e "${C_CYAN}[*] Running secondary interface scan via iw...${C_RESET}"
    cur_bssid=""
    cur_ssid="<Hidden>"
    cur_chan="N/A"
    cur_sig="N/A"

    while IFS= read -r line; do
        if [[ "$line" =~ ^BSS[[:space:]]+([0-9a-fA-F:]{17}) ]]; then
            if [ -n "$cur_bssid" ]; then
                SCAN_RESULTS+=("$cur_ssid|$cur_bssid|$cur_chan|$cur_sig")
            fi
            cur_bssid="${BASH_REMATCH[1]}"
            cur_ssid="<Hidden>"
            cur_chan="N/A"
            cur_sig="N/A"
        elif [[ "$line" =~ SSID:[[:space:]]*(.+) ]]; then
            cur_ssid="${BASH_REMATCH[1]}"
        elif [[ "$line" =~ primary[[:space:]]+channel:[[:space:]]+([0-9]+) ]]; then
            cur_chan="${BASH_REMATCH[1]}"
        elif [[ "$line" =~ signal:[[:space:]]+([-\.0-9]+)[[:space:]]*dBm ]]; then
            cur_sig="${BASH_REMATCH[1]} dBm"
        fi
    done < <(iw dev "$ACTIVE_MON_IFACE" scan 2>/dev/null || true)

    if [ -n "$cur_bssid" ]; then
        SCAN_RESULTS+=("$cur_ssid|$cur_bssid|$cur_chan|$cur_sig")
    fi
fi

sel_ssid=""
sel_bssid=""
sel_chan=""

# 6. Resolve Target Parameters
if [ "$AUTO_MODE" = true ]; then
    echo -e "${C_CYAN}[Auto-Resolve] Looking for target matching SSID='$TARGET_LOOKUP_SSID' / BSSID='$TARGET_LOOKUP_BSSID'...${C_RESET}"
    
    for entry in "${SCAN_RESULTS[@]}"; do
        IFS='|' read -r s_ssid s_bssid s_chan s_sig <<< "$entry"
        if [ -n "$TARGET_LOOKUP_BSSID" ] && [ "${s_bssid,,}" = "${TARGET_LOOKUP_BSSID,,}" ]; then
            sel_ssid="$s_ssid"
            sel_bssid="$s_bssid"
            sel_chan="$s_chan"
            break
        elif [ -n "$TARGET_LOOKUP_SSID" ] && [ "$s_ssid" = "$TARGET_LOOKUP_SSID" ]; then
            sel_ssid="$s_ssid"
            sel_bssid="$s_bssid"
            sel_chan="$s_chan"
            break
        fi
    done

    # Fallbacks if not detected in passive sweep
    if [ -z "$sel_bssid" ]; then
        sel_ssid="${TARGET_LOOKUP_SSID:-TestNetwork}"
        sel_bssid="${TARGET_LOOKUP_BSSID:-00:11:22:33:44:55}"
        sel_chan="6"
        echo -e "${C_YELLOW}[!] Target not found in immediate scan. Applying defaults (Ch: 6).${C_RESET}"
    else
        echo -e "${C_GREEN}[✓] Target resolved automatically:${C_RESET} SSID='$sel_ssid', BSSID='$sel_bssid', Channel='$sel_chan'"
    fi
else
    # Interactive Selection Table
    if [ ${#SCAN_RESULTS[@]} -eq 0 ]; then
        echo -e "${C_YELLOW}[!] No live broadcast networks captured.${C_RESET}"
        read -rp "Target SSID: " manual_ssid
        read -rp "Target BSSID: " manual_bssid
        read -rp "Target Channel: " manual_chan
        sel_ssid="${manual_ssid:-TestNetwork}"
        sel_bssid="${manual_bssid:-00:11:22:33:44:55}"
        sel_chan="${manual_chan:-6}"
    else
        printf "\n${C_BOLD}%-4s %-26s %-20s %-8s %-10s${C_RESET}\n" "#" "SSID" "BSSID" "Channel" "Signal"
        echo "─────────────────────────────────────────────────────────────────────────"
        idx=1
        for entry in "${SCAN_RESULTS[@]}"; do
            IFS='|' read -r s_ssid s_bssid s_chan s_sig <<< "$entry"
            printf "%-4s %-26s %-20s %-8s %-10s\n" "[$idx]" "${s_ssid:0:25}" "$s_bssid" "$s_chan" "$s_sig"
            ((idx++))
        done
        echo "─────────────────────────────────────────────────────────────────────────"
        echo -e "  ${C_DIM}[c] Enter Custom Target Network manually${C_RESET}"

        while true; do
            read -rp "Select target network [1-${#SCAN_RESULTS[@]} or c]: " choice
            if [[ "$choice" =~ ^[0-9]+$ ]] && [ "$choice" -ge 1 ] && [ "$choice" -le ${#SCAN_RESULTS[@]} ]; then
                selected_entry="${SCAN_RESULTS[$((choice - 1))]}"
                IFS='|' read -r sel_ssid sel_bssid sel_chan sel_sig <<< "$selected_entry"
                break
            elif [[ "$choice" =~ ^[cC]$ ]]; then
                read -rp "Custom Target SSID: " sel_ssid
                read -rp "Custom Target BSSID: " sel_bssid
                read -rp "Custom Target Channel: " sel_chan
                break
            else
                echo -e "${C_RED}[!] Invalid choice.${C_RESET}"
            fi
        done
    fi
fi

# 7. Persist to config.env & Tune Channel (HT20)
set_config_val "MON_IFACE" "$ACTIVE_MON_IFACE"
set_config_val "TARGET_SSID" "$sel_ssid"
set_config_val "TARGET_BSSID" "$sel_bssid"
set_config_val "TARGET_CHANNEL" "$sel_chan"

existing_lab_iface="$(get_config_val "LAB_IFACE")"
if [ -z "$existing_lab_iface" ]; then
    set_config_val "LAB_IFACE" "$ACTIVE_MON_IFACE"
fi

if [[ "$sel_chan" =~ ^[0-9]+$ ]] && [ "$sel_chan" -gt 0 ]; then
    echo -e "${C_CYAN}[*] Tuning $ACTIVE_MON_IFACE to channel $sel_chan (HT20)...${C_RESET}"
    iw dev "$ACTIVE_MON_IFACE" set channel "$sel_chan" HT20 2>/dev/null || \
    iw dev "$ACTIVE_MON_IFACE" set channel "$sel_chan" 2>/dev/null || \
    iwconfig "$ACTIVE_MON_IFACE" channel "$sel_chan" 2>/dev/null || true
fi

echo -e "\n${C_GREEN}${C_BOLD}[✓] Configuration synchronized in lab/config.env:${C_RESET}"
echo "    - MON_IFACE:      $ACTIVE_MON_IFACE"
echo "    - LAB_IFACE:      ${existing_lab_iface:-$ACTIVE_MON_IFACE}"
echo "    - TARGET_SSID:    $sel_ssid"
echo "    - TARGET_BSSID:   $sel_bssid"
echo "    - TARGET_CHANNEL: $sel_chan"
echo ""
