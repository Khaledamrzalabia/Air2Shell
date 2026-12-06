"""
dependencies.py - System Integration & Environment Readiness Checker.
Discovers installed tools, versions, root privileges, and validates module prerequisites
without mutating system packages unexpectedly.
"""

import os
import sys
import shutil
import platform
import subprocess
from typing import Dict, List, Any, Tuple


TOOLS_CATALOG: List[Dict[str, Any]] = [
    {"cmd": "iw", "pkg": "iw", "version_args": ["--version"], "required_by": ["wifi_select", "wifi_stream", "lab_demo", "frame_runner"]},
    {"cmd": "ip", "pkg": "iproute2", "version_args": ["-V"], "required_by": ["wifi_select", "evil_twin", "dns_service", "arp_spoof"]},
    {"cmd": "aircrack-ng", "pkg": "aircrack-ng", "version_args": ["--help"], "required_by": ["wifi_select", "lab_demo"]},
    {"cmd": "airodump-ng", "pkg": "aircrack-ng", "version_args": ["--help"], "required_by": ["wifi_select"]},
    {"cmd": "aireplay-ng", "pkg": "aircrack-ng", "version_args": ["--help"], "required_by": ["lab_demo"]},
    {"cmd": "hostapd", "pkg": "hostapd", "version_args": ["-v"], "required_by": ["evil_twin", "lab_demo"]},
    {"cmd": "dnsmasq", "pkg": "dnsmasq", "version_args": ["--version"], "required_by": ["evil_twin", "dns_service"]},
    {"cmd": "iptables", "pkg": "iptables", "version_args": ["--version"], "required_by": ["net_forward"]},
    {"cmd": "arpspoof", "pkg": "dsniff", "version_args": [], "required_by": ["arp_spoof"]},
    {"cmd": "tcpdump", "pkg": "tcpdump", "version_args": ["--version"], "required_by": ["mitm_stream", "dns_stream"]},
    {"cmd": "tshark", "pkg": "tshark", "version_args": ["--version"], "required_by": ["dsp_stream", "frame_runner", "dns_stream"]},
    {"cmd": "jq", "pkg": "jq", "version_args": ["--version"], "required_by": ["wifi_stream", "mitm_stream", "evil_twin", "dns_service", "dns_stream", "arp_spoof", "device_stream"]},
    {"cmd": "adb", "pkg": "adb", "version_args": ["version"], "required_by": ["device_stream", "device_link"]},
    {"cmd": "scrcpy", "pkg": "scrcpy", "version_args": ["--version"], "required_by": ["device_link"]},
    {"cmd": "nmcli", "pkg": "network-manager", "version_args": ["--version"], "required_by": []},
    {"cmd": "python3", "pkg": "python3", "version_args": ["--version"], "required_by": ["broker", "dsp_stream"]},
]

MODULE_REQUIRED_TOOLS: Dict[str, List[str]] = {
    "wifi_stream": ["iw", "jq"],
    "dsp_stream": ["tshark", "python3"],
    "frame_runner": ["iw", "tshark", "python3"],
    "lab_demo": ["iw", "hostapd", "dnsmasq", "jq"],
    "evil_twin": ["ip", "hostapd", "dnsmasq", "jq"],
    "mitm_stream": ["tcpdump", "ip", "jq"],
    "net_forward": ["iptables", "ip"],
    "dns_service": ["dnsmasq", "ip", "jq"],
    "dns_stream": ["jq"],  # uses tshark or tcpdump
    "arp_spoof": ["ip", "jq"],  # arpspoof optional for passive mode, required for active
    "device_stream": ["adb", "jq"],
    "device_link": ["adb", "scrcpy"],
}


def _probe_version(cmd_path: str, version_args: List[str]) -> str:
    if not version_args:
        return "installed (no --version flag)"
    try:
        proc = subprocess.run(
            [cmd_path] + version_args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=2,
            check=False,
        )
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if line:
                return line[:120]
        return "installed"
    except Exception:
        return "installed"


class DependencyChecker:
    def __init__(self):
        self._cache: Dict[str, Any] = {}

    def check_all(self, probe_versions: bool = True) -> Dict[str, Any]:
        is_posix = os.name == "posix"
        is_root = (os.geteuid() == 0) if hasattr(os, "geteuid") else False
        pty_supported = False
        if is_posix:
            try:
                import pty  # noqa: F401
                pty_supported = True
            except ImportError:
                pty_supported = False

        tools_report: List[Dict[str, Any]] = []
        missing_packages = set()

        for entry in TOOLS_CATALOG:
            cmd = entry["cmd"]
            path = shutil.which(cmd)
            installed = path is not None
            version = _probe_version(path, entry["version_args"]) if (installed and probe_versions) else ("installed" if installed else "missing")
            if not installed:
                missing_packages.add(entry["pkg"])
            tools_report.append({
                "command": cmd,
                "package": entry["pkg"],
                "installed": installed,
                "path": path,
                "version": version,
                "required_by": entry["required_by"],
            })

        report = {
            "os": platform.system(),
            "release": platform.release(),
            "python_version": sys.version.split()[0],
            "is_posix": is_posix,
            "is_root": is_root,
            "pty_supported": pty_supported,
            "tools": tools_report,
            "missing_packages": sorted(missing_packages),
            "ready": is_posix and is_root and len(missing_packages) == 0,
        }
        self._cache = report
        return report

    def validate_module(self, module_id: str) -> Tuple[bool, List[str], List[str]]:
        """
        Validate whether a specific module's required binaries and OS privileges are met.
        Returns (ok, missing_commands, missing_packages).
        """
        req_cmds = MODULE_REQUIRED_TOOLS.get(module_id, [])
        missing_cmds: List[str] = []
        missing_pkgs = set()

        pkg_map = {t["cmd"]: t["pkg"] for t in TOOLS_CATALOG}
        for cmd in req_cmds:
            if shutil.which(cmd) is None:
                missing_cmds.append(cmd)
                missing_pkgs.add(pkg_map.get(cmd, cmd))

        # Special case: dns_stream needs either tshark or tcpdump
        if module_id == "dns_stream":
            if shutil.which("tshark") is None and shutil.which("tcpdump") is None:
                missing_cmds.append("tshark|tcpdump")
                missing_pkgs.add("tshark")

        return len(missing_cmds) == 0, missing_cmds, sorted(missing_pkgs)
