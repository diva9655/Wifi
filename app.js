/* ==========================================================================
   NetPulse ESP32 — Real Flask + SQLite REST API Dashboard Client
   NO FAKE / SIMULATED DATA — Connects strictly to live backend endpoints
   ========================================================================== */

(() => {
  'use strict';

  const VIEW_META = {
    home: { title: 'Overview', subtitle: 'Real Flask + SQLite Telemetry • No Fake Data' },
    dashboard: { title: 'Network Monitoring Dashboard', subtitle: 'Wi-Fi gateway latency vs Internet latency & measured throughput' },
    live: { title: 'Live History & SQLite Logs', subtitle: 'Stored real measurements and 4-tier quality rating' },
    esp32: { title: 'ESP32 & Backend API', subtitle: 'Hardware status, Wi-Fi metadata & REST API configuration' },
    optimization: { title: 'Optimization Advisor', subtitle: 'Root-cause diagnostics separating Wi-Fi from ISP latency' }
  };

  const DEFAULT_API = (window.location.protocol === 'http:' || window.location.protocol === 'https:')
    ? window.location.origin
    : 'http://localhost:5000';

  const state = {
    activeView: 'home',
    apiBase: (localStorage.getItem('netpulse_api_base') || DEFAULT_API).replace(/\/+$/, ''),
    pollSeconds: Math.max(1, Number(localStorage.getItem('netpulse_poll_sec')) || 3),
    autoRefresh: true,
    backendOnline: false,
    testingPing: false,
    testingSpeed: false,

    statusData: null,
    networkData: null,
    historyData: null,
    suggestionsData: null,
    logs: []
  };

  let pollTimer = null;
  let resizeRaf = null;

  /* ------------------------------------------------------------------------
     Helpers
     ------------------------------------------------------------------------ */
  const $ = (id) => document.getElementById(id);
  const clamp = (v, min, max) => Math.max(min, Math.min(max, v));
  const fmtNum = (v, digits = 1) => (v === null || v === undefined || Number.isNaN(Number(v)) ? '--' : Number(v).toFixed(digits));
  const fmtTimeShort = (iso) => {
    if (!iso) return '--:--:--';
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? String(iso).slice(11, 19) : d.toTimeString().slice(0, 8);
  };
  const fmtUptime = (secs) => {
    if (secs === null || secs === undefined) return '--';
    const h = String(Math.floor(secs / 3600)).padStart(2, '0');
    const m = String(Math.floor((secs % 3600) / 60)).padStart(2, '0');
    const s = String(secs % 60).padStart(2, '0');
    return `${h}:${m}:${s}`;
  };
  const escapeHtml = (str) => String(str).replace(/[&<>"']/g, (m) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[m]));

  function ratingKey(rating) {
    const r = String(rating || 'No Data').toLowerCase();
    if (r === 'excellent') return 'excellent';
    if (r === 'good') return 'good';
    if (r === 'average') return 'average';
    if (r === 'poor') return 'poor';
    return 'nodata';
  }

  function diagnosisLabel(code) {
    const map = {
      wifi_link_issue: 'Local Wi-Fi Link Issue',
      isp_or_wan_issue: 'ISP / WAN Latency Issue',
      bandwidth_congestion: 'Bandwidth Bottleneck',
      optimal: 'Optimal Performance',
      awaiting_data: 'Awaiting Data'
    };
    return map[code] || (code || 'Pending');
  }

  function showToast(message, type = 'info') {
    const c = $('toastContainer');
    if (!c) return;
    const t = document.createElement('div');
    t.className = `toast ${type}`;
    const dot = type === 'success' ? '#10b981' : type === 'warn' ? '#f59e0b' : type === 'error' ? '#ef4444' : '#00d4ff';
    t.innerHTML = `<span style="width:8px;height:8px;border-radius:50%;background:${dot};flex-shrink:0;"></span><span>${escapeHtml(message)}</span>`;
    c.appendChild(t);
    setTimeout(() => {
      t.style.opacity = '0';
      t.style.transition = 'opacity 0.25s ease';
      setTimeout(() => t.remove(), 260);
    }, 3400);
  }

  function addLog(message, level = 'info') {
    state.logs.unshift({ time: new Date().toTimeString().slice(0, 8), level, message });
    if (state.logs.length > 50) state.logs.pop();
    const list = $('eventLogList');
    if (!list) return;
    if (!state.logs.length) {
      list.innerHTML = `<div class="log-entry"><span class="log-time">--:--:--</span><span class="log-level info">idle</span><span class="muted">Log cleared.</span></div>`;
      return;
    }
    list.innerHTML = state.logs.slice(0, 25).map((l) => `
      <div class="log-entry">
        <span class="log-time">${l.time}</span>
        <span class="log-level ${l.level}">${l.level}</span>
        <span>${escapeHtml(l.message)}</span>
      </div>
    `).join('');
  }

  /* ------------------------------------------------------------------------
     API Fetching Layer
     ------------------------------------------------------------------------ */
  async function apiFetch(path, options = {}) {
    const url = `${state.apiBase}${path}`;
    const res = await fetch(url, {
      ...options,
      headers: { ...(options.headers || {}) }
    });
    const text = await res.text();
    let json = null;
    try { json = text ? JSON.parse(text) : {}; } catch (_) {}
    if (!res.ok) {
      throw new Error((json && json.error) || `HTTP ${res.status} on ${path}`);
    }
    return json;
  }

  async function syncAllFromBackend(showSuccessToast = false) {
    try {
      const [statusData, networkData, historyData, suggestionsData] = await Promise.all([
        apiFetch('/api/status'),
        apiFetch('/api/network'),
        apiFetch('/api/history?limit=40'),
        apiFetch('/api/suggestions')
      ]);

      const wasOffline = !state.backendOnline;
      state.backendOnline = true;
      state.statusData = statusData;
      state.networkData = networkData;
      state.historyData = historyData;
      state.suggestionsData = suggestionsData;

      if (wasOffline) {
        addLog(`Connected to Flask backend at ${state.apiBase}`, 'success');
      }
      if (showSuccessToast) {
        showToast('Synced latest real data from Flask API', 'success');
      }
    } catch (err) {
      if (state.backendOnline) {
        addLog(`Backend connection lost: ${err.message}`, 'critical');
      }
      state.backendOnline = false;
      if (showSuccessToast) {
        showToast(`Cannot reach Flask backend (${state.apiBase})`, 'error');
      }
    }
    renderAll();
  }

  async function runRealPingTest() {
    if (state.testingPing) return;
    state.testingPing = true;
    const btns = ['runPingTestBtn', 'homeRunPingBtn', 'livePingNowBtn', 'optPingBtn'].map($).filter(Boolean);
    btns.forEach((b) => (b.disabled = true));
    showToast('Running real ICMP ping to gateway & 8.8.8.8...', 'info');
    addLog('Triggered POST /api/measure/ping (real OS ping)', 'info');

    try {
      const res = await apiFetch('/api/measure/ping', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ count: 4, internet_host: '8.8.8.8' })
      });
      const gw = res.results?.wifi_gateway;
      const net = res.results?.internet;
      const msg = `Ping saved — Wi-Fi: ${gw?.reachable ? gw.latency_ms + ' ms' : 'N/A'} | Internet: ${net?.reachable ? net.latency_ms + ' ms' : 'unreachable'}`;
      addLog(msg, 'success');
      showToast(msg, 'success');
      await syncAllFromBackend(false);
    } catch (err) {
      addLog(`Ping test failed: ${err.message}`, 'critical');
      showToast(`Ping failed: ${err.message}`, 'error');
    } finally {
      btns.forEach((b) => (b.disabled = false));
      state.testingPing = false;
    }
  }

  async function runRealSpeedTest() {
    if (state.testingSpeed) return;
    state.testingSpeed = true;
    const btn = $('runSpeedTestBtn');
    const panel = $('speedTestPanel');
    btn.disabled = true;
    panel.classList.remove('hidden');

    const DL_BYTES = 524288; // 512 KB real download
    const UL_BYTES = 262144; // 256 KB real upload

    $('speedTestPhase').textContent = 'Testing Real HTTP Download Throughput...';
    $('speedTestBar').style.width = '25%';
    $('speedTestPct').textContent = '25%';
    $('stDown').textContent = '-- Mbps';
    $('stUp').textContent = '-- Mbps';
    $('stBytes').textContent = `${Math.round(DL_BYTES / 1024)} KB`;
    addLog('Started real HTTP binary download/upload speed test against Flask LAN server', 'info');

    try {
      // 1. Real Download Test
      const t0 = performance.now();
      const dlRes = await fetch(`${state.apiBase}/api/speedtest/download?bytes=${DL_BYTES}&t=${Date.now()}`, { cache: 'no-store' });
      if (!dlRes.ok) throw new Error(`Download failed (HTTP ${dlRes.status})`);
      const dlBuf = await dlRes.arrayBuffer();
      const dlMs = Math.max(1, performance.now() - t0);
      const dlMbps = Number((((dlBuf.byteLength * 8) / ((dlMs / 1000) * 1_000_000))).toFixed(2));

      $('stDown').textContent = `${dlMbps} Mbps`;
      $('speedTestPhase').textContent = 'Testing Real HTTP Upload Throughput...';
      $('speedTestBar').style.width = '65%';
      $('speedTestPct').textContent = '65%';
      $('stBytes').textContent = `${Math.round(UL_BYTES / 1024)} KB`;

      // 2. Real Upload Test
      const ulPayload = new Uint8Array(UL_BYTES);
      ulPayload.fill(0x41);
      const t1 = performance.now();
      const ulRes = await fetch(`${state.apiBase}/api/speedtest/upload`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: ulPayload
      });
      if (!ulRes.ok) throw new Error(`Upload failed (HTTP ${ulRes.status})`);
      const ulMs = Math.max(1, performance.now() - t1);
      const ulMbps = Number((((UL_BYTES * 8) / ((ulMs / 1000) * 1_000_000))).toFixed(2));

      $('stUp').textContent = `${ulMbps} Mbps`;
      $('speedTestBar').style.width = '90%';
      $('speedTestPct').textContent = '90%';

      // 3. Persist real results into SQLite via POST /api/bandwidth
      await apiFetch('/api/bandwidth', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          device_id: 'browser-lan-client',
          name: 'Browser LAN Speedtest',
          download_mbps: dlMbps,
          upload_mbps: ulMbps,
          bytes_downloaded: dlBuf.byteLength,
          bytes_uploaded: UL_BYTES,
          test_duration_ms: Math.round(dlMs + ulMs),
          test_method: 'browser_http_speedtest',
          target_url: `${state.apiBase}/api/speedtest`
        })
      });

      $('speedTestPhase').textContent = 'Real Speed Test Saved to SQLite';
      $('speedTestBar').style.width = '100%';
      $('speedTestPct').textContent = '100%';
      addLog(`Real LAN test saved: ${dlMbps} Mbps Down / ${ulMbps} Mbps Up`, 'success');
      showToast(`Saved: ${dlMbps}↓ / ${ulMbps}↑ Mbps (LAN → Flask)`, 'success');
      await syncAllFromBackend(false);
    } catch (err) {
      addLog(`Speed test failed: ${err.message}`, 'critical');
      showToast(`Speed test failed: ${err.message}`, 'error');
      $('speedTestPhase').textContent = 'Speed Test Failed';
    } finally {
      btn.disabled = false;
      state.testingSpeed = false;
      setTimeout(() => { if (!state.testingSpeed) panel.classList.add('hidden'); }, 4500);
    }
  }

  /* ------------------------------------------------------------------------
     HiDPI HTML5 Canvas Charts (with honest empty-state text)
     ------------------------------------------------------------------------ */
  function setupCanvas(canvas) {
    if (!canvas || !canvas.parentElement) return null;
    const rect = canvas.parentElement.getBoundingClientRect();
    const w = Math.max(140, Math.floor(rect.width));
    const h = Math.max(120, Math.floor(rect.height));
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { ctx, w, h };
  }

  function drawEmptyState(ctx, w, h, text) {
    ctx.fillStyle = '#647fa3';
    ctx.font = '13px Inter, -apple-system, sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, w / 2, h / 2);
  }

  function drawMultiLineChart(canvasId, seriesList, emptyText) {
    const info = setupCanvas($(canvasId));
    if (!info) return;
    const { ctx, w, h } = info;

    const validSeries = seriesList.filter((s) => s.data && s.data.length > 0);
    if (!validSeries.length) {
      drawEmptyState(ctx, w, h, emptyText);
      return;
    }

    const pad = { top: 18, right: 16, bottom: 26, left: 44 };
    const cw = w - pad.left - pad.right;
    const ch = h - pad.top - pad.bottom;

    let maxVal = 10;
    let maxLen = 1;
    validSeries.forEach((s) => {
      maxLen = Math.max(maxLen, s.data.length);
      s.data.forEach((v) => { if (v !== null && v > maxVal) maxVal = v; });
    });
    const maxY = Math.ceil((maxVal * 1.2) / 10) * 10 || 10;
    const yToPx = (val) => pad.top + ch - (clamp(val, 0, maxY) / maxY) * ch;

    ctx.font = '11px "JetBrains Mono", Consolas, monospace';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    for (let i = 0; i <= 4; i++) {
      const val = (maxY * i) / 4;
      const y = yToPx(val);
      ctx.strokeStyle = 'rgba(56, 189, 248, 0.1)';
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(w - pad.right, y);
      ctx.stroke();
      ctx.fillStyle = '#647fa3';
      ctx.fillText(`${Math.round(val)}`, pad.left - 8, y);
    }

    validSeries.forEach((s) => {
      const pts = s.data.map((v, i) => ({
        x: maxLen === 1 ? pad.left + cw / 2 : pad.left + (cw * i) / (maxLen - 1),
        y: yToPx(v)
      }));

      if (pts.length > 1) {
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(pts[0].x, pts[0].y);
        for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i].x, pts[i].y);
        ctx.strokeStyle = s.color;
        ctx.lineWidth = 2.4;
        ctx.shadowColor = s.color;
        ctx.shadowBlur = 8;
        ctx.stroke();
        ctx.restore();
      }

      pts.forEach((p) => {
        ctx.beginPath();
        ctx.arc(p.x, p.y, pts.length === 1 ? 5 : 3, 0, Math.PI * 2);
        ctx.fillStyle = '#ffffff';
        ctx.fill();
        ctx.strokeStyle = s.color;
        ctx.lineWidth = 2;
        ctx.stroke();
      });
    });
  }

  function renderCharts() {
    if (state.activeView !== 'dashboard') return;
    const h = state.historyData;
    const wifiPts = (h?.wifi_latency || []).map((r) => r.latency_ms);
    const netPts = (h?.internet_latency || []).map((r) => r.latency_ms);
    drawMultiLineChart('dashLatencyCompareChart', [
      { data: wifiPts, color: '#00d4ff' },
      { data: netPts, color: '#f59e0b' }
    ], 'No real latency readings stored yet.');

    const dlPts = (h?.bandwidth || []).filter((r) => r.download_mbps !== null).map((r) => r.download_mbps);
    const ulPts = (h?.bandwidth || []).filter((r) => r.upload_mbps !== null).map((r) => r.upload_mbps);
    drawMultiLineChart('dashBandwidthChart', [
      { data: dlPts, color: '#10b981' },
      { data: ulPts, color: '#6366f1' }
    ], 'No real bandwidth tests stored yet.');
  }

  /* ------------------------------------------------------------------------
     UI Renderer
     ------------------------------------------------------------------------ */
  function renderAll() {
    const net = state.networkData;
    const st = state.statusData;
    const sug = state.suggestionsData;
    const hist = state.historyData;

    const espOnline = Boolean(st?.esp32_connected);
    const dev = net?.device || st?.device || null;
    const wlat = net?.wifi_latency || null;
    const ilat = net?.internet_latency || null;
    const bw = net?.bandwidth || null;
    const perf = net?.performance || { rating: 'No Data', score: null, diagnosis: 'awaiting_data', summary: 'Connect Flask backend to view real data.', warnings: [] };
    const rKey = ratingKey(perf.rating);

    // Topbar & Sidebar
    $('globalQualityChip').className = `status-chip ${rKey}`;
    $('globalQualityLabel').textContent = perf.rating;
    $('globalEspDot').className = `chip-dot ${espOnline ? 'live' : 'offline'}`;
    $('globalEspLabel').textContent = !state.backendOnline ? 'API: Offline' : (espOnline ? 'ESP32: Online' : 'ESP32: Offline');

    $('sidebarBackendDot').className = `status-indicator ${state.backendOnline ? 'online' : 'offline'}`;
    $('sidebarBackendTitle').textContent = state.backendOnline ? 'Flask API Online' : 'Flask API Offline';
    $('sidebarEspMeta').textContent = !state.backendOnline
      ? `Unreachable: ${state.apiBase}`
      : (espOnline ? `ESP32 online • ${dev?.ip_address || ''}` : `ESP32: ${st?.esp32_state || 'offline'}`);

    const warnCount = perf.warnings?.length || 0;
    const navAlert = $('navAlertCount');
    navAlert.textContent = String(warnCount);
    navAlert.classList.toggle('zero', warnCount === 0);

    // Alert Banner
    const banner = $('performanceAlertBanner');
    if (!state.backendOnline) {
      banner.classList.remove('hidden');
      banner.classList.add('critical');
      $('performanceAlertText').textContent = `Flask backend unreachable at ${state.apiBase}. Run "python backend/app.py" to collect real telemetry.`;
      $('bannerActionBtn').textContent = 'API Settings';
      $('bannerActionBtn').onclick = () => navigateTo('esp32');
    } else if (rKey === 'poor' || rKey === 'average') {
      banner.classList.remove('hidden');
      banner.classList.toggle('critical', rKey === 'poor');
      $('performanceAlertText').textContent = perf.warnings?.[0] || perf.summary;
      $('bannerActionBtn').textContent = 'View Suggestions';
      $('bannerActionBtn').onclick = () => navigateTo('optimization');
    } else {
      banner.classList.add('hidden');
    }

    // Home
    $('homeBackendStatus').textContent = state.backendOnline ? 'Online' : 'Offline';
    $('homeBackendStatus').className = `strip-value ${state.backendOnline ? 'status-ok' : 'status-bad'}`;
    $('homeEspStatus').textContent = espOnline ? 'Online' : (st?.esp32_state === 'offline' ? 'Offline' : 'Waiting');
    $('homeEspStatus').className = `strip-value ${espOnline ? 'status-ok' : 'status-warn'}`;
    $('homeWifiLat').textContent = wlat ? `${fmtNum(wlat.latency_ms)} ms` : '-- ms';
    $('homeNetLat').textContent = ilat ? `${fmtNum(ilat.latency_ms)} ms` : '-- ms';
    $('homeRating').textContent = perf.rating;

    // Dashboard KPIs
    $('dashLastUpdated').textContent = state.backendOnline ? `Synced: ${new Date().toTimeString().slice(0, 8)}` : 'API Offline';
    $('dashWifiLatVal').textContent = wlat ? fmtNum(wlat.latency_ms) : '--';
    $('dashWifiJitter').textContent = wlat?.jitter_ms != null ? `±${fmtNum(wlat.jitter_ms)} ms` : '±-- ms';
    $('dashWifiLatBar').style.width = wlat ? `${clamp((wlat.latency_ms / 100) * 100, 5, 100)}%` : '0%';
    $('dashWifiTarget').textContent = wlat ? `${wlat.target_host} (${wlat.source})` : 'Target: waiting';
    $('dashWifiStatus').textContent = !wlat ? 'No Data' : (wlat.is_high_latency ? 'High' : 'Healthy');
    $('dashWifiStatus').className = `kpi-trend ${!wlat ? '' : (wlat.is_high_latency ? 'negative' : 'positive')}`;

    $('dashNetLatVal').textContent = ilat ? fmtNum(ilat.latency_ms) : '--';
    $('dashNetLoss').textContent = ilat ? `Loss ${fmtNum(ilat.packet_loss_pct)}%` : 'Loss --%';
    $('dashNetLatBar').style.width = ilat ? `${clamp((ilat.latency_ms / 150) * 100, 5, 100)}%` : '0%';
    $('dashNetTarget').textContent = ilat ? `${ilat.target_host} (${ilat.source})` : 'Target: 8.8.8.8';
    $('dashNetStatus').textContent = !ilat ? 'No Data' : (ilat.is_high_latency ? 'High' : 'Healthy');
    $('dashNetStatus').className = `kpi-trend ${!ilat ? '' : (ilat.is_high_latency ? 'negative' : 'positive')}`;

    $('dashDownloadVal').textContent = bw?.download_mbps != null ? fmtNum(bw.download_mbps, 2) : '--';
    $('dashDownloadBar').style.width = bw?.download_mbps != null ? `${clamp((bw.download_mbps / 50) * 100, 4, 100)}%` : '0%';
    $('dashBwMethod').textContent = bw?.test_method || 'Not Tested';
    $('dashDownloadStatus').textContent = bw?.download_mbps != null ? 'Measured' : '--';
    $('dashDownloadStatus').className = `kpi-trend ${bw?.download_mbps != null ? 'positive' : ''}`;

    $('dashUploadVal').textContent = bw?.upload_mbps != null ? fmtNum(bw.upload_mbps, 2) : '--';
    $('dashUploadBar').style.width = bw?.upload_mbps != null ? `${clamp((bw.upload_mbps / 30) * 100, 4, 100)}%` : '0%';
    $('dashRssiPill').textContent = dev?.rssi_dbm != null ? `RSSI ${dev.rssi_dbm}` : 'RSSI --';
    $('dashUploadStatus').textContent = bw?.upload_mbps != null ? 'Measured' : '--';
    $('dashUploadStatus').className = `kpi-trend ${bw?.upload_mbps != null ? 'positive' : ''}`;

    // Secondary Cards
    const rssi = dev?.rssi_dbm;
    const rssiPct = rssi != null ? Math.round(clamp(((rssi + 92) / 57) * 100, 5, 100)) : 0;
    $('dashRssiBig').textContent = rssi != null ? rssi : '--';
    $('dashRssiBar').style.width = `${rssiPct}%`;
    $('dashRssiBadge').textContent = rssi == null ? 'No Data' : (rssi >= -65 ? 'Strong' : rssi >= -75 ? 'Fair' : 'Weak');
    $('dashRssiBadge').className = `badge-status ${rssi == null ? 'idle' : (rssi >= -65 ? 'ok' : rssi >= -75 ? 'warn' : 'crit')}`;

    $('dashDiagText').textContent = diagnosisLabel(perf.diagnosis);
    $('dashDiagSummary').textContent = perf.summary;
    $('dashDiagBadge').textContent = perf.rating;
    $('dashDiagBadge').className = `badge-status ${rKey === 'excellent' || rKey === 'good' ? 'ok' : rKey === 'average' ? 'warn' : rKey === 'poor' ? 'crit' : 'idle'}`;

    $('dashScoreVal').textContent = perf.score != null ? perf.score : '--';
    $('dashScoreBar').style.width = perf.score != null ? `${perf.score}%` : '0%';
    $('dashScoreBadge').textContent = perf.rating;
    $('dashScoreBadge').className = $('dashDiagBadge').className;

    // Live History View
    $('liveStatusBanner').className = `card live-status-banner ${rKey}`;
    $('liveOrbScore').textContent = perf.score != null ? perf.score : '--';
    $('liveQualityPill').textContent = perf.rating;
    $('liveQualityPill').className = `quality-pill ${rKey}`;
    $('liveStatusHeadline').textContent = diagnosisLabel(perf.diagnosis);
    $('liveStatusSummary').textContent = perf.summary;

    $('tierExcellent').classList.toggle('active', rKey === 'excellent');
    $('tierGood').classList.toggle('active', rKey === 'good');
    $('tierAverage').classList.toggle('active', rKey === 'average');
    $('tierPoor').classList.toggle('active', rKey === 'poor');

    const latRows = [...(hist?.latency_all || [])].reverse();
    $('historyLatCount').textContent = `${latRows.length} rows`;
    $('latencyTableBody').innerHTML = latRows.length
      ? latRows.slice(0, 20).map((r) => `
          <tr>
            <td class="mono">${fmtTimeShort(r.measured_at)}</td>
            <td><span class="type-tag ${r.latency_type === 'internet' ? 'internet' : 'wifi'}">${escapeHtml(r.latency_type)}</span></td>
            <td class="mono">${escapeHtml(r.target_host)}</td>
            <td class="mono"><strong>${fmtNum(r.latency_ms)}</strong></td>
            <td class="mono">${r.jitter_ms != null ? fmtNum(r.jitter_ms) + ' ms' : '--'}</td>
            <td class="mono">${fmtNum(r.packet_loss_pct)}%</td>
            <td>${escapeHtml(r.source)}</td>
          </tr>
        `).join('')
      : `<tr><td colspan="7" class="muted center-cell">No latency readings stored yet. Run a real ping test or connect ESP32.</td></tr>`;

    const bwRows = [...(hist?.bandwidth || [])].reverse();
    $('historyBwCount').textContent = `${bwRows.length} rows`;
    $('bandwidthTableBody').innerHTML = bwRows.length
      ? bwRows.slice(0, 20).map((r) => `
          <tr>
            <td class="mono">${fmtTimeShort(r.measured_at)}</td>
            <td class="mono">${escapeHtml(r.device_id)}</td>
            <td class="mono"><strong>${r.download_mbps != null ? fmtNum(r.download_mbps, 2) : '--'}</strong></td>
            <td class="mono"><strong>${r.upload_mbps != null ? fmtNum(r.upload_mbps, 2) : '--'}</strong></td>
            <td class="mono">${r.test_duration_ms != null ? r.test_duration_ms : '--'}</td>
            <td>${escapeHtml(r.test_method)}</td>
          </tr>
        `).join('')
      : `<tr><td colspan="6" class="muted center-cell">No bandwidth tests stored yet. Click "Run LAN Speed Test" or connect ESP32.</td></tr>`;

    // ESP32 & API View
    $('backendStatusBadge').textContent = state.backendOnline ? 'Online' : 'Offline';
    $('backendStatusBadge').className = `badge-status ${state.backendOnline ? 'ok' : 'crit'}`;
    if (st?.database?.counts) {
      const c = st.database.counts;
      $('dbCountsSummary').value = `${c.latency_readings} lat / ${c.bandwidth_readings} bw / ${c.devices} dev`;
    } else {
      $('dbCountsSummary').value = '--';
    }
    $('espHealthPulse').className = `pulse-dot ${espOnline ? 'online' : 'offline'}`;
    $('espStateText').textContent = espOnline ? 'Online' : (st?.esp32_state === 'offline' ? 'Offline (Timeout)' : 'Never Connected');
    $('espDeviceId').textContent = dev?.device_id || '--';
    $('espLastSeen').textContent = st?.last_seen_seconds_ago != null ? `${st.last_seen_seconds_ago}s ago` : '--';
    $('espUptime').textContent = fmtUptime(dev?.uptime_sec);
    $('espHeap').textContent = dev?.free_heap_kb != null ? `${dev.free_heap_kb} KB` : '--';
    $('espTemp').textContent = dev?.chip_temp_c != null ? `${dev.chip_temp_c} °C` : '--';
    $('espFirmware').textContent = dev?.firmware || '--';

    $('wifiSsid').textContent = dev?.ssid || '--';
    $('wifiBssid').textContent = dev?.bssid || '--';
    $('wifiIp').textContent = dev?.ip_address || '--';
    $('wifiGateway').textContent = dev?.gateway_ip || '--';
    $('wifiSubnet').textContent = dev?.subnet_mask || '--';
    $('wifiDns').textContent = dev?.dns_server || '--';
    $('wifiChannel').textContent = dev?.channel != null ? `CH ${dev.channel} (${dev.frequency_mhz || '?'} MHz)` : '--';
    $('wifiRssi').textContent = dev?.rssi_dbm != null ? `${dev.rssi_dbm} dBm` : '--';
    $('wifiMac').textContent = dev?.mac_address || '--';
    $('wifiSecurity').textContent = dev?.security || '--';

    $('liveJsonViewer').textContent = JSON.stringify(net || { error: 'Backend offline' }, null, 2);

    // Optimization View
    const score = sug?.score;
    $('optScoreNum').textContent = score != null ? score : '--';
    const gaugeColor = rKey === 'excellent' ? '#10b981' : rKey === 'good' ? '#38bdf8' : rKey === 'average' ? '#f59e0b' : rKey === 'poor' ? '#ef4444' : '#647fa3';
    $('optGauge').style.background = `conic-gradient(${gaugeColor} 0% ${score || 0}%, rgba(255,255,255,0.08) ${score || 0}% 100%)`;
    $('optRatingTitle').textContent = `Rating: ${sug?.rating || 'No Data'}`;
    $('optSummaryText').textContent = sug?.summary || 'Waiting for Flask backend.';
    $('optDiagBadge').textContent = `Diagnosis: ${diagnosisLabel(sug?.diagnosis)}`;
    $('optWarnCount').textContent = `${sug?.warnings?.length || 0} Warning${(sug?.warnings?.length || 0) === 1 ? '' : 's'}`;

    const sugList = sug?.suggestions || [];
    $('suggestionsBadge').textContent = `${sugList.length} Item${sugList.length === 1 ? '' : 's'}`;
    $('suggestionsList').innerHTML = sugList.length
      ? sugList.map((s) => `
          <div class="suggestion-item ${s.severity === 'info' ? 'tip' : s.severity}">
            <div class="sug-body">
              <h4>
                <span>${escapeHtml(s.title)}</span>
                <span class="badge-status ${s.severity === 'critical' ? 'crit' : s.severity === 'warning' ? 'warn' : s.severity === 'good' ? 'ok' : 'idle'}">${escapeHtml(s.severity)}</span>
              </h4>
              <p>${escapeHtml(s.description)}</p>
              <span class="sug-impact">${escapeHtml(s.impact || '')}</span>
            </div>
          </div>
        `).join('')
      : `<div class="suggestion-item tip"><div class="sug-body"><h4>No Suggestions Yet</h4><p>Start the Flask backend and collect real measurements to generate recommendations.</p></div></div>`;

    renderCharts();
  }

  /* ------------------------------------------------------------------------
     Navigation & Events
     ------------------------------------------------------------------------ */
  function navigateTo(view) {
    if (!VIEW_META[view]) return;
    state.activeView = view;
    document.querySelectorAll('.view').forEach((v) => v.classList.remove('active'));
    $(`view-${view}`).classList.add('active');
    document.querySelectorAll('.nav-item, .bottom-nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
    $('topbarTitle').textContent = VIEW_META[view].title;
    $('topbarSubtitle').textContent = VIEW_META[view].subtitle;
    $('sidebar').classList.remove('open');
    $('sidebarBackdrop').classList.remove('open');
    requestAnimationFrame(() => renderCharts());
  }

  function startPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => {
      if (state.autoRefresh) syncAllFromBackend(false);
    }, state.pollSeconds * 1000);
  }

  function bindEvents() {
    document.querySelectorAll('.nav-item, .bottom-nav-item').forEach((b) => b.addEventListener('click', () => navigateTo(b.dataset.view)));
    document.querySelectorAll('[data-goto]').forEach((el) => el.addEventListener('click', () => navigateTo(el.dataset.goto)));
    $('brandLogoBtn').addEventListener('click', () => navigateTo('home'));
    $('globalEspChip').addEventListener('click', () => navigateTo('esp32'));
    $('mobileMenuBtn').addEventListener('click', () => {
      $('sidebar').classList.add('open');
      $('sidebarBackdrop').classList.add('open');
    });
    $('sidebarBackdrop').addEventListener('click', () => {
      $('sidebar').classList.remove('open');
      $('sidebarBackdrop').classList.remove('open');
    });

    $('toggleAutoRefreshBtn').addEventListener('click', () => {
      state.autoRefresh = !state.autoRefresh;
      $('pollPauseIcon').classList.toggle('hidden', !state.autoRefresh);
      $('pollPlayIcon').classList.toggle('hidden', state.autoRefresh);
      showToast(state.autoRefresh ? 'Auto-refresh resumed' : 'Auto-refresh paused', 'info');
    });

    ['sidebarRefreshBtn', 'liveRefreshBtn', 'optRefreshBtn', 'testApiBtn'].forEach((id) => {
      $(id).addEventListener('click', () => syncAllFromBackend(true));
    });
    ['runPingTestBtn', 'homeRunPingBtn', 'livePingNowBtn', 'optPingBtn'].forEach((id) => {
      $(id).addEventListener('click', runRealPingTest);
    });
    $('runSpeedTestBtn').addEventListener('click', runRealSpeedTest);
    $('clearLogsBtn').addEventListener('click', () => { state.logs = []; addLog('Log cleared.', 'info'); });

    $('apiBaseUrl').value = state.apiBase;
    $('pollIntervalSec').value = state.pollSeconds;
    $('apiConfigForm').addEventListener('submit', (e) => {
      e.preventDefault();
      state.apiBase = ($('apiBaseUrl').value.trim() || DEFAULT_API).replace(/\/+$/, '');
      state.pollSeconds = clamp(Number($('pollIntervalSec').value) || 3, 1, 60);
      localStorage.setItem('netpulse_api_base', state.apiBase);
      localStorage.setItem('netpulse_poll_sec', String(state.pollSeconds));
      startPolling();
      syncAllFromBackend(true);
    });

    $('copyPayloadBtn').addEventListener('click', () => {
      navigator.clipboard?.writeText($('liveJsonViewer').textContent)
        .then(() => showToast('JSON copied to clipboard', 'success'))
        .catch(() => showToast('Copy failed', 'error'));
    });

    $('exportDataBtn').addEventListener('click', () => $('exportModal').classList.remove('hidden'));
    $('openEndpointsModalBtn').addEventListener('click', () => $('endpointsModal').classList.remove('hidden'));
    document.querySelectorAll('[data-close-modal]').forEach((b) => {
      b.addEventListener('click', () => $(b.dataset.closeModal).classList.add('hidden'));
    });
    document.querySelectorAll('.modal-backdrop').forEach((bd) => {
      bd.addEventListener('click', (e) => { if (e.target === bd) bd.classList.add('hidden'); });
    });

    $('downloadCsvBtn').addEventListener('click', () => {
      window.open(`${state.apiBase}/api/report?format=csv`, '_blank');
      $('exportModal').classList.add('hidden');
    });
    $('downloadJsonBtn').addEventListener('click', async () => {
      try {
        const rep = await apiFetch('/api/report?format=json');
        const blob = new Blob([JSON.stringify(rep, null, 2)], { type: 'application/json' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = 'esp32-network-report.json';
        a.click();
        URL.revokeObjectURL(url);
        showToast('Downloaded JSON report', 'success');
      } catch (err) {
        showToast(`Export failed: ${err.message}`, 'error');
      }
      $('exportModal').classList.add('hidden');
    });

    window.addEventListener('resize', () => {
      if (resizeRaf) cancelAnimationFrame(resizeRaf);
      resizeRaf = requestAnimationFrame(() => renderCharts());
    });
  }

  function init() {
    bindEvents();
    addLog(`Initialized Real API client targeting ${state.apiBase}`, 'info');
    syncAllFromBackend(false);
    startPolling();
  }

  document.addEventListener('DOMContentLoaded', init);
})();
