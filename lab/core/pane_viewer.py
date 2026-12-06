#!/usr/bin/env python3
"""
pane_viewer.py - Color-Coded Live Terminal HUD Pane for Air2Shell.
Spawns inside a tmux split pane whenever a module starts, displaying
real-time frames, TX counters, sparklines, and streaming telemetry
in a theme color matching the operation (red=TX/Attack, cyan=RF/Scan,
amber=EvilTwin/MITM, purple=DNS, green=ARP/Device).
"""

import os
import sys
import json
import time
import shutil
import signal
import argparse
import urllib.request
from collections import deque

THEMES = {
    "red": {
        "border": "\033[38;5;196m",
        "bg_hdr": "\033[48;5;52m\033[1;38;5;210m",
        "accent": "\033[1;38;5;196m",
        "dim": "\033[38;5;131m",
        "bar": "\033[38;5;203m",
        "tag": "TX / ATTACK",
    },
    "cyan": {
        "border": "\033[38;5;45m",
        "bg_hdr": "\033[48;5;23m\033[1;38;5;123m",
        "accent": "\033[1;38;5;51m",
        "dim": "\033[38;5;67m",
        "bar": "\033[38;5;45m",
        "tag": "RF / MONITOR",
    },
    "amber": {
        "border": "\033[38;5;214m",
        "bg_hdr": "\033[48;5;94m\033[1;38;5;222m",
        "accent": "\033[1;38;5;214m",
        "dim": "\033[38;5;136m",
        "bar": "\033[38;5;208m",
        "tag": "AP / MITM",
    },
    "purple": {
        "border": "\033[38;5;141m",
        "bg_hdr": "\033[48;5;54m\033[1;38;5;183m",
        "accent": "\033[1;38;5;177m",
        "dim": "\033[38;5;97m",
        "bar": "\033[38;5;141m",
        "tag": "DNS HIJACK",
    },
    "green": {
        "border": "\033[38;5;48m",
        "bg_hdr": "\033[48;5;22m\033[1;38;5;120m",
        "accent": "\033[1;38;5;48m",
        "dim": "\033[38;5;65m",
        "bar": "\033[38;5;42m",
        "tag": "ARP / LINK",
    },
}

MODULE_CONFIG = {
    "lab_demo": {
        "theme": "red",
        "title": "DEAUTH + EVIL TWIN TX",
        "files": [
            "outputs/wifi/demo_frames.jsonl",
            "outputs/logs/aireplay.log",
            "outputs/logs/evil_twin_dhcp.log",
        ],
    },
    "evil_twin": {
        "theme": "amber",
        "title": "EVIL TWIN AP + DHCP",
        "files": [
            "outputs/mitm/traffic_stream.jsonl",
            "outputs/logs/evil_twin.log",
        ],
    },
    "dsp_stream": {
        "theme": "cyan",
        "title": "2.4GHz RF DSP SPECTRUM",
        "files": ["outputs/wifi/dsp_stream.jsonl"],
    },
    "wifi_stream": {
        "theme": "cyan",
        "title": "WI-FI TELEMETRY STREAM",
        "files": ["outputs/wifi/wifi_events.jsonl"],
    },
    "frame_runner": {
        "theme": "cyan",
        "title": "802.11 FRAME RUNNER",
        "files": [
            "outputs/wifi/dsp_stream.jsonl",
            "outputs/logs/frame_runner.log",
        ],
    },
    "dns_service": {
        "theme": "purple",
        "title": "DNS SPOOFER ENGINE",
        "files": [
            "outputs/dns/dns_stream.jsonl",
            "outputs/logs/dns_service.log",
        ],
    },
    "dns_stream": {
        "theme": "purple",
        "title": "DNS PACKET SNIFFER",
        "files": ["outputs/dns/dns_stream.jsonl"],
    },
    "arp_spoof": {
        "theme": "green",
        "title": "ARP INTERCEPTOR",
        "files": [
            "outputs/arp/arp_stream.jsonl",
            "outputs/logs/arp_spoof.log",
        ],
    },
    "mitm_stream": {
        "theme": "amber",
        "title": "MITM TRAFFIC CAPTURE",
        "files": ["outputs/mitm/traffic_stream.jsonl"],
    },
    "net_forward": {
        "theme": "amber",
        "title": "IP FORWARDING & NAT",
        "files": ["outputs/logs/net_forward.log"],
    },
    "device_stream": {
        "theme": "green",
        "title": "ADB DEVICE MONITOR",
        "files": ["outputs/device/device_stream.jsonl"],
    },
    "device_link": {
        "theme": "green",
        "title": "ADB SCREEN MIRROR",
        "files": ["outputs/device/device_stream.jsonl", "outputs/device/device_link.log"],
    },
}

RST = "\033[0m"
BOLD = "\033[1m"
WHITE = "\033[38;5;255m"
GRAY = "\033[38;5;244m"
SPARKS = " ▂▃▄▅▆▇█"

RUNNING = True


def _sig_stop(sig, frame):
    global RUNNING
    RUNNING = False


signal.signal(signal.SIGINT, _sig_stop)
signal.signal(signal.SIGTERM, _sig_stop)


def is_module_running(broker_url: str, mod_id: str) -> tuple:
    try:
        req = urllib.request.Request(f"{broker_url}/api/modules")
        with urllib.request.urlopen(req, timeout=1.5) as r:
            data = json.loads(r.read().decode("utf-8"))
        for m in data.get("modules", []):
            if m.get("module_id") == mod_id:
                return bool(m.get("running")), m.get("pid"), m.get("uptime_sec", 0)
    except Exception:
        return True, None, 0
    return False, None, 0


def format_line(raw: str, theme: dict) -> tuple:
    """Format a JSONL or plain log line nicely and return (display_str, frame_weight)."""
    raw = raw.strip()
    if not raw:
        return "", 0
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            ev = obj.get("event") or obj.get("status") or "event"
            ts = (obj.get("timestamp") or obj.get("ts") or "")[-9:-1]
            if ev == "airborne_metrics":
                ssid = (obj.get("ssid") or "<Hidden>")[:14]
                ch = obj.get("channel", "?")
                rssi = obj.get("rssi_avg_dbm", "?")
                fps = obj.get("frames_per_sec", 0)
                surge = " [SURGE!]" if obj.get("surge_detected") else ""
                return (
                    f"{GRAY}{ts}{RST} {theme['accent']}CH{str(ch):<2}{RST} "
                    f"{WHITE}{ssid:<14}{RST} {theme['bar']}{str(rssi):>4}dBm{RST} "
                    f"{fps:>5} fps{theme['accent']}{surge}{RST}",
                    max(1, int(fps)),
                )
            if ev == "awareness_client_connected":
                return (
                    f"{GRAY}{ts}{RST} {theme['accent']}VICTIM{RST} "
                    f"{WHITE}{obj.get('client_ip','?')}{RST} ({obj.get('client_mac','?')}) "
                    f"{obj.get('hostname','')}",
                    5,
                )
            if ev in ("dns_query", "dns_packet"):
                q = obj.get("qname") or obj.get("summary") or ""
                hit = f" {theme['accent']}[HIJACKED]{RST}" if obj.get("target_matched") else ""
                return (
                    f"{GRAY}{ts}{RST} {theme['accent']}DNS{RST} "
                    f"{obj.get('client_ip','')} -> {WHITE}{q[:28]}{RST}{hit}",
                    2,
                )
            if ev == "arp_neighbor_entry":
                return (
                    f"{GRAY}{ts}{RST} {theme['accent']}ARP{RST} "
                    f"{WHITE}{obj.get('ip',''):<15}{RST} {obj.get('mac','?'):<17} [{obj.get('state','')}]",
                    1,
                )
            if ev == "running" or "bssid" in obj:
                return (
                    f"{GRAY}{ts}{RST} {theme['accent']}TX FRAME{RST} "
                    f"IF:{obj.get('iface','?')} CH:{obj.get('channel','?')} BSSID:{obj.get('bssid','?')}",
                    4,
                )
            if ev == "channel_hopped":
                return (
                    f"{GRAY}{ts}{RST} {theme['accent']}CH HOP{RST} -> CH {obj.get('channel','?')} (auto-synced)",
                    6,
                )
            msg = obj.get("message") or obj.get("summary") or ev
            return f"{GRAY}{ts}{RST} {theme['dim']}{ev}{RST} {str(msg)[:42]}", 1
        except Exception:
            pass
    # Plain log line (e.g., aireplay-ng)
    clean = raw.replace("\r", "")
    weight = 3 if ("DeAuth" in clean or "Sending" in clean or "ACKs" in clean) else 1
    return f"{theme['dim']}>{RST} {clean[:68]}", weight


def render_sparkline(history: deque, width: int, color: str) -> str:
    if not history:
        return ""
    vals = list(history)[-width:]
    peak = max(1, max(vals))
    chars = []
    for v in vals:
        idx = min(len(SPARKS) - 1, int((v / peak) * (len(SPARKS) - 1)))
        chars.append(SPARKS[idx])
    return f"{color}{''.join(chars)}{RST}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--module", required=True)
    parser.add_argument("--lab-root", required=True)
    parser.add_argument("--broker-url", default="http://127.0.0.1:8080")
    args = parser.parse_args()

    mod_id = args.module
    cfg = MODULE_CONFIG.get(mod_id, {
        "theme": "cyan",
        "title": mod_id.upper(),
        "files": [f"outputs/logs/{mod_id}.log"],
    })
    theme = THEMES[cfg["theme"]]
    watch_paths = [os.path.join(args.lab_root, rel) for rel in cfg["files"]]

    file_handles = {}
    lines_buf = deque(maxlen=40)
    rate_hist = deque([0] * 36, maxlen=36)
    total_events = 0
    tick_events = 0
    spinner = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    spin_i = 0
    last_status_check = 0.0
    pid = None
    uptime = 0
    stopped_checks = 0

    # Alternate screen buffer + Hide cursor + Set X11 Title
    sys.stdout.write(f"\033]0;AIR2SHELL // {cfg['title']}\007\033[?1049h\033[?25l\033[2J\033[H")
    sys.stdout.flush()

    try:
        while RUNNING:
            now = time.time()
            # Check broker status every 1.2s; auto-close pane when module stops
            if now - last_status_check >= 1.2:
                last_status_check = now
                alive, pid, uptime = is_module_running(args.broker_url, mod_id)
                if not alive:
                    stopped_checks += 1
                    if stopped_checks >= 2:
                        break
                else:
                    stopped_checks = 0

            # Poll watched files
            for fp in watch_paths:
                if not os.path.exists(fp):
                    continue
                fh = file_handles.get(fp)
                if fh is None:
                    try:
                        fh = open(fp, "r", encoding="utf-8", errors="replace")
                        fh.seek(0, os.SEEK_END)
                        size = fh.tell()
                        fh.seek(max(0, size - 2048))
                        if size > 2048:
                            fh.readline()
                        file_handles[fp] = fh
                    except Exception:
                        continue
                try:
                    for _ in range(15):
                        line = fh.readline()
                        if not line:
                            break
                        formatted, w = format_line(line, theme)
                        if formatted:
                            lines_buf.append(formatted)
                            total_events += w
                            tick_events += w
                except Exception:
                    pass

            rate_hist.append(tick_events)
            tick_events = 0
            spin_i = (spin_i + 1) % len(spinner)

            cols, rows = shutil.get_terminal_size((64, 18))
            inner_w = max(24, cols - 2)

            out = ["\033[H"]
            # Top Header Bar
            hdr_left = f" {spinner[spin_i]} {cfg['title']} "
            hdr_right = f" [{theme['tag']}] PID:{pid or '-'} {int(uptime)}s "
            pad = max(1, cols - len(hdr_left) - len(hdr_right))
            out.append(f"{theme['bg_hdr']}{hdr_left}{' ' * pad}{hdr_right}{RST}\033[K\n")

            # Live Activity Sparkline + Counter Bar
            spark_w = max(10, min(36, cols - 30))
            spark = render_sparkline(rate_hist, spark_w, theme["bar"])
            pulse_dot = f"{theme['accent']}● LIVE{RST}" if (spin_i % 2 == 0) else f"{theme['dim']}○ LIVE{RST}"
            out.append(
                f"{theme['border']}│{RST} {pulse_dot}  "
                f"{GRAY}PKTS/EV:{RST} {theme['accent']}{total_events:<7}{RST} "
                f"{spark}\033[K\n"
            )
            out.append(f"{theme['border']}├{'─' * inner_w}┤{RST}\033[K\n")

            # Stream Body
            body_rows = max(3, rows - 4)
            visible = list(lines_buf)[-body_rows:]
            if not visible:
                out.append(f"{theme['border']}│{RST} {theme['dim']}Listening for live {mod_id} telemetry...{RST}\033[K\n")
                for _ in range(body_rows - 1):
                    out.append(f"{theme['border']}│{RST}\033[K\n")
            else:
                for ln in visible:
                    out.append(f"{theme['border']}│{RST} {ln}{RST}\033[K\n")
                for _ in range(body_rows - len(visible)):
                    out.append(f"{theme['border']}│{RST}\033[K\n")

            # Footer
            out.append(f"{theme['border']}└{'─' * inner_w}┘{RST}\033[K")
            sys.stdout.write("".join(out))
            sys.stdout.flush()
            time.sleep(0.25)
    finally:
        for fh in file_handles.values():
            try:
                fh.close()
            except Exception:
                pass
        sys.stdout.write(f"\033[?1049l\033[?25h{RST}\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
