#include <Arduino.h>
#include <ESP_I2S.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <vector>
#include "wifi_config.h"

constexpr int MIC_WS = 42;
constexpr int MIC_SD = 40;
constexpr int MIC_BCLK = 41;
constexpr uint32_t SAMPLE_RATE = 16000;
constexpr uint8_t CAPTURE_SECONDS = 7;
constexpr size_t FRAMES_PER_BLOCK = SAMPLE_RATE / 10; // 100 ms

I2SClass mic;
int32_t frames[FRAMES_PER_BLOCK][2];

bool connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return true;
  Serial.printf("Connecting Wi-Fi: %s\n", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  const uint32_t started = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - started < 20000) {
    delay(300);
    Serial.print('.');
  }
  Serial.println();
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("Wi-Fi failed; check SSID/password and same-LAN access.");
    return false;
  }
  Serial.print("Wi-Fi connected. ESP IP: "); Serial.println(WiFi.localIP());
  Serial.printf("SmartDoor server: http://%s:%u\n", SERVER_IP, SERVER_PORT);
  return true;
}

bool captureAndSend() {
  if (!connectWifi()) return false;
  Serial.println("Speak the six digits now; recording 7 seconds...");
  std::vector<int16_t> pcm;
  pcm.reserve(SAMPLE_RATE * CAPTURE_SECONDS);
  const uint32_t started = millis();
  while (millis() - started < CAPTURE_SECONDS * 1000UL) {
    const size_t bytesRead = mic.readBytes(reinterpret_cast<char*>(frames), sizeof(frames));
    const size_t count = bytesRead / sizeof(frames[0]);
    for (size_t i = 0; i < count; ++i) {
      int32_t sample = frames[i][0] >> 16; // signed 16-bit PCM, left I2S slot
      sample = constrain(sample, -32768, 32767);
      pcm.push_back(static_cast<int16_t>(sample));
    }
  }
  if (pcm.size() < SAMPLE_RATE) {
    Serial.println("I2S returned too little audio.");
    return false;
  }
  Serial.printf("Sending %u PCM samples to SmartDoor...\n", static_cast<unsigned>(pcm.size()));
  HTTPClient http;
  const String url = String("http://") + SERVER_IP + ":" + SERVER_PORT + "/api/verify-voice-pcm?sample_rate=16000";
  http.setTimeout(25000);
  if (!http.begin(url)) { Serial.println("HTTP connection setup failed."); return false; }
  http.addHeader("Content-Type", "application/octet-stream");
  const int status = http.POST(reinterpret_cast<uint8_t*>(pcm.data()), pcm.size() * sizeof(int16_t));
  const String response = http.getString();
  http.end();
  Serial.printf("Server HTTP %d: %s\n", status, response.c_str());
  return status >= 200 && status < 300;
}

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(30);
  mic.setTimeout(300);
  mic.setPins(MIC_BCLK, MIC_WS, -1, MIC_SD);
  if (!mic.begin(I2S_MODE_STD, SAMPLE_RATE, I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO)) {
    Serial.println("I2S microphone failed to start; check BCLK/WS/SD wiring.");
    for (;;) delay(1000);
  }
  Serial.println("ESP32-S3 mic ready. Select VOICE_CODE on SmartDoor, then type r + Enter here.");
  connectWifi();
}

bool pollCaptureRequest() {
  HTTPClient http;
  const String url = String("http://") + SERVER_IP + ":" + SERVER_PORT + "/api/voice/capture/poll";
  http.setTimeout(1200);
  if (!http.begin(url)) return false;
  const int status = http.GET();
  const String response = status == HTTP_CODE_OK ? http.getString() : String();
  http.end();
  return status == HTTP_CODE_OK && response.indexOf("\"capture\":true") >= 0;
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    connectWifi();
    return;
  }
  // The web dashboard can request capture; keep Serial `r` as a manual fallback.
  static uint32_t lastPoll = 0;
  if (millis() - lastPoll >= 700) {
    lastPoll = millis();
    if (pollCaptureRequest()) {
      Serial.println("Dashboard requested ESP32 mic capture.");
      captureAndSend();
    }
  }
  if (Serial.available()) {
    const char command = Serial.read();
    if (command == 'r' || command == 'R') captureAndSend();
  }
  delay(5);
}
