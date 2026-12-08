#!/usr/bin/env python3
"""
stream_broker.py - Unified HTTP/SSE Broker & Daemon Entrypoint for Air2Shell.
Presentation / Transport Layer delegating to core ProcessManager, PTYManager,
DependencyChecker, ErrorManager, ConfigStore, and LabService.
"""

import os
import sys
import json
import time
import signal
import argparse
import threading
import hashlib
import base64
import struct
import socket
import secrets
import random
import urllib.parse
from typing import Dict, Any
from collections import deque
from queue import Queue, Empty
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LAB_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))
if LAB_ROOT not in sys.path:
    sys.path.insert(0, LAB_ROOT)

from core.config_store import ConfigStore
from core.error_log import ErrorManager
from core.dependencies import DependencyChecker
from core.process_manager import ProcessManager, _is_pid_alive
from core.pty_manager import PTYManager
from core.lab_service import LabService
from core.kill_chain import KillChain
from core.site_cloner import clone_target_url
from core.arp_engine import get_arp_engine, ARPEngine
from core.system_sanitizer import sanitize_system

OUTPUTS_DIR = os.path.join(LAB_ROOT, "outputs")
STREAMS = {
    "wifi": os.path.join(OUTPUTS_DIR, "wifi", "wifi_events.jsonl"),
    "wifi_dsp": os.path.join(OUTPUTS_DIR, "wifi", "dsp_stream.jsonl"),
    "wifi_demo": os.path.join(OUTPUTS_DIR, "wifi", "demo_frames.jsonl"),
    "mitm": os.path.join(OUTPUTS_DIR, "mitm", "traffic_stream.jsonl"),
    "dns": os.path.join(OUTPUTS_DIR, "dns", "dns_stream.jsonl"),
    "dns_submissions": os.path.join(OUTPUTS_DIR, "dns", "dns_submissions.jsonl"),
    "device": os.path.join(OUTPUTS_DIR, "device", "device_stream.jsonl"),
    "arp": os.path.join(OUTPUTS_DIR, "arp", "arp_stream.jsonl"),
}

HTML_PATH = os.path.join(SCRIPT_DIR, "index.html")
DSP_HTML_PATH = os.path.join(LAB_ROOT, "01-wifi-lab", "dsp_panel.html")

# OS captive-portal connectivity-probe URLs. When the lab AP has no internet, phones/
# laptops hit one of these to check for a "sign-in required" network; answering them
# with the awareness page triggers the native captive-portal popup — the same trick a
# real captive portal uses, but here it only ever shows the neutral awareness page.
CAPTIVE_PROBE_PATHS = (
    "/generate_204", "/gen_204", "/ncsi.txt", "/connecttest.txt",
    "/hotspot-detect.html", "/library/test/success.html",
    "/success.txt", "/canonical.html", "/redirect", "/mobile/status.php",
)

# Neutral built-in awareness page served when no custom portal file exists. No brand
# clone, no credential fields — awareness message only, per the lab's scope.
DEFAULT_AWARENESS_HTML = """<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lab Awareness Portal</title>
<style>
 body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
  background:#0f1115;color:#e8eaed;font-family:system-ui,"Segoe UI",sans-serif;padding:24px}
 .card{max-width:560px;background:#171a21;border:1px solid #2a2e37;border-radius:12px;padding:32px}
 h1{font-size:20px;margin:0 0 12px;color:#e5566f}
 p{line-height:1.7;color:#b9bcc4;font-size:15px}
 ul{line-height:1.9;color:#b9bcc4;font-size:14px}
 .tag{display:inline-block;font-size:12px;letter-spacing:.5px;color:#4a8ad6;
  border:1px solid #2a2e37;border-radius:6px;padding:3px 9px;margin-bottom:14px}
</style></head><body><div class="card">
<div class="tag">LAB AWARENESS — SIMULATION</div>
<h1>⚠ انت متصل بشبكة غير موثوقة</h1>
<p>لو دي كانت شبكة حقيقية، كان ممكن حد يوجّهك لأي صفحة مزيفة بعد ما تتصل بها.
دي صفحة توعية داخل معمل معزول — مفيش جمع لأي بيانات.</p>
<p><strong>ازاي تحمي نفسك:</strong></p>
<ul>
<li>استخدم HTTPS دايمًا، وما تتجاوزش تحذير الشهادة أبدًا.</li>
<li>فعّل Private DNS (DoH/DoT) على جهازك.</li>
<li>اقفل الاتصال التلقائي بالشبكات المفتوحة، وامسح الشبكات المحفوظة.</li>
<li>استخدم VPN على أي شبكة عامة.</li>
</ul>
</div></body></html>"""

# Global state
SUBSCRIBERS = set()
SUBSCRIBERS_LOCK = threading.Lock()
RUNNING = True
CURRENT_LAB_MODE = "normal"
BROKER_TOKEN = secrets.token_urlsafe(24)
SIM_MODE = False
_PORTAL_PORT: int = 0


def _is_loopback(addr: str) -> bool:
    return addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def _write_broker_token(lab_root: str, token: str) -> str:
    run_dir = os.path.join(lab_root, "run")
    os.makedirs(run_dir, exist_ok=True)
    tok_path = os.path.join(run_dir, "broker.token")
    with open(tok_path, "w", encoding="utf-8") as tf:
        tf.write(token + "\n")
    try:
        os.chmod(tok_path, 0o600)
    except OSError:
        pass
    return tok_path


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return b""
        buf.extend(chunk)
    return bytes(buf)

# --- Ring Buffer for WebSocket replay ---
class RingBuffer:
    """Thread-safe ring buffer backed by a deque with fixed maxlen."""
    def __init__(self, maxlen: int):
        self._buf = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def append(self, item):
        with self._lock:
            self._buf.append(item)

    def snapshot(self):
        with self._lock:
            return list(self._buf)


RING_BUFFER = RingBuffer(500)

# WebSocket client registry
WS_CLIENTS = set()
WS_CLIENTS_LOCK = threading.Lock()

# Live Discovered AP Cache
LIVE_APS: Dict[str, Dict[str, Any]] = {}
LIVE_APS_LOCK = threading.Lock()

# Core Services (initialized in main / init_services)
CONFIG_STORE: ConfigStore = None  # type: ignore
ERROR_MANAGER: ErrorManager = None  # type: ignore
DEP_CHECKER: DependencyChecker = None  # type: ignore
PROC_MANAGER: ProcessManager = None  # type: ignore
PTY_MANAGER: PTYManager = None  # type: ignore
LAB_SERVICE: LabService = None  # type: ignore
ARP_ENGINE: ARPEngine = None  # type: ignore
KILL_CHAIN: KillChain = None  # type: ignore


# ---------------------------------------------------------------------------
# WebSocket helpers
# ---------------------------------------------------------------------------

def _ws_encode_frame(payload_str: str) -> bytes:
    """Encode a UTF-8 text string as a WebSocket frame (FIN=1, opcode=1, no mask)."""
    data = payload_str.encode("utf-8")
    length = len(data)
    # First byte: FIN=1 (0x80) | opcode=1 (text) = 0x81
    header = bytearray([0x81])
    if length <= 125:
        header.append(length)
    elif length <= 65535:
        header.append(126)
        header += struct.pack(">H", length)
    else:
        header.append(127)
        header += struct.pack(">Q", length)
    return bytes(header) + data


def broadcast_ws(payload_str: str):
    """Send a text frame to every connected WebSocket client; drop dead connections."""
    frame = _ws_encode_frame(payload_str)
    with WS_CLIENTS_LOCK:
        dead = []
        for conn in WS_CLIENTS:
            try:
                conn.sendall(frame)
            except Exception:
                dead.append(conn)
        for conn in dead:
            WS_CLIENTS.discard(conn)
            try:
                conn.close()
            except Exception:
                pass


def clean_ssid(val):
    if not val:
        return ""
    val = str(val).strip()
    if len(val) >= 4 and len(val) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in val):
        try:
            decoded = bytes.fromhex(val).decode("utf-8", errors="replace")
            if decoded and sum(32 <= ord(c) <= 126 for c in decoded) / len(decoded) > 0.7:
                val = decoded
        except Exception:
            pass
    val = "".join(c for c in val if 32 <= ord(c) <= 126)
    return val.strip()


def broadcast_event(event_dict):
    if isinstance(event_dict, dict):
        if "ssid" in event_dict and event_dict["ssid"]:
            event_dict["ssid"] = clean_ssid(event_dict["ssid"])
        if "TARGET_SSID" in event_dict and event_dict["TARGET_SSID"]:
            event_dict["TARGET_SSID"] = clean_ssid(event_dict["TARGET_SSID"])
    payload = json.dumps(event_dict, ensure_ascii=False)
    # Append to ring buffer before SSE/WS delivery
    RING_BUFFER.append(payload)
    with SUBSCRIBERS_LOCK:
        dead = []
        for q in SUBSCRIBERS:
            try:
                q.put_nowait(payload)
            except Exception:
                dead.append(q)
        for q in dead:
            SUBSCRIBERS.discard(q)
    # Broadcast to WebSocket clients
    broadcast_ws(payload)


def register_subscriber(q):
    with SUBSCRIBERS_LOCK:
        SUBSCRIBERS.add(q)


def unregister_subscriber(q):
    with SUBSCRIBERS_LOCK:
        SUBSCRIBERS.discard(q)


# ---------------------------------------------------------------------------
# WebSocket Server
# ---------------------------------------------------------------------------

class WebSocketServer:
    """
    Raw-socket WebSocket server implementing RFC 6455.
    Listens on port = HTTP port + 1.
    Each client is handled in its own daemon thread.
    On connect, replays the last 500 events from RING_BUFFER.
    """

    WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self._server_sock: socket.socket = None  # type: ignore
        self._thread: threading.Thread = None  # type: ignore

    def _do_handshake(self, conn: socket.socket) -> bool:
        """Read the HTTP upgrade request and reply with 101 Switching Protocols."""
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return False
                data += chunk
                if len(data) > 8192:
                    return False
            request = data.decode("utf-8", errors="replace")
            key = None
            for line in request.splitlines():
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
                    break
            if not key:
                return False
            accept = base64.b64encode(
                hashlib.sha1((key + self.WS_GUID).encode("utf-8")).digest()
            ).decode("utf-8")
            response = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n"
                "\r\n"
            )
            conn.sendall(response.encode("utf-8"))
            return True
        except Exception:
            return False

    def _handle_client(self, conn: socket.socket, addr):
        """Handle a single WebSocket client connection."""
        try:
            if not self._do_handshake(conn):
                return
            with WS_CLIENTS_LOCK:
                WS_CLIENTS.add(conn)
            # Replay ring buffer history
            snapshot = RING_BUFFER.snapshot()
            for payload_str in snapshot:
                try:
                    conn.sendall(_ws_encode_frame(payload_str))
                except Exception:
                    break
            # Keep connection alive — read incoming frames (ping/close) until disconnect
            conn.settimeout(60)
            while RUNNING:
                try:
                    header = _recv_exact(conn, 2)
                    if len(header) < 2:
                        break
                    opcode = header[0] & 0x0F
                    if opcode == 0x8:  # close frame
                        break
                    masked = bool(header[1] & 0x80)
                    payload_len = header[1] & 0x7F
                    if payload_len == 126:
                        ext = _recv_exact(conn, 2)
                        if len(ext) < 2:
                            break
                        payload_len = struct.unpack(">H", ext)[0]
                    elif payload_len == 127:
                        ext = _recv_exact(conn, 8)
                        if len(ext) < 8:
                            break
                        payload_len = struct.unpack(">Q", ext)[0]
                    if payload_len > 65536:
                        # Reject oversized client frames to prevent memory exhaustion DoS
                        break
                    if masked:
                        if len(_recv_exact(conn, 4)) < 4:
                            break
                    if payload_len > 0:
                        if len(_recv_exact(conn, payload_len)) < payload_len:
                            break
                except socket.timeout:
                    # Send a ping (opcode 0x89, empty payload) to keep alive
                    try:
                        conn.sendall(bytes([0x89, 0x00]))
                    except Exception:
                        break
                except Exception:
                    break
        finally:
            with WS_CLIENTS_LOCK:
                WS_CLIENTS.discard(conn)
            try:
                conn.close()
            except Exception:
                pass

    def _serve(self):
        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._server_sock.bind((self.host, self.port))
        except OSError as e:
            print(f"[WARN] WebSocketServer could not bind to {self.host}:{self.port}: {e}")
            return
        self._server_sock.listen(32)
        self._server_sock.settimeout(1.0)
        while RUNNING:
            try:
                conn, addr = self._server_sock.accept()
                t = threading.Thread(
                    target=self._handle_client,
                    args=(conn, addr),
                    daemon=True,
                    name=f"ws-client-{addr[0]}:{addr[1]}",
                )
                t.start()
            except socket.timeout:
                continue
            except Exception:
                break
        try:
            self._server_sock.close()
        except Exception:
            pass

    def start(self):
        self._thread = threading.Thread(target=self._serve, daemon=True, name="ws-server")
        self._thread.start()

    def stop(self):
        try:
            if self._server_sock:
                self._server_sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Service initialisation
# ---------------------------------------------------------------------------

def init_services(lab_root: str = LAB_ROOT) -> None:
    global CONFIG_STORE, ERROR_MANAGER, DEP_CHECKER, PROC_MANAGER, PTY_MANAGER, LAB_SERVICE, KILL_CHAIN, ARP_ENGINE
    CONFIG_STORE = ConfigStore(lab_root)
    ERROR_MANAGER = ErrorManager(lab_root, broadcaster=broadcast_event)
    DEP_CHECKER = DependencyChecker()
    PROC_MANAGER = ProcessManager(
        lab_root, CONFIG_STORE, ERROR_MANAGER, DEP_CHECKER, broadcaster=broadcast_event
    )
    PTY_MANAGER = PTYManager(lab_root, broadcaster=broadcast_event)
    LAB_SERVICE = LabService(
        lab_root, CONFIG_STORE, ERROR_MANAGER, DEP_CHECKER, PROC_MANAGER
    )
    KILL_CHAIN = KillChain(PROC_MANAGER, CONFIG_STORE, broadcaster=broadcast_event)
    ARP_ENGINE = get_arp_engine(CONFIG_STORE.read_config().get('LAB_IFACE', 'eth0'), broadcaster=broadcast_event)


def tail_file(module_name, file_path):
    """Tail a JSONL file continuously and broadcast new lines via SSE."""
    file_obj = None
    last_inode = None

    while RUNNING:
        try:
            if not os.path.exists(file_path):
                if file_obj:
                    file_obj.close()
                    file_obj = None
                    last_inode = None
                time.sleep(0.5)
                continue

            st = os.stat(file_path)
            current_inode = st.st_ino
            if file_obj is None or current_inode != last_inode:
                if file_obj:
                    file_obj.close()
                file_obj = open(file_path, "r", encoding="utf-8", errors="replace")
                file_obj.seek(0, os.SEEK_END)
                last_inode = current_inode
            elif st.st_size < file_obj.tell():
                # File was truncated; rewind cleanly
                file_obj.seek(0, os.SEEK_SET)

            line = file_obj.readline()
            if line:
                line = line.strip()
                if line:
                    try:
                        record = json.loads(line)
                        if "module" not in record:
                            record["module"] = module_name
                        # Auto-update TARGET_CHANNEL if live DSP telemetry sees the locked target
                        if module_name == "wifi_dsp" and record.get("event") == "airborne_metrics":
                            bssid = (record.get("bssid") or "").lower()
                            if bssid and bssid != "broadcast/unknown":
                                if "ssid" in record and record["ssid"]:
                                    record["ssid"] = clean_ssid(record["ssid"])
                                with LIVE_APS_LOCK:
                                    LIVE_APS[bssid] = dict(record)
                            if CONFIG_STORE:
                                ch = str(record.get("channel") or "").strip()
                                ssid = record.get("ssid") or ""
                                if ch.isdigit():
                                    cfg = CONFIG_STORE.read_config()
                                    tb = (cfg.get("TARGET_BSSID") or "").lower()
                                    ts = cfg.get("TARGET_SSID") or ""
                                    if ((tb and bssid == tb) or (ts and ssid == ts)) and cfg.get("TARGET_CHANNEL") != ch:
                                        CONFIG_STORE.update_config({"TARGET_CHANNEL": ch})
                    except json.JSONDecodeError:
                        record = {
                            "module": module_name,
                            "event": "raw_log",
                            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "raw": line,
                        }
                    broadcast_event(record)
            else:
                time.sleep(0.15)
        except Exception:
            time.sleep(1.0)

    if file_obj:
        try:
            file_obj.close()
        except Exception:
            pass


class BrokerHTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _read_json_body(self):
        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except (ValueError, TypeError):
            content_length = 0
        if content_length <= 0 or content_length > 1048576:
            return {}
        raw = self.rfile.read(content_length).decode("utf-8", errors="replace")
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except Exception:
            return {"_raw": raw}

    def _send_json(self, code: int, data, allow_cors: bool = False):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if allow_cors:
                self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_OPTIONS(self):
        path = urllib.parse.urlparse(self.path).path
        self.send_response(204)
        if path == "/api/dns/submit":
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def _require_control_auth(self, strict_loopback: bool = False) -> bool:
        client_ip = self.client_address[0] if self.client_address else ""
        token = (self.headers.get("X-Air2Shell-Token") or "").strip()
        if token and secrets.compare_digest(token, BROKER_TOKEN):
            return True
        if _is_loopback(client_ip):
            return True
        self._send_json(403, {
            "ok": False,
            "error": "Forbidden: control-plane API requires localhost or valid X-Air2Shell-Token header.",
        })
        return False

    def do_POST(self):
        global CURRENT_LAB_MODE
        path = urllib.parse.urlparse(self.path).path
        if path != "/api/dns/submit":
            if not self._require_control_auth(strict_loopback=path.startswith("/api/terminal/")):
                return

        # --- Unified Module Lifecycle API ---
        if path == "/api/modules/stop_all":
            res = PROC_MANAGER.stop_all()
            if ARP_ENGINE:
                try:
                    ARP_ENGINE.stop_poison()
                except Exception:
                    pass
            sanitize_system(LAB_ROOT)
            return self._send_json(200, res)

        if path == "/api/system/disarm":
            res = PROC_MANAGER.stop_all()
            if ARP_ENGINE:
                try:
                    ARP_ENGINE.stop_poison()
                except Exception:
                    pass
            san = sanitize_system(LAB_ROOT)
            return self._send_json(200, {"ok": True, "status": "System fully disarmed and restored", "details": san})

        if path.startswith("/api/modules/"):
            parts = [p for p in path.split("/") if p]
            # ['api', 'modules', '<id>', '<action>']
            if len(parts) == 4:
                mod_id, action = parts[2], parts[3]
                payload = self._read_json_body()
                if action == "start":
                    res = PROC_MANAGER.start(mod_id, env_overrides=payload if isinstance(payload, dict) else None)
                    return self._send_json(200 if res.get("ok") else 400, res)
                elif action == "stop":
                    res = PROC_MANAGER.stop(mod_id)
                    return self._send_json(200 if res.get("ok") else 400, res)
                elif action == "restart":
                    res = PROC_MANAGER.restart(mod_id, env_overrides=payload if isinstance(payload, dict) else None)
                    return self._send_json(200 if res.get("ok") else 400, res)

        # --- Real PTY Terminal API ---
        if path == "/api/terminal/start":
            payload = self._read_json_body()
            cmd = payload.get("command")
            if isinstance(cmd, str):
                cmd = ["/bin/bash", "-lc", cmd]
            try:
                cols = max(20, min(300, int(payload.get("cols", 100))))
                rows = max(5, min(120, int(payload.get("rows", 28))))
            except (ValueError, TypeError):
                cols, rows = 100, 28
            res = PTY_MANAGER.create_session(command=cmd, cols=cols, rows=rows)
            return self._send_json(200 if res.get("ok") else 400, res)

        if path == "/api/terminal/input":
            payload = self._read_json_body()
            sid = payload.get("session_id", "")
            data = payload.get("data", "")
            res = PTY_MANAGER.write_input(sid, data)
            return self._send_json(200 if res.get("ok") else 400, res)

        if path == "/api/terminal/resize":
            payload = self._read_json_body()
            sid = payload.get("session_id", "")
            try:
                cols = max(20, min(300, int(payload.get("cols", 100))))
                rows = max(5, min(120, int(payload.get("rows", 28))))
            except (ValueError, TypeError):
                cols, rows = 100, 28
            res = PTY_MANAGER.resize(sid, cols, rows)
            return self._send_json(200 if res.get("ok") else 400, res)

        if path == "/api/terminal/close":
            payload = self._read_json_body()
            sid = payload.get("session_id", "")
            res = PTY_MANAGER.close_session(sid)
            return self._send_json(200 if res.get("ok") else 400, res)

        # --- Config & Target Selection ---
        if path == "/api/config":
            payload = self._read_json_body()
            if "_raw" in payload:
                return self._send_json(400, {"error": "Invalid JSON payload"})
            try:
                cfg = CONFIG_STORE.update_config(payload)
                broadcast_event({
                    "module": "system",
                    "event": "config_updated",
                    "config": cfg,
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                })
                return self._send_json(200, {"ok": True, "config": cfg})
            except ValueError as ve:
                return self._send_json(400, {"ok": False, "error": str(ve)})

        if path == "/api/errors/clear":
            ERROR_MANAGER.clear()
            return self._send_json(200, {"ok": True})

        # --- Backwards-Compatible Demo / DNS / ARP / Runner Endpoints ---
        if path == "/api/demo/start":
            payload = self._read_json_body()
            ssid = payload.get("ssid") or payload.get("TARGET_SSID")
            bssid = payload.get("bssid") or payload.get("TARGET_BSSID")
            chan = payload.get("channel") or payload.get("TARGET_CHANNEL")
            if ssid or bssid or chan:
                LAB_SERVICE.select_target(ssid=ssid, bssid=bssid, channel=chan)
            res = PROC_MANAGER.start("lab_demo")
            return self._send_json(200 if res.get("ok") else 400, res)

        if path == "/api/demo/stop":
            return self._send_json(200, PROC_MANAGER.stop("lab_demo"))

        if path == "/api/dns/start":
            res = PROC_MANAGER.start("dns_service")
            return self._send_json(200 if res.get("ok") else 400, res)

        if path == "/api/dns/stop":
            return self._send_json(200, PROC_MANAGER.stop("dns_service"))

                # --- Advanced Native ARP Engine API ---
        if path == "/api/arp/scan":
            if ARP_ENGINE:
                ARP_ENGINE.set_iface(CONFIG_STORE.read_config().get("LAB_IFACE", ARP_ENGINE.iface))
                threading.Thread(target=ARP_ENGINE.active_subnet_sweep, daemon=True).start()
            return self._send_json(200, {"ok": True, "status": "Subnet ARP sweep initiated"})

        if path == "/api/arp/poison":
            payload = self._read_json_body()
            action = payload.get("action", "start")
            tgt = payload.get("target_ip", "")
            gw = payload.get("gateway_ip")
            if action == "stop":
                if ARP_ENGINE:
                    ARP_ENGINE.stop_poison()
                PROC_MANAGER.stop("arp_spoof")
                return self._send_json(200, {"ok": True, "status": "ARP poisoning stopped & cache healed"})
            if not tgt:
                return self._send_json(400, {"ok": False, "error": "target_ip is required"})
            # Single poisoner: the arpspoof (dsniff) shell module does the actual
            # poisoning and owns ip_forward via the shared refcount guard. The native
            # engine only reflects state + resolves MACs for active healing on stop —
            # it no longer runs its own raw-socket loop or writes ip_forward, so the
            # two no longer fight and forwarding is restored correctly afterwards.
            if ARP_ENGINE:
                ARP_ENGINE.set_iface(CONFIG_STORE.read_config().get("LAB_IFACE", ARP_ENGINE.iface))
                ARP_ENGINE.mark_external_poison(tgt, gw)
            PROC_MANAGER.start("arp_spoof", env_overrides={"TARGET_CLIENT_IP": tgt, "GATEWAY_IP": gw or ""})
            return self._send_json(200, {"ok": True, "status": f"ARP poisoning active on {tgt}", "target": tgt})

        if path == "/api/arp/start":
            res = PROC_MANAGER.start("arp_spoof")
            return self._send_json(200 if res.get("ok") else 400, res)

        if path == "/api/arp/stop":
            return self._send_json(200, PROC_MANAGER.stop("arp_spoof"))

        if path == "/api/runner/start":
            payload = self._read_json_body()
            overrides = {
                k: str(payload[k])
                for k in ("MON_IFACE", "TARGET_BSSID", "TARGET_CHANNEL", "TARGET_CLIENT")
                if k in payload and payload[k]
            }
            res = PROC_MANAGER.start("frame_runner", env_overrides=overrides)
            return self._send_json(200 if res.get("ok") else 400, res)

        if path == "/api/runner/stop":
            return self._send_json(200, PROC_MANAGER.stop("frame_runner"))

        if path == "/api/mode":
            payload = self._read_json_body()
            mode = str(payload.get("mode", "normal")).lower()
            if mode in ("active", "normal"):
                CURRENT_LAB_MODE = mode
            return self._send_json(200, {"status": "ok", "mode": CURRENT_LAB_MODE})

        if path == "/api/dns/submit":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
            except (ValueError, TypeError):
                content_length = 0
            body = ""
            if 0 < content_length <= 65536:
                body = self.rfile.read(content_length).decode("utf-8", errors="replace")
            submitted_data = {}
            if body:
                try:
                    submitted_data = json.loads(body)
                except Exception:
                    parsed = urllib.parse.parse_qs(body)
                    submitted_data = {k: v[0] if len(v) == 1 else v for k, v in parsed.items()}

            client_ip = self.client_address[0] if self.client_address else "unknown"
            ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            record = {
                "module": "dns",
                "event": "dns_page_submission",
                "timestamp": ts,
                "client_ip": client_ip,
                "data": submitted_data,
            }
            submissions_file = os.path.join(OUTPUTS_DIR, "dns", "dns_submissions.jsonl")
            os.makedirs(os.path.dirname(submissions_file), exist_ok=True)
            with open(submissions_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
            # Note: tail_file('dns_submissions', ...) tails and broadcasts this file automatically (avoids duplicate SSE delivery)
            accept_hdr = self.headers.get("Accept", "")
            if "text/html" in accept_hdr:
                html_resp = b'<!DOCTYPE html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="6;url=/"><title>Authenticating...</title><style>body{background:#0d1117;color:#c9d1d9;font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;}.card{background:#161b22;padding:32px;border-radius:8px;border:1px solid #30363d;text-align:center;box-shadow:0 8px 24px rgba(0,0,0,0.5);max-width:380px;}.spinner{border:3px solid rgba(255,255,255,0.1);border-top:3px solid #58a6ff;border-radius:50%;width:36px;height:36px;animation:spin 1s linear infinite;margin:0 auto 18px;}@keyframes spin{0%{transform:rotate(0deg);}100%{transform:rotate(360deg);}}h2{font-size:18px;margin:0 0 10px;color:#f0f6fc;}p{font-size:13px;color:#8b949e;margin:0;line-height:1.5;}</style></head><body><div class="card"><div class="spinner"></div><h2>Verifying Credentials</h2><p>Please wait while your network access session is established...</p></div></body></html>'
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(html_resp)))
                self.end_headers()
                self.wfile.write(html_resp)
                return
            return self._send_json(200, {"status": "received", "timestamp": ts, "client_ip": client_ip}, allow_cors=True)

        if path == "/api/dsp/mode":
            payload = self._read_json_body()
            mode = str(payload.get("mode", "PASSIVE_SCAN")).upper()
            mode_file = os.path.join(OUTPUTS_DIR, "wifi", "dsp_mode.txt")
            os.makedirs(os.path.dirname(mode_file), exist_ok=True)
            with open(mode_file, "w", encoding="utf-8") as f:
                f.write(mode + "\n")
            return self._send_json(200, {"status": "ok", "mode": mode})

        # --- Kill-Chain Campaign API ---
        if path == "/api/campaign/start":
            payload = self._read_json_body()
            bssid = str(payload.get("bssid", ""))
            ssid = str(payload.get("ssid", ""))
            channel = str(payload.get("channel", "1"))
            client = str(payload.get("client", ""))
            if not bssid or not ssid:
                return self._send_json(400, {"ok": False, "error": "bssid and ssid required"})
            return self._send_json(200, KILL_CHAIN.start_campaign(bssid, ssid, channel, client))

                # --- Dynamic Web Page Cloner API ---
        if path == "/api/dns/clone":
            payload = self._read_json_body()
            url = payload.get("url", "")
            domain = payload.get("domain")
            if not url:
                return self._send_json(400, {"ok": False, "error": "url parameter is required"})
            res = clone_target_url(url, domain, lab_root=LAB_ROOT)
            if res.get("ok"):
                broadcast_event({
                    "module": "dns",
                    "event": "portal_cloned",
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "url": res.get("url"),
                    "domain": res.get("domain"),
                    "title": res.get("title"),
                    "forms": res.get("forms_rewritten"),
                })
                if CONFIG_STORE:
                    CONFIG_STORE.update_config({"DNS_TARGET_DOMAIN": res.get("domain")})
            return self._send_json(200 if res.get("ok") else 400, res)

        if path == "/api/campaign/abort":
            return self._send_json(200, KILL_CHAIN.abort())

        self._send_json(404, {"error": f"Unknown endpoint: {path}"})

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

                # Serve Cloned Portal on /cloned or if Host header matches spoofed domain
        cloned_path = os.path.join(OUTPUTS_DIR, "dns", "cloned_portal.html")
        host_hdr = (self.headers.get("Host") or "").split(":")[0].lower()
        cfg_dom = ""
        if CONFIG_STORE:
            try:
                cfg_dom = (CONFIG_STORE.read_config().get("DNS_TARGET_DOMAIN") or "").lower()
            except Exception:
                pass

        # Full captive-portal mode: DNS_CAPTIVE_ALL resolves every domain to this host,
        # so any site the client opens should land on the awareness page. Read the flag
        # from the environment or config.env (a mode toggle, not a per-network target).
        captive_all = (os.environ.get("DNS_CAPTIVE_ALL", "") == "1")
        if not captive_all and CONFIG_STORE:
            try:
                captive_all = ((CONFIG_STORE.read_config().get("DNS_CAPTIVE_ALL") or "") == "1")
            except Exception:
                pass

        # Serve the awareness portal on: explicit portal paths; OS captive-probe URLs
        # (triggers the native "sign-in to network" popup); the spoofed domain's root;
        # and — in captive-all mode — the root of ANY host the client requests.
        serve_portal = (
            path in ("/cloned", "/portal", "/login", "/auth")
            or path in CAPTIVE_PROBE_PATHS
            or (path in ("/", "/index.html") and cfg_dom and host_hdr == cfg_dom)
            or (captive_all and path in ("/", "/index.html") and host_hdr not in ("127.0.0.1", "localhost"))
        )
        if serve_portal:
            return self._serve_awareness(cloned_path)

        if path in ("/", "/index.html"):
            return self.serve_html(HTML_PATH)
        if path in ("/dsp", "/dsp_panel.html"):
            return self.serve_html(DSP_HTML_PATH)
        # Static dashboard assets (split-out CSS/JS and the offline-bundled fonts),
        # served from the collector-ui directory with strict path-traversal protection.
        if path.endswith((".css", ".js", ".woff2", ".woff", ".ttf", ".png", ".svg", ".ico")):
            return self.serve_static(path)
        if path == "/events":
            return self.serve_sse()
        if path == "/health":
            return self._send_json(200, {
                "status": "ok",
                "pid": os.getpid(),
                "pty_supported": PTY_MANAGER.is_supported(),
                "sim_mode": SIM_MODE,
                "ws_port": _WS_PORT,
            })

        # --- Unified Module & System APIs ---
        if path == "/api/modules":
            return self._send_json(200, {"modules": PROC_MANAGER.list_statuses()})

        if path.startswith("/api/modules/") and path.endswith("/logs"):
            parts = [p for p in path.split("/") if p]
            if len(parts) == 4:
                mod_id = parts[2]
                tail_param = qs.get("tail", qs.get("lines", ["100"]))[0]
                try:
                    tail = max(1, min(1000, int(tail_param)))
                except (ValueError, TypeError):
                    tail = 100
                raw_logs = PROC_MANAGER.get_logs(mod_id, tail=tail)
                return self._send_json(200, {
                    "module_id": mod_id,
                    "logs": raw_logs,
                    "lines": raw_logs.splitlines(),
                })

        if path == "/api/system/dependencies":
            probe = qs.get("probe", ["1"])[0] != "0"
            return self._send_json(200, DEP_CHECKER.check_all(probe_versions=probe))

        if path == "/api/system/interfaces":
            return self._send_json(200, {"interfaces": LAB_SERVICE.list_interfaces()})

        if path == "/api/errors":
            mod = qs.get("module", [None])[0]
            try:
                limit = max(1, min(200, int(qs.get("limit", ["50"])[0])))
            except (ValueError, TypeError):
                limit = 50
            return self._send_json(200, {"errors": ERROR_MANAGER.list_errors(module=mod, limit=limit)})

        if path == "/api/terminal/sessions":
            return self._send_json(200, {
                "pty_supported": PTY_MANAGER.is_supported(),
                "sessions": PTY_MANAGER.list_sessions(),
            })

        if path.startswith("/api/terminal/history/"):
            sid = path.rsplit("/", 1)[-1]
            hist = PTY_MANAGER.get_history(sid)
            if hist is None:
                return self._send_json(404, {"error": "Session not found"})
            return self._send_json(200, {"session_id": sid, "history": hist})

        if path == "/api/networks/scan":
            with LIVE_APS_LOCK:
                if LIVE_APS:
                    return self._send_json(200, {
                        "networks": list(LIVE_APS.values()),
                        "count": len(LIVE_APS),
                        "source": "live_dsp"
                    })
            return self._send_json(200, LAB_SERVICE.scan_networks())

        if path == "/api/config":
            return self._send_json(200, CONFIG_STORE.read_config())

        if path == "/api/snapshot":
            events = []
            with LIVE_APS_LOCK:
                for ap_rec in LIVE_APS.values():
                    events.append(dict(ap_rec))
            for mod_name in ("wifi_dsp", "arp", "dns", "mitm", "wifi_demo"):
                fpath = STREAMS.get(mod_name)
                if fpath and os.path.exists(fpath):
                    try:
                        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                            tail_lines = f.readlines()[-30:]
                        for raw_l in tail_lines:
                            raw_l = raw_l.strip()
                            if raw_l:
                                try:
                                    rec = json.loads(raw_l)
                                    rec.setdefault("module", mod_name)
                                    events.append(rec)
                                except Exception:
                                    pass
                    except Exception:
                        pass
            return self._send_json(200, {"events": events})

        # --- Backwards-Compatible Status Endpoints ---
        if path == "/api/mode":
            return self._send_json(200, {"mode": CURRENT_LAB_MODE})
        if path == "/api/runner/status":
            return self._send_json(200, PROC_MANAGER.get_status("frame_runner"))
        if path == "/api/demo/status":
            return self._send_json(200, PROC_MANAGER.get_status("lab_demo"))
        if path == "/api/dns/status":
            return self._send_json(200, PROC_MANAGER.get_status("dns_service"))
        if path == "/api/arp/hosts":
            hosts_list = ARP_ENGINE.list_hosts() if ARP_ENGINE else []
            return self._send_json(200, {
                "hosts": hosts_list,
                "poisoning": ARP_ENGINE.poisoning if ARP_ENGINE else False,
                "target_ip": ARP_ENGINE.target_ip if ARP_ENGINE else None,
                "gateway_ip": ARP_ENGINE.gateway_ip if ARP_ENGINE else None,
                "stats": ARP_ENGINE.stats if ARP_ENGINE else {},
            })

        if path == "/api/arp/status":
            return self._send_json(200, PROC_MANAGER.get_status("arp_spoof"))

        if path == "/api/dns/submissions":
            submissions_file = os.path.join(OUTPUTS_DIR, "dns", "dns_submissions.jsonl")
            items = []
            if os.path.exists(submissions_file):
                try:
                    with open(submissions_file, "r", encoding="utf-8") as f:
                        for line in f:
                            line = line.strip()
                            if line:
                                try:
                                    items.append(json.loads(line))
                                except Exception:
                                    pass
                except Exception:
                    pass
            return self._send_json(200, {"submissions": items[-50:]})

        # --- Kill-Chain Campaign Status ---
        if path == "/api/campaign/status":
            return self._send_json(200, KILL_CHAIN.get_status())

        # --- WebSocket port discovery ---
        if path == "/api/ws_port":
            return self._send_json(200, {"ws_port": _WS_PORT, "sim_mode": SIM_MODE, "portal_port": _PORTAL_PORT})

        # --- Purple-Team Defense Verification & Academic Report Export ---
        if path == "/api/defense/verify":
            return self._send_json(200, build_defense_verification())

        if path == "/api/report/export":
            report = build_lab_report()
            body = json.dumps(report, indent=2, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="air2shell_lab_report.json"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        self._send_json(404, {"error": f"Not found: {path}"})

    STATIC_TYPES = {
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".woff2": "font/woff2",
        ".woff": "font/woff",
        ".ttf": "font/ttf",
        ".png": "image/png",
        ".svg": "image/svg+xml; charset=utf-8",
        ".ico": "image/x-icon",
    }

    def serve_static(self, url_path):
        """Serve a static asset from the collector-ui dir; reject path traversal."""
        rel = url_path.lstrip("/").split("?")[0]
        base = os.path.realpath(SCRIPT_DIR)
        target = os.path.realpath(os.path.join(base, rel))
        if not (target == base or target.startswith(base + os.sep)) or not os.path.isfile(target):
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not found.")
            return
        ext = os.path.splitext(target)[1].lower()
        ctype = self.STATIC_TYPES.get(ext, "application/octet-stream")
        try:
            with open(target, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _serve_awareness(self, cloned_path):
        """Serve the custom portal file if present, else the neutral built-in page."""
        if os.path.isfile(cloned_path):
            return self.serve_html(cloned_path)
        body = DEFAULT_AWARENESS_HTML.encode("utf-8")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def serve_html(self, file_path):
        if not os.path.exists(file_path):
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"File not found.")
            return

        with open(file_path, "rb") as f:
            content = f.read()

        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def serve_sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        client_queue = Queue(maxsize=1000)
        register_subscriber(client_queue)

        try:
            init_msg = json.dumps({
                "module": "system",
                "event": "client_connected",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "message": "Connected to unified Air2Shell telemetry & process broker",
            })
            self.wfile.write(f"data: {init_msg}\n\n".encode("utf-8"))
            self.wfile.flush()
        except Exception:
            unregister_subscriber(client_queue)
            return

        try:
            while RUNNING:
                try:
                    payload = client_queue.get(timeout=1.0)
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except Empty:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # Client closed the SSE stream (expected on page navigation / tab close).
            pass
        finally:
            unregister_subscriber(client_queue)


def daemonize_posix(log_file: str) -> None:
    """Detach from controlling terminal so closing terminal never kills the broker."""
    if os.name != "posix":
        return
    pid = os.fork()
    if pid > 0:
        sys.exit(0)
    os.setsid()
    pid2 = os.fork()
    if pid2 > 0:
        sys.exit(0)
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    sys.stdout.flush()
    sys.stderr.flush()
    with open(os.devnull, "r") as devnull:
        os.dup2(devnull.fileno(), sys.stdin.fileno())
    with open(log_file, "a") as lf:
        os.dup2(lf.fileno(), sys.stdout.fileno())
        os.dup2(lf.fileno(), sys.stderr.fileno())


# Module-level variable to hold the WS port for /api/ws_port
_WS_PORT: int = 8081




# ---------------------------------------------------------------------------
# Purple-Team Defense Verification, Academic Export & Simulation Mode
# ---------------------------------------------------------------------------

def build_defense_verification() -> Dict[str, Any]:
    """Compute live blue-team defense indicators from current telemetry and host state."""
    ssid_to_bssids: Dict[str, list] = {}
    with LIVE_APS_LOCK:
        for bssid, ap in LIVE_APS.items():
            ssid = (ap.get("ssid") or "").strip()
            if ssid and ssid != "Unknown":
                ssid_to_bssids.setdefault(ssid, []).append(bssid)
    duplicate_ssids = [
        {"ssid": ssid, "bssids": sorted(set(bssids))}
        for ssid, bssids in ssid_to_bssids.items()
        if len(set(bssids)) > 1
    ]

    mac_to_ips: Dict[str, list] = {}
    hosts = ARP_ENGINE.list_hosts() if ARP_ENGINE else []
    for h in hosts:
        mac = (h.get("mac") or "").lower()
        ip = h.get("ip") or ""
        if mac and ip:
            mac_to_ips.setdefault(mac, []).append(ip)
    arp_anomalies = [
        {"mac": mac, "ips": sorted(set(ips))}
        for mac, ips in mac_to_ips.items()
        if len(set(ips)) > 1
    ]

    ip_forward_val = "unknown"
    ipf_path = "/proc/sys/net/ipv4/ip_forward"
    if os.path.isfile(ipf_path):
        try:
            with open(ipf_path, "r", encoding="utf-8") as f:
                ip_forward_val = f.read().strip()
        except Exception:
            pass

    cfg = CONFIG_STORE.read_config() if CONFIG_STORE else {}
    return {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "sim_mode": SIM_MODE,
        "checks": {
            "duplicate_ssid_alert": len(duplicate_ssids) > 0,
            "duplicate_ssids": duplicate_ssids,
            "arp_spoof_alert": len(arp_anomalies) > 0,
            "arp_anomalies": arp_anomalies,
            "ip_forward": ip_forward_val,
            "dns_target_domain": cfg.get("DNS_TARGET_DOMAIN", "portal.lab"),
            "dns_captive_all": cfg.get("DNS_CAPTIVE_ALL", "0") == "1",
        },
        "mitigations": [
            {"layer": "802.11 Wireless", "control": "WPA3-SAE + PMF (802.11w)", "verifies": "Blocks forged Deauth/Disassoc frames & Evil Twin downgrade"},
            {"layer": "DNS / Application", "control": "DoH / DoT + DNSSEC + HTTPS/HSTS", "verifies": "Prevents local port-53 DNS override & flags mismatched TLS certs"},
            {"layer": "Layer 2 / LAN", "control": "Dynamic ARP Inspection (DAI) + arpwatch + Static ARP", "verifies": "Detects IP-to-MAC flip-flop & blocks gratuitous ARP poisoning"},
        ],
    }


def build_lab_report() -> Dict[str, Any]:
    """Generate a structured JSON evidence bundle for university lab assignments."""
    with LIVE_APS_LOCK:
        aps = list(LIVE_APS.values())
    return {
        "platform": "Air2Shell Academic Network Security Lab",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "sim_mode": SIM_MODE,
        "defense_verification": build_defense_verification(),
        "discovered_access_points": aps,
        "modules": PROC_MANAGER.list_statuses() if PROC_MANAGER else [],
        "recent_events_count": len(RING_BUFFER.snapshot()),
    }


class PortalHTTPHandler(BaseHTTPRequestHandler):
    """
    Isolated, read-only Captive / Awareness Portal listener.
    Intentionally exposes ZERO control-plane, terminal, module, or config APIs.
    """
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        cloned_path = os.path.join(OUTPUTS_DIR, "dns", "cloned_portal.html")
        if os.path.isfile(cloned_path):
            with open(cloned_path, "rb") as f:
                body = f.read()
        else:
            body = DEFAULT_AWARENESS_HTML.encode("utf-8")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


def _sim_telemetry_loop():
    """
    Synthetic educational telemetry stream (--sim mode).
    Lets students run the full SOC dashboard & defense verification on any laptop
    without root privileges or monitor-mode USB Wi-Fi hardware.
    """
    sim_aps = [
        {"bssid": "02:aa:11:22:33:01", "ssid": "Lab-Awareness-Test", "channel": 6, "rssi": -42, "security": "WPA3-PMF"},
        {"bssid": "02:aa:11:22:33:99", "ssid": "Lab-Awareness-Test", "channel": 6, "rssi": -38, "security": "OPEN (ROGUE)"},
        {"bssid": "02:bb:44:55:66:02", "ssid": "Campus-Edu-5G", "channel": 11, "rssi": -61, "security": "WPA2-Enterprise"},
        {"bssid": "02:cc:77:88:99:03", "ssid": "IoT-Sensor-Lab", "channel": 1, "rssi": -74, "security": "WPA2-PSK"},
    ]
    tick = 0
    while RUNNING:
        tick += 1
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        for ap in sim_aps:
            jitter = random.randint(-3, 3)
            fps = random.randint(12, 48)
            deauth = random.randint(8, 22) if (tick % 6 == 0 and ap["bssid"].endswith("99")) else 0
            rec = {
                "module": "wifi_dsp",
                "event": "airborne_metrics",
                "timestamp": ts,
                "interface": "sim0",
                "bssid": ap["bssid"],
                "ssid": ap["ssid"],
                "channel": ap["channel"],
                "rssi_avg": ap["rssi"] + jitter,
                "frame_rate_fps": fps,
                "data_rate_kbps": round(fps * 1.8, 1),
                "beacons": random.randint(5, 10),
                "mgt_frames": random.randint(6, 15) + deauth,
                "auth_deauth_disassoc": deauth,
                "anomaly": "DEAUTH_SURGE" if deauth > 0 else None,
                "security": ap["security"],
                "simulated": True,
            }
            with LIVE_APS_LOCK:
                LIVE_APS[ap["bssid"]] = dict(rec)
            broadcast_event(rec)

        if tick % 2 == 0:
            qname = "portal.lab" if tick % 4 == 0 else "cloudflare-dns.com"
            matched = qname == "portal.lab"
            broadcast_event({
                "module": "dns",
                "event": "dns_query",
                "timestamp": ts,
                "interface": "sim0",
                "direction": "query",
                "client_ip": "192.168.4.52",
                "qname": qname,
                "record_type": "A",
                "resolved_ip": "192.168.4.1" if matched else "1.1.1.1 (DoH Verified)",
                "target_matched": matched,
                "simulated": True,
            })

        if tick % 3 == 0:
            broadcast_event({
                "module": "arp",
                "event": "arp_neighbor_entry",
                "timestamp": ts,
                "interface": "sim0",
                "ip": "192.168.4.1",
                "mac": "02:aa:11:22:33:99" if tick % 6 == 0 else "02:aa:11:22:33:01",
                "state": "REACHABLE",
                "simulated": True,
            })
        time.sleep(1.5)


def main():
    global RUNNING, _WS_PORT, SIM_MODE, _PORTAL_PORT
    parser = argparse.ArgumentParser(description="Air2Shell Unified Telemetry & Process Broker")
    parser.add_argument("--host", default="127.0.0.1", help="Host address to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Port to bind (default: 8080)")
    parser.add_argument("--daemon", action="store_true", help="Run detached as background daemon (POSIX)")
    parser.add_argument("--stop-daemon", action="store_true", help="Stop running daemon cleanly")
    parser.add_argument("--sim", action="store_true", help="Run in hardware-free academic simulation mode")
    parser.add_argument("--portal-host", default="0.0.0.0", help="Isolated awareness portal bind host")
    parser.add_argument("--portal-port", type=int, default=0, help="Optional isolated awareness portal port (0=disabled)")
    args = parser.parse_args()

    _WS_PORT = args.port + 1
    SIM_MODE = bool(args.sim)
    _PORTAL_PORT = int(args.portal_port or 0)

    cfg_store = ConfigStore(LAB_ROOT)

    if args.stop_daemon:
        info = cfg_store.read_broker_info()
        if info and info.get("pid") and _is_pid_alive(int(info["pid"])):
            os.kill(int(info["pid"]), signal.SIGTERM)
            print(f"[+] Sent SIGTERM to Air2Shell daemon (PID: {info['pid']}).")
        else:
            print("[*] Air2Shell daemon is not running.")
        return

    existing = cfg_store.read_broker_info()
    if existing and existing.get("pid") and _is_pid_alive(int(existing["pid"])):
        print(f"[*] Air2Shell broker already running (PID: {existing['pid']}) at http://{existing.get('host', args.host)}:{existing.get('port', args.port)}")
        return

    if args.daemon:
        if os.name == "posix":
            daemon_log = os.path.join(OUTPUTS_DIR, "logs", "broker_daemon.log")
            daemonize_posix(daemon_log)
        else:
            print("[WARN] --daemon fork is POSIX-only; running in foreground on non-POSIX OS.")

    init_services(LAB_ROOT)
    for stream_path in STREAMS.values():
        os.makedirs(os.path.dirname(stream_path), exist_ok=True)

    CONFIG_STORE.write_broker_pid(os.getpid(), args.host, args.port)
    _write_broker_token(LAB_ROOT, BROKER_TOKEN)
    if SIM_MODE:
        threading.Thread(target=_sim_telemetry_loop, daemon=True, name="sim-telemetry").start()
        print("[INFO] Air2Shell Simulation Mode (--sim) ACTIVE — streaming synthetic lab telemetry.")
    portal_server = None
    if _PORTAL_PORT > 0:
        try:
            portal_server = ThreadingHTTPServer((args.portal_host, _PORTAL_PORT), PortalHTTPHandler)
            threading.Thread(target=portal_server.serve_forever, daemon=True, name="portal-http").start()
            print(f"[INFO] Isolated Awareness Portal running on http://{args.portal_host}:{_PORTAL_PORT}")
        except OSError as pe:
            print(f"[WARN] Could not start isolated portal server on {args.portal_host}:{_PORTAL_PORT}: {pe}")

    # Start WebSocket server on port+1
    ws_server = WebSocketServer(args.host, _WS_PORT)
    ws_server.start()
    print(f"[INFO] Air2Shell WebSocket server running on ws://{args.host}:{_WS_PORT}")

    # Lazy launch: by default NOTHING starts on boot — each module runs only when the
    # operator starts it, so a module can never clobber work already in progress (e.g.
    # DNS/NAT coming up unasked and disrupting a live capture). Opt in to passive Wi-Fi
    # recon on boot with AIR2SHELL_AUTOSTART=1.
    if os.environ.get("AIR2SHELL_AUTOSTART", "0") == "1" and os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0:
        PROC_MANAGER.start("wifi_stream")
        # Only auto-start dsp_stream if multiple wireless adapters exist,
        # so single-radio setups are not locked into monitor mode prematurely.
        wifi_count = 0
        net_dir = "/sys/class/net"
        if os.path.isdir(net_dir):
            for n in os.listdir(net_dir):
                if os.path.exists(os.path.join(net_dir, n, "wireless")) or os.path.exists(os.path.join(net_dir, n, "phy80211")):
                    wifi_count += 1
        if wifi_count >= 2:
            PROC_MANAGER.start("dsp_stream")

    for module_name, stream_path in STREAMS.items():
        t = threading.Thread(
            target=tail_file,
            args=(module_name, stream_path),
            daemon=True,
            name=f"tail-{module_name}",
        )
        t.start()

    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.host, args.port), BrokerHTTPHandler)

    def _shutdown_async():
        try:
            ws_server.stop()
        except Exception:
            pass
        if ARP_ENGINE:
            try:
                ARP_ENGINE.stop_poison()
            except Exception:
                pass
        PROC_MANAGER.shutdown()
        sanitize_system(LAB_ROOT)
        PTY_MANAGER.close_all()
        CONFIG_STORE.clear_broker_pid()
        server.shutdown()

    def sig_handler(sig, frame):
        global RUNNING
        RUNNING = False
        threading.Thread(target=_shutdown_async, daemon=True).start()

    signal.signal(signal.SIGINT, sig_handler)
    signal.signal(signal.SIGTERM, sig_handler)
    if hasattr(signal, "SIGHUP"):
        # Ignore SIGHUP so terminal closure doesn't kill the broker
        signal.signal(signal.SIGHUP, signal.SIG_IGN)

    print(f"[INFO] Air2Shell Unified Broker running on http://{args.host}:{args.port} (PID: {os.getpid()})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sig_handler(signal.SIGINT, None)
    finally:
        CONFIG_STORE.clear_broker_pid()
        server.server_close()


if __name__ == "__main__":
    main()
