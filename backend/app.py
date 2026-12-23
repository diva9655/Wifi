"""
=============================================================================
Wi-Fi Latency and Network Bandwidth Optimization Using ESP32
Single-File Flask Backend + SQLite Database + Performance Analyzer + REST API
=============================================================================

Features:
  - Auto-creates SQLite database (devices, latency_readings, bandwidth_readings, analysis_logs)
  - Tracks ESP32 online/offline status via real heartbeat & telemetry timestamps
  - Clearly separates Wi-Fi (gateway/LAN) latency from Internet (WAN) latency
  - Measures genuine latency via OS ICMP ping (Windows / Linux / macOS)
  - Provides real binary HTTP download/upload endpoints for authentic throughput tests
  - Classifies network quality as: Excellent, Good, Average, or Poor
  - Generates root-cause optimization suggestions (Wi-Fi vs ISP vs Bandwidth)
  - NO fake / simulated / random data anywhere in the backend!

Run:
  pip install -r backend/requirements.txt
  python backend/app.py
"""

from __future__ import annotations

import csv
import io
import os
import platform
import re
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException

try:
    from flask_cors import CORS
    HAS_FLASK_CORS = True
except ImportError:
    HAS_FLASK_CORS = False


# =============================================================================
# 1. CONFIGURATION
# =============================================================================
BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent
DB_PATH = BASE_DIR / "network_monitor.db"

ESP32_TIMEOUT_SECONDS = int(os.environ.get("ESP32_TIMEOUT_SECONDS", "30"))
SERVER_HOST = os.environ.get("HOST", "0.0.0.0")
SERVER_PORT = int(os.environ.get("PORT", "5000"))

# Latency thresholds (in milliseconds)
THRESHOLDS = {
    "wifi_latency_warn": 25.0,     # Local hop (ESP32 -> Wi-Fi router)
    "wifi_latency_high": 60.0,
    "internet_latency_warn": 50.0, # Full hop (ESP32/PC -> 8.8.8.8)
    "internet_latency_high": 100.0,
    "jitter_warn": 8.0,
    "packet_loss_warn": 1.0,
    "packet_loss_high": 3.0,
    "rssi_warn": -68,              # dBm
    "rssi_poor": -78,
    "download_target_mbps": 15.0,  # Realistic ESP32 LAN HTTP baseline target
    "upload_target_mbps": 8.0,
}

# Pre-allocated deterministic payload chunk for real HTTP download speedtests
SPEEDTEST_CHUNK = (b"NETPULSE-ESP32-THROUGHPUT-TEST-BLOCK-0123456789ABCDEF" * 16)[:1024]
MAX_SPEEDTEST_BYTES = 4 * 1024 * 1024  # 4 MB safety cap


app = Flask(__name__, static_folder=str(FRONTEND_DIR), static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024  # 8 MB max upload for speedtests

if HAS_FLASK_CORS:
    CORS(app)
else:
    @app.after_request
    def add_cors_headers(response: Response) -> Response:
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Device-Id"
        return response


# =============================================================================
# 2. TIME & VALIDATION HELPERS
# =============================================================================
def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_iso_age_seconds(iso_str: str | None) -> float | None:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
    except ValueError:
        return None


def safe_float(value: Any, name: str, min_val: float = 0.0, max_val: float | None = None, required: bool = False) -> float | None:
    if value is None or value == "":
        if required:
            raise ValueError(f"Missing required numeric field '{name}'.")
        return None
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Field '{name}' must be a valid number.") from exc
    if num < min_val:
        raise ValueError(f"Field '{name}' must be >= {min_val}.")
    if max_val is not None and num > max_val:
        raise ValueError(f"Field '{name}' must be <= {max_val}.")
    return round(num, 2)


def safe_int(value: Any, name: str, min_val: int | None = None, max_val: int | None = None) -> int | None:
    if value is None or value == "":
        return None
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Field '{name}' must be an integer.") from exc
    if min_val is not None and num < min_val:
        raise ValueError(f"Field '{name}' must be >= {min_val}.")
    if max_val is not None and num > max_val:
        raise ValueError(f"Field '{name}' must be <= {max_val}.")
    return num


def channel_to_freq_mhz(channel: int | None) -> int | None:
    if channel is None:
        return None
    if 1 <= channel <= 13:
        return 2407 + channel * 5
    if channel == 14:
        return 2484
    return None


def require_json_body(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({
                "status": "error",
                "error": "Request body must be valid JSON object with Content-Type: application/json."
            }), 400
        return func(data, *args, **kwargs)
    return wrapper


# =============================================================================
# 3. DATABASE MANAGEMENT (SQLite)
# =============================================================================
def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db() -> None:
    """Create SQLite database tables and indexes if they do not already exist."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL UNIQUE,
                name TEXT DEFAULT 'ESP32 Wi-Fi Monitor',
                ip_address TEXT,
                gateway_ip TEXT,
                subnet_mask TEXT,
                dns_server TEXT,
                mac_address TEXT,
                ssid TEXT,
                bssid TEXT,
                channel INTEGER,
                rssi_dbm INTEGER,
                tx_power_dbm REAL,
                security TEXT,
                firmware TEXT,
                free_heap_kb INTEGER,
                chip_temp_c REAL,
                uptime_sec INTEGER,
                last_seen TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS latency_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                latency_type TEXT NOT NULL CHECK(latency_type IN ('wifi_gateway', 'internet', 'lan_backend')),
                target_host TEXT NOT NULL,
                latency_ms REAL NOT NULL,
                min_ms REAL,
                max_ms REAL,
                jitter_ms REAL,
                packet_loss_pct REAL DEFAULT 0.0,
                is_high_latency INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT 'esp32',
                measured_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bandwidth_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                download_mbps REAL,
                upload_mbps REAL,
                bytes_downloaded INTEGER,
                bytes_uploaded INTEGER,
                test_duration_ms INTEGER,
                test_method TEXT NOT NULL DEFAULT 'esp32_http_speedtest',
                target_url TEXT,
                measured_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS analysis_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                performance_rating TEXT NOT NULL,
                score INTEGER NOT NULL,
                wifi_latency_ms REAL,
                internet_latency_ms REAL,
                download_mbps REAL,
                upload_mbps REAL,
                summary TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_latency_measured_at ON latency_readings(measured_at DESC);
            CREATE INDEX IF NOT EXISTS idx_latency_type ON latency_readings(latency_type);
            CREATE INDEX IF NOT EXISTS idx_bandwidth_measured_at ON bandwidth_readings(measured_at DESC);
            CREATE INDEX IF NOT EXISTS idx_analysis_created_at ON analysis_logs(created_at DESC);
            """
        )
        conn.commit()


def upsert_device(conn: sqlite3.Connection, payload: dict[str, Any], fallback_ip: str | None = None) -> str:
    """Insert or update an ESP32 device row with the latest reported metadata."""
    device_id = str(payload.get("device_id") or payload.get("mac") or "esp32-node-01").strip()[:64]
    now = utc_now_iso()

    existing = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()

    ip_addr = payload.get("ip_address") or payload.get("ip") or fallback_ip
    gateway_ip = payload.get("gateway_ip") or payload.get("gateway")
    subnet = payload.get("subnet_mask") or payload.get("subnet")
    dns = payload.get("dns_server") or payload.get("dns")
    mac = payload.get("mac_address") or payload.get("mac")
    ssid = payload.get("ssid")
    bssid = payload.get("bssid")
    security = payload.get("security")
    firmware = payload.get("firmware")
    name = payload.get("name") or (existing["name"] if existing else "ESP32 Wi-Fi Monitor")

    channel = safe_int(payload.get("channel"), "channel", 1, 165)
    rssi = safe_int(payload.get("rssi_dbm") if "rssi_dbm" in payload else payload.get("rssi"), "rssi_dbm", -120, 0)
    tx_power = safe_float(payload.get("tx_power_dbm") if "tx_power_dbm" in payload else payload.get("txPower"), "tx_power_dbm", 0, 30)
    free_heap = safe_int(payload.get("free_heap_kb") if "free_heap_kb" in payload else payload.get("freeHeap"), "free_heap_kb", 0, 8192)
    chip_temp = safe_float(payload.get("chip_temp_c") if "chip_temp_c" in payload else payload.get("chipTemp"), "chip_temp_c", -40, 150)
    uptime = safe_int(payload.get("uptime_sec") if "uptime_sec" in payload else payload.get("uptime"), "uptime_sec", 0)

    if existing:
        conn.execute(
            """
            UPDATE devices SET
                name = COALESCE(?, name),
                ip_address = COALESCE(?, ip_address),
                gateway_ip = COALESCE(?, gateway_ip),
                subnet_mask = COALESCE(?, subnet_mask),
                dns_server = COALESCE(?, dns_server),
                mac_address = COALESCE(?, mac_address),
                ssid = COALESCE(?, ssid),
                bssid = COALESCE(?, bssid),
                channel = COALESCE(?, channel),
                rssi_dbm = COALESCE(?, rssi_dbm),
                tx_power_dbm = COALESCE(?, tx_power_dbm),
                security = COALESCE(?, security),
                firmware = COALESCE(?, firmware),
                free_heap_kb = COALESCE(?, free_heap_kb),
                chip_temp_c = COALESCE(?, chip_temp_c),
                uptime_sec = COALESCE(?, uptime_sec),
                last_seen = ?
            WHERE device_id = ?
            """,
            (
                name, ip_addr, gateway_ip, subnet, dns, mac, ssid, bssid,
                channel, rssi, tx_power, security, firmware, free_heap,
                chip_temp, uptime, now, device_id
            )
        )
    else:
        conn.execute(
            """
            INSERT INTO devices (
                device_id, name, ip_address, gateway_ip, subnet_mask, dns_server,
                mac_address, ssid, bssid, channel, rssi_dbm, tx_power_dbm,
                security, firmware, free_heap_kb, chip_temp_c, uptime_sec,
                last_seen, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                device_id, name, ip_addr, gateway_ip, subnet, dns,
                mac, ssid, bssid, channel, rssi, tx_power,
                security, firmware, free_heap, chip_temp, uptime,
                now, now
            )
        )
    return device_id


def is_high_latency(latency_type: str, latency_ms: float) -> bool:
    if latency_type in ("wifi_gateway", "lan_backend"):
        return latency_ms > THRESHOLDS["wifi_latency_warn"]
    return latency_ms > THRESHOLDS["internet_latency_warn"]


# =============================================================================
# 4. REAL SYSTEM PING HELPER (Backend Diagnostic Probe)
# =============================================================================
def detect_default_gateway() -> str | None:
    """Best-effort detection of the local router/gateway IP (Windows/Linux/macOS)."""
    system = platform.system().lower()
    try:
        if "windows" in system:
            out = subprocess.check_output(["ipconfig"], text=True, errors="ignore", timeout=5)
            match = re.search(r"Default Gateway[.\s]*:\s*([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)", out)
            return match.group(1) if match else None
        out = subprocess.check_output(["ip", "route", "show", "default"], text=True, errors="ignore", timeout=5)
        match = re.search(r"default via ([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)", out)
        return match.group(1) if match else None
    except Exception:
        return None


def run_system_ping(host: str, count: int = 4, timeout_ms: int = 2000) -> dict[str, Any]:
    """Execute a real ICMP ping using the OS ping binary and parse RTT & packet loss."""
    count = max(1, min(int(count), 10))
    system = platform.system().lower()
    if "windows" in system:
        cmd = ["ping", "-n", str(count), "-w", str(timeout_ms), host]
    else:
        timeout_sec = max(1, round(timeout_ms / 1000))
        cmd = ["ping", "-c", str(count), "-W", str(timeout_sec), host]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="ignore", timeout=count * 4 + 5)
        output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"Ping to {host} timed out.") from exc
    except FileNotFoundError as exc:
        raise RuntimeError("System 'ping' utility is not available on this host.") from exc

    # Extract individual RTT times (handles 'time=18ms', 'time<1ms', 'time=12.4 ms')
    rtts: list[float] = []
    for m in re.finditer(r"time\s*([=<])\s*([0-9]+(?:\.[0-9]+)?)\s*ms", output, re.IGNORECASE):
        op, num_str = m.group(1), m.group(2)
        val = 0.5 if op == "<" else float(num_str)
        rtts.append(val)

    # Extract packet loss percentage
    loss_match = re.search(r"(\d+(?:\.\d+)?)%\s*(?:packet\s+)?loss", output, re.IGNORECASE)
    if loss_match:
        packet_loss = float(loss_match.group(1))
    else:
        packet_loss = round(((count - len(rtts)) / count) * 100.0, 1)

    if not rtts:
        return {
            "host": host,
            "reachable": False,
            "latency_ms": None,
            "min_ms": None,
            "max_ms": None,
            "jitter_ms": None,
            "packet_loss_pct": 100.0,
            "samples": []
        }

    avg_ms = round(sum(rtts) / len(rtts), 2)
    min_ms = round(min(rtts), 2)
    max_ms = round(max(rtts), 2)
    if len(rtts) > 1:
        diffs = [abs(rtts[i] - rtts[i - 1]) for i in range(1, len(rtts))]
        jitter_ms = round(sum(diffs) / len(diffs), 2)
    else:
        jitter_ms = 0.0

    return {
        "host": host,
        "reachable": True,
        "latency_ms": avg_ms,
        "min_ms": min_ms,
        "max_ms": max_ms,
        "jitter_ms": jitter_ms,
        "packet_loss_pct": round(packet_loss, 1),
        "samples": [round(x, 2) for x in rtts]
    }


# =============================================================================
# 5. NETWORK PERFORMANCE ANALYZER & OPTIMIZATION ENGINE
# =============================================================================
def fetch_latest_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    """Gather the latest real records from SQLite (never fabricating missing metrics)."""
    device = conn.execute("SELECT * FROM devices ORDER BY last_seen DESC LIMIT 1").fetchone()
    wifi_lat = conn.execute(
        "SELECT * FROM latency_readings WHERE latency_type IN ('wifi_gateway', 'lan_backend') ORDER BY measured_at DESC, id DESC LIMIT 1"
    ).fetchone()
    internet_lat = conn.execute(
        "SELECT * FROM latency_readings WHERE latency_type = 'internet' ORDER BY measured_at DESC, id DESC LIMIT 1"
    ).fetchone()
    bandwidth = conn.execute(
        "SELECT * FROM bandwidth_readings ORDER BY measured_at DESC, id DESC LIMIT 1"
    ).fetchone()

    last_seen_age = parse_iso_age_seconds(device["last_seen"]) if device else None
    esp_online = bool(device and last_seen_age is not None and last_seen_age <= ESP32_TIMEOUT_SECONDS)

    return {
        "device": dict(device) if device else None,
        "esp32_online": esp_online,
        "last_seen_seconds_ago": round(last_seen_age, 1) if last_seen_age is not None else None,
        "wifi_latency": dict(wifi_lat) if wifi_lat else None,
        "internet_latency": dict(internet_lat) if internet_lat else None,
        "bandwidth": dict(bandwidth) if bandwidth else None,
    }


def analyze_performance(snapshot: dict[str, Any]) -> dict[str, Any]:
    """
    Classify network performance as: Excellent, Good, Average, or Poor
    (returns 'No Data' if zero measurements exist yet).
    Also returns targeted root-cause optimization suggestions.
    """
    dev = snapshot["device"]
    wlat = snapshot["wifi_latency"]
    ilat = snapshot["internet_latency"]
    bw = snapshot["bandwidth"]

    has_any = any([wlat, ilat, bw])
    if not has_any:
        return {
            "rating": "No Data",
            "score": None,
            "diagnosis": "awaiting_data",
            "summary": "No real network measurements recorded yet. Connect the ESP32 or run a real backend ping test.",
            "warnings": [],
            "suggestions": [
                {
                    "id": "no-data",
                    "severity": "info",
                    "category": "setup",
                    "title": "Waiting for Real Measurements",
                    "description": "Upload esp32/esp32_monitor.ino to your ESP32 or click 'Run Real Ping Test' to collect authentic latency data.",
                    "impact": "Zero fake or simulated data is stored in this backend."
                }
            ]
        }

    score = 100.0
    warnings: list[str] = []
    suggestions: list[dict[str, str]] = []

    wifi_ms = wlat["latency_ms"] if wlat else None
    net_ms = ilat["latency_ms"] if ilat else None
    jitter_ms = (wlat["jitter_ms"] if (wlat and wlat["jitter_ms"] is not None) else (ilat["jitter_ms"] if ilat else None))
    loss_pct = max(
        wlat["packet_loss_pct"] if (wlat and wlat["packet_loss_pct"] is not None) else 0.0,
        ilat["packet_loss_pct"] if (ilat and ilat["packet_loss_pct"] is not None) else 0.0,
    )
    rssi = dev["rssi_dbm"] if dev else None
    dl_mbps = bw["download_mbps"] if bw else None
    ul_mbps = bw["upload_mbps"] if bw else None

    # --- 1. Wi-Fi (Gateway/LAN) Latency Analysis ---
    if wifi_ms is not None:
        if wifi_ms > THRESHOLDS["wifi_latency_high"]:
            score -= 32
            warnings.append(f"Critical local Wi-Fi latency: {wifi_ms} ms to gateway/LAN.")
            suggestions.append({
                "id": "wifi-lat-high",
                "severity": "critical",
                "category": "wifi",
                "title": f"High Local Wi-Fi Latency ({wifi_ms} ms)",
                "description": "Delay between the ESP32 and your Wi-Fi router is high. Disable ESP32 modem sleep (esp_wifi_set_ps(WIFI_PS_NONE)), move closer to the router, and switch to channel 1, 6, or 11.",
                "impact": "Fixes the local wireless hop directly"
            })
        elif wifi_ms > THRESHOLDS["wifi_latency_warn"]:
            score -= 16
            warnings.append(f"Elevated local Wi-Fi latency: {wifi_ms} ms.")
            suggestions.append({
                "id": "wifi-lat-warn",
                "severity": "warning",
                "category": "wifi",
                "title": f"Moderate Wi-Fi Hop Delay ({wifi_ms} ms)",
                "description": "Local router response should normally stay under 10–25 ms. Check for neighboring 2.4 GHz interference or heavy LAN traffic.",
                "impact": "Est. gain: -10 to -20 ms local RTT"
            })

    # --- 2. Internet (WAN) Latency Analysis (distinguished from Wi-Fi hop!) ---
    if net_ms is not None:
        if net_ms > THRESHOLDS["internet_latency_high"]:
            score -= 26
            warnings.append(f"High Internet latency: {net_ms} ms.")
            if wifi_ms is not None and wifi_ms <= THRESHOLDS["wifi_latency_warn"]:
                suggestions.append({
                    "id": "isp-lat-root",
                    "severity": "critical",
                    "category": "internet",
                    "title": f"ISP / WAN Latency Issue ({net_ms} ms Internet vs {wifi_ms} ms Wi-Fi)",
                    "description": "Your local Wi-Fi link is healthy, so the slowdown originates upstream (ISP congestion, DNS delay, or background WAN uploads). Try DNS 1.1.1.1 / 8.8.8.8 or enable router QoS.",
                    "impact": "Confirms bottleneck is NOT the ESP32 Wi-Fi link"
                })
            else:
                suggestions.append({
                    "id": "net-lat-high",
                    "severity": "critical",
                    "category": "internet",
                    "title": f"High Internet Latency ({net_ms} ms)",
                    "description": "External ping RTT exceeds 100 ms. Pause bulk downloads/streams on the network and prioritize interactive traffic using router QoS.",
                    "impact": "Est. gain: -25 to -60 ms RTT"
                })
        elif net_ms > THRESHOLDS["internet_latency_warn"]:
            score -= 12
            warnings.append(f"Elevated Internet latency: {net_ms} ms.")
            suggestions.append({
                "id": "net-lat-warn",
                "severity": "warning",
                "category": "internet",
                "title": f"Moderate Internet Latency ({net_ms} ms)",
                "description": "Consider switching to a low-latency DNS resolver (1.1.1.1 or 8.8.8.8) and reducing concurrent uploads on the router.",
                "impact": "Est. gain: -8 to -20 ms RTT"
            })

    # --- 3. Jitter & Packet Loss ---
    if jitter_ms is not None and jitter_ms > THRESHOLDS["jitter_warn"]:
        score -= 12
        warnings.append(f"High jitter detected: {jitter_ms} ms.")
        suggestions.append({
            "id": "high-jitter",
            "severity": "warning",
            "category": "stability",
            "title": f"Unstable Latency Jitter ({jitter_ms} ms)",
            "description": "High RTT variation disrupts real-time IoT and voice streams. Disable Wi-Fi power saving on the ESP32 and reduce Bluetooth/microwave interference nearby.",
            "impact": "Stabilizes response timing"
        })

    if loss_pct > THRESHOLDS["packet_loss_high"]:
        score -= 24
        warnings.append(f"Critical packet loss: {loss_pct}%.")
        suggestions.append({
            "id": "loss-high",
            "severity": "critical",
            "category": "stability",
            "title": f"High Packet Loss ({loss_pct}%)",
            "description": "Dropped packets force TCP retransmissions and cut effective bandwidth. Inspect signal strength, antenna orientation, and router channel overlap.",
            "impact": "Prevents stalls and timeouts"
        })
    elif loss_pct > THRESHOLDS["packet_loss_warn"]:
        score -= 10
        warnings.append(f"Elevated packet loss: {loss_pct}%.")
        suggestions.append({
            "id": "loss-warn",
            "severity": "warning",
            "category": "stability",
            "title": f"Packet Loss Warning ({loss_pct}%)",
            "description": "Loss above 1% indicates minor interference or congestion. Monitor RSSI and consider shifting to a cleaner 2.4 GHz channel.",
            "impact": "Target packet loss < 1%"
        })

    # --- 4. RSSI Signal Strength ---
    if rssi is not None:
        if rssi < THRESHOLDS["rssi_poor"]:
            score -= 20
            warnings.append(f"Very weak Wi-Fi signal: {rssi} dBm.")
            suggestions.append({
                "id": "rssi-poor",
                "severity": "critical",
                "category": "signal",
                "title": f"Weak ESP32 Signal ({rssi} dBm)",
                "description": "Signal is below -78 dBm. Reposition the ESP32 closer to the router, avoid metal enclosures/walls, or add a Wi-Fi repeater.",
                "impact": "Est. gain: +10 to +18 dBm RSSI"
            })
        elif rssi < THRESHOLDS["rssi_warn"]:
            score -= 9
            warnings.append(f"Fair/Weak Wi-Fi signal: {rssi} dBm.")
            suggestions.append({
                "id": "rssi-warn",
                "severity": "warning",
                "category": "signal",
                "title": f"Suboptimal Signal Strength ({rssi} dBm)",
                "description": "Keep ESP32 RSSI stronger than -65 dBm for reliable latency and maximum TCP throughput.",
                "impact": "Improves link modulation rate"
            })

    # --- 5. Measured Bandwidth Analysis ---
    if dl_mbps is not None:
        if dl_mbps < THRESHOLDS["download_target_mbps"] * 0.4:
            score -= 22
            warnings.append(f"Low measured download throughput: {dl_mbps} Mbps.")
            suggestions.append({
                "id": "dl-low",
                "severity": "critical",
                "category": "bandwidth",
                "title": f"Low Download Throughput ({dl_mbps} Mbps)",
                "description": "Actual HTTP download speed is very low. Check for airtime congestion on 2.4 GHz, weak RSSI, or competing devices downloading simultaneously.",
                "impact": "Frees up Wi-Fi bandwidth headroom"
            })
        elif dl_mbps < THRESHOLDS["download_target_mbps"]:
            score -= 10
            warnings.append(f"Download throughput below target: {dl_mbps} Mbps.")
            suggestions.append({
                "id": "dl-warn",
                "severity": "warning",
                "category": "bandwidth",
                "title": f"Moderate Download Speed ({dl_mbps} Mbps)",
                "description": "Use 20 MHz channel width in noisy areas and avoid overlapping channels (use only 1, 6, or 11) to stabilize throughput.",
                "impact": "Note: ESP32 TCP typically peaks ~10–30 Mbps"
            })

    if ul_mbps is not None and ul_mbps < THRESHOLDS["upload_target_mbps"] * 0.4:
        score -= 10
        warnings.append(f"Low measured upload throughput: {ul_mbps} Mbps.")
        suggestions.append({
            "id": "ul-low",
            "severity": "warning",
            "category": "bandwidth",
            "title": f"Low Upload Throughput ({ul_mbps} Mbps)",
            "description": "Increase HTTP send buffer size on the ESP32 and keep it closer to the access point to reduce upload retransmissions.",
            "impact": "Faster telemetry & payload delivery"
        })

    final_score = int(max(0, min(100, round(score))))

    # Four-tier classification requested: Excellent, Good, Average, or Poor
    if final_score >= 85:
        rating = "Excellent"
    elif final_score >= 70:
        rating = "Good"
    elif final_score >= 50:
        rating = "Average"
    else:
        rating = "Poor"

    # Root-cause diagnosis label
    if wifi_ms is not None and wifi_ms > THRESHOLDS["wifi_latency_warn"]:
        diagnosis = "wifi_link_issue"
    elif net_ms is not None and net_ms > THRESHOLDS["internet_latency_warn"] and (wifi_ms is None or wifi_ms <= THRESHOLDS["wifi_latency_warn"]):
        diagnosis = "isp_or_wan_issue"
    elif dl_mbps is not None and dl_mbps < THRESHOLDS["download_target_mbps"]:
        diagnosis = "bandwidth_congestion"
    else:
        diagnosis = "optimal"

    if not suggestions:
        suggestions.append({
            "id": "optimal",
            "severity": "good",
            "category": "optimal",
            "title": "All Measured Network Metrics Are Optimal",
            "description": "Wi-Fi latency, internet latency, jitter, packet loss, and measured bandwidth are all performing cleanly.",
            "impact": "Continue periodic monitoring for latency spikes."
        })

    summary_map = {
        "Excellent": "Low latency, strong stability, and healthy measured bandwidth.",
        "Good": "Stable connection with minor variations inside acceptable bounds.",
        "Average": "Noticeable latency or throughput degradation — review suggestions.",
        "Poor": "High latency, packet loss, or severe bandwidth bottleneck detected."
    }

    return {
        "rating": rating,
        "score": final_score,
        "diagnosis": diagnosis,
        "summary": summary_map[rating],
        "warnings": warnings,
        "suggestions": suggestions
    }


def record_analysis(conn: sqlite3.Connection, device_id: str) -> dict[str, Any]:
    snapshot = fetch_latest_snapshot(conn)
    analysis = analyze_performance(snapshot)
    if analysis["score"] is not None:
        conn.execute(
            """
            INSERT INTO analysis_logs (
                device_id, performance_rating, score, wifi_latency_ms,
                internet_latency_ms, download_mbps, upload_mbps, summary, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                device_id,
                analysis["rating"],
                analysis["score"],
                snapshot["wifi_latency"]["latency_ms"] if snapshot["wifi_latency"] else None,
                snapshot["internet_latency"]["latency_ms"] if snapshot["internet_latency"] else None,
                snapshot["bandwidth"]["download_mbps"] if snapshot["bandwidth"] else None,
                snapshot["bandwidth"]["upload_mbps"] if snapshot["bandwidth"] else None,
                analysis["summary"],
                utc_now_iso()
            )
        )
    return analysis


# =============================================================================
# 6. GLOBAL ERROR HANDLERS
# =============================================================================
@app.errorhandler(ValueError)
def handle_value_error(err: ValueError):
    return jsonify({"status": "error", "error": str(err)}), 400


@app.errorhandler(HTTPException)
def handle_http_exception(err: HTTPException):
    return jsonify({"status": "error", "error": err.description}), err.code


@app.errorhandler(Exception)
def handle_unexpected_error(err: Exception):
    app.logger.exception("Unhandled server error: %s", err)
    return jsonify({"status": "error", "error": "Internal server error."}), 500


# =============================================================================
# 7. REQUIRED REST API ENDPOINTS
# =============================================================================

@app.route("/api/status", methods=["GET"])
def api_status():
    """GET /api/status — ESP32 connection status, device info, and DB counts."""
    with get_db() as conn:
        snap = fetch_latest_snapshot(conn)
        counts = {
            "devices": conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0],
            "latency_readings": conn.execute("SELECT COUNT(*) FROM latency_readings").fetchone()[0],
            "bandwidth_readings": conn.execute("SELECT COUNT(*) FROM bandwidth_readings").fetchone()[0],
            "analysis_logs": conn.execute("SELECT COUNT(*) FROM analysis_logs").fetchone()[0],
        }

    dev = snap["device"]
    if dev:
        dev["frequency_mhz"] = channel_to_freq_mhz(dev.get("channel"))

    return jsonify({
        "status": "ok",
        "backend_online": True,
        "esp32_connected": snap["esp32_online"],
        "esp32_state": "online" if snap["esp32_online"] else ("offline" if dev else "never_connected"),
        "timeout_seconds": ESP32_TIMEOUT_SECONDS,
        "last_seen_seconds_ago": snap["last_seen_seconds_ago"],
        "device": dev,
        "database": {
            "path": str(DB_PATH.name),
            "counts": counts
        },
        "server_time": utc_now_iso()
    })


@app.route("/api/network", methods=["GET"])
def api_network():
    """GET /api/network — Current real network performance with Wi-Fi vs Internet latency distinction."""
    with get_db() as conn:
        snap = fetch_latest_snapshot(conn)
        analysis = analyze_performance(snap)

    dev = snap["device"]
    if dev:
        dev["frequency_mhz"] = channel_to_freq_mhz(dev.get("channel"))

    wlat = snap["wifi_latency"]
    ilat = snap["internet_latency"]
    bw = snap["bandwidth"]

    return jsonify({
        "status": "ok",
        "data_mode": "real",
        "has_data": analysis["rating"] != "No Data",
        "esp32_connected": snap["esp32_online"],
        "last_seen_seconds_ago": snap["last_seen_seconds_ago"],
        "device": dev,
        "wifi_latency": wlat,
        "internet_latency": ilat,
        "bandwidth": bw,
        "performance": {
            "rating": analysis["rating"],
            "score": analysis["score"],
            "diagnosis": analysis["diagnosis"],
            "summary": analysis["summary"],
            "warning_count": len(analysis["warnings"]),
            "warnings": analysis["warnings"]
        },
        "thresholds": THRESHOLDS,
        "server_time": utc_now_iso()
    })


@app.route("/api/latency", methods=["POST"])
@require_json_body
def api_post_latency(data: dict[str, Any]):
    """
    POST /api/latency — Receive real latency data from ESP32 or external probe.

    Supports TWO convenient JSON formats:
      A) Single reading:
         { "device_id": "esp32-01", "latency_type": "wifi_gateway", "target_host": "192.168.1.1",
           "latency_ms": 6.4, "jitter_ms": 1.1, "packet_loss_pct": 0.0, "rssi_dbm": -52 }
      B) Combined ESP32 reading (saves both Wi-Fi & Internet latency separately!):
         { "device_id": "esp32-01", "wifi_latency_ms": 5.8, "gateway_ip": "192.168.1.1",
           "internet_latency_ms": 28.4, "internet_host": "8.8.8.8", "jitter_ms": 2.1,
           "packet_loss_pct": 0.0, "rssi": -52, "ssid": "MyWiFi", "ip": "192.168.1.105" }
    """
    now = utc_now_iso()
    source = str(data.get("source") or "esp32").strip()[:32]
    inserted: list[dict[str, Any]] = []

    with get_db() as conn:
        device_id = upsert_device(conn, data, fallback_ip=request.remote_addr)

        # Format B: combined dual-latency payload from ESP32
        has_wifi = "wifi_latency_ms" in data and data["wifi_latency_ms"] is not None
        has_inet = "internet_latency_ms" in data and data["internet_latency_ms"] is not None

        if has_wifi or has_inet:
            if has_wifi:
                w_ms = safe_float(data.get("wifi_latency_ms"), "wifi_latency_ms", 0, 10000, required=True)
                w_host = str(data.get("gateway_ip") or data.get("gateway") or "gateway")[:100]
                w_jit = safe_float(data.get("wifi_jitter_ms", data.get("jitter_ms")), "wifi_jitter_ms", 0, 5000)
                w_loss = safe_float(data.get("wifi_packet_loss_pct", data.get("packet_loss_pct")), "wifi_packet_loss_pct", 0, 100) or 0.0
                high = int(is_high_latency("wifi_gateway", w_ms))
                cur = conn.execute(
                    """
                    INSERT INTO latency_readings
                    (device_id, latency_type, target_host, latency_ms, min_ms, max_ms, jitter_ms, packet_loss_pct, is_high_latency, source, measured_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        device_id, "wifi_gateway", w_host, w_ms,
                        safe_float(data.get("wifi_min_ms"), "wifi_min_ms", 0, 10000),
                        safe_float(data.get("wifi_max_ms"), "wifi_max_ms", 0, 10000),
                        w_jit, w_loss, high, source, now
                    )
                )
                inserted.append({"id": cur.lastrowid, "latency_type": "wifi_gateway", "target_host": w_host, "latency_ms": w_ms, "is_high_latency": bool(high)})

            if has_inet:
                i_ms = safe_float(data.get("internet_latency_ms"), "internet_latency_ms", 0, 10000, required=True)
                i_host = str(data.get("internet_host") or "8.8.8.8")[:100]
                i_jit = safe_float(data.get("internet_jitter_ms", data.get("jitter_ms")), "internet_jitter_ms", 0, 5000)
                i_loss = safe_float(data.get("internet_packet_loss_pct", data.get("packet_loss_pct")), "internet_packet_loss_pct", 0, 100) or 0.0
                high = int(is_high_latency("internet", i_ms))
                cur = conn.execute(
                    """
                    INSERT INTO latency_readings
                    (device_id, latency_type, target_host, latency_ms, min_ms, max_ms, jitter_ms, packet_loss_pct, is_high_latency, source, measured_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        device_id, "internet", i_host, i_ms,
                        safe_float(data.get("internet_min_ms"), "internet_min_ms", 0, 10000),
                        safe_float(data.get("internet_max_ms"), "internet_max_ms", 0, 10000),
                        i_jit, i_loss, high, source, now
                    )
                )
                inserted.append({"id": cur.lastrowid, "latency_type": "internet", "target_host": i_host, "latency_ms": i_ms, "is_high_latency": bool(high)})
        else:
            # Format A: single reading
            latency_ms = safe_float(data.get("latency_ms"), "latency_ms", 0, 10000, required=True)
            latency_type = str(data.get("latency_type") or "internet").strip()
            if latency_type not in ("wifi_gateway", "internet", "lan_backend"):
                raise ValueError("Field 'latency_type' must be 'wifi_gateway', 'internet', or 'lan_backend'.")
            target_host = str(data.get("target_host") or ("gateway" if latency_type == "wifi_gateway" else "8.8.8.8"))[:100]
            jitter_ms = safe_float(data.get("jitter_ms"), "jitter_ms", 0, 5000)
            loss_pct = safe_float(data.get("packet_loss_pct"), "packet_loss_pct", 0, 100) or 0.0
            high = int(is_high_latency(latency_type, latency_ms))

            cur = conn.execute(
                """
                INSERT INTO latency_readings
                (device_id, latency_type, target_host, latency_ms, min_ms, max_ms, jitter_ms, packet_loss_pct, is_high_latency, source, measured_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_id, latency_type, target_host, latency_ms,
                    safe_float(data.get("min_ms"), "min_ms", 0, 10000),
                    safe_float(data.get("max_ms"), "max_ms", 0, 10000),
                    jitter_ms, loss_pct, high, source, now
                )
            )
            inserted.append({"id": cur.lastrowid, "latency_type": latency_type, "target_host": target_host, "latency_ms": latency_ms, "is_high_latency": bool(high)})

        analysis = record_analysis(conn, device_id)
        conn.commit()

    return jsonify({
        "status": "ok",
        "message": f"Stored {len(inserted)} latency reading(s).",
        "device_id": device_id,
        "records": inserted,
        "performance": {
            "rating": analysis["rating"],
            "score": analysis["score"],
            "diagnosis": analysis["diagnosis"]
        },
        "measured_at": now
    }), 201


@app.route("/api/bandwidth", methods=["POST"])
@require_json_body
def api_post_bandwidth(data: dict[str, Any]):
    """
    POST /api/bandwidth — Receive real measured download/upload bandwidth results.
    If Mbps is omitted but bytes + test_duration_ms are supplied, calculates exact Mbps.
    """
    now = utc_now_iso()
    dl_mbps = safe_float(data.get("download_mbps"), "download_mbps", 0, 10000)
    ul_mbps = safe_float(data.get("upload_mbps"), "upload_mbps", 0, 10000)
    bytes_dl = safe_int(data.get("bytes_downloaded"), "bytes_downloaded", 0)
    bytes_ul = safe_int(data.get("bytes_uploaded"), "bytes_uploaded", 0)
    dur_ms = safe_int(data.get("test_duration_ms"), "test_duration_ms", 1)

    if dl_mbps is None and bytes_dl is not None and dur_ms is not None:
        dl_mbps = round((bytes_dl * 8.0) / ((dur_ms / 1000.0) * 1_000_000.0), 2)
    if ul_mbps is None and bytes_ul is not None and dur_ms is not None:
        ul_mbps = round((bytes_ul * 8.0) / ((dur_ms / 1000.0) * 1_000_000.0), 2)

    if dl_mbps is None and ul_mbps is None:
        raise ValueError("Provide at least one of 'download_mbps' or 'upload_mbps' (or bytes + test_duration_ms).")

    test_method = str(data.get("test_method") or "esp32_http_speedtest").strip()[:64]
    target_url = str(data.get("target_url") or "")[:200] or None

    with get_db() as conn:
        device_id = upsert_device(conn, data, fallback_ip=request.remote_addr)
        cur = conn.execute(
            """
            INSERT INTO bandwidth_readings
            (device_id, download_mbps, upload_mbps, bytes_downloaded, bytes_uploaded, test_duration_ms, test_method, target_url, measured_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (device_id, dl_mbps, ul_mbps, bytes_dl, bytes_ul, dur_ms, test_method, target_url, now)
        )
        analysis = record_analysis(conn, device_id)
        conn.commit()

    return jsonify({
        "status": "ok",
        "message": "Bandwidth measurement stored.",
        "record": {
            "id": cur.lastrowid,
            "device_id": device_id,
            "download_mbps": dl_mbps,
            "upload_mbps": ul_mbps,
            "bytes_downloaded": bytes_dl,
            "bytes_uploaded": bytes_ul,
            "test_duration_ms": dur_ms,
            "test_method": test_method,
            "measured_at": now
        },
        "performance": {
            "rating": analysis["rating"],
            "score": analysis["score"],
            "diagnosis": analysis["diagnosis"]
        }
    }), 201


@app.route("/api/history", methods=["GET"])
def api_history():
    """GET /api/history — Retrieve stored historical latency, bandwidth, and analysis records."""
    limit = safe_int(request.args.get("limit", 50), "limit", 1, 500) or 50
    kind = (request.args.get("type") or "all").lower()

    with get_db() as conn:
        result: dict[str, Any] = {"status": "ok", "limit": limit}

        if kind in ("all", "latency"):
            wifi_rows = conn.execute(
                "SELECT * FROM latency_readings WHERE latency_type IN ('wifi_gateway', 'lan_backend') ORDER BY measured_at DESC, id DESC LIMIT ?",
                (limit,)
            ).fetchall()
            net_rows = conn.execute(
                "SELECT * FROM latency_readings WHERE latency_type = 'internet' ORDER BY measured_at DESC, id DESC LIMIT ?",
                (limit,)
            ).fetchall()
            all_lat = conn.execute(
                "SELECT * FROM latency_readings ORDER BY measured_at DESC, id DESC LIMIT ?",
                (limit,)
            ).fetchall()
            result["wifi_latency"] = [dict(r) for r in reversed(wifi_rows)]
            result["internet_latency"] = [dict(r) for r in reversed(net_rows)]
            result["latency_all"] = [dict(r) for r in reversed(all_lat)]

        if kind in ("all", "bandwidth"):
            bw_rows = conn.execute(
                "SELECT * FROM bandwidth_readings ORDER BY measured_at DESC, id DESC LIMIT ?",
                (limit,)
            ).fetchall()
            result["bandwidth"] = [dict(r) for r in reversed(bw_rows)]

        if kind in ("all", "analysis"):
            an_rows = conn.execute(
                "SELECT * FROM analysis_logs ORDER BY created_at DESC, id DESC LIMIT ?",
                (limit,)
            ).fetchall()
            result["analysis"] = [dict(r) for r in reversed(an_rows)]

    return jsonify(result)


@app.route("/api/suggestions", methods=["GET"])
def api_suggestions():
    """GET /api/suggestions — Analyze stored real metrics and return optimization suggestions."""
    with get_db() as conn:
        snap = fetch_latest_snapshot(conn)
        analysis = analyze_performance(snap)

    return jsonify({
        "status": "ok",
        "rating": analysis["rating"],
        "score": analysis["score"],
        "diagnosis": analysis["diagnosis"],
        "summary": analysis["summary"],
        "warnings": analysis["warnings"],
        "suggestions": analysis["suggestions"],
        "evaluated_at": utc_now_iso()
    })


# =============================================================================
# 8. ADDITIONAL PRACTICAL ENDPOINTS (Heartbeat, Real Ping, Speedtest, Report)
# =============================================================================

@app.route("/api/heartbeat", methods=["POST"])
@require_json_body
def api_heartbeat(data: dict[str, Any]):
    """POST /api/heartbeat — Lightweight ESP32 keepalive + Wi-Fi metadata update."""
    with get_db() as conn:
        device_id = upsert_device(conn, data, fallback_ip=request.remote_addr)
        conn.commit()
    return jsonify({"status": "ok", "device_id": device_id, "server_time": utc_now_iso()})


@app.route("/api/measure/ping", methods=["POST"])
def api_measure_ping():
    """
    POST /api/measure/ping — Trigger a REAL ICMP ping from the Flask host machine
    to BOTH the local Wi-Fi gateway (if detected) and an internet target (8.8.8.8).
    Stores authentic measured values in SQLite.
    """
    body = request.get_json(silent=True) or {}
    internet_host = str(body.get("internet_host") or "8.8.8.8").strip()
    gateway_host = str(body.get("gateway_host") or "").strip() or detect_default_gateway()
    count = safe_int(body.get("count", 4), "count", 1, 8) or 4

    now = utc_now_iso()
    results: dict[str, Any] = {}

    with get_db() as conn:
        # 1. Local Wi-Fi / Router Gateway Ping
        if gateway_host:
            gw_res = run_system_ping(gateway_host, count=count)
            results["wifi_gateway"] = gw_res
            if gw_res["reachable"]:
                conn.execute(
                    """
                    INSERT INTO latency_readings
                    (device_id, latency_type, target_host, latency_ms, min_ms, max_ms, jitter_ms, packet_loss_pct, is_high_latency, source, measured_at)
                    VALUES (?, 'wifi_gateway', ?, ?, ?, ?, ?, ?, ?, 'backend_ping', ?)
                    """,
                    (
                        "backend-host", gateway_host, gw_res["latency_ms"],
                        gw_res["min_ms"], gw_res["max_ms"], gw_res["jitter_ms"],
                        gw_res["packet_loss_pct"],
                        int(is_high_latency("wifi_gateway", gw_res["latency_ms"])), now
                    )
                )

        # 2. Internet Ping (8.8.8.8)
        net_res = run_system_ping(internet_host, count=count)
        results["internet"] = net_res
        if net_res["reachable"]:
            conn.execute(
                """
                INSERT INTO latency_readings
                (device_id, latency_type, target_host, latency_ms, min_ms, max_ms, jitter_ms, packet_loss_pct, is_high_latency, source, measured_at)
                VALUES (?, 'internet', ?, ?, ?, ?, ?, ?, ?, 'backend_ping', ?)
                """,
                (
                    "backend-host", internet_host, net_res["latency_ms"],
                    net_res["min_ms"], net_res["max_ms"], net_res["jitter_ms"],
                    net_res["packet_loss_pct"],
                    int(is_high_latency("internet", net_res["latency_ms"])), now
                )
            )

        analysis = record_analysis(conn, "backend-host")
        conn.commit()

    return jsonify({
        "status": "ok",
        "source": "backend_ping",
        "results": results,
        "performance": {
            "rating": analysis["rating"],
            "score": analysis["score"],
            "diagnosis": analysis["diagnosis"]
        },
        "measured_at": now
    })


@app.route("/api/speedtest/download", methods=["GET"])
def api_speedtest_download():
    """
    GET /api/speedtest/download?bytes=262144
    Streams genuine binary payload bytes so the ESP32 or browser can measure
    real HTTP download throughput (local Wi-Fi/LAN speed to Flask server).
    """
    requested = safe_int(request.args.get("bytes", 262144), "bytes", 1024, MAX_SPEEDTEST_BYTES) or 262144

    def generate():
        remaining = requested
        while remaining > 0:
            if remaining >= len(SPEEDTEST_CHUNK):
                yield SPEEDTEST_CHUNK
                remaining -= len(SPEEDTEST_CHUNK)
            else:
                yield SPEEDTEST_CHUNK[:remaining]
                remaining = 0

    return Response(
        generate(),
        mimetype="application/octet-stream",
        headers={
            "Content-Length": str(requested),
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "X-Test-Scope": "lan_to_flask_server"
        }
    )


@app.route("/api/speedtest/upload", methods=["POST"])
def api_speedtest_upload():
    """
    POST /api/speedtest/upload
    Receives genuine raw binary bytes from the ESP32 or browser and returns
    actual measured upload duration and throughput in Mbps.
    """
    t0 = time.perf_counter()
    raw = request.get_data(cache=False, as_text=False)
    elapsed_sec = max(0.001, time.perf_counter() - t0)
    byte_count = len(raw)

    if byte_count == 0:
        return jsonify({"status": "error", "error": "Empty upload body."}), 400

    mbps = round((byte_count * 8.0) / (elapsed_sec * 1_000_000.0), 2)
    return jsonify({
        "status": "ok",
        "bytes_received": byte_count,
        "server_duration_ms": round(elapsed_sec * 1000.0, 2),
        "upload_mbps_server_estimate": mbps,
        "scope": "lan_to_flask_server"
    })


@app.route("/api/report", methods=["GET"])
def api_report():
    """GET /api/report?format=json|csv — Aggregated performance report from SQLite."""
    fmt = (request.args.get("format") or "json").lower()

    with get_db() as conn:
        def stats_for(ltype_sql: str):
            row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS count,
                    ROUND(AVG(latency_ms), 2) AS avg_ms,
                    ROUND(MIN(latency_ms), 2) AS min_ms,
                    ROUND(MAX(latency_ms), 2) AS max_ms,
                    ROUND(AVG(jitter_ms), 2) AS avg_jitter_ms,
                    ROUND(AVG(packet_loss_pct), 2) AS avg_loss_pct,
                    SUM(is_high_latency) AS high_latency_events
                FROM latency_readings
                WHERE {ltype_sql}
                """
            ).fetchone()
            return dict(row) if row else {}

        bw_stats = dict(conn.execute(
            """
            SELECT
                COUNT(*) AS count,
                ROUND(AVG(download_mbps), 2) AS avg_download_mbps,
                ROUND(MAX(download_mbps), 2) AS peak_download_mbps,
                ROUND(AVG(upload_mbps), 2) AS avg_upload_mbps,
                ROUND(MAX(upload_mbps), 2) AS peak_upload_mbps
            FROM bandwidth_readings
            """
        ).fetchone())

        rating_rows = conn.execute(
            "SELECT performance_rating, COUNT(*) AS cnt FROM analysis_logs GROUP BY performance_rating"
        ).fetchall()
        rating_dist = {r["performance_rating"]: r["cnt"] for r in rating_rows}

        if fmt == "csv":
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(["category", "device_id", "latency_type", "target_host", "latency_ms", "jitter_ms", "packet_loss_pct", "download_mbps", "upload_mbps", "source", "measured_at"])
            for r in conn.execute("SELECT * FROM latency_readings ORDER BY measured_at DESC LIMIT 500"):
                writer.writerow(["latency", r["device_id"], r["latency_type"], r["target_host"], r["latency_ms"], r["jitter_ms"], r["packet_loss_pct"], "", "", r["source"], r["measured_at"]])
            for r in conn.execute("SELECT * FROM bandwidth_readings ORDER BY measured_at DESC LIMIT 500"):
                writer.writerow(["bandwidth", r["device_id"], "", r["target_url"] or "", "", "", "", r["download_mbps"], r["upload_mbps"], r["test_method"], r["measured_at"]])
            return Response(
                output.getvalue(),
                mimetype="text/csv",
                headers={"Content-Disposition": "attachment; filename=esp32-network-report.csv"}
            )

        snap = fetch_latest_snapshot(conn)
        analysis = analyze_performance(snap)

        return jsonify({
            "status": "ok",
            "generated_at": utc_now_iso(),
            "wifi_gateway_latency_stats": stats_for("latency_type IN ('wifi_gateway', 'lan_backend')"),
            "internet_latency_stats": stats_for("latency_type = 'internet'"),
            "bandwidth_stats": bw_stats,
            "rating_distribution": rating_dist,
            "current_assessment": analysis
        })


# =============================================================================
# 9. SERVE FRONTEND FILES (Single-Command Full-Stack Launch)
# =============================================================================
@app.route("/")
def serve_index():
    return send_from_directory(str(FRONTEND_DIR), "index.html")


@app.route("/<path:filename>")
def serve_static(filename: str):
    if filename.startswith("api/"):
        return jsonify({"status": "error", "error": "API endpoint not found."}), 404
    allowed = {"index.html", "styles.css", "app.js"}
    if filename in allowed and (FRONTEND_DIR / filename).is_file():
        return send_from_directory(str(FRONTEND_DIR), filename)
    return jsonify({"status": "error", "error": "Resource not found."}), 404


# =============================================================================
# 10. ENTRYPOINT
# =============================================================================
if __name__ == "__main__":
    init_db()
    print("=" * 68)
    print("  Wi-Fi Latency & Bandwidth Optimization — Flask Backend")
    print("=" * 68)
    print(f"  Database : {DB_PATH}")
    print(f"  Dashboard: http://localhost:{SERVER_PORT}")
    print(f"  API Base : http://localhost:{SERVER_PORT}/api")
    print("  Endpoints: GET  /api/status")
    print("             GET  /api/network")
    print("             POST /api/latency")
    print("             POST /api/bandwidth")
    print("             GET  /api/history")
    print("             GET  /api/suggestions")
    print("             POST /api/measure/ping")
    print("             GET  /api/report")
    print("=" * 68)
    app.run(host=SERVER_HOST, port=SERVER_PORT, debug=False, threaded=True)
