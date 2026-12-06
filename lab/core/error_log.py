"""
error_log.py - Centralized Structured Error Handling & Logging.
Records failures with module, function, reason, command, exit_code, timestamp, and retryable flag.
"""

import os
import json
import time
import uuid
import threading
from typing import Callable, Dict, List, Any, Optional


class ErrorManager:
    def __init__(
        self,
        lab_root: str,
        broadcaster: Optional[Callable[[Dict[str, Any]], None]] = None,
        max_memory: int = 200,
    ):
        self.lab_root = os.path.abspath(lab_root)
        self.logs_dir = os.path.join(self.lab_root, "outputs", "logs")
        self.error_file = os.path.join(self.logs_dir, "errors.jsonl")
        self.readable_log_file = os.path.join(self.logs_dir, "all_errors.log")
        self.broadcaster = broadcaster
        self.max_memory = max_memory
        self._lock = threading.RLock()
        self._errors: List[Dict[str, Any]] = []
        os.makedirs(self.logs_dir, exist_ok=True)
        self._load_recent()

    def _load_recent(self) -> None:
        if not os.path.exists(self.error_file):
            return
        try:
            with open(self.error_file, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()[-self.max_memory :]
            for line in lines:
                line = line.strip()
                if line:
                    try:
                        self._errors.append(json.loads(line))
                    except Exception:
                        pass
        except Exception:
            pass

    def record(
        self,
        module: str,
        function: str,
        reason: str,
        command: str = "",
        exit_code: Optional[int] = None,
        retryable: bool = True,
        details: str = "",
    ) -> Dict[str, Any]:
        """Record a structured error, persist to errors.jsonl, and broadcast via SSE."""
        entry: Dict[str, Any] = {
            "id": str(uuid.uuid4())[:8],
            "module": module,
            "event": "error_recorded",
            "function": function,
            "reason": reason,
            "command": command,
            "exit_code": exit_code,
            "retryable": bool(retryable),
            "details": details,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        with self._lock:
            self._errors.append(entry)
            if len(self._errors) > self.max_memory:
                self._errors = self._errors[-self.max_memory :]
            try:
                with open(self.error_file, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                with open(self.readable_log_file, "a", encoding="utf-8") as rf:
                    rf.write(
                        f"[{entry['timestamp']}] [MODULE:{module}] [FN:{function}] "
                        f"[EXIT:{exit_code}] [RETRY:{entry['retryable']}] {reason}\n"
                    )
                    if command:
                        rf.write(f"    CMD: {command}\n")
                    if details:
                        for dline in details.splitlines():
                            rf.write(f"    LOG: {dline}\n")
                    rf.write("-" * 72 + "\n")
            except Exception:
                pass

        if self.broadcaster:
            try:
                self.broadcaster(entry)
            except Exception:
                pass
        return entry

    def list_errors(self, module: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            items = self._errors
            if module:
                items = [e for e in items if e.get("module") == module]
            return list(reversed(items[-limit:]))

    def clear(self) -> None:
        with self._lock:
            self._errors.clear()
            try:
                if os.path.exists(self.error_file):
                    with open(self.error_file, "w", encoding="utf-8") as f:
                        f.write("")
                if os.path.exists(self.readable_log_file):
                    with open(self.readable_log_file, "w", encoding="utf-8") as rf:
                        rf.write("")
            except Exception:
                pass
