// ============= TACTICAL AUDIO ENGINE =============
const AudioCtx = window.AudioContext || window.webkitAudioContext;
let _audioCtx = null;
let _audioEnabled = false;

function getAudioCtx() {
  if (!_audioCtx && _audioEnabled) {
    try { _audioCtx = new AudioCtx(); } catch(e) {}
  }
  return _audioCtx;
}

function toggleAudio() {
  _audioEnabled = !_audioEnabled;
  const btn = document.getElementById('audio-btn');
  if (btn) {
    btn.textContent = _audioEnabled ? 'AUDIO ON' : 'AUDIO OFF';
    btn.classList.toggle('on', _audioEnabled);
  }
  if (_audioEnabled && !_audioCtx) {
    try { _audioCtx = new AudioCtx(); } catch(e) {}
  }
}

function playTone(freq, duration, type='sine', gainVal=0.12, fadeOut=true) {
  const ctx = getAudioCtx();
  if (!ctx) return;
  try {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.type = type;
    osc.frequency.setValueAtTime(freq, ctx.currentTime);
    gain.gain.setValueAtTime(gainVal, ctx.currentTime);
    if (fadeOut) gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + duration);
    osc.start(ctx.currentTime);
    osc.stop(ctx.currentTime + duration);
  } catch(e) {}
}

function playGeigerClick() {
  // Short sharp click like a Geiger counter tick
  playTone(1800 + Math.random() * 400, 0.04, 'sawtooth', 0.08, true);
}

function playRadarPing() {
  // Sonar-style descending ping synced with radar sweep
  const ctx = getAudioCtx();
  if (!ctx) return;
  try {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.type = 'sine';
    osc.frequency.setValueAtTime(880, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(220, ctx.currentTime + 0.6);
    gain.gain.setValueAtTime(0.1, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.6);
    osc.start(ctx.currentTime);
    osc.stop(ctx.currentTime + 0.6);
  } catch(e) {}
}

function playTargetLock() {
  // Military double-chime for target acquisition
  playTone(880, 0.15, 'sine', 0.15, true);
  setTimeout(() => playTone(1320, 0.25, 'sine', 0.18, true), 160);
}

function playAttackStart() {
  // Rising alarm for attack launch
  const ctx = getAudioCtx();
  if (!ctx) return;
  try {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.type = 'sawtooth';
    osc.frequency.setValueAtTime(220, ctx.currentTime);
    osc.frequency.linearRampToValueAtTime(440, ctx.currentTime + 0.3);
    gain.gain.setValueAtTime(0.1, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.4);
    osc.start(ctx.currentTime);
    osc.stop(ctx.currentTime + 0.4);
  } catch(e) {}
}

function playAttackStop() {
  // Descending disengagement tone
  playTone(440, 0.08, 'sine', 0.1, true);
  setTimeout(() => playTone(220, 0.2, 'sine', 0.08, true), 90);
}

// Geiger click interval during active TX attacks
let _geigerInterval = null;
function startGeigerTicks(fps=30) {
  if (_geigerInterval) return;
  _geigerInterval = setInterval(() => {
    if (Math.random() < fps / 200) playGeigerClick();
  }, 60);
}
function stopGeigerTicks() {
  if (_geigerInterval) { clearInterval(_geigerInterval); _geigerInterval = null; }
}

// Radar ping — called every full revolution (~3s)
let _radarPingLast = 0;
function maybeRadarPing() {
  const now = Date.now();
  if (now - _radarPingLast > 3000) {
    _radarPingLast = now;
    playRadarPing();
  }
}

const PASSIVE_SENSORS = ['dsp_stream', 'wifi_stream', 'dns_stream', 'device_stream'];
const apMap = {};
const arpMap = {};
const dhcpMap = {};          // client_mac -> DHCP-lease client (Evil Twin associations)
let sensorStates = {};

// Authenticity: the DSP backend emits NOTHING for a BSSID whose window had zero
// frames (antenna covered/unplugged -> no capture). So "no signal" never arrives as
// an explicit zero; the UI must age readings out itself. An AP is considered LIVE
// only while it was updated within AP_STALE_MS; past that its traffic/strength read
// as zero and it drops off every scope. This is what makes the pull-the-antenna test
// genuinely collapse the display instead of freezing the last value.
const AP_STALE_MS = 3000;    // live window
const AP_DROP_MS  = 9000;    // hard-prune window

// Calm-instrument canvas palette: one cool accent for live data, neutral greys for
// secondary series, a muted red reserved for genuine alerts/high traffic. No neon.
const CLR = {
  accent:  '#4a8ad6',
  accentHi:'#7db2e8',
  accentDim:'#345f94',
  ink:     '#ffffff',
  muted:   '#8a8c92',
  grid:    'rgba(255,255,255,0.045)',
  track:   'rgba(255,255,255,0.05)',
  alert:   '#e5566f',
  ok:      '#44a282',
  s2:      '#9a9ca2',   // secondary series (DNS) — neutral grey
  s3:      '#6c6e74'    // tertiary series (ARP) — dim grey
};

function liveAps() {
  const t = performance.now();
  return Object.values(apMap).filter(a => t - (a.lastTs || 0) < AP_STALE_MS);
}
function pruneAps() {
  const t = performance.now();
  for (const k of Object.keys(apMap)) {
    if (t - (apMap[k].lastTs || 0) > AP_DROP_MS) delete apMap[k];
  }
}
let surgeTotal = 0;
let dnsTotal = 0;
let eventTotal = 0;
let activeSampling = false;

const OSC_LEN = 120;
const oscWifi = new Array(OSC_LEN).fill(0);
const oscDns = new Array(OSC_LEN).fill(0);
const oscArp = new Array(OSC_LEN).fill(0);
const oscAlerts = new Array(OSC_LEN).fill(false);
let liveWifi = 0, liveDns = 0, liveArp = 0;

const wfCanvas = document.getElementById('wf-canvas');
const wfCtx = wfCanvas.getContext('2d');
let lastShift = performance.now();
let lastWf = 0;

function esc(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function parseRssi(val) {
  if (typeof val === 'number') return val;
  const m = String(val ?? '-82').match(/-?\d+/);
  if (!m) return -82;
  const n = parseInt(m[0], 10);
  return n > 0 ? -(100 - n) : n;
}

function appendLog(line) {
  const b = document.getElementById('drawer-body');
  b.textContent += `\n[${new Date().toISOString().slice(11, 19)}] ${line}`;
  if (b.textContent.length > 18000) b.textContent = b.textContent.slice(-14000);
  b.scrollTop = b.scrollHeight;
}

function pushToast(title, msg, level = 'info') {
  const rail = document.getElementById('toast-rail');
  const el = document.createElement('div');
  el.className = `toast ${level === 'crit' ? 'crit' : level === 'warn' ? 'warn' : ''}`;
  const col = level === 'crit' ? 'var(--crimson)' : level === 'warn' ? 'var(--amber)' : 'var(--cyan)';
  el.innerHTML = `<div class="toast-hdr" style="color:${col};"><span>${esc(title)}</span><span>${new Date().toISOString().slice(11, 19)}</span></div><div style="color:var(--muted);font-size:11px;">${esc(msg)}</div>`;
  rail.prepend(el);
  while (rail.children.length > 4) rail.lastChild.remove();
  setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 300); }, 4200);
}

function addFeed(tag, msg, cls = '') {
  eventTotal++;
  document.getElementById('ev-badge').textContent = `${eventTotal} EVENTS`;
  const box = document.getElementById('event-feed');
  const empty = box.querySelector('.empty');
  if (empty) empty.remove();
  const row = document.createElement('div');
  row.className = `feed-row ${cls}`;
  const col = cls === 'crit' ? 'var(--crimson)' : cls === 'warn' ? 'var(--amber)' : cls === 'ok' ? 'var(--emerald)' : 'var(--cyan)';
  row.innerHTML = `<span style="color:${col};font-weight:800;">[${esc(tag)}]</span><span style="flex:1;">${esc(msg)}</span><span style="color:var(--dim);">${new Date().toISOString().slice(11, 19)}</span>`;
  box.prepend(row);
  while (box.children.length > 40) box.lastChild.remove();
}

function switchView(id, btn) {
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  document.querySelectorAll('.rail-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('view-' + id).classList.add('active');
  if (btn) btn.classList.add('active');
  if (id === 'sensors') { refreshSensors();
  refreshArpHosts();
  updateAttackDock(); fetchErrors(); }
}

function toggleDrawer(force) {
  const d = document.getElementById('log-drawer');
  d.classList.toggle('open', typeof force === 'boolean' ? force : !d.classList.contains('open'));
}

function syncApTable() {
  const list = Object.values(apMap);
  animateCount(document.getElementById('kpi-aps'), list.length);
  document.getElementById('rail-ap-cnt').textContent = list.length;
  const cntBadge = document.getElementById('overview-ap-count');
  if (cntBadge) cntBadge.textContent = `${list.length} NETWORKS`;

  if (list.length === 0) return;

  const renderRow = (n, compact=false) => {
    const f = n.frames || {};
    const rssi = parseRssi(n.signal ?? n.rssi_avg_dbm);
    const rCol = rssi >= -65 ? 'var(--emerald)' : rssi >= -78 ? 'var(--amber)' : 'var(--crimson)';
    const norm = Math.max(0, Math.min(8, Math.round((rssi + 95) / 5.0)));
    const bar = '█'.repeat(norm) + '░'.repeat(8 - norm);
    const cleanName = cleanSsid(n.ssid) || '<HIDDEN>';
    const isLocked = window.lockedTarget && window.lockedTarget.bssid === n.bssid.toLowerCase();
    const rowCls = isLocked ? 'style="background:rgba(255,30,66,0.15);font-weight:bold;"' : '';
    const status = isLocked
      ? '<span class="badge badge-red">⌖ LOCKED</span>'
      : (n.surge_detected ? '<span class="badge badge-red">SURGE ALERT</span>' : '<span class="badge badge-green">ACTIVE</span>');
    const lockBtn = isLocked
      ? '<button class="btn btn-crimson" style="padding:2px 8px;font-size:10px;" disabled>LOCKED</button>'
      : `<button class="btn" style="padding:2px 8px;font-size:10px;border-color:var(--crimson);color:var(--crimson);" onclick="lockTarget('${esc(n.bssid)}', '${esc(cleanName)}', '${esc(n.channel)}', '', event); event.stopPropagation();">⌖ LOCK</button>`;

    if (compact) {
      return `<tr ${rowCls} style="cursor:pointer;" onclick="lockTarget('${esc(n.bssid)}', '${esc(cleanName)}', '${esc(n.channel)}', '', event)">
        <td style="color:${isLocked ? 'var(--crimson)' : 'var(--white)'};"><strong>${esc(cleanName)}</strong></td>
        <td style="font-family:monospace; color:var(--muted);">${esc(n.bssid)}</td>
        <td style="color:var(--cyan); font-weight:bold;">CH ${esc(n.channel || '?')}</td>
        <td style="color:${rCol}; font-family:monospace;">${rssi} dBm <span style="font-size:9px;">${bar}</span></td>
        <td><strong>${esc(n.frames_per_sec ?? 0)}</strong></td>
        <td>${esc(n.airborne_rate_kbps ?? 0)}</td>
        <td>${status}</td>
        <td>${lockBtn}</td>
      </tr>`;
    }

    return `<tr ${rowCls} style="cursor:pointer;" onclick="lockTarget('${esc(n.bssid)}', '${esc(cleanName)}', '${esc(n.channel)}', '', event)" title="Click to LOCK ON target">
      <td style="color:${isLocked ? 'var(--crimson)' : 'var(--white)'};"><strong>${esc(cleanName)}</strong></td>
      <td style="font-family:monospace;">${esc(n.bssid)}</td>
      <td style="color:var(--cyan);">CH ${esc(n.channel || '?')}</td>
      <td style="color:${rCol}; font-family:monospace;">${rssi} dBm <span style="font-size:9px;">${bar}</span></td>
      <td><strong>${esc(n.frames_per_sec ?? 0)}</strong></td>
      <td>${esc(n.airborne_rate_kbps ?? 0)}</td>
      <td>${esc(f.beacon_frames ?? 0)}</td>
      <td style="color:${(f.auth_deauth_spikes || 0) > 0 ? 'var(--crimson)' : 'inherit'};">${esc(f.management_frames ?? 0)} (${esc(f.auth_deauth_spikes ?? 0)})</td>
      <td>${esc(n.airtime_pct ?? 0)}%</td>
      <td>${status}</td>
    </tr>`;
  };

  const tbody1 = document.getElementById('rf-tbody');
  if (tbody1) tbody1.innerHTML = list.map(n => renderRow(n, false)).join('');

  const tbody2 = document.getElementById('overview-rf-tbody');
  if (tbody2) tbody2.innerHTML = list.map(n => renderRow(n, true)).join('');
}

async function scanSpectrum() {
  const btn = document.getElementById('btn-scan');
  btn.disabled = true;
  try {
    const res = await fetch('/api/networks/scan');
    if (res.ok) {
      const data = await res.json();
      (data.networks || []).forEach(n => {
        if (n.bssid) apMap[n.bssid.toLowerCase()] = { ...apMap[n.bssid.toLowerCase()], ...n };
      });
      syncApTable();
      addFeed('RF SCAN', `Detected ${(data.networks || []).length} wireless beacons`, 'ok');
      appendLog(`RF_SCAN count=${(data.networks || []).length}`);
    }
  } catch (e) {}
  finally { btn.disabled = false; }
}

async function toggleSampling() {
  activeSampling = !activeSampling;
  const mode = activeSampling ? 'ACTIVE_SAMPLING' : 'PASSIVE_SCAN';
  try {
    await fetch('/api/dsp/mode', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode })
    });
  } catch (e) {}
  document.getElementById('btn-sampling').textContent = activeSampling ? 'FAST 250MS' : 'PASSIVE 1.0S';
  pushToast('SAMPLING RATE', `DSP window set to ${mode}`);
}

async function togglePassiveSensor(modId) {
  if (!PASSIVE_SENSORS.includes(modId)) return;
  const running = !!sensorStates[modId]?.running;
  const action = running ? 'stop' : 'start';
  try {
    const res = await fetch(`/api/modules/${modId}/${action}`, { method: 'POST' });
    const d = await res.json();
    if (!res.ok || d.ok === false) pushToast('SENSOR ERROR', d.error || 'Operation failed', 'crit');
  } catch (e) {}
  refreshSensors();
  refreshArpHosts();
  updateAttackDock();
}


// ================= TACTICAL OFFENSIVE LAUNCHPAD LOGIC =================
const ATTACK_DEFS = [
  { id: 'lab_demo', name: '01 // 802.11 FRAME & AP LAB', desc: 'Wireless: 802.11 Frame Runner & AP', color: 'red', icon: 'RF' },
  { id: 'evil_twin', name: '02 // AWARENESS AP + DHCP', desc: 'Wireless: Awareness AP + DHCP Telemetry', color: 'amber', icon: 'AP' },
  { id: 'dns_service', name: '03 // DNS OVERRIDE LAB', desc: 'On AP: Scoped Port 53 Override', color: 'purple', icon: 'DNS' },
  { id: 'arp_spoof', name: '04 // L2 ARP INTERCEPT', desc: 'LAN: L2 Neighbor Telemetry & MITM', color: 'amber', icon: 'ARP' },
  { id: 'net_forward', name: '05 // NAT & IP ROUTING', desc: 'LAN: Scoped Kernel Forwarding', color: 'cyan', icon: 'NAT' },
  { id: 'device_link', name: '06 // DEVICE SCREEN MIRROR', desc: 'Simulation: Authorized Test Device Link', color: 'green', icon: 'DEV' }
];

async function toggleAttack(modId) {
  const isRunning = !!(sensorStates[modId]?.running);
  const action = isRunning ? 'stop' : 'start';
  try {
    const res = await fetch(`/api/modules/${modId}/${action}`, { method: 'POST' });
    const data = await res.json();
    if (!res.ok || data.ok === false) {
      pushToast('OPERATION ERROR', data.error || 'Failed to toggle module', 'crit');
    } else {
      pushToast('OPERATION ' + action.toUpperCase(), `Module ${modId.toUpperCase()} ${action}ed`, isRunning ? 'warn' : 'info');
    }
  } catch (err) {
    pushToast('NETWORK FAULT', err.message, 'crit');
  }
  await refreshSensors();
  refreshArpHosts();
  updateAttackDock();
}

async function stopAllAttacks() {
  try {
    await fetch('/api/campaign/abort', { method: 'POST' });
    const res = await fetch('/api/system/disarm', { method: 'POST' });
    const data = await res.json();
    if (res.ok && data.ok !== false) {
      pushToast('DISARM COMPLETE', data.status || 'System fully disarmed and restored', 'warn');
    } else {
      pushToast('DISARM WARNING', data.error || 'Partial disarm', 'crit');
    }
  } catch (err) {
    pushToast('NETWORK FAULT', err.message, 'crit');
  }
  await refreshSensors();
  refreshArpHosts();
  updateAttackDock();
}

function updateAttackDock() {
  const grid = document.getElementById('attack-grid');
  if (!grid) return;
  let activeCount = 0;
  grid.innerHTML = ATTACK_DEFS.map(atk => {
    const m = sensorStates[atk.id] || { running: false, pid: null };
    const running = !!m.running;
    if (running) activeCount++;
    const activeCls = running ? `active-${atk.color}` : '';
    const stateTxt = running ? `LIVE [PID ${m.pid || '?'}]` : 'IDLE';
    return `
      <div class="attack-btn ${activeCls}" onclick="toggleAttack('${atk.id}')" title="Click to ${running ? 'STOP' : 'LAUNCH'} ${atk.name}">
        <div class="btn-top">
          <span class="btn-lbl">${atk.name}</span>
          <span class="btn-state">${stateTxt}</span>
        </div>
        <div class="btn-desc">${atk.desc}</div>
      </div>
    `;
  }).join('');

  const badge = document.getElementById('dock-status-badge');
  const countSpan = document.getElementById('active-attacks-count');
  const pulse = document.getElementById('dock-pulse');
  const threatCell = document.getElementById('posture-threat');

  if (activeCount > 0) {
    if (badge) {
      badge.textContent = `ENGAGED (${activeCount} ACTIVE)`;
      badge.className = 'badge badge-red';
    }
    if (countSpan) countSpan.textContent = `${activeCount} OPERATIONS ENGAGED`;
    if (pulse) pulse.classList.add('active');
    if (threatCell) {
      threatCell.textContent = `THREAT POSTURE: ENGAGED (${activeCount} OPS)`;
      threatCell.className = 'posture-cell live-crimson';
    }
  } else {
    if (badge) {
      badge.textContent = 'DEFENSIVE STANDBY';
      badge.className = 'badge';
    }
    if (countSpan) countSpan.textContent = '0 OPERATIONS ACTIVE';
    if (pulse) pulse.classList.remove('active');
    if (threatCell && (!window.surgeTotal || window.surgeTotal === 0)) {
      threatCell.textContent = 'THREAT: NOMINAL';
      threatCell.className = 'posture-cell live-cyan';
    }
  }
}


// ============= UTILITY: SSID CLEANER (HEX DECODER) =============
function cleanSsid(val) {
  if (!val) return '';
  val = String(val).trim();
  if (val.length >= 4 && val.length % 2 === 0 && /^[0-9a-fA-F]+$/.test(val)) {
    try {
      let str = '';
      for (let i = 0; i < val.length; i += 2) {
        str += String.fromCharCode(parseInt(val.substr(i, 2), 16));
      }
      let printable = 0;
      for (let i = 0; i < str.length; i++) {
        const c = str.charCodeAt(i);
        if (c >= 32 && c <= 126) printable++;
      }
      if (printable / str.length > 0.7) val = str;
    } catch(e) {}
  }
  return val.replace(/[\x00-\x1f\x7f-\x9f]/g, '').trim();
}

// ============= ARP NEIGHBOR REFRESH ENGINE =============
// Accurate connected-device accounting. A device counts only when it is actually
// resolved: an ARP neighbour with a real MAC, or a DHCP lease on the rogue AP. ARP
// INCOMPLETE rows (probed but never answered) are shown as "unresolved", not counted,
// and the ARP table is rebuilt from the engine's current set each poll so stale rows
// from earlier do not inflate the number.
function isResolvedArp(h) {
  return h && h.mac && h.mac !== 'INCOMPLETE' && String(h.state || '').toLowerCase() !== 'incomplete';
}

function renderHosts() {
  const hosts = Object.values(arpMap);
  const resolved = hosts.filter(isResolvedArp);
  const dhcp = Object.values(dhcpMap);

  // unique physical devices across resolved ARP neighbours and DHCP leases
  const macs = new Set();
  resolved.forEach(h => macs.add(h.mac.toLowerCase()));
  dhcp.forEach(d => { if (d.client_mac) macs.add(String(d.client_mac).toLowerCase()); });

  const arpCnt = document.getElementById('arp-cnt');
  if (arpCnt) arpCnt.textContent = resolved.length;
  const kh = document.getElementById('kpi-hosts');
  if (kh) kh.textContent = macs.size;

  const list = document.getElementById('arp-list');
  if (!list) return;
  const rows = [];
  resolved.forEach(h => rows.push(
    `<div class="feed-row ok"><span style="color:var(--emerald);">${esc(h.ip)}</span><span>${esc(h.mac)} [${esc(h.vendor || h.state || 'arp')}]</span></div>`));
  dhcp.forEach(d => rows.push(
    `<div class="feed-row ok"><span style="color:var(--violet);">${esc(d.client_ip || '')}</span><span>${esc(d.client_mac || '')} [dhcp:${esc(d.hostname || 'lease')}]</span></div>`));
  const unresolved = hosts.length - resolved.length;
  if (rows.length === 0) {
    list.innerHTML = '<div class="empty">AWAITING NEIGHBOR DISCOVERY...</div>';
  } else {
    list.innerHTML = rows.join('') +
      (unresolved > 0 ? `<div class="feed-row"><span style="color:var(--muted);">${unresolved} unresolved (ARP incomplete)</span><span></span></div>` : '');
  }
}

async function refreshArpHosts() {
  try {
    const res = await fetch('/api/arp/hosts');
    if (!res.ok) return;
    const d = await res.json();
    // authoritative current neighbour set — rebuild rather than accumulate
    Object.keys(arpMap).forEach(k => delete arpMap[k]);
    (d.hosts || []).forEach(h => { if (h.ip) arpMap[h.ip] = h; });
    renderHosts();
  } catch(e) {}
}

// ============= TARGET LOCK-ON & CROSSHAIR ENGINE =============
window.lockedTarget = null;

function lockTarget(bssid, ssid, channel, client='', event=null) {
  const clean = cleanSsid(ssid) || bssid;
  window.lockedTarget = { bssid: bssid.toLowerCase(), ssid: clean, channel, client };
  
  // Audio feedback: military double chime
  if (typeof playTargetLock === 'function') playTargetLock();
  
  // Tactical toast
  pushToast('TARGET ACQUIRED', `Locked: ${clean} [${bssid}] on CH ${channel || '?'}`, 'warn');
  
  // Update crosshair overlay
  const overlay = document.getElementById('target-lock-overlay');
  const label = document.getElementById('crosshair-label');
  if (overlay) {
    if (event && event.clientX && event.clientY) {
      overlay.style.left = event.clientX + 'px';
      overlay.style.top = event.clientY + 'px';
    } else {
      overlay.style.left = '50%';
      overlay.style.top = '35%';
    }
    if (label) label.textContent = `LOCKED: ${clean} CH${channel}`;
    overlay.classList.add('visible');
    setTimeout(() => { overlay.classList.remove('visible'); }, 3000);
  }
  
  // Sync to config store so Terminal and Daemons sync immediately!
  fetch('/api/config', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      TARGET_BSSID: bssid.toLowerCase(),
      TARGET_SSID: clean,
      TARGET_CHANNEL: String(channel || '6')
    })
  }).catch(() => {});
  
  updateLockedTargetDisplay();
  if (typeof syncApTable === 'function') syncApTable();
}

function updateLockedTargetDisplay() {
  if (!window.lockedTarget) return;
  const { bssid, ssid, channel } = window.lockedTarget;
  const tb = document.getElementById('overview-target-badge');
  if (tb) {
    tb.textContent = `TARGET: ⌖ ${ssid} [${bssid}] CH ${channel}`;
    tb.className = 'badge badge-red';
  }
  const st2meta = document.getElementById('st2-meta');
  if (st2meta) st2meta.textContent = `Target AP: ${ssid} [${bssid}] on CH ${channel}`;
  const st3meta = document.getElementById('st3-meta');
  if (st3meta) st3meta.textContent = `Rogue Beacon: '${ssid}' (Open AP) on CH ${channel}`;
}

function updateLockedTargetFromConfig(cfg) {
  if (cfg && cfg.TARGET_BSSID && cfg.TARGET_BSSID !== 'UNSET') {
    const bssid = cfg.TARGET_BSSID.toLowerCase();
    const clean = cleanSsid(cfg.TARGET_SSID) || bssid;
    const ch = cfg.TARGET_CHANNEL || '6';
    window.lockedTarget = { bssid, ssid: clean, channel: ch };
    updateLockedTargetDisplay();
    if (typeof syncApTable === 'function') syncApTable();
  }
}

async function executeFullKillChain() {
  if (!window.lockedTarget) {
    pushToast('LOCK TARGET FIRST', 'Select a target network in the table below before launching kill-chain', 'crit');
    return;
  }
  try {
    const res = await fetch('/api/campaign/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        bssid: window.lockedTarget.bssid,
        ssid: window.lockedTarget.ssid,
        channel: String(window.lockedTarget.channel || '6')
      })
    });
    const d = await res.json();
    if (d.ok) {
      pushToast('KILL-CHAIN ENGAGED', `Synchronizing Stages 1 -> 2 -> 3 on '${window.lockedTarget.ssid}'`, 'crit');
    } else {
      pushToast('CAMPAIGN FAILED', d.error || 'Failed to start kill-chain', 'crit');
    }
  } catch(e) {
    pushToast('NETWORK FAULT', e.message, 'crit');
  }
}

// Radar canvas click to lock-on
document.addEventListener('DOMContentLoaded', () => {
  setupRadarClick();
});

function setupRadarClick() {
  const radar = document.getElementById('radar-canvas');
  if (!radar) return;
  radar.style.cursor = 'crosshair';
  radar.addEventListener('click', (e) => {
    const rect = radar.getBoundingClientRect();
    const clickX = (e.clientX - rect.left) * (radar.width / rect.width);
    const clickY = (e.clientY - rect.top) * (radar.height / rect.height);
    const cx = radar.width / 2, cy = radar.height / 2;
    const maxR = Math.min(cx, cy) - 18;
    
    const aps = Object.values(apMap);
    let bestAp = null;
    let bestDist = 9999;
    aps.slice(0, 14).forEach((ap, idx) => {
      const rssi = Math.max(-96, Math.min(-35, parseRssi(ap.signal ?? ap.rssi_avg_dbm)));
      const distNorm = Math.max(0.18, Math.min(0.95, (-35 - rssi) / 65));
      const angle = (idx / Math.max(1, Math.min(aps.length, 14))) * Math.PI * 2 - Math.PI / 2;
      const x = cx + Math.cos(angle) * maxR * distNorm;
      const y = cy + Math.sin(angle) * maxR * distNorm;
      const d = Math.hypot(clickX - x, clickY - y);
      if (d < 25 && d < bestDist) {
        bestDist = d;
        bestAp = ap;
      }
    });
    if (bestAp) {
      lockTarget(bestAp.bssid, bestAp.ssid, bestAp.channel, '', e);
    }
  });
}



// ============= 3D CYBER-GRAPH TOPOLOGY ENGINE =============
let _camRotX = 0.45;
let _camRotY = -0.35;
let _isDragging3D = false;
let _prevMouseX = 0;
let _prevMouseY = 0;
let _particles3D = [];
let _3dPulseActive = false;
let _3dPulseTime = 0;

function reset3DCamera() {
  _camRotX = 0.45;
  _camRotY = -0.35;
}

function trigger3DAttackPulse() {
  _3dPulseActive = true;
  _3dPulseTime = Date.now();
  if (typeof playAttackStart === 'function') playAttackStart();
  pushToast('VECTOR PULSE', 'Transmitting simulated 3D vector burst', 'warn');
  setTimeout(() => { _3dPulseActive = false; }, 3500);
}

function init3DParticles() {
  _particles3D = [];
  for (let i = 0; i < 45; i++) {
    _particles3D.push({
      progress: Math.random(),
      speed: 0.008 + Math.random() * 0.015,
      path: Math.random() > 0.5 ? 'target_to_air' : 'air_to_client'
    });
  }
}
init3DParticles();

function draw3DCyberGraph(now) {
  const c = document.getElementById('cyber3d-canvas');
  if (!c) return;
  fitCanvas(c);
  const ctx = c.getContext('2d');
  const w = c.width, h = c.height;
  if (!w || !h) return;
  ctx.clearRect(0, 0, w, h);

  const cx = w / 2;
  const cy = h / 2 + 30;
  const scale = Math.min(w, h) * 0.42;

  // 3D Projection Helper (Isometric/Perspective)
  function project(x, y, z) {
    // Rotate Y
    const cosY = Math.cos(_camRotY), sinY = Math.sin(_camRotY);
    const x1 = x * cosY + z * sinY;
    const z1 = -x * sinY + z * cosY;
    // Rotate X
    const cosX = Math.cos(_camRotX), sinX = Math.sin(_camRotX);
    const y2 = y * cosX - z1 * sinX;
    const z2 = y * sinX + z1 * cosX;
    // Perspective division
    const fov = 3.2;
    const p = fov / (fov + z2 * 0.6);
    return {
      x: cx + x1 * scale * p,
      y: cy + y2 * scale * p,
      z: z2,
      scale: p
    };
  }

  // Draw 3D Grid Planes
  ctx.strokeStyle = 'rgba(0, 240, 255, 0.08)';
  ctx.lineWidth = 1;
  const gridSize = 1.2;
  const steps = 6;
  for (let i = -steps; i <= steps; i++) {
    const v = (i / steps) * gridSize;
    const p1 = project(-gridSize, 0.5, v);
    const p2 = project(gridSize, 0.5, v);
    ctx.beginPath(); ctx.moveTo(p1.x, p1.y); ctx.lineTo(p2.x, p2.y); ctx.stroke();
    const p3 = project(v, 0.5, -gridSize);
    const p4 = project(v, 0.5, gridSize);
    ctx.beginPath(); ctx.moveTo(p3.x, p3.y); ctx.lineTo(p4.x, p4.y); ctx.stroke();
  }

  // Define Nodes in 3D Space
  // Attacker Node (Air2Shell) at Center-Front
  const nodeAttacker = { name: 'AIR2SHELL C2', pos: [0, 0, 0.3], col: '#ff1e42', type: 'c2' };
  // Target AP at Upper-Right
  const targetApName = window.lockedTarget ? (window.lockedTarget.ssid || 'LOCKED AP') : 'TARGET AP';
  const nodeTargetAP = { name: targetApName, pos: [0.75, -0.4, -0.4], col: '#00f0ff', type: 'ap' };
  // Rogue AP at Upper-Left
  const nodeRogueAP = { name: 'ROGUE EVIL TWIN', pos: [-0.75, -0.35, -0.3], col: '#ffb000', type: 'rogue' };
  // Victim Clients
  const nodeClient1 = { name: 'TARGET CLIENT (VICTIM)', pos: [0.35, 0.25, -0.1], col: '#00ff88', type: 'client' };
  const nodeClient2 = { name: 'HOST B', pos: [-0.4, 0.35, 0.1], col: '#b066ff', type: 'client' };

  const nodes = [nodeAttacker, nodeTargetAP, nodeRogueAP, nodeClient1, nodeClient2];

  // Draw Laser Connections
  function drawLaser(n1, n2, col, width=1.5, dashed=false) {
    const p1 = project(...n1.pos);
    const p2 = project(...n2.pos);
    ctx.save();
    ctx.strokeStyle = col;
    ctx.lineWidth = width * p1.scale;
    if (dashed) ctx.setLineDash([6, 6]);
    ctx.beginPath();
    ctx.moveTo(p1.x, p1.y);
    ctx.lineTo(p2.x, p2.y);
    ctx.stroke();
    ctx.restore();
  }

  const isEngaged = document.body.classList.contains('engaged') || _3dPulseActive;
  
  // Links
  drawLaser(nodeTargetAP, nodeClient1, isEngaged ? 'rgba(255,30,66,0.35)' : 'rgba(0,240,255,0.4)', 1.2, isEngaged);
  drawLaser(nodeAttacker, nodeTargetAP, 'rgba(255,30,66,0.6)', isEngaged ? 2.5 : 1.2);
  drawLaser(nodeAttacker, nodeRogueAP, 'rgba(255,176,0,0.7)', 1.8);
  drawLaser(nodeRogueAP, nodeClient1, isEngaged ? 'rgba(0,255,136,0.85)' : 'rgba(255,176,0,0.3)', isEngaged ? 2.4 : 1.0);
  drawLaser(nodeAttacker, nodeClient2, 'rgba(176,102,255,0.4)', 1.0);

  // Animate Particles along Lasers
  _particles3D.forEach(pt => {
    pt.progress += pt.speed;
    if (pt.progress > 1) pt.progress = 0;
    let nStart, nEnd, pCol;
    if (pt.path === 'target_to_air') {
      nStart = nodeTargetAP; nEnd = nodeAttacker; pCol = '#ff1e42';
    } else {
      nStart = isEngaged ? nodeRogueAP : nodeTargetAP; nEnd = nodeClient1; pCol = isEngaged ? '#00ff88' : '#00f0ff';
    }
    const curX = nStart.pos[0] + (nEnd.pos[0] - nStart.pos[0]) * pt.progress;
    const curY = nStart.pos[1] + (nEnd.pos[1] - nStart.pos[1]) * pt.progress;
    const curZ = nStart.pos[2] + (nEnd.pos[2] - nStart.pos[2]) * pt.progress;
    const prj = project(curX, curY, curZ);
    ctx.beginPath();
    ctx.arc(prj.x, prj.y, 2.8 * prj.scale, 0, Math.PI * 2);
    ctx.fillStyle = pCol;
    ctx.shadowColor = pCol; ctx.shadowBlur = 8;
    ctx.fill(); ctx.shadowBlur = 0;
  });

  // Render 3D Spheres & Holographic Rings for Nodes
  nodes.forEach(nd => {
    const pr = project(...nd.pos);
    const r = (nd.type === 'c2' ? 10 : nd.type === 'ap' || nd.type === 'rogue' ? 8 : 6) * pr.scale;

    // Outer Orbit Ring
    ctx.strokeStyle = nd.col;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(pr.x, pr.y, r * 2.2 + Math.sin(now / 200 + nd.pos[0]) * 3, 0, Math.PI * 2);
    ctx.stroke();

    // Glowing Core
    ctx.beginPath();
    ctx.arc(pr.x, pr.y, r, 0, Math.PI * 2);
    ctx.fillStyle = nd.col;
    ctx.shadowColor = nd.col; ctx.shadowBlur = 14;
    ctx.fill(); ctx.shadowBlur = 0;

    // Label
    ctx.fillStyle = '#ffffff';
    ctx.font = 'bold 10px monospace';
    ctx.textAlign = 'center';
    ctx.fillText(nd.name, pr.x, pr.y - r - 8);
  });
}

// 3D Canvas Mouse Drag Controls
document.addEventListener('DOMContentLoaded', () => {
  const c3d = document.getElementById('cyber3d-canvas');
  if (!c3d) return;
  c3d.addEventListener('mousedown', (e) => {
    _isDragging3D = true;
    _prevMouseX = e.clientX;
    _prevMouseY = e.clientY;
  });
  window.addEventListener('mouseup', () => { _isDragging3D = false; });
  window.addEventListener('mousemove', (e) => {
    if (!_isDragging3D) return;
    const dx = e.clientX - _prevMouseX;
    const dy = e.clientY - _prevMouseY;
    _camRotY += dx * 0.008;
    _camRotX = Math.max(-0.8, Math.min(1.2, _camRotX + dy * 0.008));
    _prevMouseX = e.clientX;
    _prevMouseY = e.clientY;
  });
});


async function refreshSensors() {
  try {
    const res = await fetch('/api/modules');
    if (!res.ok) return;
    const d = await res.json();
    sensorStates = {};
    (d.modules || []).forEach(m => { sensorStates[m.module_id] = m; });

    const activePassive = PASSIVE_SENSORS.map(id => sensorStates[id]).filter(m => m && m.running);
    const strip = document.getElementById('sensor-strip');
    if (activePassive.length > 0) {
      strip.classList.add('active');
      strip.innerHTML = activePassive.map(m =>
        `<div class="sensor-chip"><span>●</span><span>${esc(m.module_id.toUpperCase())}</span><span style="opacity:0.65;">PID ${esc(m.pid || '-')}</span></div>`
      ).join('');
      document.getElementById('posture-rf').textContent = `RF SENSORS: ${activePassive.length} LIVE`;
      document.getElementById('posture-rf').className = 'posture-cell live-cyan';
    } else {
      strip.classList.remove('active');
      strip.innerHTML = '';
      document.getElementById('posture-rf').textContent = 'RF SENSORS: IDLE';
      document.getElementById('posture-rf').className = 'posture-cell';
    }

    updateAttackDock();
    // Wire ambient lighting to attack state
    const anyActive = ATTACK_DEFS.some(a => sensorStates[a.id]?.running);
    updateAmbientLighting(anyActive);
    // Audio for surges
    if (anyActive) startGeigerTicks(); else stopGeigerTicks();
    const matrix = document.getElementById('sensor-matrix');
    matrix.innerHTML = PASSIVE_SENSORS.map(id => {
      const m = sensorStates[id] || { module_id: id, name: id, description: 'Passive telemetry sensor', running: false, status: 'stopped' };
      return `<div class="hud-card" style="padding:11px;">
        <div class="card-hdr">
          <strong style="color:var(--text);">${esc(m.name)}</strong>
          <span class="badge ${m.running ? 'badge-green' : ''}">${m.running ? 'ACTIVE' : esc((m.status || 'IDLE').toUpperCase())}</span>
        </div>
        <div style="color:var(--muted);font-size:11px;">${esc(m.description)}</div>
        <div style="display:flex;justify-content:space-between;align-items:center;margin-top:4px;">
          <span style="color:var(--dim);font-size:10px;">PID: ${esc(m.pid || '-')} | ${esc(m.uptime_sec || 0)}s</span>
          <button class="btn ${m.running ? 'btn-crimson' : 'btn-emerald'}" style="padding:3px 9px;font-size:10px;" onclick="togglePassiveSensor('${esc(id)}')">${m.running ? 'STOP' : 'START'}</button>
        </div>
      </div>`;
    }).join('');
  } catch (e) {}
}

async function fetchErrors() {
  try {
    const res = await fetch('/api/errors?limit=30');
    if (!res.ok) return;
    const d = await res.json();
    const errs = d.errors || [];
    document.getElementById('rail-err-cnt').textContent = errs.length;
    const box = document.getElementById('errors-feed');
    if (errs.length === 0) {
      box.innerHTML = '<div class="empty">NO SYSTEM ERRORS RECORDED</div>';
      return;
    }
    box.innerHTML = errs.map(e =>
      `<div class="feed-row crit"><span style="color:var(--crimson);font-weight:800;">[${esc(e.module)}]</span><span style="flex:1;color:var(--muted);">${esc(e.reason)}</span></div>`
    ).join('');
  } catch (e) {}
}

async function clearErrors() {
  await fetch('/api/errors/clear', { method: 'POST' });
  fetchErrors();
}

// ============================================================================
// REAL-TIME CANVAS VISUALIZERS (RADAR + RF BELL SPECTRUM + WATERFALL + SCOPE)
// ============================================================================
function fitCanvas(c) {
  const w = c.clientWidth, h = c.clientHeight;
  if (w > 0 && h > 0 && (c.width !== w || c.height !== h)) { c.width = w; c.height = h; }
}

function drawRadar(now) {
  // Live per-network signal-strength bars (replaces the old decorative spinning
  // radar). Bar length = real RSSI, colour = signal quality, right-side meta = real
  // frame-rate + channel. Everything is captured telemetry: cover the antenna and the
  // bars shrink (lower RSSI/fps); unplug it and each AP goes stale and drops off.
  const c = document.getElementById('radar-canvas');
  fitCanvas(c);
  const ctx = c.getContext('2d');
  const w = c.width, h = c.height;
  if (!w || !h) return;
  ctx.clearRect(0, 0, w, h);

  const aps = liveAps()
    .map(a => ({ ...a, _rssi: parseRssi(a.signal ?? a.rssi_avg_dbm) }))
    .filter(a => !isNaN(a._rssi))
    .sort((a, b) => b._rssi - a._rssi)
    .slice(0, 9);

  const padL = 12, padR = 12, padT = 14, padB = 10;
  const labelW = 92, metaW = 88;
  const x0 = padL + labelW;
  const barMaxW = Math.max(40, w - x0 - padR - metaW);

  if (aps.length === 0) {
    ctx.fillStyle = 'rgba(120,140,170,0.55)';
    ctx.font = '12px monospace';
    ctx.textAlign = 'center';
    ctx.fillText('— NO RF IN RANGE  /  CHECK ANTENNA —', w / 2, h / 2);
    ctx.textAlign = 'left';
    return;
  }

  const rowH = Math.min(28, (h - padT - padB) / aps.length);
  const barH = Math.max(6, rowH * 0.46);
  const RSSI_MIN = -92, RSSI_MAX = -32;
  // One hue at three intensities for strength; alert red only for a surge.
  const colFor = (rssi, surge) => surge ? CLR.alert
    : rssi >= -55 ? CLR.accentHi
    : rssi >= -70 ? CLR.accent : CLR.accentDim;

  aps.forEach((ap, i) => {
    const cy = padT + i * rowH + rowH / 2;
    const rssi = Math.max(RSSI_MIN, Math.min(RSSI_MAX, ap._rssi));
    const norm = (rssi - RSSI_MIN) / (RSSI_MAX - RSSI_MIN);
    const len = Math.max(3, norm * barMaxW);
    const color = colFor(ap._rssi, ap.surge_detected);
    const name = (cleanSsid(ap.ssid) || ap.bssid || '?').slice(0, 13);
    const fps = Math.round(ap.frames_per_sec || 0);

    ctx.fillStyle = CLR.ink;
    ctx.font = '10.5px system-ui, "Segoe UI", sans-serif';
    ctx.textAlign = 'right';
    ctx.fillText(name, x0 - 8, cy + 3);

    ctx.fillStyle = CLR.track;
    ctx.fillRect(x0, cy - barH / 2, barMaxW, barH);

    ctx.fillStyle = color;
    ctx.fillRect(x0, cy - barH / 2, len, barH);

    ctx.textAlign = 'left';
    ctx.fillStyle = color;
    ctx.font = '10px ui-monospace, monospace';
    ctx.fillText(`${Math.round(ap._rssi)} dBm`, x0 + barMaxW + 8, cy + 1);
    ctx.fillStyle = ap.surge_detected ? CLR.alert : CLR.muted;
    ctx.font = '8.5px ui-monospace, monospace';
    ctx.fillText(`${fps} f/s · CH${ap.channel ?? '?'}`, x0 + barMaxW + 8, cy + 11);
  });
  ctx.textAlign = 'left';
}

function drawBellSpectrum() {
  const c = document.getElementById('bell-canvas');
  fitCanvas(c);
  const ctx = c.getContext('2d');
  const w = c.width, h = c.height;
  if (!w || !h) return;
  ctx.clearRect(0, 0, w, h);

  const padL = 34, padR = 12, padT = 14, padB = 20;
  const pw = w - padL - padR, ph = h - padT - padB;

  ctx.font = '9px monospace';
  ctx.textAlign = 'right';
  [-40, -60, -80, -100].forEach(dbm => {
    const y = padT + ((-30 - dbm) / 70) * ph;
    ctx.strokeStyle = CLR.grid;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.fillStyle = CLR.muted;
    ctx.fillText(dbm, padL - 5, y + 3);
  });

  ctx.textAlign = 'center';
  for (let ch = 1; ch <= 14; ch++) {
    const x = padL + ((ch - 1) / 13) * pw;
    ctx.fillStyle = (ch === 1 || ch === 6 || ch === 11) ? CLR.accent : CLR.dim || '#5b6472';
    ctx.fillText(`C${ch}`, x, h - 5);
  }

  liveAps().forEach((ap, idx) => {
    const ch = parseInt(ap.channel, 10);
    if (isNaN(ch) || ch < 1 || ch > 14) return;
    const rssi = Math.max(-98, Math.min(-32, parseRssi(ap.signal ?? ap.rssi_avg_dbm)));
    const col = ap.surge_detected ? CLR.alert : CLR.accent;
    const cx = padL + ((ch - 1) / 13) * pw;
    const py = padT + ((-30 - rssi) / 70) * ph;
    const by = padT + ph;
    const hw = (2.1 / 13) * pw;

    ctx.beginPath();
    ctx.moveTo(cx - hw, by);
    ctx.bezierCurveTo(cx - hw * 0.45, py, cx + hw * 0.45, py, cx + hw, by);
    ctx.closePath();
    ctx.fillStyle = ap.surge_detected ? 'rgba(224,107,120,0.16)' : 'rgba(90,160,214,0.14)';
    ctx.fill();
    ctx.strokeStyle = col; ctx.lineWidth = ap.surge_detected ? 2 : 1.3; ctx.stroke();

    ctx.fillStyle = ap.surge_detected ? CLR.alert : CLR.ink;
    ctx.font = '9px system-ui, "Segoe UI", sans-serif';
    ctx.fillText((cleanSsid(ap.ssid) || '?').slice(0, 10), cx, Math.max(padT + 8, py - 4));
  });
}

function tickWaterfall() {
  // Horizontal live spectrogram: time flows right -> left (newest column at the right
  // edge), vertical axis = channel (CH1 top .. CH14 bottom), colour = real per-channel
  // energy derived from live AP RSSI. No synthetic floor: with no live AP the whole
  // strip is the dark silence colour, so covering/removing the antenna visibly empties it.
  fitCanvas(wfCanvas);
  const w = wfCanvas.width, h = wfCanvas.height;
  if (!w || !h) return;
  const CW = 3;
  wfCtx.drawImage(wfCanvas, CW, 0, w - CW, h, 0, 0, w - CW, h);
  const img = wfCtx.createImageData(CW, h);
  const aps = liveAps();

  for (let y = 0; y < h; y++) {
    const chPos = 1 + (y / h) * 13;
    let energy = 0;
    for (const ap of aps) {
      const ch = parseInt(ap.channel, 10);
      if (isNaN(ch) || ch < 1 || ch > 14) continue;
      const dist = Math.abs(chPos - ch);
      if (dist < 2.2) {
        const rssi = parseRssi(ap.signal ?? ap.rssi_avg_dbm);
        if (isNaN(rssi)) continue;
        const norm = Math.max(0.15, Math.min(1, (rssi + 100) / 68));
        energy = Math.min(1, energy + Math.exp(-(dist * dist) / 0.85) * norm * (ap.surge_detected ? 1.1 : 0.72));
      }
    }
    // Silence ground -> accent ramp -> muted alert at the very top.
    let r = 11, g = 13, b = 16;
    if (energy > 0.8) { r = 224; g = 107; b = 120; }
    else if (energy > 0.1) {
      const t = Math.min(1, (energy - 0.1) / 0.7);
      r = Math.round(11 + (90 - 11) * t);
      g = Math.round(13 + (160 - 13) * t);
      b = Math.round(16 + (214 - 16) * t);
    }
    for (let dx = 0; dx < CW; dx++) {
      const i = (y * CW + dx) * 4;
      img.data[i] = r; img.data[i + 1] = g; img.data[i + 2] = b; img.data[i + 3] = 255;
    }
  }
  wfCtx.putImageData(img, w - CW, 0);
}

function drawOscilloscope() {
  const c = document.getElementById('osc-canvas');
  fitCanvas(c);
  const ctx = c.getContext('2d');
  const w = c.width, h = c.height;
  if (!w || !h) return;
  ctx.clearRect(0, 0, w, h);

  ctx.strokeStyle = CLR.grid;
  for (let y = 26; y < h - 10; y += 34) {
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
  }

  oscAlerts.forEach((flag, i) => {
    if (!flag) return;
    const x = (i / (OSC_LEN - 1)) * w;
    ctx.strokeStyle = 'rgba(224, 107, 120, 0.6)';
    ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(x, 18); ctx.lineTo(x, h - 10); ctx.stroke();
    ctx.setLineDash([]);
  });

  const maxV = Math.max(12, ...oscWifi, ...oscDns, ...oscArp);
  const trace = (arr, col, fill) => {
    ctx.beginPath();
    arr.forEach((v, i) => {
      const x = (i / (OSC_LEN - 1)) * w;
      const y = h - 12 - (v / maxV) * (h - 34);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = col; ctx.lineWidth = 1.9; ctx.stroke();
    ctx.lineTo(w, h - 12); ctx.lineTo(0, h - 12); ctx.closePath();
    const g = ctx.createLinearGradient(0, 14, 0, h - 12);
    g.addColorStop(0, fill); g.addColorStop(1, 'rgba(2,5,11,0)');
    ctx.fillStyle = g; ctx.fill();
  };

  // Wi-Fi traffic river reddens with real volume: cool when quiet, amber busy, red on
  // a flood (e.g. the DNS high-traffic phase pushing data frames up).
  const cur = oscWifi[OSC_LEN - 1];
  const hot = cur > 100, warm = cur > 45;
  const wifiCol = hot ? CLR.alert : warm ? CLR.accentHi : CLR.accent;
  const wifiFill = hot ? 'rgba(224,107,120,0.22)' : warm ? 'rgba(142,195,236,0.16)' : 'rgba(90,160,214,0.16)';
  trace(oscWifi, wifiCol, wifiFill);
  trace(oscDns, CLR.s2, 'rgba(138,160,200,0.14)');
  trace(oscArp, CLR.s3, 'rgba(127,138,153,0.14)');

  if (hot) {
    ctx.fillStyle = CLR.alert;
    ctx.font = 'bold 10px ui-monospace, monospace';
    ctx.textAlign = 'right';
    ctx.fillText('⚠ HIGH TRAFFIC', w - 10, 14);
    ctx.textAlign = 'left';
  }

  const fps = Math.round(oscWifi[OSC_LEN - 1]);
  document.getElementById('osc-badge').textContent = `${fps} FPS`;
  document.getElementById('kpi-fps').innerHTML = `${fps} <span style="font-size:11px;color:var(--muted);">FPS</span>`;
  document.getElementById('hw-fps').textContent = `${fps} FPS`;
  ctx.font = '10px ui-monospace, monospace';
  ctx.fillStyle = CLR.accent; ctx.fillText(`RF ${fps} f/s`, 10, 14);
  ctx.fillStyle = CLR.s2; ctx.fillText(`DNS ${Math.round(oscDns[OSC_LEN - 1])}`, 100, 14);
  ctx.fillStyle = CLR.s3; ctx.fillText(`ARP ${Math.round(oscArp[OSC_LEN - 1])}`, 170, 14);
}

function loop(now) {
  if (!document.hidden) {
    if (now - lastShift >= 120) {
      lastShift = now;
      pruneAps();
      // Real Wi-Fi traffic = summed frame-rate of all LIVE APs, recomputed every tick.
      // When frames stop arriving (antenna covered/removed) the APs age out and this
      // sum falls to zero on its own — no decay fudge, no synthetic floor.
      let wifiRate = 0;
      for (const ap of liveAps()) wifiRate += (ap.frames_per_sec || 0);
      oscWifi.push(wifiRate); oscWifi.shift();
      oscDns.push(liveDns); oscDns.shift();
      oscArp.push(liveArp); oscArp.shift();
      oscAlerts.push(false); oscAlerts.shift();
      // DNS/ARP arrive as discrete events; decay the per-tick accumulator quickly so a
      // burst (e.g. the DNS high-traffic phase) spikes and then falls back when it stops.
      liveDns *= 0.55; liveArp *= 0.55;
    }
    if (now - lastWf >= 90) { lastWf = now; tickWaterfall(); }
    drawRadar(now);
    drawBellSpectrum();
    drawOscilloscope();
  }
  requestAnimationFrame(loop);
}

// ============================================================================
// REAL-TIME SSE STREAM HANDLER
// ============================================================================
function handleEvent(data) {
  if (!data || typeof data !== 'object') return;

  if (data.event === 'hardware_status') {
    document.getElementById('hw-iface').textContent = data.connected ? (data.interface || 'READY') : 'NONE';
    if (!data.connected) {
      window._radioLost = true;
      pushToast('HARDWARE LOSS', 'Wireless adapter disconnected', 'crit');
    } else if (window._radioLost) {
      window._radioLost = false;
      pushToast('RADIO RECONNECTED', `Adapter back on ${data.interface || 'wireless'} — restoring modules...`, 'info');
    }
    return;
  }
  if (data.event === 'radio_auto_resumed') {
    const mods = Array.isArray(data.modules) ? data.modules : [];
    pushToast('AUTO-RESUMED', mods.length ? `Restarted after replug: ${mods.join(', ')}` : 'Previous modules restarted after replug', 'info');
    refreshSensors();
    updateAttackDock();
    return;
  }
  if (data.event === 'module_status') {
    refreshSensors();
  refreshArpHosts();
  updateAttackDock();
    return;
  }
  if (data.event === 'config_updated' && data.config) {
    if (typeof updateLockedTargetFromConfig === 'function') updateLockedTargetFromConfig(data.config);
    return;
  }
  if (data.event === 'campaign_update') {
    updateCampaignStrip(data);
    return;
  }
  if (data.event === 'airborne_metrics') {
    if (data.bssid && data.bssid !== 'broadcast/unknown') {
      const k = data.bssid.toLowerCase();
      apMap[k] = {
        ...apMap[k],
        lastTs: performance.now(),
        bssid: data.bssid,
        ssid: data.ssid && !String(data.ssid).includes('\\x00') ? data.ssid : (apMap[k]?.ssid || '<HIDDEN>'),
        channel: data.channel || '?',
        signal: data.rssi_avg_dbm !== null ? `${data.rssi_avg_dbm} dBm` : 'N/A',
        rssi_avg_dbm: data.rssi_avg_dbm,
        frames_per_sec: data.frames_per_sec,
        airborne_rate_kbps: data.airborne_rate_kbps,
        airtime_pct: data.airtime_pct,
        frames: data.frames,
        surge_detected: !!data.surge_detected
      };
      syncApTable();
    }
    if (data.surge_detected) {
      surgeTotal++;
      oscAlerts[OSC_LEN - 1] = true;
      animateCount(document.getElementById('kpi-surges'), surgeTotal);
      document.getElementById('hw-surges').textContent = surgeTotal;
      document.getElementById('alert-cnt').textContent = surgeTotal;
      const p = document.getElementById('posture-threat');
      p.textContent = 'THREAT: RF SURGE DETECTED';
      p.className = 'posture-cell alert-red';

      const msg = `Mgmt/Deauth burst on ${data.ssid || data.bssid} (CH ${data.channel})`;
      addFeed('IDS SURGE', msg, 'crit');
      pushToast('RF ANOMALY DETECTED', msg, 'crit');
      appendLog(`IDS_SURGE bssid=${data.bssid} ch=${data.channel}`);

      const al = document.getElementById('alerts-list');
      const emp = al.querySelector('.empty');
      if (emp) emp.remove();
      const r = document.createElement('div');
      r.className = 'feed-row crit';
      r.innerHTML = `<span style="color:var(--crimson);font-weight:800;">SURGE</span><span>${esc(msg)}</span>`;
      al.prepend(r);
      while (al.children.length > 30) al.lastChild.remove();
    }
  } else if (data.event === 'dns_query' || data.event === 'dns_packet') {
    liveDns += 4;
    dnsTotal++;
    document.getElementById('dns-cnt').textContent = dnsTotal;
    const box = document.getElementById('dns-list');
    const emp = box.querySelector('.empty');
    if (emp) emp.remove();
    const r = document.createElement('div');
    r.className = 'feed-row';
    r.innerHTML = `<span style="color:var(--violet);">${esc(data.qname || data.summary || '')}</span><span style="color:var(--muted);">${esc(data.client_ip || '')}</span>`;
    box.prepend(r);
    while (box.children.length > 35) box.lastChild.remove();
  } else if (data.event === 'arp_neighbor_entry' && data.ip) {
    liveArp += 3;
    arpMap[data.ip] = data;
    renderHosts();
  } else if (data.event === 'awareness_client_connected' && data.client_mac) {
    // A device associated to the Evil Twin AP and took a DHCP lease — a genuine
    // connected client, counted alongside resolved ARP neighbours.
    dhcpMap[String(data.client_mac).toLowerCase()] = data;
    liveArp += 2;
    if (typeof addFeed === 'function') addFeed('ROGUE AP CLIENT', `${data.hostname || data.client_mac} joined (${data.client_ip || '?'})`, 'warn');
    renderHosts();
  } else if (data.event === 'error_recorded') {
    pushToast(`SYS ERROR: ${data.module}`, data.reason || 'Error recorded', 'crit');
    fetchErrors();
  }
}

function connectSSE() {
  const sse = new EventSource('/events');
  sse.onopen = () => {
    document.getElementById('conn-led').className = 'led online';
    const txt = document.getElementById('conn-txt');
    if (txt) { txt.textContent = 'ONLINE (LIVE SYNC)'; txt.style.color = 'var(--emerald)'; }
  };
  sse.onmessage = (e) => {
    if (_wsConn && _wsConn.readyState === WebSocket.OPEN) return;
    try { handleEvent(JSON.parse(e.data)); } catch (err) {}
  };
  sse.onerror = () => {
    document.getElementById('conn-led').className = 'led';
    const txt = document.getElementById('conn-txt');
    if (txt) { txt.textContent = 'RECONNECTING...'; txt.style.color = 'var(--amber)'; }
  };
}

setInterval(() => {
  document.getElementById('posture-clock').textContent = 'UTC ' + new Date().toISOString().slice(11, 19);
}, 1000);

// ---- Captive-portal DNS toggle (DNS_CAPTIVE_ALL) ----
let _captiveOn = false;
function setCaptiveBtn(on) {
  _captiveOn = !!on;
  const btn = document.getElementById('captive-btn');
  if (!btn) return;
  btn.textContent = _captiveOn ? 'CAPTIVE: ON' : 'CAPTIVE: OFF';
  btn.classList.toggle('btn-crimson', _captiveOn);
}
async function toggleCaptive() {
  const next = _captiveOn ? '0' : '1';
  try {
    await fetch('/api/config', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ DNS_CAPTIVE_ALL: next }),
    });
    setCaptiveBtn(next === '1');
    // Apply live: if the DNS service is already running, restart it so the new
    // dnsmasq wildcard config takes effect immediately.
    let dnsRunning = false;
    try {
      const r = await fetch('/api/modules');
      if (r.ok) {
        const data = await r.json();
        dnsRunning = (data.modules || []).some(m => m.module_id === 'dns_service' && m.running);
      }
    } catch (e) {}
    if (dnsRunning) {
      await fetch('/api/modules/dns_service/restart', { method: 'POST' });
    }
  } catch (e) {}
}

async function boot() {
  try {
    const cfg = await fetch('/api/config');
    if (cfg.ok) {
      const c = await cfg.json();
      setCaptiveBtn((c.DNS_CAPTIVE_ALL || '') === '1');
      if (typeof updateLockedTargetFromConfig === 'function') updateLockedTargetFromConfig(c);
      if (c.MON_IFACE || c.LAB_IFACE) document.getElementById('hw-iface').textContent = c.MON_IFACE || c.LAB_IFACE;
      if (c.TARGET_CHANNEL) document.getElementById('hw-chan').textContent = `CH ${c.TARGET_CHANNEL}`;
    }
  } catch (e) {}
  try {
    const snap = await fetch('/api/snapshot');
    if (snap.ok) {
      const s = await snap.json();
      (s.events || []).forEach(ev => handleEvent(ev));
    }
  } catch (e) {}
  refreshSensors();
  refreshArpHosts();
  updateAttackDock();
  fetchErrors();
  scanSpectrum();
  connectSSE();
  connectWS();
  pollCampaign();
  requestAnimationFrame(loop);
  setInterval(refreshSensors, 3000);
  setInterval(refreshArpHosts, 4000);
}
// ============= COMMAND PALETTE ENGINE =============
const CMD_PALETTE_COMMANDS = [
  { icon: '🔴', title: 'Step 1 — Start: Deauth Lab', desc: 'Wireless: beacon + deauth frame runner', action: () => toggleAttack('lab_demo') },
  { icon: '🟠', title: 'Step 2 — Start: Rogue AP (Evil Twin)', desc: 'Wireless: open awareness AP with DHCP', action: () => toggleAttack('evil_twin') },
  { icon: '🟣', title: 'Step 3 — Start: DNS Spoofer', desc: 'On AP: override port 53 with dnsmasq', action: () => toggleAttack('dns_service') },
  { icon: '🟡', title: 'Step 4 — Start: ARP Cache Poison', desc: 'LAN: L2 neighbor hijack + MITM', action: () => toggleAttack('arp_spoof') },
  { icon: '🔵', title: 'Step 5 — Start: NAT Routing', desc: 'LAN: iptables IP forwarding + NAT', action: () => toggleAttack('net_forward') },
  { icon: '🟢', title: 'Step 6 — Start: ADB Mirror', desc: 'Impact: Android test device screen link', action: () => toggleAttack('device_link') },
  { icon: '⛔', title: 'DISARM ALL', desc: 'Stop all running offensive operations', action: () => stopAllAttacks() },
  { icon: '📡', title: 'View: RF Spectrum', desc: 'Switch to spectrum analyzer view', action: () => switchView('spectrum', null) },
  { icon: '🛰', title: 'View: Sensors & IDS', desc: 'Switch to passive sensors view', action: () => switchView('sensors', null) },
  { icon: '🏠', title: 'View: Overview', desc: 'Return to main overview dashboard', action: () => switchView('overview', null) },
  { icon: '🎯', title: 'Campaign: Auto Kill-Chain', desc: 'Open automated campaign launcher', action: () => openCampaignDialog() },
  { icon: '🟡', title: 'ARP: Active Subnet Sweep', desc: 'Scan /24 subnet for active LAN targets', action: () => triggerArpSweep() },
  { icon: '⚡', title: 'ARP: Poison LAN Target', desc: 'Select and poison LAN host cache', action: () => triggerArpSweep() },
  { icon: '🌐', title: 'DNS: Clone Portal & Spoof', desc: 'Fetch target login URL & rewrite forms for capture', action: () => openClonePortalDialog() },
];
let _cmdSelected = 0;
let _filteredCmds = [...CMD_PALETTE_COMMANDS];
let _paletteOpen = false;

function openCmdPalette() {
  _paletteOpen = true;
  const overlay = document.getElementById('cmd-palette-overlay');
  if (overlay) overlay.classList.add('open');
  const inp = document.getElementById('cmd-palette-input');
  if (inp) { inp.value = ''; inp.focus(); }
  _filteredCmds = [...CMD_PALETTE_COMMANDS];
  _cmdSelected = 0;
  renderCmdResults();
}

function closeCmdPalette(e) {
  _paletteOpen = false;
  const overlay = document.getElementById('cmd-palette-overlay');
  if (overlay) overlay.classList.remove('open');
}

function filterCmds(query) {
  const q = query.toLowerCase().replace(/^[:>]/, '');
  _filteredCmds = q ? CMD_PALETTE_COMMANDS.filter(c =>
    c.title.toLowerCase().includes(q) || c.desc.toLowerCase().includes(q)
  ) : [...CMD_PALETTE_COMMANDS];
  _cmdSelected = 0;
  renderCmdResults();
}

function renderCmdResults() {
  const el = document.getElementById('cmd-results');
  if (!el) return;
  el.innerHTML = _filteredCmds.map((c, i) => `
    <div class="cmd-result-item ${i === _cmdSelected ? 'selected' : ''}" onclick="execCmd(${i})">
      <div class="cmd-result-icon" style="background:rgba(255,255,255,0.05)">${c.icon}</div>
      <div>
        <div class="cmd-result-title">${esc(c.title)}</div>
        <div class="cmd-result-desc">${esc(c.desc)}</div>
      </div>
    </div>
  `).join('');
}

function cmdKeydown(e) {
  if (e.key === 'Escape') { closeCmdPalette(null); return; }
  if (e.key === 'ArrowDown') { _cmdSelected = Math.min(_cmdSelected + 1, _filteredCmds.length - 1); renderCmdResults(); e.preventDefault(); }
  if (e.key === 'ArrowUp') { _cmdSelected = Math.max(_cmdSelected - 1, 0); renderCmdResults(); e.preventDefault(); }
  if (e.key === 'Enter') { execCmd(_cmdSelected); }
}

function execCmd(idx) {
  closeCmdPalette(null);
  const cmd = _filteredCmds[idx];
  if (cmd && cmd.action) cmd.action();
}

// Keyboard listener for opening palette
document.addEventListener('keydown', (e) => {
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') {
    if (e.key === 'Escape' && _paletteOpen) closeCmdPalette(null);
    return;
  }
  if ((e.key === ':' || e.key === ' ') && !_paletteOpen) {
    e.preventDefault();
    openCmdPalette();
  }
  if (e.key === 'Escape' && _paletteOpen) closeCmdPalette(null);
});

// ============= CAMPAIGN MANAGER =============
let _campaignPollInterval = null;


// ============= CLONE PORTAL & DNS SPOOFER =============
// ============= ARP ACTIVE SUBNET SWEEP =============
async function triggerArpSweep() {
  pushToast('ARP SWEEP', 'Transmitting active ARP who-has broadcast across /24 subnet...', 'info');
  try {
    await fetch('/api/arp/scan', { method: 'POST' });
    setTimeout(refreshArpHosts, 1500);
    setTimeout(refreshArpHosts, 3500);
  } catch(e) {
    pushToast('NETWORK FAULT', e.message, 'crit');
  }
}

// ============= DYNAMIC PORTAL CLONER MODAL =============
let _clonerLastAutoDomain = '';

function openClonerModal() {
  const overlay = document.getElementById('cloner-modal');
  if (overlay) overlay.classList.add('open');
  const statusBox = document.getElementById('cloner-status-box');
  if (statusBox) statusBox.style.display = 'none';
  const urlInp = document.getElementById('cloner-url-input');
  if (urlInp) { updateClonerDomain(urlInp.value); setTimeout(() => urlInp.focus(), 50); }
}

function closeClonerModal(e) {
  const overlay = document.getElementById('cloner-modal');
  if (overlay) overlay.classList.remove('open');
}

// Auto-fill the spoofed DNS domain from the URL's hostname,
// unless the operator has manually edited the domain field.
function updateClonerDomain(value) {
  const domInp = document.getElementById('cloner-domain-input');
  if (!domInp) return;
  let host = '';
  try {
    host = new URL(/^https?:\/\//i.test(value) ? value : 'http://' + value).hostname;
  } catch(e) { return; }
  if (!host) return;
  if (!domInp.value.trim() || domInp.value === _clonerLastAutoDomain) {
    domInp.value = host;
    _clonerLastAutoDomain = host;
  }
}

async function executeCloneFromModal() {
  const urlInp = document.getElementById('cloner-url-input');
  const domInp = document.getElementById('cloner-domain-input');
  const statusBox = document.getElementById('cloner-status-box');
  const submitBtn = document.getElementById('cloner-submit-btn');
  const url = (urlInp?.value || '').trim();
  const domain = (domInp?.value || '').trim();
  if (!url) {
    if (urlInp) urlInp.focus();
    return;
  }
  const showStatus = (msg, color) => {
    if (!statusBox) return;
    statusBox.style.display = 'block';
    statusBox.style.color = color;
    statusBox.textContent = msg;
  };
  if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = '⏳ CLONING...'; }
  showStatus('Fetching target and rewriting forms...', 'var(--cyan)');
  pushToast('CLONING PORTAL', `Fetching and rewriting forms for ${url}...`, 'info');
  try {
    const res = await fetch('/api/dns/clone', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ url, domain: domain || undefined })
    });
    const d = await res.json();
    if (d.ok) {
      showStatus(`✓ Staged '${d.title}' [${d.domain}] · ${d.forms_rewritten} forms · ${d.flow_type || 'flow adapted'}`, 'var(--emerald, #34d399)');
      pushToast('PORTAL CLONED', `Staged '${d.title}' [${d.domain}]. Rewrote ${d.forms_rewritten} forms. DNS armed!`, 'warn');
      if (typeof playTargetLock === 'function') playTargetLock();
      if (!sensorStates['dns_service']?.running) {
        toggleAttack('dns_service');
      }
      setTimeout(closeClonerModal, 1800);
    } else {
      showStatus(`✖ ${d.error || 'Failed to clone URL'}`, 'var(--red, #ff1e42)');
      pushToast('CLONE FAILED', d.error || 'Failed to clone URL', 'crit');
    }
  } catch(e) {
    showStatus(`✖ ${e.message}`, 'var(--red, #ff1e42)');
    pushToast('NETWORK FAULT', e.message, 'crit');
  } finally {
    if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = 'STAGE PORTAL & ARM DNS'; }
  }
}

async function openClonePortalDialog() {
  const url = prompt('Target Login URL to clone (e.g. http://192.168.1.1/login or http://portal.local):', 'http://192.168.1.1/login.html');
  if (!url) return;
  pushToast('CLONING PORTAL', `Fetching and rewriting forms for ${url}...`, 'info');
  try {
    const res = await fetch('/api/dns/clone', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({url})
    });
    const d = await res.json();
    if (d.ok) {
      pushToast('PORTAL CLONED', `Staged '${d.title}' [${d.domain}]. Rewrote ${d.forms_rewritten} forms. DNS armed!`, 'warn');
      if (typeof playTargetLock === 'function') playTargetLock();
      if (!sensorStates['dns_service']?.running) {
        toggleAttack('dns_service');
      }
    } else {
      pushToast('CLONE FAILED', d.error || 'Failed to clone URL', 'crit');
    }
  } catch(e) {
    pushToast('NETWORK FAULT', e.message, 'crit');
  }
}


async function startCampaign(bssid, ssid, channel, client='') {
  try {
    const res = await fetch('/api/campaign/start', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({bssid, ssid, channel, client})
    });
    const d = await res.json();
    if (d.ok) {
      pushToast('CAMPAIGN LAUNCH', `Kill-chain initiated: ${ssid} [${bssid}]`, 'warn');
      playAttackStart();
      startCampaignPoll();
    } else {
      pushToast('CAMPAIGN ERROR', d.error || 'Failed to start campaign', 'crit');
    }
  } catch(e) {}
}

async function abortCampaign() {
  try {
    await fetch('/api/campaign/abort', {method: 'POST'});
    pushToast('CAMPAIGN ABORT', 'Kill-chain campaign aborted', 'warn');
    playAttackStop();
    stopCampaignPoll();
    hideCampaignStrip();
  } catch(e) {}
}

function startCampaignPoll() {
  stopCampaignPoll();
  _campaignPollInterval = setInterval(pollCampaign, 2500);
}

function stopCampaignPoll() {
  if (_campaignPollInterval) { clearInterval(_campaignPollInterval); _campaignPollInterval = null; }
}

async function pollCampaign() {
  try {
    const res = await fetch('/api/campaign/status');
    const d = await res.json();
    updateCampaignStrip(d);
    if (d.state === 'complete' || d.state === 'aborted' || d.state === 'idle') {
      stopCampaignPoll();
      setTimeout(hideCampaignStrip, 3000);
    }
  } catch(e) {}
}

function updateCampaignStrip(d) {
  const strip = document.getElementById('campaign-strip');
  const badge = document.getElementById('campaign-state-badge');
  const info = document.getElementById('campaign-info');
  if (!strip) return;
  if (!d || d.state === 'idle') { hideCampaignStrip(); return; }
  strip.classList.add('visible');
  if (badge) badge.textContent = (d.state || 'UNKNOWN').toUpperCase();
  const last = d.timeline && d.timeline.length ? d.timeline[d.timeline.length - 1] : null;
  if (info) info.textContent = last ? last.note : `Target: ${d.target_ssid || '?'} [${d.target_bssid || '?'}]`;
}

function hideCampaignStrip() {
  const strip = document.getElementById('campaign-strip');
  if (strip) strip.classList.remove('visible');
}

function openCampaignDialog() {
  // Find selected AP from apMap or prompt
  const apKeys = Object.keys(window.apMap || {});
  if (apKeys.length === 0) {
    pushToast('NO TARGETS', 'No APs detected yet. Run RF scan first.', 'warn');
    return;
  }
  const firstAp = (window.apMap || {})[apKeys[0]] || {};
  const bssid = prompt('Target BSSID (MAC):', firstAp.bssid || '');
  if (!bssid) return;
  const ssid = prompt('Target SSID:', firstAp.ssid || '');
  if (!ssid) return;
  const ch = prompt('Target Channel:', firstAp.channel || '6');
  if (!ch) return;
  startCampaign(bssid, ssid, ch);
}

// ============= AMBIENT LIGHTING SYSTEM =============
function updateAmbientLighting(anyAttackActive) {
  if (anyAttackActive) {
    document.body.classList.add('engaged');
    startGeigerTicks();
  } else {
    document.body.classList.remove('engaged');
    stopGeigerTicks();
  }
}

// ============= WEBSOCKET CONNECTION (parallel to SSE) =============
let _wsConn = null;
let _wsReconnectTimer = null;

async function connectWS() {
  try {
    let wsPort = (parseInt(location.port, 10) || (location.protocol === 'https:' ? 443 : 80)) + 1;
    try {
      const r = await fetch('/api/ws_port');
      if (r.ok) {
        const info = await r.json();
        if (info.ws_port) wsPort = info.ws_port;
        if (info.sim_mode) {
          const rfEl = document.getElementById('posture-rf');
          if (rfEl) rfEl.textContent = 'MODE: SIMULATION (--sim)';
        }
      }
    } catch (_) {}
    const wsProto = location.protocol === 'https:' ? 'wss' : 'ws';
    const wsUrl = `${wsProto}://${location.hostname}:${wsPort}/ws`;
    const ws = new WebSocket(wsUrl);
    ws.onopen = () => {
      _wsConn = ws;
      const led = document.getElementById('ws-led');
      const txt = document.getElementById('ws-txt');
      if (led) led.classList.add('ws-on');
      if (txt) txt.textContent = 'WS';
    };
    ws.onmessage = (e) => {
      try { handleEvent(JSON.parse(e.data)); } catch(err) {}
    };
    ws.onclose = ws.onerror = () => {
      _wsConn = null;
      const led = document.getElementById('ws-led');
      if (led) led.classList.remove('ws-on');
      if (!_wsReconnectTimer) {
        _wsReconnectTimer = setTimeout(() => { _wsReconnectTimer = null; connectWS(); }, 5000);
      }
    };
  } catch(e) {}
}

boot();

/* ===== boot sequence + count-up (was the 2nd inline block) ===== */
/* ---- Signature layer helpers: count-up KPIs + boot sequence ---- */
function animateCount(el, to) {
  if (!el) return;
  to = Number(to); if (!isFinite(to)) return;
  const from = Number(el.getAttribute('data-v')) || 0;
  el.setAttribute('data-v', to);
  if (from === to) { el.textContent = to; return; }
  const t0 = performance.now(), dur = 550;
  (function step(t) {
    const p = Math.min(1, (t - t0) / dur);
    el.textContent = Math.round(from + (to - from) * (1 - Math.pow(1 - p, 3)));
    if (p < 1) requestAnimationFrame(step);
  })(t0);
}

async function verifyDefense() {
  try {
    const res = await fetch('/api/defense/verify');
    if (!res.ok) throw new Error('Defense endpoint unreachable');
    const data = await res.json();
    const c = data.checks || {};
    const alerts = [];
    if (c.duplicate_ssid_alert) {
      alerts.push('ROGUE AP ALERT: Duplicate SSID (' + c.duplicate_ssids.map(x => x.ssid).join(', ') + ')');
    }
    if (c.arp_spoof_alert) {
      alerts.push('ARP ANOMALY: Shared MAC across multiple IPs');
    }
    if (c.ip_forward === '1') {
      alerts.push('KERNEL: ip_forward=1 active');
    }
    const summary = alerts.length
      ? alerts.join(' | ')
      : `NOMINAL — No Rogue SSID or ARP anomalies detected (DNS target: ${c.dns_target_domain || 'portal.lab'})`;
    pushToast('PURPLE-TEAM DEFENSE VERIFY', summary, alerts.length ? 'crit' : 'info');
  } catch (err) {
    pushToast('DEFENSE CHECK FAILED', err.message, 'crit');
  }
}

function exportLabReport() {
  window.open('/api/report/export', '_blank');
  pushToast('LAB REPORT', 'Exporting academic evidence bundle (JSON)...', 'info');
}

(async function runBootSequence() {
  const seq = document.getElementById('boot-seq');
  if (!seq) return;
  const checks = [...document.querySelectorAll('#boot-checks .boot-check')];
  let healthy = false;
  try {
    const r = await fetch('/health', { cache: 'no-store' });
    healthy = r.ok;
  } catch (_) {
    healthy = false;
  }
  checks.forEach((c, i) => {
    setTimeout(() => {
      if (!healthy && i === checks.length - 1) {
        const badge = c.querySelector('.ok');
        if (badge) { badge.textContent = 'OFFLINE'; badge.style.color = 'var(--crimson)'; }
      }
      c.classList.add('show');
    }, 150 + i * 180);
  });
  const bar = document.getElementById('boot-bar-fill');
  if (bar) setTimeout(() => { bar.style.width = '100%'; }, 100);
  const total = 150 + checks.length * 180 + 350;
  setTimeout(() => { seq.classList.add('done'); setTimeout(() => seq.remove(), 500); }, total);
})();
