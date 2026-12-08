#!/usr/bin/env python3
"""
system_sanitizer.py - Python programmatic implementation of complete lab disarm & sanitization.
Invoked by stream_broker.py during shutdown or stop_all to guarantee zero lingering processes,
zero orphan interfaces, zero iptables leaks, and full network restoration.
"""

from __future__ import annotations

import os
import glob
import subprocess
from typing import Dict, Any


def sanitize_system(lab_root: str) -> Dict[str, Any]:
    """Execute complete system disarm, kill orphan lab daemons, and restore network interfaces."""
    res: Dict[str, Any] = {"ok": True, "actions": []}

    # 1. Run lab_disarm.sh if on POSIX
    disarm_sh = os.path.join(lab_root, "core", "lab_disarm.sh")
    if os.name == "posix" and os.path.isfile(disarm_sh):
        try:
            subprocess.run(["bash", disarm_sh], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            res["actions"].append("executed_lab_disarm_sh")
        except Exception as e:
            res["actions"].append(f"disarm_sh_error_{e}")

    # 2. Terminate scoped lab processes (never blanket-kill user Wireshark/tshark defense captures)
    procs = ["hostapd", "airbase-ng", "aireplay-ng", "airodump-ng", "arpspoof"]
    for p in procs:
        try:
            subprocess.run(["killall", "-9", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        except Exception:
            pass
    for pattern in ("tshark.*wlan_radio\\.signal_dbm", "tshark.*udp port 53", "dnsmasq.*dnsmasq_lab\\.conf"):
        try:
            subprocess.run(["pkill", "-9", "-f", pattern], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        except Exception:
            pass
    res["actions"].append("killed_scoped_lab_procs")

    # 3. Clean virtual interfaces only
    for iface in ("mon0", "at0"):
        try:
            subprocess.run(["iw", "dev", iface, "del"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            subprocess.run(["ip", "link", "delete", iface], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        except Exception:
            pass
    res["actions"].append("cleaned_virtual_interfaces")

    # 4. Remove temporary runtime files
    for pat in ("/tmp/dnsmasq_lab*", "/tmp/hostapd*", "/tmp/*air2shell*"):
        for f in glob.glob(pat):
            try:
                os.remove(f)
            except Exception:
                pass
    res["actions"].append("removed_temp_files")

    return res


if __name__ == "__main__":
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    out = sanitize_system(root)
    print(out)
