# Air2Shell — Tactical RF & Cyber-Ops Lab Deck

> **Academic / authorized-lab use only.** Air2Shell is a controlled, self-contained
> demonstration environment for a university **network-security course project**. Every
> module is scoped to hardware and test devices **you own**. Running any offensive module
> (deauth, evil-twin AP, DNS spoofing, ARP poisoning, MITM) against networks, devices, or
> people you do not own and do not have explicit written permission to test is illegal in
> most jurisdictions. The authors assume no liability for misuse.

Air2Shell unifies a set of wireless / Layer-2 / DNS lab tools behind one Python broker
with three synchronized front-ends:

- a **web SOC dashboard** (`http://127.0.0.1:8080`),
- a full-screen **covert-ops console** (TUI), and
- an optional **tmux** multi-pane workspace.

All three talk to the same daemon, so a module started in one surface shows live in all of
them.

---

## 1. Architecture

```
                    ┌──────────────────────────────────────────┐
                    │  air2shell.sh   (bash entrypoint / menu)   │
                    └───────────────┬────────────────────────────┘
                                    │ starts & talks to (HTTP/JSON)
                    ┌───────────────▼────────────────────────────┐
                    │  collector-ui/stream_broker.py              │
                    │  HTTP + SSE + raw WebSocket broker (daemon) │
                    │  :8080 HTTP/SSE      :8081 WebSocket        │
                    └───┬───────────────┬───────────────┬─────────┘
                        │               │               │
          ┌─────────────▼───┐  ┌────────▼────────┐  ┌───▼──────────────┐
          │ core/ services  │  │ collector-ui/   │  │ core/            │
          │ ProcessManager  │  │ index.html      │  │ covert_console.py│
          │ LabService      │  │ (web dashboard) │  │ (TUI)            │
          │ ArpEngine ...   │  └─────────────────┘  └──────────────────┘
          └───────┬─────────┘
                  │ launches module scripts, captures JSONL telemetry
   ┌──────────────┼───────────────┬────────────────┬───────────────┐
   ▼              ▼               ▼                ▼               ▼
 01-wifi-lab  02-evil-twin-mitm  03-dns-lab   04-device-view  05-arp-spoof-lab
```

- **`core/`** — Python service layer: `process_manager.py` (module lifecycle + watchdog),
  `lab_service.py` (Wi-Fi scanning), `arp_engine.py`, `site_cloner.py`, `kill_chain.py`,
  `config_store.py`, `error_log.py`, `dependencies.py`, `pty_manager.py`, plus the TUI
  (`covert_console.py`, `tui.py`) and HUD sync (`hud_window_sync.py`).
- **`collector-ui/`** — `stream_broker.py` (the daemon) and `index.html` (the web dashboard).
- **`01-…05-`** — one directory per lab stage; each holds the standalone bash/Python
  scripts the broker launches as modules.
- **`outputs/`** — runtime logs, JSONL telemetry streams, generated configs (git-ignored).
- **`run/`** — PID files and daemon state (git-ignored).

---

## 2. Requirements

- **OS:** Kali Linux (or any Debian-based distro) with root.
- **Python:** 3.8+ (standard library only — no pip packages required).
- **Hardware:** a Wi-Fi adapter that supports **monitor mode + injection** (for the
  airborne / deauth / evil-twin stages). The L2/DNS/ARP stages work over any interface.
- **External tools** (checked at runtime, install only what the stages you demo need):

  ```bash
  sudo apt install -y aircrack-ng hostapd dnsmasq dsniff iw iproute2 iptables jq tcpdump
  # optional device-view stage:
  sudo apt install -y android-tools-adb scrcpy
  ```

  The dashboard's **Dependencies** panel (`[d]` in the menu) reports exactly what is
  present or missing.

---

## 3. Quick start

```bash
# from the lab/ directory, as root
sudo ./air2shell.sh
```

What happens:

1. Root is enforced.
2. **Preflight** checks the full lab toolchain and **auto-installs any missing packages**
   via `apt-get` (skip with `--no-deps`; logged to `outputs/logs/preflight.log`).
3. If no valid `LAB_IFACE` is set, you are prompted to pick the network card before launch.
4. **Lazy launch:** no module runs on boot — each starts only when you start it, so nothing
   clobbers work in progress. Opt into boot-time passive recon with `AIR2SHELL_AUTOSTART=1`.
5. A **tmux** session (`air2shell`) opens automatically with a live status bar (skip it
   with `--no-tmux`).
6. The broker daemon starts on `:8080` (HTTP/SSE) and `:8081` (WebSocket).
7. The full-screen **covert-ops console** opens by default. Use `--menu` to get the classic
   numbered text menu instead.
8. Open the web dashboard at **http://127.0.0.1:8080** from any browser on the host.

### CLI flags

| Flag | Effect |
|------|--------|
| `--install` / `-i` | Symlink `air2shell` into `/usr/bin` (run as root), then `sudo air2shell`. |
| `--menu` / `-m` | Launch the numbered text menu instead of the covert console. |
| `--no-tmux` | Do not auto-launch the tmux workspace. |
| `--no-deps` | Skip the preflight dependency check / auto-install. |

### Menu keys (text menu)

`1–9`, `0` toggle modules · `c` covert console · `t` scan/select target · `i` pick interface
· `s` stop all · `e` errors · `d` dependencies · `q` detach · `x` shutdown.

---

## 4. Lab stages & modules

| # | Module ID | Name | Stage | What it demonstrates |
|---|-----------|------|-------|----------------------|
| 1 | `dsp_stream` | DSP 2.4 GHz Air Stream | 1 Recon | 802.11 radiotap frame / spectrum telemetry |
| 2 | `wifi_stream` | Wi-Fi Telemetry Stream | 1 Recon | Live nl80211 interface telemetry |
| 3 | `frame_runner` | Lab Frame Runner | 2 Deauth | Automated monitor-mode + deauth frame injection |
| 4 | `lab_demo` | Wi-Fi / Evil Twin Lab | 2 Pipeline | Combined deauth → evil-twin pipeline |
| 5 | `evil_twin` | Evil Twin AP + DHCP | 3 Harvest | Open "awareness" rogue AP + DHCP lease telemetry |
| 6 | `dns_service` | DNS Spoofer Service | 3 Harvest | Scoped `dnsmasq` domain override + query logging |
| 7 | `dns_stream` | DNS Packet Sniffer | 3 Harvest | Port-53 live query extraction |
| 8 | `arp_spoof` | ARP Spoofing Lab | L2/MITM | Neighbor telemetry + scoped `arpspoof` |
| 9 | `mitm_stream` | MITM Traffic Stream | L2/MITM | Live `tcpdump` + ARP neighbor stream |
| 0 | `net_forward` | IP Forwarding & NAT | L2/MITM | Scoped `iptables` forwarding + `MASQUERADE` |
| — | `device_stream` / `device_link` | ADB Device View | Device | Android test-device link + `scrcpy` screen mirror |

Every module script:

- enforces **root**,
- sources `config.env`,
- verifies its own dependencies and **fails fast with a clear message** (never a silent
  `apt-get`),
- installs a **trap/cleanup** handler that restores interface state, firewall rules, and
  `net.ipv4.ip_forward` on exit,
- streams structured **JSONL** telemetry into `outputs/` for the dashboards.

---

## 5. Configuration (`config.env`)

The broker and scripts read `lab/config.env`. It is auto-populated as you pick an interface
and scan/lock a target from the UI, or you can edit it directly. Template:
`config.env.example`.

| Key | Meaning |
|-----|---------|
| `LAB_IFACE` | Primary lab Wi-Fi interface |
| `MON_IFACE` | Monitor-mode interface |
| `WAN_IFACE` | Uplink for NAT (`net_forward`) |
| `TARGET_SSID` / `TARGET_BSSID` / `TARGET_CHANNEL` | Locked target AP |
| `TARGET_CLIENT` / `TARGET_CLIENT_IP` | Target station for ARP/MITM |
| `GATEWAY_IP` | Gateway for ARP poisoning |
| `DNS_TARGET_DOMAIN` / `DNS_LOCAL_IP` | DNS override domain → IP |

---

## 6. Stopping & cleanup

- **Reset before a demo (clear stale data):** the dashboard replays whatever is in
  `outputs/**/*.jsonl` on load, so clear old sessions first — they archive automatically:
  ```bash
  bash core/reset_lab_outputs.sh          # archives to outputs/_archive/ then clears
  ```
- **Serve the cloned/awareness portal on `portal.lab` (port 80):** DNS returns the lab IP,
  but the broker listens on `:8080` by default. For a seamless `http://portal.lab`, run the
  broker on port 80, or point the audience to `http://portal.lab:8080`:
  ```bash
  sudo python3 collector-ui/stream_broker.py --host 0.0.0.0 --port 80
  ```
- **Stop all modules:** `s` in the menu, `DISARM ALL` on the dashboard, or
  `POST /api/system/disarm`.
- **Full shutdown:** `x` / `q` (menu) or `stream_broker.py --stop-daemon`. This disarms every
  module, runs `core/lab_disarm.sh`, and tears down the tmux session.
- On any exit the per-module traps restore interfaces, flush added IPs, remove the
  `iptables` rules they created, and restore the original `ip_forward` value.

---

## 7. Troubleshooting

| Symptom | Cause / fix |
|---------|-------------|
| Dashboard shows **OFFLINE**, menu modules won't toggle | The broker daemon isn't running. Check `outputs/logs/broker_daemon.log`. |
| `Wireless interface 'wlan0' not found` | The adapter isn't plugged in / not passed through to the VM. Re-plug, then pick it with `[i]`. On a VM, attach the USB adapter to the guest. |
| `iw scan ... timed out` / `exit status 240` | Interface is busy or down; the module auto-retries. Bring it up or re-select it. |
| Port 53 already in use (DNS stage) | `dns_lab_setup.sh` stops `systemd-resolved` for you and restores it on exit. If another DNS server holds :53, stop it first. |
| `hostapd` fails on the adapter | The evil-twin script automatically falls back to `airbase-ng` soft-AP on `at0`. |

---

## 8. Endpoint reference (broker API)

Core HTTP endpoints served by `stream_broker.py` on `:8080`:

- `GET /health`, `GET /api/snapshot`, `GET /api/modules`, `GET /events` (SSE)
- `POST /api/modules/<id>/start|stop`, `POST /api/modules/stop_all`, `POST /api/system/disarm`
- `GET/POST /api/config`, `GET /api/networks/scan`, `GET /api/system/dependencies`
- `POST /api/campaign/start|abort`, `GET /api/campaign/status` (kill-chain)
- `POST /api/dns/clone`, `GET /api/dns/submissions`, `POST /api/dns/submit`
- `GET /api/arp/hosts`, `POST /api/arp/scan`, `POST /api/arp/poison`
- `GET /api/errors`, `POST /api/errors/clear`
- WebSocket mirror of `/events` on `:8081/ws`.
