#pragma once

#include <esp_camera.h>
#include <esp_err.h>

WebSocketsClient cameraSocket;
std::atomic<bool> cameraStreaming{false};

bool initializeDoorCamera() {
  // ESP32-S3 WROOM CAM with the S3-EYE camera wiring.
  camera_config_t config{};
  config.pin_pwdn = -1;
  config.pin_reset = -1;
  config.pin_xclk = 15;
  config.pin_sccb_sda = 4;
  config.pin_sccb_scl = 5;
  config.pin_d0 = 11;
  config.pin_d1 = 9;
  config.pin_d2 = 8;
  config.pin_d3 = 10;
  config.pin_d4 = 12;
  config.pin_d5 = 18;
  config.pin_d6 = 17;
  config.pin_d7 = 16;
  config.pin_vsync = 6;
  config.pin_href = 7;
  config.pin_pclk = 13;
  config.xclk_freq_hz = 20000000;
  config.ledc_timer = LEDC_TIMER_1;
  config.ledc_channel = LEDC_CHANNEL_2;
  config.pixel_format = PIXFORMAT_JPEG;
  config.frame_size = FRAMESIZE_QVGA;
  config.jpeg_quality = 12;
  bool hasPsram = psramFound();
  config.fb_count = hasPsram ? 2 : 1;
  config.grab_mode = hasPsram ? CAMERA_GRAB_LATEST : CAMERA_GRAB_WHEN_EMPTY;
  config.fb_location = hasPsram ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  if (!hasPsram) Serial.println("[Camera] PSRAM unavailable; check OPI PSRAM setting");

  const esp_err_t result = esp_camera_init(&config);
  if (result != ESP_OK) {
    Serial.printf("[Camera] Init failed: %s (0x%x)\n", esp_err_to_name(result),
                  static_cast<unsigned>(result));
    return false;
  }
  const sensor_t *sensor = esp_camera_sensor_get();
  if (sensor) Serial.printf("[Camera] Ready, sensor PID=0x%04x\n", static_cast<unsigned>(sensor->id.PID));
  return true;
}

void doorCameraTask(void *) {
  ServerEndpoint cameraEndpoint;
  uint32_t lastFrame = 0;
  bool captureErrorReported = false;
  cameraSocket.setReconnectInterval(3000);
  cameraSocket.onEvent([](WStype_t type, uint8_t *, size_t) {
    if (type == WStype_CONNECTED) Serial.println("[Camera] WebSocket connected");
    if (type == WStype_DISCONNECTED) {
      cameraStreaming.store(false);
      Serial.println("[Camera] WebSocket disconnected");
    }
  });

  for (;;) {
    const ServerEndpoint endpoint = readServerEndpoint();
    if (cameraEndpoint.address && (WiFi.status() != WL_CONNECTED ||
        endpoint.address != cameraEndpoint.address || endpoint.port != cameraEndpoint.port)) {
      cameraSocket.disconnect();
      cameraEndpoint = {};
      cameraStreaming.store(false);
    }
    if (WiFi.status() != WL_CONNECTED || !endpoint.address) {
      vTaskDelay(pdMS_TO_TICKS(50));
      continue;
    }

    if (!cameraEndpoint.address) {
      cameraSocket.begin(IPAddress(endpoint.address).toString(), endpoint.port, "/ws/esp32");
      cameraSocket.setExtraHeaders(DEVICE_HEADERS);
      cameraSocket.enableHeartbeat(15000, 3000, 2);
      cameraEndpoint = endpoint;
    }
    cameraSocket.loop();

    uint32_t now = millis();
    if (cameraSocket.isConnected() && now - lastFrame >= 100) {
      lastFrame = now;
      camera_fb_t *frame = esp_camera_fb_get();
      if (frame) {
        captureErrorReported = false;
        bool sent = frame->format == PIXFORMAT_JPEG && frame->len > 0 &&
                    cameraSocket.sendBIN(frame->buf, frame->len);
        const unsigned bytes = frame->len;
        esp_camera_fb_return(frame);
        if (!cameraStreaming.exchange(sent) && sent) {
          Serial.printf("[Camera] First JPEG sent (%u bytes)\n", bytes);
        }
      } else {
        cameraStreaming.store(false);
        if (!captureErrorReported) Serial.println("[Camera] Frame capture failed");
        captureErrorReported = true;
      }
    }
    vTaskDelay(pdMS_TO_TICKS(10));
  }
}
