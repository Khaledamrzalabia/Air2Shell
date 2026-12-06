#!/usr/bin/env python3
"""
dsp_air_stream.py - Passive 802.11 Airborne Frame Telemetry Analyze
Computes live frame density, beacon rates, management surges, data rates,
and RSSI metrics from monitor-mode radiotap capture into dsp_stream.jsonl.
"""

import os
import sys
import time
import json
import select
import signal
import argparse
import subprocess
from collections import defaultdict

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LAB_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))
OUTPUT_DIR = os.path.join(LAB_ROOT, "outputs", "wifi")
OUTPUT_FILE = os.path.join(OUTPUT_DIR, "dsp_stream.jsonl")
MODE_FILE = os.path.join(OUTPUT_DIR, "dsp_mode.txt")

PROC = None
RUNNING = True


def freq_to_channel(freq_str):
    try:
        f = int(freq_str)
        if f == 2484:
            return 14
        elif 2412 <= f <= 2472:
            return (f - 2412) // 5 + 1
        elif 5170 <= f <= 5825:
            return (f - 5000) // 5
        return f
    except (ValueError, TypeError):
        return "N/A"


def signal_handler(sig, frame):
    global RUNNING
    RUNNING = False
    if PROC and PROC.poll() is None:
        try:
            PROC.terminate()
        except Exception:
            pass


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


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


def get_current_mode():
    if os.path.exists(MODE_FILE):
        try:
            with open(MODE_FILE, "r") as f:
                mode = f.read().strip().upper()
                if mode in ("ACTIVE_SAMPLING", "ACTIVE"):
                    return "ACTIVE_SAMPLING", 0.25
        except Exception:
            pass
    return "PASSIVE_SCAN", 1.0


def main():
    global PROC, RUNNING
    parser = argparse.ArgumentParser(description="DSP Airborne Wi-Fi Telemetry Streamer")
    default_iface = os.getenv("MON_IFACE") or os.getenv("LAB_WIFI_IFACE") or "wlan1mon"
    parser.add_argument("-i", "--iface", default=default_iface,
                        help=f"Monitor interface (default: {default_iface})")
    args = parser.parse_args()

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    if os.geteuid() != 0:
        print("[ERROR] Root privileges required for raw radiotap inspection.", file=sys.stderr)
        sys.exit(1)

    # Resolve live wireless interface if default doesn't exist
    if not os.path.exists(f"/sys/class/net/{args.iface}") and os.path.isdir("/sys/class/net"):
        for n in sorted(os.listdir("/sys/class/net")):
            if os.path.exists(f"/sys/class/net/{n}/wireless") or os.path.exists(f"/sys/class/net/{n}/phy80211"):
                args.iface = n
                break

    if not os.path.exists(f"/sys/class/net/{args.iface}"):
        print(f"[ERROR] Wireless interface '{args.iface}' not found.", file=sys.stderr)
        sys.exit(1)

    print(f"[INFO] Initializing DSP Frame Telemetry on {args.iface}...")

    def ensure_monitor_mode(iface_name):
        try:
            info_out = subprocess.check_output(["iw", "dev", iface_name, "info"], stderr=subprocess.DEVNULL, text=True)
            if "type monitor" not in info_out:
                # Try creating a virtual monitor interface mon0 first so base interface remains managed
                res = subprocess.run(["iw", "dev", iface_name, "interface", "add", "mon0", "type", "monitor"], stderr=subprocess.DEVNULL, check=False)
                if res.returncode == 0:
                    subprocess.run(["ip", "link", "set", "mon0", "up"], stderr=subprocess.DEVNULL, check=False)
                    args.iface = "mon0"
                    return True
                subprocess.run(["ip", "link", "set", iface_name, "down"], stderr=subprocess.DEVNULL, check=False)
                subprocess.run(["iw", "dev", iface_name, "set", "type", "monitor"], stderr=subprocess.DEVNULL, check=False)
            subprocess.run(["ip", "link", "set", args.iface, "up"], stderr=subprocess.DEVNULL, check=False)
            return True
        except Exception:
            return False

    ensure_monitor_mode(args.iface)

    cmd = [
        "tshark", "-i", args.iface, "-l", "-n",
        "-T", "fields",
        "-e", "frame.len",
        "-e", "wlan_radio.signal_dbm",
        "-e", "radiotap.dbm_antsignal",
        "-e", "wlan_radio.frequency",
        "-e", "wlan_radio.duration",
        "-e", "wlan.fc.type",
        "-e", "wlan.fc.type_subtype",
        "-e", "wlan.bssid",
        "-e", "wlan.ta",
        "-e", "wlan.ssid",
        "-E", "separator=\t"
    ]

    try:
        PROC = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except FileNotFoundError:
        print("[ERROR] 'tshark' is required for live frame telemetry. Please install via apt-get.", file=sys.stderr)
        sys.exit(1)

    metrics = defaultdict(lambda: {
        "ssid": "Unknown",
        "freq": None,
        "frame_count": 0,
        "byte_count": 0,
        "duration_us": 0,
        "rssi_samples": [],
        "beacons": 0,
        "mgt_frames": 0,
        "auth_deauth_disassoc": 0,
        "ctl_frames": 0,
        "data_frames": 0
    })

    current_mode, current_window = get_current_mode()
    last_flush = time.time()
    last_hw_check = time.time()
    locked_chan = os.getenv("TARGET_CHANNEL", "").strip()
    hop_channels = [1, 6, 11, 2, 7, 12, 3, 8, 13, 4, 9, 5, 10]
    hop_idx = 0

    if locked_chan.isdigit() and int(locked_chan) > 0:
        subprocess.run(["iw", "dev", args.iface, "set", "channel", locked_chan], stderr=subprocess.DEVNULL, check=False)

    with open(OUTPUT_FILE, "a", encoding="utf-8") as out_f:
        out_f.write(json.dumps({
            "module": "wifi_dsp",
            "event": "session_started",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "interface": args.iface,
            "mode": current_mode
        }) + "\n")
        out_f.flush()

        while RUNNING and PROC.poll() is None:
            now = time.time()
            # Every 2 seconds verify adapter is still plugged in & in monitor mode
            if now - last_hw_check >= 2.0:
                last_hw_check = now
                if not os.path.exists(f"/sys/class/net/{args.iface}"):
                    out_f.write(json.dumps({
                        "module": "wifi_dsp",
                        "event": "adapter_disconnected",
                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "interface": args.iface,
                    }) + "\n")
                    out_f.flush()
                    break
                ensure_monitor_mode(args.iface)
                # Only hop channels if TARGET_CHANNEL is not locked
                if not (locked_chan.isdigit() and int(locked_chan) > 0):
                    ch = hop_channels[hop_idx % len(hop_channels)]
                    hop_idx += 1
                    subprocess.run(["iw", "dev", args.iface, "set", "channel", str(ch)], stderr=subprocess.DEVNULL, check=False)
            line = ""
            if os.name == "posix" and PROC.stdout:
                ready, _, _ = select.select([PROC.stdout], [], [], 0.2)
                if ready:
                    line = PROC.stdout.readline()
            elif PROC.stdout:
                line = PROC.stdout.readline()
            now = time.time()

            if line:
                parts = line.rstrip("\r\n").split("\t")
                if len(parts) >= 7:
                    try:
                        flen = int(parts[0]) if parts[0] else 0
                        rssi_raw = parts[1] or parts[2]
                        rssi = int(rssi_raw.split(",")[0]) if rssi_raw else None
                        freq = parts[3] if parts[3] else None
                        dur = int(parts[4]) if parts[4] else 0
                        fc_type = int(parts[5], 0) if parts[5] else -1
                        subtype = int(parts[6], 0) if parts[6] else -1
                        bssid_raw = parts[7] if len(parts) > 7 and parts[7] else (parts[8] if len(parts) > 8 else "")
                        bssid = bssid_raw.lower() if bssid_raw else "broadcast/unknown"
                        raw_ssid = parts[9] if len(parts) > 9 and parts[9] else ""
                        cleaned = clean_ssid(raw_ssid)
                        # Ignore null-byte hidden SSIDs like \x00\x00\x00
                        if not cleaned or "\\x00" in cleaned or cleaned.strip("\x00") == "":
                            ssid = None
                        else:
                            ssid = cleaned

                        b = metrics[bssid]
                        if ssid:
                            b["ssid"] = ssid
                        if freq:
                            b["freq"] = freq
                        b["frame_count"] += 1
                        b["byte_count"] += flen
                        b["duration_us"] += (dur if dur > 0 else flen * 8)
                        if rssi is not None:
                            b["rssi_samples"].append(rssi)

                        # Classification by 802.11 FC Type
                        if fc_type == 0:  # Management
                            b["mgt_frames"] += 1
                            if subtype == 8:  # Beacon
                                b["beacons"] += 1
                            elif subtype in (0, 1, 10, 11, 12):  # Association, Disassoc, Auth, Deauth
                                b["auth_deauth_disassoc"] += 1
                        elif fc_type == 1:  # Control
                            b["ctl_frames"] += 1
                        elif fc_type == 2:  # Data
                            b["data_frames"] += 1
                    except ValueError:
                        pass

            # Dynamic mode check
            new_mode, new_window = get_current_mode()
            if new_mode != current_mode:
                current_mode, current_window = new_mode, new_window
                out_f.write(json.dumps({
                    "module": "wifi_dsp",
                    "event": "mode_changed",
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "mode": current_mode,
                    "window_sec": current_window
                }) + "\n")
                out_f.flush()

            # Window calculation & flush
            if now - last_flush >= current_window:
                window_duration = max(0.001, now - last_flush)
                ts_str = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

                for bssid, data in metrics.items():
                    if data["frame_count"] == 0:
                        continue

                    fps = round(data["frame_count"] / window_duration, 2)
                    bps = round(data["byte_count"] / window_duration, 2)
                    kbps = round((bps * 8) / 1000.0, 2)

                    window_us = window_duration * 1_000_000.0
                    airtime_pct = round(min(100.0, (data["duration_us"] / window_us) * 100.0), 2)

                    avg_rssi = None
                    if data["rssi_samples"]:
                        avg_rssi = round(sum(data["rssi_samples"]) / len(data["rssi_samples"]), 1)

                    # Surge indicator: auth/deauth burst or sudden management spike over data
                    surge_detected = False
                    if data["auth_deauth_disassoc"] > 4 or (data["mgt_frames"] > 20 and data["mgt_frames"] > data["data_frames"]):
                        surge_detected = True

                    ch = freq_to_channel(data["freq"])

                    event = {
                        "module": "wifi_dsp",
                        "event": "airborne_metrics",
                        "timestamp": ts_str,
                        "mode": current_mode,
                        "bssid": bssid,
                        "ssid": data["ssid"],
                        "channel": ch,
                        "frequency_mhz": data["freq"],
                        "window_sec": round(window_duration, 3),
                        "frames_per_sec": fps,
                        "bytes_per_sec": bps,
                        "airborne_rate_kbps": kbps,
                        "airtime_pct": airtime_pct,
                        "rssi_avg_dbm": avg_rssi,
                        "frames": {
                            "total": data["frame_count"],
                            "beacon_frames": data["beacons"],
                            "management_frames": data["mgt_frames"],
                            "auth_deauth_spikes": data["auth_deauth_disassoc"],
                            "control_frames": data["ctl_frames"],
                            "data_frames": data["data_frames"]
                        },
                        "surge_detected": surge_detected
                    }
                    out_f.write(json.dumps(event) + "\n")

                out_f.flush()
                metrics.clear()
                last_flush = now

    print("\n[INFO] DSP Airborne stream closed cleanly.")


if __name__ == "__main__":
    main()
