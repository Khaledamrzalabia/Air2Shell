"""
pty_manager.py - Real Interactive POSIX PTY Manager for Web Terminal Integration.
Uses Python's built-in pty, termios, fcntl, and select to run real interactive shells
and CLI scripts, streaming output via SSE and receiving keystrokes via HTTP POST.
"""

import os
import time
import uuid
import struct
import signal
import threading
import subprocess
from typing import Callable, Dict, List, Any, Optional

if os.name == "posix":
    import pty
    import fcntl
    import termios
    import select
else:
    pty = None
    fcntl = None
    termios = None
    select = None


class PTYSession:
    def __init__(
        self,
        session_id: str,
        master_fd: int,
        proc: subprocess.Popen,
        command: List[str],
        broadcaster: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.session_id = session_id
        self.master_fd = master_fd
        self.proc = proc
        self.command = command
        self.broadcaster = broadcaster
        self.created_at = time.time()
        self.alive = True
        self.exit_code: Optional[int] = None
        self._buffer: List[str] = []
        self._lock = threading.Lock()
        self._fd_closed = False

        self._reader_thread = threading.Thread(
            target=self._read_loop, daemon=True, name=f"pty-{session_id}"
        )
        self._reader_thread.start()

    def _safe_close_fd(self) -> None:
        with self._lock:
            if self._fd_closed:
                return
            self._fd_closed = True
            try:
                os.close(self.master_fd)
            except OSError:
                pass

    def _append_buffer(self, text: str) -> None:
        with self._lock:
            self._buffer.append(text)
            if len(self._buffer) > 500:
                self._buffer = self._buffer[-500:]

    def get_history(self) -> str:
        with self._lock:
            return "".join(self._buffer)

    def _emit(self, event_name: str, data: str = "", exit_code: Optional[int] = None) -> None:
        if not self.broadcaster:
            return
        try:
            self.broadcaster({
                "module": "terminal",
                "event": event_name,
                "session_id": self.session_id,
                "data": data,
                "exit_code": exit_code,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
        except Exception:
            pass

    def _read_loop(self) -> None:
        while self.alive:
            try:
                r, _, _ = select.select([self.master_fd], [], [], 0.2)
                if self.master_fd in r:
                    chunk = os.read(self.master_fd, 4096)
                    if not chunk:
                        break
                    text = chunk.decode("utf-8", errors="replace")
                    self._append_buffer(text)
                    self._emit("pty_output", data=text)
                if self.proc.poll() is not None:
                    # Drain any remaining bytes
                    while True:
                        r2, _, _ = select.select([self.master_fd], [], [], 0.05)
                        if self.master_fd not in r2:
                            break
                        chunk = os.read(self.master_fd, 4096)
                        if not chunk:
                            break
                        text = chunk.decode("utf-8", errors="replace")
                        self._append_buffer(text)
                        self._emit("pty_output", data=text)
                    break
            except OSError:
                break
            except Exception:
                break

        self.alive = False
        self.exit_code = self.proc.poll()
        self._safe_close_fd()
        self._emit("pty_exit", exit_code=self.exit_code)

    def write(self, data: str) -> None:
        if not self.alive:
            raise RuntimeError("Terminal session is closed")
        os.write(self.master_fd, data.encode("utf-8", errors="ignore"))

    def resize(self, cols: int, rows: int) -> None:
        if not self.alive or fcntl is None or termios is None:
            return
        winsize = struct.pack("HHHH", max(1, rows), max(1, cols), 0, 0)
        fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, winsize)

    def close(self) -> None:
        self.alive = False
        if self.proc.poll() is None:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    self.proc.terminate()
                except Exception:
                    pass
        self._safe_close_fd()


class PTYManager:
    def __init__(self, lab_root: str, broadcaster: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.lab_root = os.path.abspath(lab_root)
        self.broadcaster = broadcaster
        self._sessions: Dict[str, PTYSession] = {}
        self._lock = threading.RLock()

    def is_supported(self) -> bool:
        return pty is not None and os.name == "posix"

    def create_session(
        self,
        command: Optional[List[str]] = None,
        cols: int = 100,
        rows: int = 28,
        env_overrides: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        if not self.is_supported():
            return {
                "ok": False,
                "error": "Real PTY sessions require a POSIX/Linux environment (Kali Linux).",
            }

        cmd = command or ["/bin/bash", "-i"]
        master_fd, slave_fd = pty.openpty()

        try:
            winsize = struct.pack("HHHH", max(1, rows), max(1, cols), 0, 0)
            fcntl.ioctl(master_fd, termios.TIOCSWINSZ, winsize)

            env = os.environ.copy()
            env.setdefault("TERM", "xterm-256color")
            if env_overrides:
                env.update(env_overrides)

            proc = subprocess.Popen(
                cmd,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=self.lab_root,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
            os.close(slave_fd)

            session_id = str(uuid.uuid4())[:8]
            session = PTYSession(session_id, master_fd, proc, cmd, self.broadcaster)
            with self._lock:
                # Prune dead sessions to prevent memory leak
                dead_ids = [sid for sid, s in self._sessions.items() if not s.alive]
                for did in dead_ids:
                    self._sessions.pop(did, None)
                self._sessions[session_id] = session

            return {
                "ok": True,
                "session_id": session_id,
                "pid": proc.pid,
                "command": " ".join(cmd),
            }
        except Exception as e:
            try:
                os.close(master_fd)
            except OSError:
                pass
            try:
                os.close(slave_fd)
            except OSError:
                pass
            return {"ok": False, "error": f"Failed to open PTY: {e}"}

    def write_input(self, session_id: str, data: str) -> Dict[str, Any]:
        with self._lock:
            sess = self._sessions.get(session_id)
        if not sess:
            return {"ok": False, "error": f"Unknown terminal session '{session_id}'"}
        try:
            sess.write(data)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def resize(self, session_id: str, cols: int, rows: int) -> Dict[str, Any]:
        with self._lock:
            sess = self._sessions.get(session_id)
        if not sess:
            return {"ok": False, "error": f"Unknown terminal session '{session_id}'"}
        try:
            sess.resize(cols, rows)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_history(self, session_id: str) -> Optional[str]:
        with self._lock:
            sess = self._sessions.get(session_id)
        return sess.get_history() if sess else None

    def close_session(self, session_id: str) -> Dict[str, Any]:
        with self._lock:
            sess = self._sessions.pop(session_id, None)
        if not sess:
            return {"ok": False, "error": f"Unknown terminal session '{session_id}'"}
        sess.close()
        return {"ok": True, "session_id": session_id}

    def list_sessions(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "session_id": sid,
                    "pid": s.proc.pid,
                    "alive": s.alive,
                    "exit_code": s.exit_code,
                    "command": " ".join(s.command),
                    "created_at": s.created_at,
                }
                for sid, s in self._sessions.items()
            ]

    def close_all(self) -> None:
        with self._lock:
            ids = list(self._sessions.keys())
        for sid in ids:
            self.close_session(sid)
