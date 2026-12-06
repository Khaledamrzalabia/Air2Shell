#!/usr/bin/env python3
"""
tmux_sync.py - Real-Time Tmux Pane Orchestrator for Air2Shell.
Watches /api/modules (synced with both Terminal CLI & Web UI).
Whenever ANY module starts (from CLI or Web), automatically spawns a
color-coded tmux split pane running core/pane_viewer.py on the side/top.
When a module stops, its pane closes automatically.
"""

import os
import sys
import json
import time
import signal
import argparse
import subprocess
import urllib.request

PANE_BORDER_COLORS = {
    "lab_demo": "colour196",      # Red (Deauth / TX)
    "evil_twin": "colour214",     # Amber (Evil Twin AP)
    "dsp_stream": "colour45",     # Cyan (RF Spectrum)
    "wifi_stream": "colour45",    # Cyan (Wi-Fi Telemetry)
    "frame_runner": "colour51",   # Bright Cyan
    "dns_service": "colour141",   # Purple (DNS Hijack)
    "dns_stream": "colour141",    # Purple
    "arp_spoof": "colour48",      # Emerald Green
    "mitm_stream": "colour208",   # Orange
    "net_forward": "colour208",   # Orange
    "device_stream": "colour48",  # Green
    "device_link": "colour48",    # Green
}

PANE_BG_STYLES = {
    "lab_demo": "bg=#16060a,fg=#fecdd3",
    "evil_twin": "bg=#181004,fg=#fde68a",
    "dsp_stream": "bg=#04121a,fg=#cffafe",
    "wifi_stream": "bg=#04121a,fg=#cffafe",
    "frame_runner": "bg=#04121a,fg=#cffafe",
    "dns_service": "bg=#12081c,fg=#e9d5ff",
    "dns_stream": "bg=#12081c,fg=#e9d5ff",
    "arp_spoof": "bg=#051610,fg=#a7f3d0",
    "mitm_stream": "bg=#181004,fg=#fed7aa",
    "net_forward": "bg=#181004,fg=#fed7aa",
    "device_stream": "bg=#051610,fg=#a7f3d0",
    "device_link": "bg=#051610,fg=#a7f3d0",
}

# Modules that auto-start in background on boot (don't spam panes on startup unless user opens them)
QUIET_ON_BOOT = {"wifi_stream"}

RUNNING = True


def _stop(sig, frame):
    global RUNNING
    RUNNING = False


signal.signal(signal.SIGINT, _stop)
signal.signal(signal.SIGTERM, _stop)


def tmux_cmd(*args) -> str:
    try:
        out = subprocess.check_output(["tmux", *args], stderr=subprocess.DEVNULL, text=True)
        return out.strip()
    except Exception:
        return ""


def has_session(session: str) -> bool:
    try:
        return subprocess.run(["tmux", "has-session", "-t", session], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except Exception:
        return False


def pane_exists(pane_id: str) -> bool:
    if not pane_id:
        return False
    out = tmux_cmd("list-panes", "-a", "-F", "#{pane_id}")
    return pane_id in out.splitlines()


def spawn_pane(session: str, main_pane: str, mod_id: str, lab_root: str, broker_url: str, existing_count: int) -> str:
    viewer = os.path.join(lab_root, "core", "pane_viewer.py")
    cmd = f"python3 \"{viewer}\" --module \"{mod_id}\" --lab-root \"{lab_root}\" --broker-url \"{broker_url}\""

    # First live pane splits to the right of main CLI (46% width); subsequent panes stack vertically on the right
    if existing_count == 0:
        pane_id = tmux_cmd("split-window", "-h", "-d", "-p", "46", "-t", main_pane, "-P", "-F", "#{pane_id}", cmd)
    else:
        # Split the last right-side pane vertically so main CLI stays full-height on the left
        panes = [p for p in tmux_cmd("list-panes", "-t", session, "-F", "#{pane_id}").splitlines() if p and p != main_pane]
        target = panes[-1] if panes else main_pane
        pane_id = tmux_cmd("split-window", "-v", "-d", "-t", target, "-P", "-F", "#{pane_id}", cmd)

    if pane_id:
        border_col = PANE_BORDER_COLORS.get(mod_id, "colour45")
        bg_style = PANE_BG_STYLES.get(mod_id, "default")
        tmux_cmd("select-pane", "-t", pane_id, "-T", f" {mod_id.upper()} ")
        tmux_cmd("select-pane", "-t", pane_id, "-P", bg_style)
        tmux_cmd("set-option", "-p", "-t", pane_id, "pane-border-style", f"fg={border_col}")
        tmux_cmd("set-option", "-p", "-t", pane_id, "pane-active-border-style", f"fg={border_col},bold")
    return pane_id


def fetch_running_modules(broker_url: str) -> set:
    try:
        req = urllib.request.Request(f"{broker_url}/api/modules")
        with urllib.request.urlopen(req, timeout=2) as r:
            data = json.loads(r.read().decode("utf-8"))
        return {m["module_id"] for m in data.get("modules", []) if m.get("running")}
    except Exception:
        return set()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", required=True)
    parser.add_argument("--main-pane", required=True)
    parser.add_argument("--lab-root", required=True)
    parser.add_argument("--broker-url", default="http://127.0.0.1:8080")
    args = parser.parse_args()

    active_panes = {}  # mod_id -> pane_id
    first_poll = True

    while RUNNING:
        # Exit if the tmux session itself is gone
        if not has_session(args.session):
            break

        running = fetch_running_modules(args.broker_url)

        # Spawn panes for newly running modules
        for mod_id in sorted(running):
            if first_poll and mod_id in QUIET_ON_BOOT:
                continue
            existing = active_panes.get(mod_id)
            if not existing or not pane_exists(existing):
                # Cap simultaneous side panes at 3 so terminal stays crisp
                live_side = [p for p in active_panes.values() if pane_exists(p)]
                if len(live_side) < 3:
                    pid = spawn_pane(args.session, args.main_pane, mod_id, args.lab_root, args.broker_url, len(live_side))
                    if pid:
                        active_panes[mod_id] = pid

        # Close panes for stopped modules
        for mod_id in list(active_panes.keys()):
            if mod_id not in running:
                pid = active_panes.pop(mod_id)
                if pane_exists(pid):
                    tmux_cmd("kill-pane", "-t", pid)

        first_poll = False
        time.sleep(0.8)


if __name__ == "__main__":
    main()
