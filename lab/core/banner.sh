#!/usr/bin/env bash
#
# banner.sh - Red ASCII boot banner for Air2Shell.
# Source it and call print_air2shell_banner, or run it directly.
#

print_air2shell_banner() {
    local RED="\033[1;38;5;196m"
    local DIM="\033[38;5;240m"
    local CYN="\033[1;38;5;45m"
    local RST="\033[0m"

    printf "%b" "${RED}"
    cat <<'BANNER'
     █████╗ ██╗██████╗ ██████╗ ███████╗██╗  ██╗███████╗██╗     ██╗
    ██╔══██╗██║██╔══██╗╚════██╗██╔════╝██║  ██║██╔════╝██║     ██║
    ███████║██║██████╔╝ █████╔╝███████╗███████║█████╗  ██║     ██║
    ██╔══██║██║██╔══██╗██╔═══╝ ╚════██║██╔══██║██╔══╝  ██║     ██║
    ██║  ██║██║██║  ██║███████╗███████║██║  ██║███████╗███████╗███████╗
    ╚═╝  ╚═╝╚═╝╚═╝  ╚═╝╚══════╝╚══════╝╚═╝  ╚═╝╚══════╝╚══════╝╚══════╝
BANNER
    printf "%b" "${RST}"
    printf "    ${DIM}// TACTICAL RF & CYBER-OPS COMMAND DECK${RST}\n"
    printf "    ${CYN}Isolated Lab · Authorized Devices Only · Educational Use${RST}\n\n"
}

# Animated variant: reveals the banner line-by-line, then runs a short
# "arming" checklist — kept visually consistent with the web boot sequence.
# Falls back to the static banner instantly when stdout is not a TTY.
print_air2shell_banner_animated() {
    if [ ! -t 1 ]; then
        print_air2shell_banner
        return 0
    fi

    local RED="\033[1;38;5;196m"
    local DIM="\033[38;5;240m"
    local CYN="\033[1;38;5;45m"
    local GRN="\033[1;38;5;48m"
    local RST="\033[0m"

    local -a art=(
"     █████╗ ██╗██████╗ ██████╗ ███████╗██╗  ██╗███████╗██╗     ██╗"
"    ██╔══██╗██║██╔══██╗╚════██╗██╔════╝██║  ██║██╔════╝██║     ██║"
"    ███████║██║██████╔╝ █████╔╝███████╗███████║█████╗  ██║     ██║"
"    ██╔══██║██║██╔══██╗██╔═══╝ ╚════██║██╔══██║██╔══╝  ██║     ██║"
"    ██║  ██║██║██║  ██║███████╗███████║██║  ██║███████╗███████╗███████╗"
"    ╚═╝  ╚═╝╚═╝╚═╝  ╚═╝╚══════╝╚══════╝╚═╝  ╚═╝╚══════╝╚══════╝╚══════╝"
    )

    printf "\n"
    local row
    for row in "${art[@]}"; do
        printf "%b%s%b\n" "$RED" "$row" "$RST"
        sleep 0.045
    done
    printf "    %b// TACTICAL RF & CYBER-OPS COMMAND DECK%b\n" "$DIM" "$RST"
    printf "    %bIsolated Lab · Authorized Devices Only · Educational Use%b\n\n" "$CYN" "$RST"

    local -a checks=(
        "Loading service layer ....................."
        "Arming telemetry broker ..................."
        "Linking covert-ops console ................"
        "Synchronizing live SOC dashboard .........."
    )
    local c
    for c in "${checks[@]}"; do
        printf "    %b▸%b %b%s%b" "$CYN" "$RST" "$DIM" "$c" "$RST"
        sleep 0.12
        printf " %b[OK]%b\n" "$GRN" "$RST"
    done
    printf "\n"
}

# Allow running the file directly for a quick preview.
if [ "${BASH_SOURCE[0]}" = "${0}" ]; then
    print_air2shell_banner_animated
fi
