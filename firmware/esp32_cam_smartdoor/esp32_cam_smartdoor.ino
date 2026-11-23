/*
  SmartDoor camera + relay firmware for AI-Thinker ESP32-CAM.
  Install libraries: WebSockets (Markus Sattler) and ArduinoJson 7.
  Set WIFI_SSID, WIFI_PASSWORD and SERVER_IP before flashing.
*/
#include <Arduino.h>
#include <WiFi.h>
#include <WebSocketsClient.h>
#include <ArduinoJson.h>
#include "esp_camera.h"

// ---------- User configuration ----------
static const char *WIFI_SSID = "YOUR_WIFI_SSID";
static const char *WIFI_PASSWORD = "YOUR_WIFI_PASSWORD";
// Use the computer's LAN IPv4 address shown by start_server.bat (never 0.0.0.0).
static const char *SERVER_IP = "192.168.1.10";
static const uint16_t SERVER_PORT = 8000;

// ---------- SmartDoor pins ----------
static constexpr int RELAY_PIN = 13;       // Relay module IN; use a 12 V-rated driver/module.
static constexpr int RELAY_ON = HIGH;      // Change to LOW for active-low relay modules.
static constexpr int RELAY_OFF = (RELAY_ON == HIGH) ? LOW : HIGH;
static constexpr int SERIAL1_TX_PIN = 15;  // ESP32-CAM GPIO15 TX -> Uno RX (optional).
static constexpr int STATUS_LED_PIN = 4;   // AI-Thinker flash LED; flashes on spoof alert.
static constexpr int STATUS_LED_ON = HIGH;
static constexpr uint32_t UNLOCK_MS = 5000;
static constexpr uint32_t FRAME_INTERVAL_MS = 80;  // about 12.5 FPS.
static constexpr uint32_t HEARTBEAT_MS = 3000;
static constexpr uint32_t WIFI_RETRY_MS = 3000;

// AI-Thinker ESP32-CAM camera pin map.
static camera_config_t cameraConfig = {};

void configureCamera() {
  cameraConfig.pin_pwdn = 32;
  cameraConfig.pin_reset = -1;
  cameraConfig.pin_xclk = 0;
  cameraConfig.pin_sccb_sda = 26;
  cameraConfig.pin_sccb_scl = 27;
  cameraConfig.pin_d7 = 35;
  cameraConfig.pin_d6 = 34;
  cameraConfig.pin_d5 = 39;
  cameraConfig.pin_d4 = 36;
  cameraConfig.pin_d3 = 21;
  cameraConfig.pin_d2 = 19;
  cameraConfig.pin_d1 = 18;
  cameraConfig.pin_d0 = 5;
  cameraConfig.pin_vsync = 25;
  cameraConfig.pin_href = 23;
  cameraConfig.pin_pclk = 22;
  cameraConfig.xclk_freq_hz = 20000000;
  cameraConfig.ledc_timer = LEDC_TIMER_0;
  cameraConfig.ledc_channel = LEDC_CHANNEL_0;
  cameraConfig.pixel_format = PIXFORMAT_JPEG;
  cameraConfig.frame_size = FRAMESIZE_QVGA;
  cameraConfig.jpeg_quality = 12;
  cameraConfig.fb_count = 2;
  cameraConfig.grab_mode = CAMERA_GRAB_LATEST;
  cameraConfig.fb_location = CAMERA_FB_IN_PSRAM;
}

WebSocketsClient webSocket;
bool cameraReady = false;
bool socketStarted = false;
bool relayActive = false;
uint32_t relayOffAt = 0;
uint32_t lastFrameAt = 0;
uint32_t lastHeartbeatAt = 0;
uint32_t lastWifiAttemptAt = 0;
uint32_t ledOffAt = 0;
bool ledActive = false;
bool socketConnected = false;

static bool timeReached(uint32_t now, uint32_t deadline) {
  return static_cast<int32_t>(now - deadline) >= 0;
}

void startSocket() {
  if (socketStarted || WiFi.status() != WL_CONNECTED) return;
  webSocket.begin(SERVER_IP, SERVER_PORT, "/ws/esp32");
  webSocket.setReconnectInterval(3000);
  webSocket.enableHeartbeat(15000, 3000, 2);
  socketStarted = true;
}

void activateRelay() {
  digitalWrite(RELAY_PIN, RELAY_ON);
  relayActive = true;
  relayOffAt = millis() + UNLOCK_MS;
  Serial1.print("OPEN\n");
  Serial.println("Door unlock: relay on for 5 seconds");
}

void lockDoor() {
  digitalWrite(RELAY_PIN, RELAY_OFF);
  relayActive = false;
  Serial.println("Door relay off");
}

void triggerSpoofAlert() {
  Serial1.print("ALARM\n");
  digitalWrite(STATUS_LED_PIN, STATUS_LED_ON);
  ledActive = true;
  ledOffAt = millis() + 350;
  Serial.println("Spoof alert received");
}

void onWebSocketEvent(WStype_t type, uint8_t *payload, size_t length) {
  if (type == WStype_CONNECTED) {
    socketConnected = true;
    Serial.println("SmartDoor server connected");
    lastHeartbeatAt = 0;
    return;
  }
  if (type == WStype_DISCONNECTED) {
    socketConnected = false;
    Serial.println("SmartDoor server disconnected; reconnecting automatically");
    return;
  }
  if (type != WStype_TEXT) return;

  JsonDocument doc;
  DeserializationError error = deserializeJson(doc, payload, length);
  if (error) {
    Serial.printf("Invalid command JSON: %s\n", error.c_str());
    return;
  }
  const char *eventName = doc["event"] | "";
  if (strcmp(eventName, "DOOR_COMMAND") == 0) {
    const char *action = doc["action"] | "";
    if (strcmp(action, "UNLOCK") == 0) activateRelay();
    else if (strcmp(action, "LOCK") == 0) lockDoor();
  } else if (strcmp(eventName, "ALERT") == 0) {
    const char *alertType = doc["type"] | "";
    if (strcmp(alertType, "SPOOF_DETECTED") == 0) triggerSpoofAlert();
  }
}

void sendHeartbeat(uint32_t now) {
  if (!socketConnected || now - lastHeartbeatAt < HEARTBEAT_MS) return;
  JsonDocument doc;
  doc["event"] = "HEARTBEAT";
  doc["door"] = relayActive ? "unlocking" : "locked";
  doc["rssi"] = WiFi.RSSI();
  String json;
  serializeJson(doc, json);
  webSocket.sendTXT(json);
  lastHeartbeatAt = now;
}

void sendCameraFrame(uint32_t now) {
  if (!cameraReady || !socketConnected || now - lastFrameAt < FRAME_INTERVAL_MS) return;
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) return;
  if (fb->format == PIXFORMAT_JPEG && fb->len > 0) {
    webSocket.sendBIN(fb->buf, fb->len);
    lastFrameAt = now;
  }
  esp_camera_fb_return(fb);
}

void setup() {
  Serial.begin(115200);
  Serial1.begin(115200, SERIAL_8N1, -1, SERIAL1_TX_PIN);
  pinMode(RELAY_PIN, OUTPUT);
  digitalWrite(RELAY_PIN, RELAY_OFF);
  pinMode(STATUS_LED_PIN, OUTPUT);
  digitalWrite(STATUS_LED_PIN, !STATUS_LED_ON);

  configureCamera();
  cameraReady = (esp_camera_init(&cameraConfig) == ESP_OK);
  if (!cameraReady) Serial.println("Camera init failed; check AI-Thinker board selection and camera pins");
  else Serial.println("Camera ready: QVGA 320x240 JPEG");

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  lastWifiAttemptAt = millis();
  Serial.printf("Connecting Wi-Fi; SmartDoor server is %s:%u\n", SERVER_IP, SERVER_PORT);
}

void loop() {
  const uint32_t now = millis();
  if (WiFi.status() != WL_CONNECTED) {
    socketConnected = false;
    if (socketStarted) {
      webSocket.disconnect();
      socketStarted = false;
    }
    if (now - lastWifiAttemptAt >= WIFI_RETRY_MS) {
      lastWifiAttemptAt = now;
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
      Serial.println("Retrying Wi-Fi connection");
    }
  } else {
    startSocket();
  }

  if (socketStarted) webSocket.loop();
  if (relayActive && timeReached(now, relayOffAt)) lockDoor();
  if (ledActive && timeReached(now, ledOffAt)) {
    digitalWrite(STATUS_LED_PIN, !STATUS_LED_ON);
    ledActive = false;
  }
  sendHeartbeat(now);
  sendCameraFrame(now);
  yield();
}
