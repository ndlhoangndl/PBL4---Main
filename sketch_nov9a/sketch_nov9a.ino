#include <Arduino.h>
#include <ArduinoJson.h>
#include <WiFi.h>
#include <WebSocketsClient.h>
#include <esp_random.h>
#include <atomic>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <freertos/task.h>
#include "door_hardware.h"
#include "wifi_config.h"
#include "server_discovery.h"

constexpr char DEVICE_HEADERS[] = "X-SmartDoor-Key: " SMARTDOOR_DEVICE_KEY;
#include "door_camera.h"
constexpr uint32_t WIFI_RETRY_MS = 15000;
constexpr uint32_t AUTH_TIMEOUT_MS = 7500;
constexpr uint32_t DISTANCE_INTERVAL_MS = 85;
constexpr int PRESENCE_DISTANCE_CM = 50;
constexpr uint8_t REQUIRED_NEAR_SAMPLES = 4;
constexpr uint32_t PRESENCE_CLEAR_MS = 3000;

constexpr size_t SOCKET_MESSAGE_SIZE = 320;
struct SocketMessage {
  WStype_t type;
  char text[SOCKET_MESSAGE_SIZE];
};
QueueHandle_t incoming;
QueueHandle_t outgoing;
std::atomic<bool> connected{false};
WebSocketsClient smartDoorSocket;
bool socketStarted = false;
bool personPresent = false;
uint8_t nearSamples = 0;
bool enrollmentPaused = false;
bool requestedThisVisit = false;
bool attemptLeftArea = false;
uint8_t denials = 0;
uint32_t lockoutUntil = 0;
uint32_t lastDistance = 0;
uint32_t lastSeen = 0;
uint32_t lastWifi = 0;
uint32_t lastReport = 0;
uint32_t authUntil = 0;
String activeAttempt;
String lastCommand;
String waitingCommand;
LatchState commandGoal = LOCKED;

bool sendMessage(JsonDocument &doc) {
  if (!connected.load() || measureJson(doc) >= SOCKET_MESSAGE_SIZE) return false;
  SocketMessage message{};
  serializeJson(doc, message.text, sizeof(message.text));
  return xQueueSend(outgoing, &message, 0) == pdTRUE;
}

void report(const char *event, const String &id, bool applied, const char *reason) {
  JsonDocument doc;
  doc["event"] = event;
  doc["door"] = doorClosed ? "closed" : "open";
  doc["latch"] = latchName();
  doc["rssi"] = WiFi.RSSI();
  doc["enrollment_paused"] = enrollmentPaused;
  if (id.length()) {
    doc["id"] = id;
    doc["applied"] = applied;
    doc["reason"] = reason;
  }
  sendMessage(doc);
}

void telemetry() {
  report("TELEMETRY", "", false, "");
  lastReport = millis();
}

void acknowledge(const String &id, bool applied, const char *reason) {
  report("COMMAND_ACK", id, applied, reason);
  lastReport = millis();
}

void handleCommand(JsonDocument &doc, uint32_t now) {
  const char *id = doc["id"] | "";
  const char *action = doc["action"] | "";
  if (!*id || lastCommand == id) return;
  lastCommand = id;
  if (!latchAvailable) {
    acknowledge(id, false, "servo_unavailable");
    return;
  }
  if (!closeConfirmed()) {
    acknowledge(id, false, "door_open");
    return;
  }
  if (latchMoving() || waitingCommand.length()) {
    acknowledge(id, false, "busy");
    return;
  }
  if (strcmp(action, "LOCK") == 0) {
    activeAttempt = "";
    requestedThisVisit = personPresent;
    if (latch == LOCKED) {
      const bool applied = setLatchPulse(SERVO_LOCKED_US);
      acknowledge(id, applied, applied ? "" : "servo_pwm_failed");
    } else if (lockLatch(now)) {
      waitingCommand = id;
      commandGoal = LOCKED;
      telemetry();
    } else {
      acknowledge(id, false, "servo_pwm_failed");
    }
    return;
  }
  if (strcmp(action, "UNLOCK") != 0) return;
  const char *attempt = doc["attempt_id"] | "";
  if (*attempt && (enrollmentPaused || attemptLeftArea || activeAttempt != attempt || reached(now, authUntil))) {
    acknowledge(id, false, "expired_attempt");
    return;
  }
  if (latch != LOCKED) {
    acknowledge(id, false, "busy");
    return;
  }

  activeAttempt = "";
  requestedThisVisit = personPresent;
  const int duration = doc["duration_sec"] | 5;
  if (!releaseLatch(now, static_cast<uint32_t>(constrain(duration, 1, 30)) * 1000)) {
    acknowledge(id, false, "servo_pwm_failed");
    return;
  }
  waitingCommand = id;
  commandGoal = RELEASED;
  telemetry();
  if (*attempt) {
    denials = 0;
    beep(1, 150);
    play(true);
  }
}

void handleResult(JsonDocument &doc) {
  const char *attempt = doc["attempt_id"] | "";
  if (!*attempt || activeAttempt != attempt || reached(millis(), authUntil)) return;
  activeAttempt = "";
  const char *result = doc["result"] | "";
  if (strcmp(result, "ENROLLMENT_PAUSED") == 0) return;
  Serial.printf("[SmartDoor] Face result: %s\n", result);
  if (strcmp(result, "DENIED") == 0 || strcmp(result, "SPOOF") == 0) {
    play(false);
    beep(3, 160);
    if (++denials >= 3) {
      lockoutUntil = millis() + 30000;
      beep(5, 200);
    }
  } else if (!attemptLeftArea) {
    beep(2, 100);
  }
}

void setEnrollmentPaused(bool paused) {
  if (enrollmentPaused == paused) return;
  enrollmentPaused = paused;
  activeAttempt = "";
  requestedThisVisit = personPresent;
  Serial.println(paused ? "[SmartDoor] Face access paused for enrollment"
                        : "[SmartDoor] Face access resumed");
  telemetry();
}

void onSocketEvent(WStype_t type, uint8_t *payload, size_t length) {
  SocketMessage message{};
  message.type = type;
  if (type == WStype_CONNECTED) {
    connected.store(true);
    Serial.println("[SmartDoor] Controller connected");
  } else if (type == WStype_DISCONNECTED) {
    connected.store(false);
    xQueueReset(outgoing);
    xQueueReset(incoming);
    Serial.println("[SmartDoor] Controller disconnected");
  } else if (type == WStype_TEXT && length < sizeof(message.text)) {
    memcpy(message.text, payload, length);
  } else {
    return;
  }
  xQueueSend(incoming, &message, 0);
}

void handleSocketMessages() {
  SocketMessage message{};
  while (xQueueReceive(incoming, &message, 0) == pdTRUE) {
    if (message.type == WStype_CONNECTED) {
      telemetry();
    } else if (message.type == WStype_DISCONNECTED) {
      activeAttempt = "";
      waitingCommand = "";
    } else if (connected.load()) {
      JsonDocument doc;
      if (deserializeJson(doc, message.text)) continue;
      const char *event = doc["event"] | "";
      if (!strcmp(event, "DOOR_COMMAND")) handleCommand(doc, millis());
      else if (!strcmp(event, "ACCESS_RESULT")) handleResult(doc);
      else if (!strcmp(event, "ENROLLMENT_STATE") && doc["paused"].is<bool>()) {
        setEnrollmentPaused(doc["paused"].as<bool>());
      }
    }
  }
}

void updateNetwork(uint32_t now) {
  static uint32_t retryDiscoveryAt = 0;
  static uint32_t handshakeStartedAt = 0;
  static bool wasConnected = false;
  if (WiFi.status() != WL_CONNECTED) {
    if (socketStarted) {
      smartDoorSocket.disconnect();
      socketStarted = false;
      connected.store(false);
      setServerEndpoint({});
      wasConnected = false;
    }
    if (now - lastWifi >= WIFI_RETRY_MS) {
      lastWifi = now;
      WiFi.reconnect();
    }
    return;
  }
  if (socketStarted && !connected.load() &&
      (wasConnected || now - handshakeStartedAt >= 5000)) {
    smartDoorSocket.disconnect();
    setServerEndpoint({});
    socketStarted = false;
    wasConnected = false;
    retryDiscoveryAt = now;
  }
  if (!socketStarted) {
    if (!reached(now, retryDiscoveryAt)) return;
    const ServerEndpoint endpoint = discoverSmartDoorServer();
    if (!endpoint.address) {
      retryDiscoveryAt = millis() + 3000;
      return;
    }
    const IPAddress address(endpoint.address);
    smartDoorSocket.begin(address.toString(), endpoint.port, "/ws/esp32-control");
    smartDoorSocket.setExtraHeaders(DEVICE_HEADERS);
    smartDoorSocket.enableHeartbeat(15000, 3000, 2);
    socketStarted = true;
    handshakeStartedAt = millis();
    setServerEndpoint(endpoint);
    Serial.print("[WiFi] Controller IP: ");
    Serial.println(WiFi.localIP());
    Serial.printf("[SmartDoor] Connecting to ws://%s:%u/ws/esp32-control\n",
                  address.toString().c_str(), endpoint.port);
  }
  smartDoorSocket.loop();
  wasConnected = wasConnected || connected.load();
  SocketMessage message{};
  while (connected.load() && xQueueReceive(outgoing, &message, 0) == pdTRUE) {
    if (!smartDoorSocket.sendTXT(message.text)) break;
  }
}

void networkTask(void *) {
  for (;;) {
    updateNetwork(millis());
    vTaskDelay(pdMS_TO_TICKS(10));
  }
}

void updateOutside(uint32_t now) {
  if (activeAttempt.length() && reached(now, authUntil)) {
    activeAttempt = "";
    if (!attemptLeftArea) beep(2, 100);
  }
  if (lockoutUntil && reached(now, lockoutUntil)) {
    lockoutUntil = 0;
    denials = 0;
  }
  if (now - lastDistance >= DISTANCE_INTERVAL_MS) {
    lastDistance = now;
    const int cm = readDistance();
    if (cm > 0 && cm <= PRESENCE_DISTANCE_CM) {
      if (nearSamples < REQUIRED_NEAR_SAMPLES) ++nearSamples;
    } else {
      nearSamples = 0;
    }
    if (nearSamples == REQUIRED_NEAR_SAMPLES) {
      if (!personPresent) {
        personPresent = true;
        Serial.printf("[Ultrasonic] Presence confirmed at %d cm\n", cm);
        if (!enrollmentPaused && !beepCount) beep(1, 50);
      }
      lastSeen = now;
    } else if (personPresent && now - lastSeen >= PRESENCE_CLEAR_MS) {
      personPresent = false;
      requestedThisVisit = false;
      // Keep the request ID for feedback, but do not unlock after departure.
      if (activeAttempt.length()) attemptLeftArea = true;
      Serial.println("[Ultrasonic] Presence cleared");
    }
  }
  if (enrollmentPaused || !personPresent || requestedThisVisit || activeAttempt.length() ||
      lockoutUntil || !latchAvailable || latch != LOCKED ||
      !closeConfirmed() || !connected.load() || !cameraStreaming.load()) return;

  String id = String(esp_random(), HEX) + "-" + String(now, HEX);
  JsonDocument doc;
  doc["event"] = "ACCESS_REQUEST";
  doc["attempt_id"] = id;
  if (sendMessage(doc)) {
    activeAttempt = id;
    attemptLeftArea = false;
    authUntil = now + AUTH_TIMEOUT_MS;
    requestedThisVisit = true;
    Serial.println("[SmartDoor] Face verification requested");
  }
}

void setup() {
  Serial.begin(115200);
  Serial.println("[SmartDoor] ESP32-S3 WROOM CAM and door controller");
  beginHardware();
  const bool cameraReady = initializeDoorCamera();
  smartDoorSocket.onEvent(onSocketEvent);
  smartDoorSocket.setReconnectInterval(3000);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.onEvent([](arduino_event_id_t, arduino_event_info_t info) {
    Serial.printf("[WiFi] Disconnected, reason=%u\n", static_cast<unsigned>(info.wifi_sta_disconnected.reason));
  }, ARDUINO_EVENT_WIFI_STA_DISCONNECTED);
  Serial.printf("[WiFi] Connecting to %s\n", WIFI_SSID);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  lastWifi = millis();
  incoming = xQueueCreate(8, sizeof(SocketMessage));
  outgoing = xQueueCreate(8, sizeof(SocketMessage));
  if (!incoming || !outgoing || xTaskCreate(networkTask, "door-network", 8192, nullptr, 1, nullptr) != pdPASS) {
    Serial.println("[SmartDoor] Network task unavailable; local controls still active");
  }
  if (cameraReady && xTaskCreate(doorCameraTask, "door-camera", 8192, nullptr, 1, nullptr) != pdPASS) {
    Serial.println("[Camera] Streaming task unavailable");
  }
}

void loop() {
  uint32_t now = millis();
  LatchState oldLatch = latch;
  const bool oldLatchAvailable = latchAvailable;
  bool oldDoor = doorClosed;
  updateDoor(now);
  if (pressedInside(now)) {
    activeAttempt = "";
    requestedThisVisit = personPresent;
    if (latch == LOCKED || latch == LOCKING) {
      if (waitingCommand.length()) {
        acknowledge(waitingCommand, false, "inside_button");
        waitingCommand = "";
      }
      if (releaseLatch(now)) beep(1, 80);
    } else if (latch == RELEASED && closeConfirmed()) {
      lockLatch(now);
    } else if (!closeConfirmed()) {
      beep(2, 120);
    }
  }
  if (waitingCommand.length() && !latchMoving()) {
    const bool applied = latchAvailable && latch == commandGoal;
    acknowledge(waitingCommand, applied, !latchAvailable ? "servo_pwm_failed" : applied ? "" : "door_open");
    waitingCommand = "";
  } else if (oldDoor != doorClosed || oldLatch != latch || oldLatchAvailable != latchAvailable) {
    telemetry();
  }
  if (incoming) handleSocketMessages();
  if (connected.load() && millis() - lastReport >= 3000) telemetry();
  updateOutside(millis());
  updateFeedback(millis(), personPresent);
  delay(1);
}
