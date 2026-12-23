# Wi-Fi Latency and Network Bandwidth Optimization Using ESP32

Complete full-stack IoT mini project with a **mono-file architecture** per layer — cleanly separated **Frontend**, **Python Flask + SQLite Backend**, and **ESP32 Arduino IDE (C++) Firmware**.

**Zero fake/simulated data:** every reading comes from real ICMP ping probes, real ESP32 Wi-Fi telemetry, or real binary HTTP download/upload speed tests stored in SQLite.

---

## Project Architecture (Separate Mono-Files)

```text
wifi/
├── backend/
│   ├── app.py                # Complete single-file Flask backend + SQLite DB + Analyzer + API
│   ├── requirements.txt      # Flask & flask-cors
│   └── network_monitor.db    # Auto-created SQLite database on first run
├── esp32/
│   └── esp32_monitor.ino     # Complete single-file ESP32 Arduino IDE (C++) firmware
├── index.html                # Frontend UI structure
├── styles.css                # Dark blue & neon blue responsive stylesheet
├── app.js                    # Frontend API client (talks to Flask REST API)
└── README.md                 # Complete setup, API & viva guide
```

---

## 1. Wi-Fi Latency vs Internet Latency vs Bandwidth (Important Distinction)

| Metric | How It Is Measured | What It Tells You |
|---|---|---|
| **Wi-Fi (Gateway) Latency** | ICMP ping from ESP32 or PC to your local Wi-Fi router (`gateway_ip`) | Local wireless link quality, interference, signal strength & ESP32 sleep jitter |
| **Internet (WAN) Latency** | ICMP ping to `8.8.8.8` (Google DNS) | Full round-trip delay including router + ISP + internet routing |
| **LAN HTTP Throughput** | Real binary `GET /api/speedtest/download` & `POST /api/speedtest/upload` against Flask | Actual local Wi-Fi TCP speed (ESP32 typically achieves ~5–25 Mbps, NOT your ISP fiber cap) |

> **Why this matters:** If **Wi-Fi latency is low** (e.g., `4 ms`) but **Internet latency is high** (e.g., `120 ms`), the backend diagnoses an **ISP / WAN issue**, not a Wi-Fi placement problem.

---

## 2. Backend Setup & Execution (Python + Flask + SQLite)

### Step 1: Install Dependencies
Open PowerShell or Command Prompt inside `C:\Users\ELCOT\Desktop\wifi`:
```powershell
pip install -r backend/requirements.txt
```
*(If `pip` is not recognized, run `py -m pip install -r backend/requirements.txt`.)*

### Step 2: Run the Flask Server
```powershell
python backend/app.py
```
*(Or `py backend/app.py`.)*

You will see:
- **SQLite DB auto-created:** `backend/network_monitor.db`
- **Dashboard URL:** `http://localhost:5000`
- **API Base URL:** `http://localhost:5000/api`

> **Tip:** Find your PC's Wi-Fi IP address by running `ipconfig` in PowerShell (look for **IPv4 Address**, e.g. `192.168.1.100`). Allow Python through **Windows Firewall** on Private Networks so the ESP32 can reach port `5000`.

---

## 3. ESP32 Arduino IDE Setup

1. Connect the ESP32 (mounted on the breadboard) using the **USB Data Cable**.
2. In **Arduino IDE**:
   - Install **esp32** by Espressif Systems under **Boards Manager**.
   - Select your board (e.g., **DOIT ESP32 DEVKIT V1**) and COM port.
   - Install **ESP32Ping** by Marian Craciunescu under **Library Manager**.
3. Open **[esp32/esp32_monitor.ino](esp32/esp32_monitor.ino)** and edit these lines at the top:
   ```cpp
   const char* WIFI_SSID    = "YOUR_WIFI_NAME";
   const char* WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
   const char* BACKEND_HOST = "192.168.1.100"; // Your PC IPv4 from ipconfig
   ```
4. Click **Upload**, then open **Serial Monitor** at `115200` baud.
5. Watch the ESP32 connect, disable power-save (`WIFI_PS_NONE`), ping your router & `8.8.8.8`, run real HTTP speed tests, and POST real JSON to Flask!

---

## 4. SQLite Database Schema (`backend/network_monitor.db`)

Created automatically by `init_db()` in `backend/app.py`:
- **`devices`** — ESP32 metadata (`device_id`, `ip_address`, `gateway_ip`, `mac_address`, `ssid`, `bssid`, `channel`, `rssi_dbm`, `firmware`, `free_heap_kb`, `chip_temp_c`, `uptime_sec`, `last_seen`)
- **`latency_readings`** — Separated by `latency_type` (`'wifi_gateway'` | `'internet'` | `'lan_backend'`), storing `target_host`, `latency_ms`, `min_ms`, `max_ms`, `jitter_ms`, `packet_loss_pct`, `is_high_latency`, `source`, `measured_at`
- **`bandwidth_readings`** — `download_mbps`, `upload_mbps`, `bytes_downloaded`, `bytes_uploaded`, `test_duration_ms`, `test_method`, `measured_at`
- **`analysis_logs`** — Historical quality classification (`Excellent`, `Good`, `Average`, `Poor`), score (`0–100`), summary, timestamp

---

## 5. REST API Reference

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/status` | ESP32 online/offline status (30s timeout), device info, SQLite row counts |
| `GET` | `/api/network` | Current latest Wi-Fi latency, Internet latency, bandwidth & rating |
| `POST` | `/api/latency` | Store real latency reading(s) (single or combined `wifi_latency_ms` + `internet_latency_ms`) |
| `POST` | `/api/bandwidth` | Store real download/upload Mbps (or auto-calculate from bytes + duration) |
| `GET` | `/api/history?limit=50` | Retrieve stored historical latency, bandwidth, and analysis rows |
| `GET` | `/api/suggestions` | Get root-cause performance rating & optimization suggestions |
| `POST` | `/api/heartbeat` | Lightweight ESP32 keepalive & Wi-Fi metadata update |
| `POST` | `/api/measure/ping` | Trigger a real OS ICMP ping from the Flask PC to gateway + `8.8.8.8` |
| `GET` | `/api/speedtest/download?bytes=262144` | Real binary download stream for HTTP throughput testing |
| `POST` | `/api/speedtest/upload` | Real binary upload endpoint for HTTP throughput testing |
| `GET` | `/api/report?format=json\|csv` | Aggregated performance statistics report or CSV download |

### Sample `POST /api/latency` Request
```json
{
  "device_id": "esp32-node-01",
  "wifi_latency_ms": 6.4,
  "gateway_ip": "192.168.1.1",
  "internet_latency_ms": 28.5,
  "internet_host": "8.8.8.8",
  "jitter_ms": 1.8,
  "packet_loss_pct": 0.0,
  "rssi_dbm": -52,
  "ssid": "MyWiFi",
  "channel": 6
}
```

### Sample `POST /api/bandwidth` Request
```json
{
  "device_id": "esp32-node-01",
  "download_mbps": 14.8,
  "upload_mbps": 8.6,
  "bytes_downloaded": 262144,
  "bytes_uploaded": 65536,
  "test_duration_ms": 202,
  "test_method": "esp32_http_speedtest"
}
```

---

## 6. Quick Testing Without ESP32 (Real Backend Ping)

Even before flashing the ESP32, open `http://localhost:5000` and click:
1. **Run Real Ping Test** — runs a genuine OS ping from your PC to your local Wi-Fi router and `8.8.8.8` and stores real results in SQLite.
2. **Run LAN Speed Test** — transfers real binary bytes between your browser and Flask, calculates real Mbps, and saves the measurement to SQLite.
