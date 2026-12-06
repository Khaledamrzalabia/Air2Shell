#!/usr/bin/env python3
"""Air2Shell Live Multi-Pane Terminal UI (curses).

Connects to the Air2Shell daemon HTTP API and renders a flicker-free
split-pane console for module control, live traffic/logs, and error tracking.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

try:
    import curses
except ImportError:
    curses = None  # type: ignore[assignment]

EXIT_DETACH = 0
EXIT_SHUTDOWN = 10


class ApiClient:
    """Lightweight HTTP JSON client for the Air2Shell daemon."""

    def __init__(self, base_url: str, timeout: float = 1.5) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def get(self, path: str) -> Optional[Dict[str, Any]]:
        url = f"{self.base_url}{path}"
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw else {}
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return None

    def post(self, path: str, payload: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw else {"ok": False, "error": str(exc)}
            except Exception:
                return {"ok": False, "error": str(exc)}
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}


def safe_addstr(win: Any, y: int, x: int, text: str, attr: int = 0) -> None:
    """Write text clipped to window bounds without raising curses.error."""
    if win is None:
        return
    max_y, max_x = win.getmaxyx()
    if y < 0 or y >= max_y or x < 0 or x >= max_x:
        return
    avail = max_x - x - 1
    if avail <= 0:
        return
    clipped = text[:avail]
    try:
        win.addstr(y, x, clipped, attr)
    except Exception:
        pass


def draw_box(win: Any, title: str, active: bool = False) -> None:
    """Draw a clean pane border with a header title."""
    max_y, max_x = win.getmaxyx()
    if max_y < 3 or max_x < 6:
        return
    border_attr = curses.color_pair(2) if active else curses.color_pair(5)
    try:
        win.attron(border_attr)
        win.box()
        win.attroff(border_attr)
    except Exception:
        pass
    header = f" {title} "
    title_attr = (curses.color_pair(2) | curses.A_BOLD) if active else (curses.color_pair(6) | curses.A_BOLD)
    safe_addstr(win, 0, 2, header[: max(1, max_x - 4)], title_attr)


def format_uptime(seconds: Optional[float]) -> str:
    if not seconds or seconds < 0:
        return "-"
    sec = int(seconds)
    if sec < 60:
        return f"{sec}s"
    mins, sec = divmod(sec, 60)
    if mins < 60:
        return f"{mins}m{sec:02d}s"
    hrs, mins = divmod(mins, 60)
    return f"{hrs}h{mins:02d}m"


class Air2ShellTUI:
    def __init__(self, stdscr: Any, broker_url: str, lab_root: str) -> None:
        self.stdscr = stdscr
        self.client = ApiClient(broker_url)
        self.lab_root = lab_root
        self.broker_url = broker_url

        self.modules: List[Dict[str, Any]] = []
        self.config: Dict[str, Any] = {}
        self.errors: List[Dict[str, Any]] = []
        self.events: List[Dict[str, Any]] = []
        self.module_logs: List[str] = []
        self.daemon_online = False

        self.selected_idx = 0
        self.right_tab = "traffic"  # "traffic" or "logs"
        self.status_msg = "Connected to daemon."
        self.last_poll = 0.0
        self.poll_interval = 1.0

    def init_colors(self) -> None:
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except Exception:
            bg = curses.COLOR_BLACK
        curses.init_pair(1, curses.COLOR_GREEN, bg)   # Running / OK
        curses.init_pair(2, curses.COLOR_CYAN, bg)    # Accent / Active
        curses.init_pair(3, curses.COLOR_RED, bg)     # Error / Stopped-err
        curses.init_pair(4, curses.COLOR_YELLOW, bg)  # Warning / Standby
        curses.init_pair(5, curses.COLOR_WHITE, bg)   # Default / Dim border
        curses.init_pair(6, curses.COLOR_WHITE, bg)   # Bold header

    def poll_data(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self.last_poll) < self.poll_interval:
            return
        self.last_poll = now

        health = self.client.get("/health")
        self.daemon_online = bool(health and health.get("status") == "ok")
        if not self.daemon_online:
            self.status_msg = "Daemon offline or unreachable."
            return

        cfg = self.client.get("/api/config")
        if isinstance(cfg, dict):
            self.config = cfg

        mods = self.client.get("/api/modules")
        if isinstance(mods, dict) and isinstance(mods.get("modules"), list):
            self.modules = mods["modules"]
            if self.modules:
                self.selected_idx = max(0, min(self.selected_idx, len(self.modules) - 1))

        errs = self.client.get("/api/errors?limit=15")
        if isinstance(errs, dict) and isinstance(errs.get("errors"), list):
            self.errors = errs["errors"]

        if self.right_tab == "traffic":
            snap = self.client.get("/api/snapshot")
            if isinstance(snap, dict) and isinstance(snap.get("events"), list):
                self.events = snap["events"][-40:]
        elif self.modules:
            mod_id = self.modules[self.selected_idx].get("module_id")
            if mod_id:
                logs = self.client.get(f"/api/modules/{mod_id}/logs?tail=30")
                if isinstance(logs, dict):
                    if isinstance(logs.get("lines"), list):
                        self.module_logs = logs["lines"]
                    elif isinstance(logs.get("logs"), str):
                        self.module_logs = logs["logs"].splitlines()

    def toggle_selected_module(self) -> None:
        if not self.modules:
            return
        mod = self.modules[self.selected_idx]
        mod_id = mod.get("module_id", "")
        action = "stop" if mod.get("running") else "start"
        res = self.client.post(f"/api/modules/{mod_id}/{action}")
        if res and res.get("ok"):
            self.status_msg = f"{mod_id}: {action} requested."
        else:
            err = (res or {}).get("error") or "action failed"
            self.status_msg = f"{mod_id}: {err}"
        self.poll_data(force=True)

    def restart_selected_module(self) -> None:
        if not self.modules:
            return
        mod = self.modules[self.selected_idx]
        mod_id = mod.get("module_id", "")
        res = self.client.post(f"/api/modules/{mod_id}/restart")
        if res and res.get("ok"):
            self.status_msg = f"{mod_id}: restarted."
        else:
            self.status_msg = f"{mod_id}: {(res or {}).get('error', 'restart failed')}"
        self.poll_data(force=True)

    def stop_all_modules(self) -> None:
        res = self.client.post("/api/modules/stop_all")
        if res and res.get("ok"):
            self.status_msg = "All modules stopped."
        else:
            self.status_msg = f"Stop all failed: {(res or {}).get('error', 'error')}"
        self.poll_data(force=True)

    def run_interface_selector(self) -> None:
        curses.endwin()
        try:
            print("\n=== Air2Shell Interface Selector ===")
            ifaces: List[str] = []
            net_dir = "/sys/class/net"
            if os.path.isdir(net_dir):
                for name in sorted(os.listdir(net_dir)):
                    if name == "lo":
                        continue
                    ifaces.append(name)
            if not ifaces:
                print("No network interfaces found in /sys/class/net.")
            else:
                for idx, iface in enumerate(ifaces, 1):
                    is_wifi = os.path.isdir(f"/sys/class/net/{iface}/wireless")
                    tag = "wireless" if is_wifi else "wired/other"
                    print(f"  [{idx}] {iface} ({tag})")
                choice = input("Select interface number or name (Enter to cancel): ").strip()
                selected = ""
                if choice.isdigit():
                    num = int(choice)
                    if 1 <= num <= len(ifaces):
                        selected = ifaces[num - 1]
                elif choice in ifaces:
                    selected = choice
                if selected:
                    res = self.client.post("/api/config", {"LAB_IFACE": selected})
                    if res and res.get("ok"):
                        self.status_msg = f"Interface set to {selected}"
                    else:
                        self.status_msg = f"Failed to set interface: {(res or {}).get('error', 'error')}"
        except (EOFError, KeyboardInterrupt):
            pass
        finally:
            self.stdscr.refresh()
            self.poll_data(force=True)

    def run_wifi_target_selector(self) -> None:
        script_path = os.path.join(self.lab_root, "01-wifi-lab", "wifi_select.sh")
        curses.endwin()
        try:
            print("\n=== Air2Shell Target Wi-Fi Selector ===")
            if not os.path.isfile(script_path):
                print(f"Missing script: {script_path}")
                input("Press Enter to return...")
            else:
                subprocess.run(["bash", script_path], check=False)
                self.status_msg = "Target Wi-Fi selection updated."
        except (EOFError, KeyboardInterrupt):
            pass
        finally:
            self.stdscr.refresh()
            self.poll_data(force=True)

    def render(self) -> None:
        self.stdscr.erase()
        max_y, max_x = self.stdscr.getmaxyx()
        if max_y < 14 or max_x < 50:
            safe_addstr(
                self.stdscr,
                0,
                0,
                f"Terminal too small ({max_x}x{max_y}). Resize to >= 50x14.",
                curses.color_pair(4) | curses.A_BOLD,
            )
            self.stdscr.noutrefresh()
            curses.doupdate()
            return

        # 1. Top Status Bar (2 rows)
        health_txt = "ONLINE" if self.daemon_online else "OFFLINE"
        health_attr = curses.color_pair(1) | curses.A_BOLD if self.daemon_online else curses.color_pair(3) | curses.A_BOLD
        safe_addstr(self.stdscr, 0, 1, "AIR2SHELL // LIVE CONSOLE", curses.color_pair(2) | curses.A_BOLD)
        safe_addstr(self.stdscr, 0, 29, f"[{health_txt}]", health_attr)

        iface = self.config.get("LAB_IFACE") or "unset"
        mon = self.config.get("MON_IFACE") or "unset"
        ssid = self.config.get("TARGET_SSID") or "unset"
        ch = self.config.get("TARGET_CHANNEL") or "-"
        meta = f"IFACE:{iface}  MON:{mon}  TARGET:{ssid} (CH:{ch})"
        safe_addstr(self.stdscr, 0, 40, meta, curses.color_pair(5))
        safe_addstr(self.stdscr, 1, 1, f"Broker: {self.broker_url} | {self.status_msg}", curses.color_pair(4))

        # Layout dimensions
        top_y = 2
        bottom_bar_h = 2
        body_h = max_y - top_y - bottom_bar_h
        left_w = max(28, min(48, max_x // 2 - 2))
        right_w = max_x - left_w
        right_top_h = max(6, (body_h * 6) // 10)
        right_bot_h = body_h - right_top_h

        win_left = self.stdscr.derwin(body_h, left_w, top_y, 0)
        win_rtop = self.stdscr.derwin(right_top_h, right_w, top_y, left_w)
        win_rbot = self.stdscr.derwin(right_bot_h, right_w, top_y + right_top_h, left_w)

        # 2. Left Pane: Modules
        draw_box(win_left, "MODULES", active=True)
        visible_rows = body_h - 3
        start_idx = max(0, self.selected_idx - visible_rows + 1)
        for row_i, mod in enumerate(self.modules[start_idx : start_idx + visible_rows]):
            idx = start_idx + row_i
            is_sel = idx == self.selected_idx
            running = bool(mod.get("running"))
            status = str(mod.get("status", "stopped")).upper()
            mod_id = str(mod.get("module_id", ""))
            up = format_uptime(mod.get("uptime_sec"))
            marker = ">" if is_sel else " "
            tag = "[RUN]" if running else "[---]"
            line = f"{marker} {tag} {mod_id:<14} {status:<8} {up}"

            if is_sel:
                attr = curses.color_pair(2) | curses.A_REVERSE
            elif running:
                attr = curses.color_pair(1) | curses.A_BOLD
            elif status == "ERROR":
                attr = curses.color_pair(3)
            else:
                attr = curses.color_pair(5)
            safe_addstr(win_left, 2 + row_i, 1, line, attr)

        if not self.modules:
            safe_addstr(win_left, 2, 2, "No modules reported by daemon.", curses.color_pair(4))

        # 3. Right Top Pane: Traffic / Victims OR Selected Module Logs
        if self.right_tab == "traffic":
            draw_box(win_rtop, "LIVE TELEMETRY & VICTIMS (Tab: Logs)", active=False)
            r_rows = right_top_h - 2
            lines_to_show: List[Tuple[str, int]] = []
            for evt in reversed(self.events):
                src = str(evt.get("source") or evt.get("type") or "evt")
                summary = self._summarize_event(evt)
                attr = curses.color_pair(1) if "victim" in src or "dns" in src else curses.color_pair(5)
                lines_to_show.append((f"[{src}] {summary}", attr))
                if len(lines_to_show) >= r_rows:
                    break
            if not lines_to_show:
                safe_addstr(win_rtop, 1, 2, "Waiting for live airborne/MITM events...", curses.color_pair(4))
            else:
                for i, (txt, attr) in enumerate(lines_to_show):
                    safe_addstr(win_rtop, 1 + i, 2, txt, attr)
        else:
            sel_id = self.modules[self.selected_idx].get("module_id", "-") if self.modules else "-"
            draw_box(win_rtop, f"MODULE LOGS: {sel_id} (Tab: Telemetry)", active=False)
            r_rows = right_top_h - 2
            tail = self.module_logs[-r_rows:]
            if not tail:
                safe_addstr(win_rtop, 1, 2, "No log output for selected module.", curses.color_pair(4))
            else:
                for i, line in enumerate(tail):
                    safe_addstr(win_rtop, 1 + i, 2, str(line).rstrip("\r\n"), curses.color_pair(5))

        # 4. Right Bottom Pane: Recent Errors
        draw_box(win_rbot, "RECENT ERRORS & ALERTS", active=False)
        e_rows = right_bot_h - 2
        if not self.errors:
            safe_addstr(win_rbot, 1, 2, "No recent module errors recorded.", curses.color_pair(1))
        else:
            for i, err in enumerate(self.errors[:e_rows]):
                ts = str(err.get("timestamp", ""))[11:19]
                mod = str(err.get("module", "sys"))
                reason = str(err.get("reason", ""))
                code = err.get("exit_code", "")
                line = f"{ts} [{mod}] (rc={code}) {reason}"
                safe_addstr(win_rbot, 1 + i, 2, line, curses.color_pair(3))

        # 5. Bottom Keybind Bar
        keys1 = "[Up/Down] Select  [Space/Enter] Start/Stop  [r] Restart  [s] Stop All  [Tab] Telemetry/Logs"
        keys2 = "[1] Interface     [2] Target Wi-Fi            [q] Detach   [x] Shutdown Daemon & Cleanup"
        safe_addstr(self.stdscr, max_y - 2, 1, keys1, curses.color_pair(2))
        safe_addstr(self.stdscr, max_y - 1, 1, keys2, curses.color_pair(5))

        win_left.noutrefresh()
        win_rtop.noutrefresh()
        win_rbot.noutrefresh()
        self.stdscr.noutrefresh()
        curses.doupdate()

    @staticmethod
    def _summarize_event(evt: Dict[str, Any]) -> str:
        payload = evt.get("payload") if isinstance(evt.get("payload"), dict) else evt
        if "ssid" in payload or "bssid" in payload:
            ssid = payload.get("ssid") or "<hidden>"
            bssid = payload.get("bssid") or ""
            sig = payload.get("signal") or payload.get("rssi") or ""
            return f"AP {ssid} ({bssid}) sig={sig}"
        if "ip" in payload and "mac" in payload:
            return f"Host {payload.get('ip')} ({payload.get('mac')}) {payload.get('hostname', '')}".strip()
        if "domain" in payload or "query" in payload:
            return f"DNS {payload.get('domain') or payload.get('query')} from {payload.get('client_ip', '')}"
        if "message" in payload:
            return str(payload["message"])
        return json.dumps(payload, ensure_ascii=False)[:100]

    def run(self) -> int:
        curses.curs_set(0)
        self.init_colors()
        self.stdscr.keypad(True)
        self.stdscr.timeout(200)
        self.poll_data(force=True)

        while True:
            self.poll_data(force=False)
            self.render()
            ch = self.stdscr.getch()
            if ch == -1:
                continue
            if ch in (curses.KEY_UP, ord("k")):
                if self.modules:
                    self.selected_idx = (self.selected_idx - 1) % len(self.modules)
                    if self.right_tab == "logs":
                        self.poll_data(force=True)
            elif ch in (curses.KEY_DOWN, ord("j")):
                if self.modules:
                    self.selected_idx = (self.selected_idx + 1) % len(self.modules)
                    if self.right_tab == "logs":
                        self.poll_data(force=True)
            elif ch in (ord(" "), 10, 13, curses.KEY_ENTER):
                self.toggle_selected_module()
            elif ch in (ord("r"), ord("R")):
                self.restart_selected_module()
            elif ch in (ord("s"), ord("S")):
                self.stop_all_modules()
            elif ch == 9:  # Tab
                self.right_tab = "logs" if self.right_tab == "traffic" else "traffic"
                self.poll_data(force=True)
            elif ch == ord("1"):
                self.run_interface_selector()
            elif ch == ord("2"):
                self.run_wifi_target_selector()
            elif ch in (ord("q"), ord("Q")):
                return EXIT_DETACH
            elif ch in (ord("x"), ord("X")):
                self.stop_all_modules()
                return EXIT_SHUTDOWN


def main() -> int:
    parser = argparse.ArgumentParser(description="Air2Shell Live Curses TUI")
    parser.add_argument("--broker", default="http://127.0.0.1:8080", help="Broker base URL")
    parser.add_argument(
        "--lab-root",
        default=os.path.abspath(os.path.join(os.path.dirname(__file__), "..")),
        help="Path to Air2Shell lab directory",
    )
    args = parser.parse_args()

    if curses is None:
        print("Error: Python curses module is not available on this platform.", file=sys.stderr)
        return 2
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("Error: Air2Shell Live TUI requires an interactive TTY.", file=sys.stderr)
        return 2

    def _wrapped(stdscr: Any) -> int:
        app = Air2ShellTUI(stdscr, args.broker, args.lab_root)
        return app.run()

    try:
        return curses.wrapper(_wrapped)
    except KeyboardInterrupt:
        return EXIT_DETACH


if __name__ == "__main__":
    sys.exit(main())
