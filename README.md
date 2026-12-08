# Air2Shell — Academic Network Security & Purple-Team Lab Platform

> **Authorized Academic Lab Use Only.** Air2Shell is a controlled, isolated network-security teaching platform designed for university computer-networking and cybersecurity courses. Every scenario pairs protocol demonstration with live **Detection** and **Defensive Verification**. See [`SECURITY.md`](SECURITY.md) before use.

## Highlights

- **Unified Zero-Dependency Broker:** Pure Python 3 standard-library HTTP/SSE/WebSocket broker (`lab/collector-ui/stream_broker.py`) synchronizing a web SOC dashboard, terminal console (TUI), and optional `tmux` multi-pane workspace.
- **Control-Plane Isolation:** Operator APIs and interactive PTY sessions bind strictly to `127.0.0.1:8080` (with per-session `X-Air2Shell-Token` protection), cleanly separated from the optional read-only Awareness Portal server (`--portal-port`).
- **Hardware-Free Simulation Mode (`--sim`):** Students can run the entire SOC dashboard, observe simulated 802.11 Rogue AP beacons, DNS override vs. DoH telemetry, and ARP anomalies, and export a lab report on **any** laptop (Windows, macOS, Linux) without root privileges or a monitor-mode Wi-Fi adapter.
- **Purple-Team Defense Verification:** Live `/api/defense/verify` checks (Duplicate SSID / Rogue AP detection, ARP MAC-sharing alerts, `ip_forward` posture) plus one-click JSON lab evidence export (`/api/report/export`).

## Quick Start

### 1. Student Simulation Mode (Any OS, No Root, No Special Hardware)

```bash
python3 lab/collector-ui/stream_broker.py --sim --host 127.0.0.1 --port 8080
```

Open **http://127.0.0.1:8080** in your browser to explore live telemetry, click **DEFENSE VERIFY**, and download a session report via **EXPORT REPORT**.

### 2. Instructor Live Lab Mode (Kali Linux, Isolated Hardware)

```bash
cd lab
sudo ./air2shell.sh
```

To expose an isolated read-only awareness portal on a dedicated port while keeping the operator control plane locked to localhost:

```bash
sudo python3 lab/collector-ui/stream_broker.py --host 127.0.0.1 --port 8080 --portal-host 0.0.0.0 --portal-port 80
```

## Documentation

- **Full Architecture & API Reference:** [`lab/README.md`](lab/README.md)
- **Step-by-Step Practical Lab Runbook (Offense + Defense + Q&A):** [`lab/LAB_DEMO_GUIDE.md`](lab/LAB_DEMO_GUIDE.md)
- **Academic Safety & Ethics Policy:** [`SECURITY.md`](SECURITY.md)

## Running Automated Tests

```bash
python3 -m unittest discover -s tests -v
```
