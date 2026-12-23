/*
 * ============================================================================
 * Wi-Fi Latency and Network Bandwidth Optimization Using ESP32
 * Single-File ESP32 Arduino IDE (C++) Firmware
 * ============================================================================
 *
 * Hardware:
 *   - ESP32 DevKit V1 / NodeMCU-32S
 *   - Breadboard + Jumper Wires (optional status LED on GPIO 2 built-in)
 *   - USB Data Cable (5V power + Serial Monitor at 115200 baud)
 *
 * Required Arduino IDE Libraries:
 *   1. Built-in (ESP32 Board Package by Espressif):
 *      - WiFi.h
 *      - HTTPClient.h
 *      - esp_wifi.h
 *   2. Install from Library Manager:
 *      - "ESP32Ping" by Marian Craciunescu (https://github.com/marian-craciunescu/ESP32Ping)
 *
 * NO FAKE DATA:
 *   - Wi-Fi Latency    : Real ICMP ping to your Wi-Fi Router (WiFi.gatewayIP())
 *   - Internet Latency : Real ICMP ping to 8.8.8.8 (Google DNS)
 *   - Download Speed   : Real HTTP binary GET from Flask /api/speedtest/download
 *   - Upload Speed     : Real HTTP binary POST to Flask /api/speedtest/upload
 *
 * Important Note on Bandwidth Scope:
 *   The HTTP speed test runs between the ESP32 and your Flask PC on the same
 *   Wi-Fi network, so it measures real LOCAL Wi-Fi/LAN TCP throughput (ESP32
 *   typically achieves ~5-25 Mbps depending on signal strength & congestion).
 * ============================================================================
 */

#include <WiFi.h>
#include <HTTPClient.h>
#include <esp_wifi.h>
#include <ESP32Ping.h>

// ===================== USER CONFIGURATION (EDIT THESE) ======================
const char* WIFI_SSID       = "YOUR_WIFI_NAME";
const char* WIFI_PASSWORD   = "YOUR_WIFI_PASSWORD";

// IP address of the PC running `python backend/app.py` (find with `ipconfig`)
const char* BACKEND_HOST    = "192.168.1.100";
const uint16_t BACKEND_PORT = 5000;

const char* DEVICE_ID       = "esp32-node-01";
const char* DEVICE_NAME     = "ESP32 Lab Monitor";
const char* FIRMWARE_VER    = "v3.0.0-real-api";
const char* INTERNET_TARGET = "8.8.8.8";

// Set true for lowest latency jitter (disables ESP32 modem sleep mode)
const bool LOW_LATENCY_MODE = true;

// Built-in LED pin on most ESP32 DevKit boards (indicates backend sync)
const int STATUS_LED_PIN    = 2;

// Measurement intervals (milliseconds)
const unsigned long HEARTBEAT_INTERVAL_MS = 10000;   // Every 10 sec
const unsigned long LATENCY_INTERVAL_MS   = 15000;   // Every 15 sec
const unsigned long BANDWIDTH_INTERVAL_MS = 60000;   // Every 60 sec (avoids saturating Wi-Fi)

// Real HTTP throughput test sizes (bytes)
const size_t DOWNLOAD_TEST_BYTES = 262144;           // 256 KB
const size_t UPLOAD_TEST_BYTES   = 65536;            // 64 KB
const int    PING_PROBES         = 4;                // Probes per target
// ============================================================================

unsigned long lastHeartbeatMs = 0;
unsigned long lastLatencyMs   = 0;
unsigned long lastBandwidthMs = 0;

struct PingStats {
  bool reachable;
  float avgMs;
  float minMs;
  float maxMs;
  float jitterMs;
  float lossPct;
};

String apiUrl(const char* path) {
  return String("http://") + BACKEND_HOST + ":" + String(BACKEND_PORT) + String(path);
}

// Safely escape quotes/backslashes inside JSON strings (e.g., SSID names)
String jsonEscape(const String& input) {
  String out;
  out.reserve(input.length() + 4);
  for (size_t i = 0; i < input.length(); i++) {
    char c = input[i];
    if (c == '"' || c == '\\') out += '\\';
    out += c;
  }
  return out;
}

String buildDeviceJsonFields() {
  String fields;
  fields += "\"device_id\":\"" + jsonEscape(DEVICE_ID) + "\",";
  fields += "\"name\":\"" + jsonEscape(DEVICE_NAME) + "\",";
  fields += "\"ip_address\":\"" + WiFi.localIP().toString() + "\",";
  fields += "\"gateway_ip\":\"" + WiFi.gatewayIP().toString() + "\",";
  fields += "\"subnet_mask\":\"" + WiFi.subnetMask().toString() + "\",";
  fields += "\"dns_server\":\"" + WiFi.dnsIP().toString() + "\",";
  fields += "\"mac_address\":\"" + WiFi.macAddress() + "\",";
  fields += "\"ssid\":\"" + jsonEscape(WiFi.SSID()) + "\",";
  fields += "\"bssid\":\"" + WiFi.BSSIDstr() + "\",";
  fields += "\"channel\":" + String(WiFi.channel()) + ",";
  fields += "\"rssi_dbm\":" + String(WiFi.RSSI()) + ",";
  fields += "\"firmware\":\"" + String(FIRMWARE_VER) + "\",";
  fields += "\"free_heap_kb\":" + String(ESP.getFreeHeap() / 1024) + ",";
  fields += "\"chip_temp_c\":" + String(temperatureRead(), 1) + ",";
  fields += "\"uptime_sec\":" + String(millis() / 1000);
  return fields;
}

bool httpPostJson(const char* path, const String& jsonBody) {
  if (WiFi.status() != WL_CONNECTED) return false;

  HTTPClient http;
  http.setTimeout(8000);
  String url = apiUrl(path);
  http.begin(url);
  http.addHeader("Content-Type", "application/json");

  int code = http.POST(jsonBody);
  String resp = http.getString();
  http.end();

  if (code >= 200 && code < 300) {
    digitalWrite(STATUS_LED_PIN, HIGH);
    delay(40);
    digitalWrite(STATUS_LED_PIN, LOW);
    Serial.printf("[API OK] POST %s -> HTTP %d\n", path, code);
    return true;
  } else {
    Serial.printf("[API ERR] POST %s -> HTTP %d | %s\n", path, code, resp.c_str());
    return false;
  }
}

void ensureWiFiConnected() {
  if (WiFi.status() == WL_CONNECTED) return;

  Serial.printf("\n[WiFi] Connecting to SSID: %s\n", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  unsigned long startAttempt = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - startAttempt < 20000) {
    delay(400);
    Serial.print(".");
  }

  if (WiFi.status() == WL_CONNECTED) {
    if (LOW_LATENCY_MODE) {
      // Eliminates periodic modem sleep wake-up jitter
      esp_wifi_set_ps(WIFI_PS_NONE);
      Serial.println("\n[WiFi] Power-save disabled (WIFI_PS_NONE) for lower latency.");
    }
    Serial.println("[WiFi] Connected!");
    Serial.println("  IP Address : " + WiFi.localIP().toString());
    Serial.println("  Gateway IP : " + WiFi.gatewayIP().toString());
    Serial.printf ("  RSSI       : %d dBm | Channel: %d\n", WiFi.RSSI(), WiFi.channel());
  } else {
    Serial.println("\n[WiFi] Connection failed. Will retry shortly...");
  }
}

// Run genuine ICMP ping probes individually so we can compute min/max/jitter/loss
PingStats measurePing(IPAddress target, int probes) {
  PingStats stats = { false, 0, 0, 0, 0, 100.0f };
  float samples[10];
  int okCount = 0;
  if (probes > 10) probes = 10;

  for (int i = 0; i < probes; i++) {
    bool ok = Ping.ping(target, 1);
    if (ok) {
      float rtt = Ping.averageTime();
      samples[okCount++] = rtt;
    }
    delay(80);
  }

  stats.lossPct = ((float)(probes - okCount) / (float)probes) * 100.0f;
  if (okCount == 0) {
    return stats;
  }

  stats.reachable = true;
  float sum = 0.0f;
  stats.minMs = samples[0];
  stats.maxMs = samples[0];
  for (int i = 0; i < okCount; i++) {
    sum += samples[i];
    if (samples[i] < stats.minMs) stats.minMs = samples[i];
    if (samples[i] > stats.maxMs) stats.maxMs = samples[i];
  }
  stats.avgMs = sum / (float)okCount;

  if (okCount > 1) {
    float diffSum = 0.0f;
    for (int i = 1; i < okCount; i++) {
      diffSum += fabs(samples[i] - samples[i - 1]);
    }
    stats.jitterMs = diffSum / (float)(okCount - 1);
  }
  return stats;
}

void sendHeartbeat() {
  String body = "{" + buildDeviceJsonFields() + "}";
  httpPostJson("/api/heartbeat", body);
}

void runLatencyCycle() {
  IPAddress gateway = WiFi.gatewayIP();
  IPAddress inetDns;
  inetDns.fromString(INTERNET_TARGET);

  Serial.println("\n[PING] Measuring Wi-Fi (gateway) latency...");
  PingStats gw = measurePing(gateway, PING_PROBES);
  if (gw.reachable) {
    Serial.printf("  Wi-Fi Gateway (%s): avg=%.1f ms | jitter=%.1f ms | loss=%.1f%%\n",
                  gateway.toString().c_str(), gw.avgMs, gw.jitterMs, gw.lossPct);
  } else {
    Serial.println("  Wi-Fi Gateway unreachable (100% loss).");
  }

  Serial.println("[PING] Measuring Internet latency...");
  PingStats net = measurePing(inetDns, PING_PROBES);
  if (net.reachable) {
    Serial.printf("  Internet (%s): avg=%.1f ms | jitter=%.1f ms | loss=%.1f%%\n",
                  INTERNET_TARGET, net.avgMs, net.jitterMs, net.lossPct);
  } else {
    Serial.println("  Internet target unreachable (100% loss).");
  }

  if (!gw.reachable && !net.reachable) {
    Serial.println("[PING] Skipping POST — neither target responded.");
    return;
  }

  String body = "{";
  body += buildDeviceJsonFields() + ",";
  body += "\"source\":\"esp32\",";
  body += "\"internet_host\":\"" + String(INTERNET_TARGET) + "\"";

  if (gw.reachable) {
    body += ",\"wifi_latency_ms\":" + String(gw.avgMs, 2);
    body += ",\"wifi_min_ms\":" + String(gw.minMs, 2);
    body += ",\"wifi_max_ms\":" + String(gw.maxMs, 2);
    body += ",\"wifi_jitter_ms\":" + String(gw.jitterMs, 2);
    body += ",\"wifi_packet_loss_pct\":" + String(gw.lossPct, 1);
  }
  if (net.reachable) {
    body += ",\"internet_latency_ms\":" + String(net.avgMs, 2);
    body += ",\"internet_min_ms\":" + String(net.minMs, 2);
    body += ",\"internet_max_ms\":" + String(net.maxMs, 2);
    body += ",\"internet_jitter_ms\":" + String(net.jitterMs, 2);
    body += ",\"internet_packet_loss_pct\":" + String(net.lossPct, 1);
  }
  body += "}";

  httpPostJson("/api/latency", body);
}

// Measure REAL HTTP download speed (bytes/time) from Flask backend
float measureDownloadMbps(size_t& totalBytesOut, unsigned long& elapsedMsOut) {
  totalBytesOut = 0;
  elapsedMsOut = 0;

  HTTPClient http;
  http.setTimeout(15000);
  String url = apiUrl("/api/speedtest/download?bytes=") + String(DOWNLOAD_TEST_BYTES);
  http.begin(url);

  unsigned long tStart = micros();
  int code = http.GET();
  if (code != HTTP_CODE_OK) {
    Serial.printf("[BW] Download test HTTP failed: %d\n", code);
    http.end();
    return -1.0f;
  }

  WiFiClient* stream = http.getStreamPtr();
  uint8_t buf[1024];
  int contentLen = http.getSize();
  unsigned long lastReadMs = millis();

  while (http.connected() && (contentLen > 0 || contentLen == -1)) {
    size_t avail = stream->available();
    if (avail > 0) {
      int readLen = stream->readBytes(buf, avail > sizeof(buf) ? sizeof(buf) : avail);
      if (readLen > 0) {
        totalBytesOut += readLen;
        lastReadMs = millis();
        if (contentLen > 0) contentLen -= readLen;
      }
    } else {
      if (millis() - lastReadMs > 3000) break;
      delay(1);
    }
  }

  unsigned long elapsedUs = micros() - tStart;
  http.end();

  if (totalBytesOut == 0 || elapsedUs == 0) return -1.0f;
  elapsedMsOut = elapsedUs / 1000;
  float elapsedSec = (float)elapsedUs / 1000000.0f;
  return ((float)totalBytesOut * 8.0f) / (elapsedSec * 1000000.0f);
}

// Measure REAL HTTP upload speed (bytes/time) to Flask backend
float measureUploadMbps(size_t& totalBytesOut, unsigned long& elapsedMsOut) {
  totalBytesOut = 0;
  elapsedMsOut = 0;

  uint8_t* payload = (uint8_t*)malloc(UPLOAD_TEST_BYTES);
  if (!payload) {
    Serial.println("[BW] Upload buffer allocation failed (low heap).");
    return -1.0f;
  }
  memset(payload, 0x5A, UPLOAD_TEST_BYTES);

  HTTPClient http;
  http.setTimeout(15000);
  http.begin(apiUrl("/api/speedtest/upload"));
  http.addHeader("Content-Type", "application/octet-stream");

  unsigned long tStart = micros();
  int code = http.POST(payload, UPLOAD_TEST_BYTES);
  unsigned long elapsedUs = micros() - tStart;
  http.end();
  free(payload);

  if (code < 200 || code >= 300 || elapsedUs == 0) {
    Serial.printf("[BW] Upload test HTTP failed: %d\n", code);
    return -1.0f;
  }

  totalBytesOut = UPLOAD_TEST_BYTES;
  elapsedMsOut = elapsedUs / 1000;
  float elapsedSec = (float)elapsedUs / 1000000.0f;
  return ((float)totalBytesOut * 8.0f) / (elapsedSec * 1000000.0f);
}

void runBandwidthCycle() {
  Serial.println("\n[BW] Running real HTTP LAN throughput test against Flask backend...");
  size_t dlBytes = 0, ulBytes = 0;
  unsigned long dlMs = 0, ulMs = 0;

  float dlMbps = measureDownloadMbps(dlBytes, dlMs);
  float ulMbps = measureUploadMbps(ulBytes, ulMs);

  if (dlMbps < 0 && ulMbps < 0) {
    Serial.println("[BW] Throughput tests failed — skipping POST.");
    return;
  }

  Serial.printf("  Download: %.2f Mbps (%u bytes in %lu ms)\n", dlMbps, (unsigned)dlBytes, dlMs);
  Serial.printf("  Upload  : %.2f Mbps (%u bytes in %lu ms)\n", ulMbps, (unsigned)ulBytes, ulMs);

  String body = "{";
  body += buildDeviceJsonFields() + ",";
  if (dlMbps >= 0) {
    body += "\"download_mbps\":" + String(dlMbps, 2) + ",";
    body += "\"bytes_downloaded\":" + String((unsigned)dlBytes) + ",";
  }
  if (ulMbps >= 0) {
    body += "\"upload_mbps\":" + String(ulMbps, 2) + ",";
    body += "\"bytes_uploaded\":" + String((unsigned)ulBytes) + ",";
  }
  body += "\"test_duration_ms\":" + String(dlMs + ulMs) + ",";
  body += "\"test_method\":\"esp32_http_speedtest\",";
  body += "\"target_url\":\"" + apiUrl("/api/speedtest") + "\"";
  body += "}";

  httpPostJson("/api/bandwidth", body);
}

void setup() {
  pinMode(STATUS_LED_PIN, OUTPUT);
  digitalWrite(STATUS_LED_PIN, LOW);

  Serial.begin(115200);
  delay(500);
  Serial.println("\n=======================================================");
  Serial.println("  ESP32 Wi-Fi Latency & Bandwidth Monitor (Real Data)");
  Serial.println("=======================================================");

  ensureWiFiConnected();
  if (WiFi.status() == WL_CONNECTED) {
    sendHeartbeat();
    runLatencyCycle();
    runBandwidthCycle();
    lastHeartbeatMs = millis();
    lastLatencyMs   = millis();
    lastBandwidthMs = millis();
  }
}

void loop() {
  ensureWiFiConnected();
  if (WiFi.status() != WL_CONNECTED) {
    delay(3000);
    return;
  }

  unsigned long now = millis();

  if (now - lastHeartbeatMs >= HEARTBEAT_INTERVAL_MS) {
    lastHeartbeatMs = now;
    sendHeartbeat();
  }

  if (now - lastLatencyMs >= LATENCY_INTERVAL_MS) {
    lastLatencyMs = now;
    runLatencyCycle();
  }

  if (now - lastBandwidthMs >= BANDWIDTH_INTERVAL_MS) {
    lastBandwidthMs = now;
    runBandwidthCycle();
  }

  delay(200);
}
