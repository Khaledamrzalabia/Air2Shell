"""
process_manager.py - Centralized Lifecycle & Process Manager for Air2Shell.
Single source of truth for all background lab services, detached from terminal SIGHUP,
with crash detection, stdout/stderr log capture, and SSE state broadcasting.
"""

import os
import sys
import time
import signal
import threading
import subprocess
from typing import Callable, Dict, List, Any, Optional

from .config_store import ConfigStore
from .error_log import ErrorManager
from .dependencies import DependencyChecker


ALLOWED_ENV_OVERRIDES = frozenset({
    "LAB_IFACE", "MON_IFACE", "WAN_IFACE", "AP_IFACE",
    "TARGET_SSID", "TARGET_BSSID", "TARGET_CHANNEL",
    "TARGET_CLIENT", "TARGET_CLIENT_IP", "GATEWAY_IP",
    "DNS_TARGET_DOMAIN", "DNS_LOCAL_IP", "DNS_CAPTIVE_ALL",
})

def _is_pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


class ManagedProcess:
    def __init__(self, module_id: str, spec: Dict[str, Any]):
        self.module_id = module_id
        self.spec = spec
        self.proc: Optional[subprocess.Popen] = None
        self.pid: Optional[int] = None
        self.status: str = "stopped"  # stopped | starting | running | crashed
        self.started_at: Optional[float] = None
        self.stopped_at: Optional[float] = None
        self.exit_code: Optional[int] = None
        self.last_error: Optional[str] = None
        self.command_str: str = ""
        self.log_handle = None
        # Physical wireless interface this module drives while running (set at start
        # from its radio_role); used by the single-radio conflict resolver. None when
        # the module touches no radio.
        self.radio_iface: Optional[str] = None


class ProcessManager:
    def __init__(
        self,
        lab_root: str,
        config_store: ConfigStore,
        error_manager: ErrorManager,
        dep_checker: DependencyChecker,
        broadcaster: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.lab_root = os.path.abspath(lab_root)
        self.config_store = config_store
        self.error_manager = error_manager
        self.dep_checker = dep_checker
        self.broadcaster = broadcaster
        self.logs_dir = os.path.join(self.lab_root, "outputs", "logs")
        os.makedirs(self.logs_dir, exist_ok=True)

        self._lock = threading.RLock()
        self._running = True
        self._user_stopped_dsp = False
        # Auto-resume-on-replug: remember what was running when the radio was yanked so
        # we can bring the exact same modules back the moment the adapter re-enumerates
        # (works on a single card, not only the dual-radio dsp auto-heal below).
        self._last_running_snapshot: List[str] = []
        self._resume_on_replug: List[str] = []
        self._registry: Dict[str, ManagedProcess] = {}
        self._init_registry()
        self._reconcile_saved_state()

        self._watchdog = threading.Thread(target=self._watchdog_loop, daemon=True, name="process-watchdog")
        self._watchdog.start()

    def _init_registry(self) -> None:
        specs: Dict[str, Dict[str, Any]] = {
            "lab_demo": {
                "name": "Wi-Fi / Evil Twin Lab",
                "category": "wifi",
                "script": os.path.join(self.lab_root, "01-wifi-lab", "run_lab_demo.sh"),
                "runner": "bash",
                "requires_root": True,
                "radio_role": "ap",
                "description": "Deauth + Evil Twin AP + DHCP Awareness",
            },
            "wifi_stream": {
                "name": "Wi-Fi Telemetry Stream",
                "category": "wifi",
                "script": os.path.join(self.lab_root, "01-wifi-lab", "wifi_stream.sh"),
                "runner": "bash",
                "requires_root": True,
                "radio_role": "managed",
                "description": "Real-time nl80211 & interface telemetry",
            },
            "dsp_stream": {
                "name": "DSP 2.4GHz Air Stream",
                "category": "wifi",
                "script": os.path.join(self.lab_root, "01-wifi-lab", "dsp_air_stream.py"),
                "runner": sys.executable,
                "requires_root": True,
                "radio_role": "monitor",
                "description": "802.11 radiotap airborne frame analyzer",
            },
            "frame_runner": {
                "name": "Lab Frame Runner",
                "category": "wifi",
                "script": os.path.join(self.lab_root, "01-wifi-lab", "lab_frame_runner.sh"),
                "runner": "bash",
                "requires_root": True,
                "radio_role": "monitor",
                "description": "Automated 802.11 monitor & DSP runner",
            },
            "evil_twin": {
                "name": "Evil Twin AP + DHCP",
                "category": "mitm",
                "script": os.path.join(self.lab_root, "02-evil-twin-mitm", "evil_twin_dhcp.sh"),
                "runner": "bash",
                "requires_root": True,
                "radio_role": "ap",
                "description": "Open awareness AP with DHCP lease telemetry",
            },
            "mitm_stream": {
                "name": "MITM Traffic Stream",
                "category": "mitm",
                "script": os.path.join(self.lab_root, "02-evil-twin-mitm", "mitm_stream.sh"),
                "runner": "bash",
                "requires_root": True,
                "description": "Live tcpdump & ARP neighbor telemetry",
            },
            "net_forward": {
                "name": "IP Forwarding & NAT",
                "category": "mitm",
                "script": os.path.join(self.lab_root, "02-evil-twin-mitm", "net_forward_setup.sh"),
                "runner": "bash",
                "requires_root": True,
                "description": "Scoped iptables forwarding & NAT",
            },
            "dns_service": {
                "name": "DNS Spoofer Service",
                "category": "dns",
                "script": os.path.join(self.lab_root, "03-dns-lab", "dns_lab_setup.sh"),
                "runner": "bash",
                "requires_root": True,
                "description": "Scoped dnsmasq override & query logger",
            },
            "dns_stream": {
                "name": "DNS Packet Sniffer",
                "category": "dns",
                "script": os.path.join(self.lab_root, "03-dns-lab", "dns_stream.sh"),
                "runner": "bash",
                "requires_root": True,
                "description": "Port 53 live DNS packet extractor",
            },
            "arp_spoof": {
                "name": "ARP Spoofing Lab",
                "category": "arp",
                "script": os.path.join(self.lab_root, "05-arp-spoof-lab", "arp_spoof_setup.sh"),
                "runner": "bash",
                "requires_root": True,
                "description": "ARP neighbor telemetry & scoped arpspoof",
            },
            "device_stream": {
                "name": "ADB Device Stream",
                "category": "device",
                "script": os.path.join(self.lab_root, "04-device-view", "device_stream.sh"),
                "runner": "bash",
                "requires_root": False,
                "description": "Live Android test device & Wi-Fi link state",
            },
            "device_link": {
                "name": "ADB Screen Mirror",
                "category": "device",
                "script": os.path.join(self.lab_root, "04-device-view", "device_link.sh"),
                "runner": "bash",
                "requires_root": False,
                "description": "scrcpy Android test device screen link",
            },
        }
        for mod_id, spec in specs.items():
            self._registry[mod_id] = ManagedProcess(mod_id, spec)

    def _reconcile_saved_state(self) -> None:
        state = self.config_store.read_state()
        saved_procs = state.get("processes", {})
        changed = False
        for mod_id, info in saved_procs.items():
            if mod_id not in self._registry:
                continue
            pid = info.get("pid")
            if pid and _is_pid_alive(int(pid)):
                mp = self._registry[mod_id]
                mp.pid = int(pid)
                mp.status = "running"
                mp.started_at = info.get("started_at")
                mp.command_str = info.get("command", "")
            elif info.get("status") == "running":
                changed = True
        if changed:
            self._persist_state()

    def _persist_state(self) -> None:
        procs_state = {}
        for mod_id, mp in self._registry.items():
            procs_state[mod_id] = {
                "pid": mp.pid,
                "status": mp.status,
                "started_at": mp.started_at,
                "stopped_at": mp.stopped_at,
                "exit_code": mp.exit_code,
                "last_error": mp.last_error,
                "command": mp.command_str,
            }
        self.config_store.write_state({"processes": procs_state})

    def _broadcast_status(self, mp: ManagedProcess) -> None:
        if not self.broadcaster:
            return
        try:
            self.broadcaster({
                "module": "system",
                "event": "module_status",
                "module_id": mp.module_id,
                "status": mp.status,
                "pid": mp.pid,
                "exit_code": mp.exit_code,
                "last_error": mp.last_error,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
        except Exception:
            pass

    def _read_log_tail(self, module_id: str, lines: int = 15, max_bytes: int = 65536) -> str:
        log_path = os.path.join(self.logs_dir, f"{module_id}.log")
        if not os.path.exists(log_path):
            return ""
        try:
            with open(log_path, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - max_bytes), os.SEEK_SET)
                chunk = f.read().decode("utf-8", errors="ignore")
            return "\n".join(chunk.splitlines()[-lines:]).strip()
        except Exception:
            return ""

    def _watchdog_loop(self) -> None:
        hw_tick = 0
        last_hw_state = None
        while self._running:
            time.sleep(0.5)
            hw_tick += 1
            with self._lock:
                changed = False
                for mod_id, mp in self._registry.items():
                    if mp.status != "running":
                        continue
                    rc = None
                    alive = False
                    if mp.proc is not None:
                        rc = mp.proc.poll()
                        alive = rc is None
                    elif mp.pid is not None:
                        alive = _is_pid_alive(mp.pid)
                        if not alive:
                            rc = -1

                    if not alive:
                        mp.stopped_at = time.time()
                        mp.exit_code = rc
                        if mp.log_handle:
                            try:
                                mp.log_handle.close()
                            except Exception:
                                pass
                            mp.log_handle = None

                        tail = self._read_log_tail(mod_id, 12)
                        if rc is not None and rc != 0:
                            mp.status = "crashed"
                            mp.last_error = tail.splitlines()[-1] if tail else f"Exited unexpectedly with code {rc}"
                            self.error_manager.record(
                                module=mod_id,
                                function="process_watchdog",
                                reason=mp.last_error,
                                command=mp.command_str,
                                exit_code=rc,
                                retryable=True,
                                details=tail,
                            )
                        else:
                            mp.status = "stopped"
                        mp.pid = None
                        mp.proc = None
                        changed = True
                        self._broadcast_status(mp)
                if changed:
                    self._persist_state()

            # Hardware Radio Supervisor (every 2 seconds on POSIX root)
            if hw_tick % 4 == 0 and os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0:
                wifi_if = None
                net_dir = "/sys/class/net"
                if os.path.isdir(net_dir):
                    for n in sorted(os.listdir(net_dir)):
                        if os.path.exists(os.path.join(net_dir, n, "wireless")) or os.path.exists(os.path.join(net_dir, n, "phy80211")):
                            wifi_if = n
                            if not n.startswith("mon"):
                                break

                hw_state = (wifi_if is not None, wifi_if)
                # While the radio is present, keep a fresh snapshot of what is running so
                # we know exactly what to bring back if the adapter is suddenly yanked.
                if wifi_if is not None:
                    with self._lock:
                        self._last_running_snapshot = [
                            mid for mid, mp in self._registry.items() if mp.status == "running"
                        ]
                if hw_state != last_hw_state:
                    was_connected = last_hw_state is not None and last_hw_state[0]
                    now_connected = wifi_if is not None
                    if was_connected and not now_connected:
                        # Adapter just dropped: remember what to auto-resume on replug.
                        self._resume_on_replug = list(self._last_running_snapshot)
                    if last_hw_state is not None and not was_connected and now_connected:
                        # Freshly replugged: allow dsp auto-heal AND auto-resume the exact
                        # modules that were live before the drop (single-card friendly).
                        self._user_stopped_dsp = False
                        if self._resume_on_replug:
                            to_resume = self._resume_on_replug
                            self._resume_on_replug = []
                            threading.Thread(
                                target=self._resume_modules,
                                args=(to_resume,),
                                daemon=True,
                                name="radio-resume",
                            ).start()
                    last_hw_state = hw_state
                    if self.broadcaster:
                        try:
                            self.broadcaster({
                                "module": "system",
                                "event": "hardware_status",
                                "connected": wifi_if is not None,
                                "interface": wifi_if,
                                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            })
                        except Exception:
                            pass

                # Auto-heal: only if multiple wireless interfaces exist (dual-radio), no AP attack is running, and user didn't stop dsp_stream
                wifi_count = 0
                if os.path.isdir(net_dir):
                    for n in os.listdir(net_dir):
                        if os.path.exists(os.path.join(net_dir, n, "wireless")) or os.path.exists(os.path.join(net_dir, n, "phy80211")):
                            wifi_count += 1

                if wifi_if is not None and not self._user_stopped_dsp and wifi_count >= 2:
                    with self._lock:
                        ap_busy = (
                            self._registry["lab_demo"].status == "running"
                            or self._registry["evil_twin"].status == "running"
                        )
                        dsp_mp = self._registry.get("dsp_stream")
                        if not ap_busy and dsp_mp and dsp_mp.status == "stopped":
                            self.start("dsp_stream", env_overrides={"MON_IFACE": wifi_if, "LAB_IFACE": wifi_if})

    def _resume_modules(self, module_ids: List[str]) -> None:
        """Restart the modules that were live when the radio dropped, after it returns.

        Runs in its own thread so the watchdog keeps ticking. Each module's own start
        script re-applies its radio mode (monitor/AP) and start() self-heals the (possibly
        renamed) interface, so a single-card rig comes back clean without any operator
        click. Order respects the build sequence; the radio conflict resolver keeps the
        single card from being double-claimed.
        """
        time.sleep(1.2)  # let udev/firmware bring the re-enumerated adapter up
        order = [
            "lab_demo", "evil_twin", "frame_runner", "dsp_stream", "wifi_stream",
            "net_forward", "dns_service", "arp_spoof", "mitm_stream", "device_stream",
        ]
        ordered = [m for m in order if m in module_ids]
        for mid in ordered:
            if not self._running:
                return
            try:
                mp = self._registry.get(mid)
                if mp and mp.status != "running":
                    self.start(mid)
                    time.sleep(0.6)  # let each settle before the next claims the radio
            except Exception:
                pass
        if self.broadcaster and ordered:
            try:
                self.broadcaster({
                    "module": "system",
                    "event": "radio_auto_resumed",
                    "modules": ordered,
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                })
            except Exception:
                pass

    def _radio_iface_for(self, mp: "ManagedProcess", child_env: Dict[str, str]) -> Optional[str]:
        """Physical wireless card a module occupies, derived from its radio_role.

        monitor modules capture on MON_IFACE; ap / managed modules drive LAB_IFACE.
        On the lab's single-radio rig MON_IFACE == LAB_IFACE, so every radio module
        resolves to the same card and is mutually exclusive. On a genuine two-card
        rig the monitor card and the AP card differ, so recon and the AP coexist.
        Returns None when the module touches no radio (DNS, ARP, MITM, NAT, device).
        """
        role = mp.spec.get("radio_role")
        if not role:
            return None
        if role == "monitor":
            return child_env.get("MON_IFACE") or child_env.get("LAB_IFACE") or "*"
        return child_env.get("LAB_IFACE") or child_env.get("MON_IFACE") or "*"

    def _radio_conflicts(self, module_id: str, this_iface: str) -> List[str]:
        """Running radio modules that share this module's physical card.

        "*" means the card could not be resolved; it is treated as colliding with
        any other radio module so a start is never silently allowed onto an unknown
        card. Same-card collisions are returned so the caller can stop them first.
        """
        victims: List[str] = []
        for other_id, c_mp in self._registry.items():
            if other_id == module_id or c_mp.status != "running":
                continue
            if not c_mp.spec.get("radio_role"):
                continue
            other_iface = c_mp.radio_iface
            if other_iface is None:
                continue
            if this_iface == "*" or other_iface == "*" or this_iface == other_iface:
                victims.append(other_id)
        return victims

    def start(self, module_id: str, env_overrides: Optional[Dict[str, str]] = None, extra_args: Optional[List[str]] = None) -> Dict[str, Any]:
        with self._lock:
            if module_id not in self._registry:
                err = self.error_manager.record(
                    module=module_id,
                    function="ProcessManager.start",
                    reason=f"Unknown module '{module_id}'",
                    retryable=False,
                )
                return {"ok": False, "error": err["reason"], "error_record": err}

            mp = self._registry[module_id]
            if mp.status == "running" and ((mp.proc and mp.proc.poll() is None) or (mp.pid and _is_pid_alive(mp.pid))):
                return {"ok": True, "status": "already_running", "pid": mp.pid, "module_id": module_id}

            script_path = mp.spec["script"]
            if not os.path.exists(script_path):
                err = self.error_manager.record(
                    module=module_id,
                    function="ProcessManager.start",
                    reason=f"Script file not found: {script_path}",
                    command=script_path,
                    exit_code=127,
                    retryable=False,
                )
                mp.status = "crashed"
                mp.last_error = err["reason"]
                self._persist_state()
                return {"ok": False, "error": err["reason"], "error_record": err}

            # Check root on POSIX if required
            if mp.spec.get("requires_root") and os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0:
                err = self.error_manager.record(
                    module=module_id,
                    function="ProcessManager.start",
                    reason="Root privileges (sudo) required to run this module on Linux.",
                    command=script_path,
                    exit_code=1,
                    retryable=False,
                )
                mp.last_error = err["reason"]
                return {"ok": False, "error": err["reason"], "error_record": err}

            # Pre-flight dependency validation
            deps_ok, missing_cmds, missing_pkgs = self.dep_checker.validate_module(module_id)
            if not deps_ok:
                reason = f"Missing required tools: {', '.join(missing_cmds)} (packages: {', '.join(missing_pkgs)})"
                err = self.error_manager.record(
                    module=module_id,
                    function="ProcessManager.start",
                    reason=reason,
                    command=script_path,
                    exit_code=127,
                    retryable=False,
                )
                mp.last_error = reason
                return {"ok": False, "error": reason, "missing_commands": missing_cmds, "missing_packages": missing_pkgs, "error_record": err}

            child_env = os.environ.copy()
            child_env.update(self.config_store.read_config())
            if env_overrides:
                for k, v in env_overrides.items():
                    key = str(k).strip()
                    if key in ALLOWED_ENV_OVERRIDES and v is not None:
                        child_env[key] = str(v)

            # Self-healing: resolve live wireless/network interfaces if configured ones are stale
            if os.name == "posix":
                net_dir = "/sys/class/net"
                if os.path.isdir(net_dir):
                    cfg_lab = child_env.get("LAB_IFACE", "")
                    if not cfg_lab or not os.path.exists(os.path.join(net_dir, cfg_lab)):
                        for n in sorted(os.listdir(net_dir)):
                            if n != "lo" and not n.startswith("mon") and os.path.exists(os.path.join(net_dir, n, "wireless")):
                                child_env["LAB_IFACE"] = n
                                break
                        else:
                            for n in sorted(os.listdir(net_dir)):
                                if n != "lo" and not n.startswith("mon"):
                                    child_env["LAB_IFACE"] = n
                                    break
                    cfg_mon = child_env.get("MON_IFACE", "")
                    if not cfg_mon or not os.path.exists(os.path.join(net_dir, cfg_mon)):
                        if child_env.get("LAB_IFACE") and os.path.exists(os.path.join(net_dir, child_env["LAB_IFACE"], "wireless")):
                            child_env["MON_IFACE"] = child_env["LAB_IFACE"]

                # Declarative single-radio conflict resolver. A module that drives the
                # Wi-Fi radio (radio_role monitor/ap/managed) cannot share one physical
                # card with another radio module: monitor, AP (hostapd) and managed
                # nl80211 reads each need the card in an incompatible state. Any running
                # module whose radio interface collides with this one is stopped first,
                # in BOTH directions (starting recon stops the AP, starting the AP stops
                # recon), so the operator can launch modules in any order without a clash.
                this_iface = self._radio_iface_for(mp, child_env)
                mp.radio_iface = this_iface
                if this_iface is not None:
                    for conflict_id in self._radio_conflicts(module_id, this_iface):
                        self.stop(conflict_id)
                if module_id == "dsp_stream":
                    self._user_stopped_dsp = False

            cmd = [mp.spec["runner"], script_path]
            if extra_args:
                cmd.extend(extra_args)
            mp.command_str = " ".join(cmd)

            log_path = os.path.join(self.logs_dir, f"{module_id}.log")
            try:
                log_f = open(log_path, "a", encoding="utf-8", buffering=1)
                log_f.write(f"\n=== [{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}] START: {mp.command_str} ===\n")
                log_f.flush()

                popen_kwargs: Dict[str, Any] = {
                    "env": child_env,
                    "stdout": log_f,
                    "stderr": subprocess.STDOUT,
                    "stdin": subprocess.DEVNULL,
                    "cwd": self.lab_root,
                }
                if os.name == "posix":
                    popen_kwargs["start_new_session"] = True
                elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
                    popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

                proc = subprocess.Popen(cmd, **popen_kwargs)
                mp.proc = proc
                mp.pid = proc.pid
                mp.status = "running"
                mp.started_at = time.time()
                mp.stopped_at = None
                mp.exit_code = None
                mp.last_error = None
                mp.log_handle = log_f

                self._persist_state()
                self._broadcast_status(mp)
                return {"ok": True, "status": "started", "pid": mp.pid, "module_id": module_id}

            except Exception as e:
                err = self.error_manager.record(
                    module=module_id,
                    function="ProcessManager.start",
                    reason=f"Failed to spawn process: {e}",
                    command=mp.command_str,
                    exit_code=1,
                    retryable=True,
                )
                mp.status = "crashed"
                mp.last_error = err["reason"]
                self._persist_state()
                return {"ok": False, "error": err["reason"], "error_record": err}

    def stop(self, module_id: str) -> Dict[str, Any]:
        with self._lock:
            if module_id not in self._registry:
                return {"ok": False, "error": f"Unknown module '{module_id}'"}
            if module_id == "dsp_stream":
                self._user_stopped_dsp = True

            mp = self._registry[module_id]
            pid = mp.pid or (mp.proc.pid if mp.proc else None)
            if pid and _is_pid_alive(pid):
                try:
                    if os.name == "posix" and hasattr(os, "killpg"):
                        try:
                            os.killpg(os.getpgid(pid), signal.SIGTERM)
                        except Exception:
                            os.kill(pid, signal.SIGTERM)
                    else:
                        if mp.proc:
                            mp.proc.terminate()
                        else:
                            os.kill(pid, signal.SIGTERM)

                    # Wait briefly for graceful trap cleanup
                    deadline = time.time() + 5.0
                    while time.time() < deadline and _is_pid_alive(pid):
                        if mp.proc and mp.proc.poll() is not None:
                            break
                        time.sleep(0.1)

                    if _is_pid_alive(pid):
                        if os.name == "posix" and hasattr(os, "killpg"):
                            try:
                                os.killpg(os.getpgid(pid), signal.SIGKILL)
                            except Exception:
                                os.kill(pid, signal.SIGKILL)
                        elif mp.proc:
                            mp.proc.kill()
                except Exception as e:
                    self.error_manager.record(
                        module=module_id,
                        function="ProcessManager.stop",
                        reason=f"Error terminating PID {pid}: {e}",
                        retryable=True,
                    )

            if mp.log_handle:
                try:
                    mp.log_handle.close()
                except Exception:
                    pass
                mp.log_handle = None

            mp.proc = None
            mp.pid = None
            mp.status = "stopped"
            mp.stopped_at = time.time()
            self._persist_state()
            self._broadcast_status(mp)
            return {"ok": True, "status": "stopped", "module_id": module_id}

    def restart(self, module_id: str, env_overrides: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        self.stop(module_id)
        time.sleep(0.2)
        return self.start(module_id, env_overrides=env_overrides)

    def stop_all(self) -> Dict[str, Any]:
        self._user_stopped_dsp = True
        stopped = []
        for mod_id in list(self._registry.keys()):
            mp = self._registry[mod_id]
            if mp.status == "running" or (mp.pid and _is_pid_alive(mp.pid)):
                self.stop(mod_id)
                stopped.append(mod_id)
        return {"ok": True, "stopped": stopped}

    def get_status(self, module_id: str) -> Dict[str, Any]:
        with self._lock:
            mp = self._registry.get(module_id)
            if not mp:
                return {"error": f"Unknown module '{module_id}'"}
            uptime = round(time.time() - mp.started_at, 1) if (mp.status == "running" and mp.started_at) else 0
            return {
                "module_id": mp.module_id,
                "name": mp.spec["name"],
                "category": mp.spec["category"],
                "description": mp.spec["description"],
                "status": mp.status,
                "running": mp.status == "running",
                "pid": mp.pid,
                "uptime_sec": uptime,
                "exit_code": mp.exit_code,
                "last_error": mp.last_error,
                "command": mp.command_str,
            }

    def list_statuses(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [self.get_status(mod_id) for mod_id in self._registry]

    def get_logs(self, module_id: str, tail: int = 100) -> str:
        return self._read_log_tail(module_id, lines=tail)

    def shutdown(self) -> None:
        self._running = False
        self.stop_all()
