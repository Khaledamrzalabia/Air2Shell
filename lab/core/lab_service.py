"""
lab_service.py - Application / Business Logic Layer for Air2Shell.
Handles interface discovery, Wi-Fi scanning, target locking, and module orchestration.
"""

import os
import re
import shutil
import subprocess
from typing import Dict, List, Any, Optional

from .config_store import ConfigStore
from .error_log import ErrorManager
from .dependencies import DependencyChecker
from .process_manager import ProcessManager


class LabService:
    def __init__(
        self,
        lab_root: str,
        config_store: ConfigStore,
        error_manager: ErrorManager,
        dep_checker: DependencyChecker,
        process_manager: ProcessManager,
    ):
        self.lab_root = os.path.abspath(lab_root)
        self.config_store = config_store
        self.error_manager = error_manager
        self.dep_checker = dep_checker
        self.process_manager = process_manager

    def list_interfaces(self) -> List[Dict[str, Any]]:
        interfaces: Dict[str, Dict[str, Any]] = {}
        net_dir = "/sys/class/net"
        if os.path.isdir(net_dir):
            for name in sorted(os.listdir(net_dir)):
                if name == "lo":
                    continue
                base = os.path.join(net_dir, name)
                is_wifi = os.path.isdir(os.path.join(base, "wireless")) or os.path.isdir(os.path.join(base, "phy80211"))
                state = "unknown"
                try:
                    with open(os.path.join(base, "operstate"), "r") as f:
                        state = f.read().strip()
                except Exception:
                    pass
                interfaces[name] = {
                    "name": name,
                    "type": "wireless" if is_wifi else "ethernet",
                    "state": state,
                    "mode": "unknown",
                }

        if shutil.which("iw"):
            try:
                out = subprocess.check_output(["iw", "dev"], stderr=subprocess.DEVNULL, text=True, timeout=3)
                cur_if = None
                for line in out.splitlines():
                    line = line.strip()
                    if line.startswith("Interface "):
                        cur_if = line.split()[1]
                        if cur_if not in interfaces:
                            interfaces[cur_if] = {"name": cur_if, "type": "wireless", "state": "unknown", "mode": "unknown"}
                    elif cur_if and line.startswith("type "):
                        interfaces[cur_if]["mode"] = line.split()[1]
            except Exception:
                pass

        return list(interfaces.values())

    def get_live_wireless_adapter(self) -> Optional[Dict[str, str]]:
        """Discover the real currently-attached wireless adapter from the kernel."""
        ifaces = self.list_interfaces()
        wifi_ifaces = [i for i in ifaces if i.get("type") == "wireless"]
        if not wifi_ifaces:
            return None
        # Prefer primary non-virtual adapter (e.g. wlan0/wlan1) over mon0
        for i in wifi_ifaces:
            if not i["name"].startswith("mon"):
                return i
        return wifi_ifaces[0]

    def scan_networks(self) -> Dict[str, Any]:
        cfg = self.config_store.read_config()
        live_wifi = self.get_live_wireless_adapter()
        if os.name == "posix" and not live_wifi:
            return {"networks": [], "count": 0, "error": "No wireless adapter connected."}

        mon_iface = (live_wifi["name"] if live_wifi else None) or cfg.get("MON_IFACE") or cfg.get("LAB_IFACE") or ""
        networks: List[Dict[str, str]] = []

        if mon_iface and shutil.which("ip"):
            subprocess.run(["ip", "link", "set", mon_iface, "up"], stderr=subprocess.DEVNULL, check=False)

        # Method 1: nmcli (only if not in monitor mode)
        iface_mode = live_wifi.get("mode", "unknown") if live_wifi else "unknown"
        if iface_mode != "monitor" and shutil.which("nmcli"):
            try:
                out = subprocess.check_output(
                    ["nmcli", "-t", "-f", "BSSID,SSID,CHAN,SIGNAL,SECURITY", "dev", "wifi", "list", "--rescan", "yes"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=8,
                )
                for line in out.splitlines():
                    # nmcli escapes colons in BSSID as \:
                    parts = re.split(r"(?<!\\):", line.strip())
                    if len(parts) >= 5:
                        bssid = parts[0].replace("\\:", ":")
                        ssid = parts[1] or "<Hidden>"
                        chan = parts[2] or "N/A"
                        sig = parts[3] or "N/A"
                        sec = parts[4] or ""
                        networks.append({
                            "ssid": ssid,
                            "bssid": bssid,
                            "channel": chan,
                            "signal": sig,
                            "security": sec,
                        })
            except Exception:
                pass

        # Method 2: iw dev scan (works when interface is in managed mode)
        iface_mode = "unknown"
        if mon_iface and shutil.which("iw"):
            try:
                info_out = subprocess.check_output(["iw", "dev", mon_iface, "info"], stderr=subprocess.DEVNULL, text=True, timeout=2)
                for l in info_out.splitlines():
                    if l.strip().startswith("type "):
                        iface_mode = l.strip().split()[1]
                        break
            except Exception:
                pass

        if not networks and mon_iface and iface_mode == "managed" and shutil.which("iw"):
            try:
                out = subprocess.check_output(
                    ["iw", "dev", mon_iface, "scan"],
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=8,
                )
                cur: Dict[str, str] = {}
                for line in out.splitlines():
                    s = line.strip()
                    if s.startswith("BSS "):
                        if cur.get("bssid"):
                            networks.append(cur)
                        m = re.search(r"BSS\s+([0-9a-fA-F:]{17})", s)
                        cur = {"bssid": m.group(1) if m else "", "ssid": "<Hidden>", "channel": "N/A", "signal": "N/A", "security": ""}
                    elif s.startswith("SSID:"):
                        cur["ssid"] = s.split(":", 1)[1].strip() or "<Hidden>"
                    elif "primary channel:" in s:
                        cur["channel"] = s.split(":", 1)[1].strip()
                    elif s.startswith("signal:"):
                        cur["signal"] = s.split(":", 1)[1].strip()
                if cur.get("bssid"):
                    networks.append(cur)
            except Exception as e:
                self.error_manager.record(
                    module="wifi_scan",
                    function="LabService.scan_networks",
                    reason=f"iw scan failed on '{mon_iface}': {e}",
                    command=f"iw dev {mon_iface} scan",
                    retryable=True,
                )

        # Method 3: thread-safe airodump-ng sweep when in monitor mode (2.4GHz + 5GHz)
        if not networks and mon_iface and iface_mode == "monitor" and shutil.which("airodump-ng"):
            import tempfile, shutil as _shutil
            scan_dir = tempfile.mkdtemp(prefix="a2s_scan_")
            tmp_prefix = os.path.join(scan_dir, "scan")
            try:
                res = subprocess.run(
                    ["timeout", "3", "airodump-ng", "--band", "abg", "--output-format", "csv", "-w", tmp_prefix, mon_iface],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=6,
                    check=False,
                )
                if not os.path.exists(f"{tmp_prefix}-01.csv"):
                    subprocess.run(
                        ["timeout", "3", "airodump-ng", "--band", "bg", "--output-format", "csv", "-w", tmp_prefix, mon_iface],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=6,
                        check=False,
                    )
                csv_path = f"{tmp_prefix}-01.csv"
                if os.path.exists(csv_path):
                    with open(csv_path, "r", encoding="utf-8", errors="ignore") as cf:
                        for line in cf:
                            parts = line.split(",")
                            if len(parts) >= 14:
                                bssid = parts[0].strip()
                                if re.match(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$", bssid):
                                    chan = parts[3].strip() or "6"
                                    pwr = parts[8].strip() or "N/A"
                                    ssid = parts[13].strip() or "<Hidden>"
                                    if "\\x00" in ssid:
                                        ssid = "<Hidden>"
                                    networks.append({
                                        "ssid": ssid,
                                        "bssid": bssid,
                                        "channel": chan,
                                        "signal": f"{pwr} dBm",
                                        "security": parts[5].strip(),
                                    })
            except Exception as e:
                self.error_manager.record(
                    module="wifi_scan",
                    function="LabService.scan_networks",
                    reason=f"airodump-ng scan failed on '{mon_iface}': {e}",
                    command=f"airodump-ng {mon_iface}",
                    retryable=True,
                )
            finally:
                _shutil.rmtree(scan_dir, ignore_errors=True)

        # Deduplicate by BSSID
        seen = set()
        unique_nets = []
        for net in networks:
            b = net.get("bssid")
            if b and b not in seen:
                seen.add(b)
                unique_nets.append(net)

        # Auto-update TARGET_CHANNEL in config.env if locked target is seen in scan
        tgt_bssid = (cfg.get("TARGET_BSSID") or "").lower()
        tgt_ssid = cfg.get("TARGET_SSID") or ""
        for net in unique_nets:
            nb = (net.get("bssid") or "").lower()
            ns = net.get("ssid") or ""
            nch = str(net.get("channel") or "").strip()
            if nch.isdigit() and ((tgt_bssid and nb == tgt_bssid) or (tgt_ssid and ns == tgt_ssid)):
                if cfg.get("TARGET_CHANNEL") != nch:
                    self.config_store.update_config({"TARGET_CHANNEL": nch})
                break

        return {"networks": unique_nets, "count": len(unique_nets)}

    def select_target(self, ssid: Optional[str] = None, bssid: Optional[str] = None, channel: Optional[str] = None, iface: Optional[str] = None) -> Dict[str, str]:
        updates: Dict[str, Any] = {}
        if ssid:
            updates["TARGET_SSID"] = ssid
        if bssid:
            updates["TARGET_BSSID"] = bssid
        if channel:
            ch_str = str(channel).strip()
            updates["TARGET_CHANNEL"] = ch_str if ch_str.isdigit() else "6"
        if iface:
            updates["LAB_IFACE"] = iface
            updates["MON_IFACE"] = iface
        return self.config_store.update_config(updates)
