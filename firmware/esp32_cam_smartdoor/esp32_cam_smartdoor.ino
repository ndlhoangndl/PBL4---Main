#include <Arduino.h>
#include <WiFi.h>
#include <WebSocketsClient.h>
#include "esp_camera.h"
#include "esp_err.h"
#include "wifi_config.h"

constexpr char DEVICE_HEADERS[] = "X-SmartDoor-Key: " SMARTDOOR_DEVICE_KEY;
constexpr uint32_t WIFI_RETRY_MS = 15000;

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
  cameraConfig.fb_count = psramFound() ? 2 : 1;
  cameraConfig.grab_mode = CAMERA_GRAB_LATEST;
  cameraConfig.fb_location = psramFound() ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
}

WebSocketsClient cameraSocket;
bool cameraReady = false;
bool socketStarted = false;
bool firstFrameSent = false;
uint32_t lastFrame = 0;
uint32_t lastWifi = 0;

void onSocketEvent(WStype_t type, uint8_t *, size_t) {
  if (type == WStype_CONNECTED) {
    firstFrameSent = false;
    Serial.println("[SmartDoor] Camera connected");
  }
  if (type == WStype_DISCONNECTED) Serial.println("[SmartDoor] Camera disconnected");
}

void setup() {
  Serial.begin(115200);
  Serial.println("[SmartDoor] AI Thinker ESP32-CAM");
  configureCamera();
  const esp_err_t cameraStatus = esp_camera_init(&cameraConfig);
  cameraReady = cameraStatus == ESP_OK;
  if (!cameraReady) {
    Serial.printf("[SmartDoor] Camera init failed: %s (0x%x)\n", esp_err_to_name(cameraStatus),
                  static_cast<unsigned>(cameraStatus));
    return;
  }
  cameraSocket.onEvent(onSocketEvent);
  cameraSocket.setReconnectInterval(3000);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.onEvent([](arduino_event_id_t, arduino_event_info_t info) {
    Serial.printf("[WiFi] Disconnected, reason=%u\n", static_cast<unsigned>(info.wifi_sta_disconnected.reason));
  }, ARDUINO_EVENT_WIFI_STA_DISCONNECTED);
  Serial.printf("[WiFi] Connecting to %s\n", WIFI_SSID);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  lastWifi = millis();
}

void loop() {
  uint32_t now = millis();
  if (!cameraReady) {
    delay(100);
    return;
  }
  if (WiFi.status() != WL_CONNECTED) {
    if (socketStarted) {
      cameraSocket.disconnect();
      socketStarted = false;
    }
    if (now - lastWifi >= WIFI_RETRY_MS) {
      lastWifi = now;
      WiFi.reconnect();
    }
    delay(5);
    return;
  }
  if (!socketStarted) {
    cameraSocket.begin(SERVER_IP, SERVER_PORT, "/ws/esp32");
    cameraSocket.setExtraHeaders(DEVICE_HEADERS);
    cameraSocket.enableHeartbeat(15000, 3000, 2);
    socketStarted = true;
    Serial.print("[WiFi] Camera IP: ");
    Serial.println(WiFi.localIP());
    Serial.printf("[SmartDoor] Connecting to ws://%s:%u/ws/esp32\n", SERVER_IP, SERVER_PORT);
  }
  cameraSocket.loop();
  if (cameraSocket.isConnected() && now - lastFrame >= 100) {
    lastFrame = now;
    camera_fb_t *fb = esp_camera_fb_get();
    if (fb) {
      if (fb->format == PIXFORMAT_JPEG && fb->len) {
        const bool sent = cameraSocket.sendBIN(fb->buf, fb->len);
        if (sent && !firstFrameSent) {
          Serial.printf("[SmartDoor] First JPEG sent (%u bytes)\n", static_cast<unsigned>(fb->len));
          firstFrameSent = true;
        }
      }
      esp_camera_fb_return(fb);
    }
  }
  yield();
}
