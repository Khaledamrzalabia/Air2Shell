#!/usr/bin/env python3
"""
hud_window_sync.py - Automatic Floating GUI Terminal Window Orchestrator for Air2Shell.
Watches /api/modules from the unified broker.
Whenever ANY module starts (from CLI menu, Covert Console, hotkey, or Web HUD),
automatically spawns a real, floating GUI terminal window (xfce4-terminal, qterminal,
x-terminal-emulator, etc.) on the user's desktop displaying color-coded live telemetry.
When a module stops, its window automatically terminates and closes.
"""

from __future__ import annotations

import os
import sys
import glob
import json
import time
import signal
import shutil
import argparse
import threading
import subprocess
import urllib.request
from typing import Dict, List, Optional, Tuple, Any

TITLES: Dict[str, str] = {
    "lab_demo": "AIR2SHELL // [TX] DEAUTH + EVIL TWIN ATTACK",
    "evil_twin": "AIR2SHELL // [AP] EVIL TWIN ROGUE GATEWAY + DHCP",
    "dsp_stream": "AIR2SHELL // [RF] 2.4GHz DSP SPECTRUM WATERFALL",
    "wifi_stream": "AIR2SHELL // [WIFI] AIRBORNE INTERFACE TELEMETRY",
    "frame_runner": "AIR2SHELL // [RF] 802.11 RAW FRAME RUNNER",
    "dns_service": "AIR2SHELL // [DNS] PORT 53 SPOOFER & INJECTOR",
    "dns_stream": "AIR2SHELL // [DNS] PORT 53 REAL-TIME SNIFFER",
    "arp_spoof": "AIR2SHELL // [L2] TOXIC ARP GATEWAY INTERCEPTOR",
    "mitm_stream": "AIR2SHELL // [MITM] CLEAR-TEXT TRAFFIC INTERCEPTOR",
    "net_forward": "AIR2SHELL // [NET] IP FORWARDING & NAT PIPELINE",
    "device_stream": "AIR2SHELL // [ADB] ANDROID DEVICE BRIDGE LINK",
    "device_link": "AIR2SHELL // [ADB] ANDROID DEVICE BRIDGE LINK",
}

# Only active operational attack and monitor modules should auto-spawn windows
SPAWNABLE_MODULES = {
    "lab_demo",
    "evil_twin",
    "dsp_stream",
    "dns_service",
    "dns_stream",
    "arp_spoof",
    "mitm_stream",
    "device_stream",
}

RUNNING = True


def _sig_handler(sig, frame):
    global RUNNING
    RUNNING = False


signal.signal(signal.SIGINT, _sig_handler)
signal.signal(signal.SIGTERM, _sig_handler)


def discover_x11_env() -> Tuple[str, str, Optional[str]]:
    """Discover active X11 DISPLAY, XAUTHORITY, and real desktop user."""
    disp = os.environ.get("DISPLAY")
    if not disp:
        sockets = glob.glob("/tmp/.X11-unix/X*")
        if sockets:
            num = sockets[0].replace("/tmp/.X11-unix/X", "")
            disp = f":{num}"
        else:
            disp = ":0"

    sudo_user = os.environ.get("SUDO_USER")
    xauth = os.environ.get("XAUTHORITY")

    if not xauth and sudo_user and sudo_user != "root":
        user_xauth = f"/home/{sudo_user}/.Xauthority"
        if os.path.isfile(user_xauth):
            xauth = user_xauth

    if not xauth:
        found = glob.glob("/home/*/.Xauthority")
        if found:
            xauth = found[0]
            if not sudo_user:
                sudo_user = xauth.split("/")[2]

    if not xauth and os.path.isfile("/root/.Xauthority"):
        xauth = "/root/.Xauthority"

    # Unlock X11 local access
    try:
        subprocess.run(["xhost", "+local:root"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        subprocess.run(["xhost", "+local:"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except Exception:
        pass

    return disp, xauth or "", sudo_user


def get_screen_resolution(disp: str, env: Dict[str, str]) -> Tuple[int, int]:
    """Detect live desktop screen resolution in pixels (falls back to 1920x1080)."""
    # 1. xdotool getdisplaygeometry
    try:
        out = subprocess.check_output(["xdotool", "getdisplaygeometry"], env=env, stderr=subprocess.DEVNULL, timeout=1.0).decode().split()
        if len(out) >= 2:
            w, h = int(out[0]), int(out[1])
            if w >= 800 and h >= 600:
                return w, h
    except Exception:
        pass

    # 2. xrandr current resolution
    try:
        out = subprocess.check_output(["xrandr", "--current"], env=env, stderr=subprocess.DEVNULL, timeout=1.0).decode()
        for line in out.splitlines():
            if "*" in line:
                parts = line.strip().split()[0].split("x")
                w, h = int(parts[0]), int(parts[1])
                if w >= 800 and h >= 600:
                    return w, h
    except Exception:
        pass

    # 3. xdpyinfo
    try:
        out = subprocess.check_output(["xdpyinfo"], env=env, stderr=subprocess.DEVNULL, timeout=1.0).decode()
        for line in out.splitlines():
            if "dimensions:" in line:
                parts = line.strip().split()[1].split("x")
                w, h = int(parts[0]), int(parts[1].split()[0])
                if w >= 800 and h >= 600:
                    return w, h
    except Exception:
        pass

    return 1920, 1080


def calculate_quadrant_geometry(slot_idx: int, screen_w: int, screen_h: int) -> Tuple[str, str, int, int, int, int]:
    """
    Calculate window pixel size and quadrant coordinates.
    Returns: (pixel_geometry, character_geometry, x, y, width_px, height_px)
    """
    # Scale window size to ~44% of screen width and ~42% of screen height
    win_w = max(640, min(860, int(screen_w * 0.44)))
    win_h = max(360, min(480, int(screen_h * 0.42)))

    # Calculate quadrant positions
    slot = slot_idx % 4
    if slot == 0:
        # Top-Right
        x = max(20, screen_w - win_w - 30)
        y = 40
    elif slot == 1:
        # Bottom-Right
        x = max(20, screen_w - win_w - 30)
        y = max(40, screen_h - win_h - 60)
    elif slot == 2:
        # Bottom-Left
        x = 30
        y = max(40, screen_h - win_h - 60)
    else:
        # Top-Left
        x = 30
        y = 40

    # Character dimensions for X11 terminals (approx 9.5px col width, 18.5px row height)
    cols = max(72, min(100, int(win_w / 9.5)))
    rows = max(18, min(26, int(win_h / 18.5)))

    pixel_geo = f"{win_w}x{win_h}+{x}+{y}"
    char_geo = f"{cols}x{rows}+{x}+{y}"

    return pixel_geo, char_geo, x, y, win_w, win_h


def enforce_window_geometry(title: str, env: Dict[str, str], x: int, y: int, w: int, h: int) -> None:
    """Background helper to snap window into its exact desktop quadrant via wmctrl / xdotool."""
    def _worker():
        time.sleep(0.35)
        # Try wmctrl by window title
        if shutil.which("wmctrl"):
            try:
                subprocess.run(
                    ["wmctrl", "-r", title, "-e", f"0,{x},{y},{w},{h}"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
                return
            except Exception:
                pass

        # Fallback xdotool
        if shutil.which("xdotool"):
            try:
                out = subprocess.check_output(
                    ["xdotool", "search", "--name", title],
                    env=env,
                    stderr=subprocess.DEVNULL,
                    timeout=1.0,
                ).decode().split()
                if out:
                    wid = out[-1]
                    subprocess.run(["xdotool", "windowsize", wid, str(w), str(h)], env=env, stderr=subprocess.DEVNULL, check=False)
                    subprocess.run(["xdotool", "windowmove", wid, str(x), str(y)], env=env, stderr=subprocess.DEVNULL, check=False)
            except Exception:
                pass

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


def get_terminal_launcher() -> Optional[str]:
    """Find the best available GUI terminal emulator on Kali/Linux."""
    candidates = [
        "xfce4-terminal",      # Default on Kali Linux (XFCE)
        "qterminal",          # Default on Kali LXQt
        "x-terminal-emulator",# Debian standard wrapper
        "gnome-terminal",
        "terminator",
        "tilix",
        "alacritty",
        "kitty",
        "xterm",
    ]
    for term in candidates:
        if shutil.which(term):
            return term
    return None


def spawn_gui_window(
    mod_id: str,
    lab_root: str,
    broker_url: str,
    term_bin: str,
    disp: str,
    xauth: str,
    slot_idx: int,
    screen_w: int,
    screen_h: int,
) -> Optional[subprocess.Popen]:
    """Spawn an independent floating GUI terminal window running launch_hud.sh."""
    launcher_sh = os.path.join(lab_root, "core", "launch_hud.sh")
    title = TITLES.get(mod_id, f"AIR2SHELL // {mod_id.upper()}")

    # Calculate exact quadrant geometry
    pixel_geo, char_geo, x, y, w, h = calculate_quadrant_geometry(slot_idx, screen_w, screen_h)

    # Configure environment
    env = os.environ.copy()
    env["DISPLAY"] = disp
    if xauth:
        env["XAUTHORITY"] = xauth

    # Build terminal invocation with proper geometry types
    if term_bin == "xfce4-terminal":
        launch_cmd = [
            "xfce4-terminal",
            "--disable-server",
            f"--title={title}",
            f"--geometry={char_geo}",
            "-e",
            f"bash '{launcher_sh}' '{mod_id}' '{lab_root}' '{broker_url}'",
        ]
    elif term_bin == "qterminal":
        # QTerminal is Qt-based: accepts pixel geometry (--geometry WIDTHxHEIGHT+X+Y)
        launch_cmd = [
            "qterminal",
            f"--geometry={pixel_geo}",
            "-e",
            f"bash '{launcher_sh}' '{mod_id}' '{lab_root}' '{broker_url}'",
        ]
    elif term_bin == "gnome-terminal":
        launch_cmd = [
            "gnome-terminal",
            f"--title={title}",
            f"--geometry={char_geo}",
            "--",
            "bash",
            launcher_sh,
            mod_id,
            lab_root,
            broker_url,
        ]
    elif term_bin in ("x-terminal-emulator", "xterm"):
        launch_cmd = [
            term_bin,
            "-title",
            title,
            "-geometry",
            char_geo,
            "-e",
            "bash",
            launcher_sh,
            mod_id,
            lab_root,
            broker_url,
        ]
    elif term_bin == "terminator":
        launch_cmd = [
            "terminator",
            "-T",
            title,
            f"--geometry={char_geo}",
            "-x",
            "bash",
            launcher_sh,
            mod_id,
            lab_root,
            broker_url,
        ]
    elif term_bin == "tilix":
        launch_cmd = [
            "tilix",
            "-t",
            title,
            f"--geometry={char_geo}",
            "-e",
            f"bash '{launcher_sh}' '{mod_id}' '{lab_root}' '{broker_url}'",
        ]
    else:
        launch_cmd = [
            term_bin,
            "-e",
            f"bash '{launcher_sh}' '{mod_id}' '{lab_root}' '{broker_url}'",
        ]

    try:
        proc = subprocess.Popen(
            launch_cmd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        # Background enforcement to guarantee window is tiled in designated quadrant
        enforce_window_geometry(title, env, x, y, w, h)
        return proc
    except Exception as e:
        sys.stderr.write(f"[-] Failed to spawn GUI window for {mod_id}: {e}\n")
        return None


def fetch_running_modules(broker_url: str) -> set:
    try:
        req = urllib.request.Request(f"{broker_url}/api/modules")
        with urllib.request.urlopen(req, timeout=1.5) as r:
            data = json.loads(r.read().decode("utf-8"))
        return {m["module_id"] for m in data.get("modules", []) if m.get("running")}
    except Exception:
        return set()


def main():
    parser = argparse.ArgumentParser(description="Air2Shell Auto-Popping Floating HUD Window Sync")
    parser.add_argument("--lab-root", required=True)
    parser.add_argument("--broker-url", default="http://127.0.0.1:8080")
    parser.add_argument("--tmux-session", default=None)
    args = parser.parse_args()

    disp, xauth, sudo_user = discover_x11_env()
    term_bin = get_terminal_launcher()

    # Detect screen resolution
    env_probe = os.environ.copy()
    env_probe["DISPLAY"] = disp
    if xauth:
        env_probe["XAUTHORITY"] = xauth
    screen_w, screen_h = get_screen_resolution(disp, env_probe)

    # Track open processes: mod_id -> subprocess.Popen
    active_windows: Dict[str, subprocess.Popen] = {}
    # Lock flag: ensures we ONLY spawn ONCE per module activation (strictly prevents flashing loops!)
    spawned_for_session: Dict[str, bool] = {}

    while RUNNING:
        running = fetch_running_modules(args.broker_url)

        # 1. Spawn new floating GUI terminal windows for active modules
        for mod_id in sorted(running):
            if mod_id not in SPAWNABLE_MODULES:
                continue

            # Only spawn if NOT already spawned for this activation session
            if not spawned_for_session.get(mod_id, False):
                if term_bin and (disp or os.environ.get("WAYLAND_DISPLAY")):
                    slot_idx = len([p for p in active_windows.values() if p and p.poll() is None])
                    new_proc = spawn_gui_window(
                        mod_id,
                        args.lab_root,
                        args.broker_url,
                        term_bin,
                        disp,
                        xauth,
                        slot_idx,
                        screen_w,
                        screen_h,
                    )
                    if new_proc:
                        active_windows[mod_id] = new_proc
                    # Lock so it NEVER repeatedly flashes or attempts re-spawn
                    spawned_for_session[mod_id] = True
                elif args.tmux_session and shutil.which("tmux"):
                    launcher_sh = os.path.join(args.lab_root, "core", "launch_hud.sh")
                    cmd = f"bash '{launcher_sh}' '{mod_id}' '{args.lab_root}' '{args.broker_url}'"
                    subprocess.run(
                        ["tmux", "new-window", "-d", "-t", args.tmux_session, "-n", f"HUD:{mod_id}", cmd],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                    spawned_for_session[mod_id] = True

        # 2. Terminate and cleanup windows when a module stops
        for mod_id in list(spawned_for_session.keys()):
            if mod_id not in running:
                # Module has stopped -> terminate window and reset session latch
                proc = active_windows.pop(mod_id, None)
                if proc and proc.poll() is None:
                    try:
                        proc.terminate()
                        try:
                            proc.wait(timeout=0.6)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                    except Exception:
                        pass
                spawned_for_session[mod_id] = False

        time.sleep(0.7)


if __name__ == "__main__":
    main()
