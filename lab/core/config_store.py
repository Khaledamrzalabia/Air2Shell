"""
config_store.py - Thread-safe Data & State Management for Air2Shell.
Manages lab/config.env without duplicate keys and persists runtime state.
"""

import os
import re
import json
import threading
from contextlib import contextmanager
from typing import Dict, Any, Optional

try:
    import fcntl  # POSIX-only; enables cross-process file locking on Kali
    _HAS_FCNTL = True
except ImportError:  # Windows dev host
    _HAS_FCNTL = False

_VALID_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_UNSAFE_SHELL_CHARS = re.compile(r"[`$\r\n]")


def _unescape_env_value(val: str) -> str:
    """Reverse the escaping applied when writing double-quoted config.env values."""
    out = []
    i = 0
    n = len(val)
    while i < n:
        if val[i] == "\\" and i + 1 < n and val[i + 1] in ('"', "\\"):
            out.append(val[i + 1])
            i += 2
        else:
            out.append(val[i])
            i += 1
    return "".join(out)


def _escape_env_value(val: str) -> str:
    """Escape backslashes and double quotes for safe storage in config.env."""
    return val.replace("\\", "\\\\").replace('"', '\\"')


class ConfigStore:
    def __init__(self, lab_root: str):
        self.lab_root = os.path.abspath(lab_root)
        self.config_path = os.path.join(self.lab_root, "config.env")
        self.run_dir = os.path.join(self.lab_root, "run")
        self.state_path = os.path.join(self.run_dir, "state.json")
        self.pid_path = os.path.join(self.run_dir, "broker.pid")
        self._lock = threading.RLock()
        os.makedirs(self.run_dir, exist_ok=True)
        self._lock_path = os.path.join(self.run_dir, "config.lock")

    @contextmanager
    def _cross_process_lock(self):
        """Exclusive lock shared across processes (broker + helper scripts)."""
        if not _HAS_FCNTL:
            yield
            return
        os.makedirs(self.run_dir, exist_ok=True)
        f = open(self._lock_path, "a+", encoding="utf-8")
        try:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(f, fcntl.LOCK_UN)
            except Exception:
                pass
            f.close()

    def read_config(self) -> Dict[str, str]:
        """Read config.env as an ordered key-value dictionary (unescaped)."""
        with self._lock:
            cfg: Dict[str, str] = {}
            if not os.path.exists(self.config_path):
                return cfg
            with open(self.config_path, "r", encoding="utf-8", errors="ignore") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    key = k.strip()
                    val = v.strip()
                    if val.startswith('"') and val.endswith('"') and len(val) >= 2:
                        val = _unescape_env_value(val[1:-1])
                    elif val.startswith("'") and val.endswith("'") and len(val) >= 2:
                        val = val[1:-1]
                    if key:
                        cfg[key] = val
            return cfg

    def update_config(self, updates: Dict[str, Any]) -> Dict[str, str]:
        """Atomically update config.env with strict key/value sanitization and no double-escaping."""
        with self._lock, self._cross_process_lock():
            cfg = self.read_config()
            for k, v in updates.items():
                key = str(k).strip()
                if not _VALID_KEY_RE.match(key):
                    raise ValueError(f"Invalid config key: {key!r}")
                if v is None:
                    cfg.pop(key, None)
                else:
                    raw_val = str(v).strip()
                    if _UNSAFE_SHELL_CHARS.search(raw_val):
                        raise ValueError(f"Unsafe shell characters rejected for key {key}")
                    cfg[key] = raw_val

            tmp_path = f"{self.config_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
                for k, v in cfg.items():
                    f.write(f'{k}="{_escape_env_value(v)}"\n')
            os.replace(tmp_path, self.config_path)
            return cfg

    def read_state(self) -> Dict[str, Any]:
        """Read persistent runtime state from lab/run/state.json."""
        with self._lock:
            if not os.path.exists(self.state_path):
                return {"processes": {}}
            try:
                with open(self.state_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        data.setdefault("processes", {})
                        return data
            except Exception:
                pass
            return {"processes": {}}

    def write_state(self, state: Dict[str, Any]) -> None:
        """Atomically persist runtime state to lab/run/state.json."""
        with self._lock:
            os.makedirs(self.run_dir, exist_ok=True)
            tmp_path = f"{self.state_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
                json.dump(state, f, indent=2)
            os.replace(tmp_path, self.state_path)

    def write_broker_pid(self, pid: int, host: str, port: int) -> None:
        with self._lock:
            os.makedirs(self.run_dir, exist_ok=True)
            with open(self.pid_path, "w", encoding="utf-8", newline="\n") as f:
                json.dump({"pid": pid, "host": host, "port": port}, f)

    def read_broker_info(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if not os.path.exists(self.pid_path):
                return None
            try:
                with open(self.pid_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return None

    def clear_broker_pid(self) -> None:
        with self._lock:
            try:
                if os.path.exists(self.pid_path):
                    os.remove(self.pid_path)
            except Exception:
                pass
