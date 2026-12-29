// SmartDoor: ESP32-S3 WROOM CAM (Freenove FNK0085).
#include <Arduino.h>
#include <ArduinoJson.h>
#include <AudioFileSourcePROGMEM.h>
#include <AudioGeneratorMP3.h>
#include <AudioOutputI2S.h>
#include <ESP_I2S.h>
#include <HTTPClient.h>
#include <WebSocketsClient.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <driver/mcpwm_prelude.h>
#include <esp_camera.h>
#include <esp_heap_caps.h>

#include <atomic>

#if __has_include("wifi_config.h")
#include "wifi_config.h"
#else
#include "../wifi_config.h"
#endif
#include "sound_data.h"
#include "sound_data_voice_correct.h"
#include "sound_data_wrong.h"

constexpr int INSIDE_BUTTON = 1;
constexpr int VOICE_BUTTON = 2;
constexpr int SERVO_PIN = 14;
constexpr int LED_PIN = 21;
constexpr int BUZZER_PIN = 38;
constexpr int MC38_PIN = 39;
constexpr int MIC_BCLK = 41;
constexpr int MIC_WS = 42;
constexpr int MIC_SD = 40;
constexpr int AMP_BCLK = 19;
constexpr int AMP_WS = 20;
constexpr int AMP_DATA = 47;

constexpr uint32_t LOCK_AFTER_CLOSE_MS = 5000;
constexpr uint32_t LOCK_IF_NOT_OPENED_MS = 10000;
constexpr uint16_t WRONG_BEEP_MS = 500;
constexpr uint16_t WRONG_BEEP_GAP_MS = 150;
constexpr uint32_t DOOR_OPEN_ALERT_MS = 30000;
constexpr uint32_t LOCKOUT_MS = 30000;
constexpr uint8_t MAX_WRONG_ATTEMPTS = 3;
constexpr uint32_t PRESENCE_TIMEOUT_MS = 3000;

constexpr uint32_t SAMPLE_RATE = 16000;
constexpr size_t CAPTURE_SAMPLES = SAMPLE_RATE * 7;
constexpr size_t FRAMES_PER_BLOCK = SAMPLE_RATE / 20;
constexpr uint32_t FRAME_INTERVAL_MS = 160;
constexpr uint32_t HEARTBEAT_MS = 3000;
constexpr uint16_t DISCOVERY_PORT = 42100;
constexpr uint32_t DISCOVERY_RETRY_MS = 2500;
constexpr uint32_t REDISCOVER_AFTER_MS = 9000;
constexpr char DISCOVERY_REQUEST[] = "PBL4_SMARTDOOR_DISCOVER_V1";
constexpr char DISCOVERY_REPLY_PREFIX[] = "PBL4_SMARTDOOR_V1 ";
constexpr uint32_t SERVO_PERIOD_US = 20000;
constexpr int SERVO_LOCKED = 180;
constexpr int SERVO_OPEN = 90;

class DebouncedInput {
 public:
  explicit DebouncedInput(int pin) : pin_(pin) {}

  void begin() {
    pinMode(pin_, INPUT_PULLUP);
    stable_ = raw_ = digitalRead(pin_) == LOW;
    changedAt_ = millis();
  }

  bool update(uint32_t now) {
    const bool pressed = digitalRead(pin_) == LOW;
    if (pressed != raw_) {
      raw_ = pressed;
      changedAt_ = now;
    }
    if (stable_ == raw_ || now - changedAt_ < 35) return false;
    stable_ = raw_;
    return true;
  }

  bool active() const { return stable_; }

 private:
  int pin_;
  bool stable_ = false;
  bool raw_ = false;
  uint32_t changedAt_ = 0;
};

enum class DoorEvent : uint8_t {
  Unlock, FaceUnlock, VoiceUnlock, Lock, Presence, VoiceRejected
};

struct ServerEvent {
  DoorEvent type;
  uint32_t commandId;
};

enum class DoorResult : uint8_t { Ok, Lockout, DoorOpen, AlreadyUnlocked, ServoUnavailable, Busy };

struct DoorReply {
  uint32_t commandId;
  DoorResult result;
};

struct DoorSnapshot {
  bool closed;
  bool unlocked;
  bool servoReady;
  bool lockout;
  uint32_t lockoutStartedAt;
};

struct ServerEndpoint {
  uint32_t ipv4;
  uint16_t port;
};

bool discoverSmartDoor(ServerEndpoint &endpoint);
String serverUrl(const ServerEndpoint &endpoint, const char *path);
String pollMicCapture(const ServerEndpoint &endpoint);
void captureAndSend(I2SClass &mic, int16_t *pcm, const ServerEndpoint &endpoint, const String &captureId);

enum class Sound : uint8_t { Correct, VoiceCorrect, Wrong };
void handleServerEvent(const ServerEvent &event, uint32_t now);
void queueSound(Sound sound);
void playMessage(Sound sound);

DebouncedInput insideButton(INSIDE_BUTTON);
DebouncedInput voiceButton(VOICE_BUTTON);
DebouncedInput doorContact(MC38_PIN);
WebSocketsClient socket;
QueueHandle_t commands;
enum class AuthButtonEvent : uint8_t { ToggleMode, StartCapture };
QueueHandle_t authButtonRequests;
QueueHandle_t serverEndpoint;
QueueHandle_t doorSnapshots;
QueueHandle_t doorReplies;
QueueHandle_t sounds;
std::atomic<bool> socketOnline{false};
std::atomic<bool> lockoutActive{false};

mcpwm_cmpr_handle_t servoComparator = nullptr;
bool servoReady = false;
bool doorUnlocked = false;
bool openedSinceUnlock = false;
bool waitingToLock = false;
bool doorAlertSent = false;
bool personPresent = false;
uint32_t unlockedAt = 0;
uint32_t doorOpenedAt = 0;
uint32_t doorClosedAt = 0;
uint32_t lastPresenceAt = 0;
uint32_t lockoutStartedAt = 0;
uint8_t wrongAttempts = 0;

struct BuzzerPattern {
  uint8_t pulses = 0;
  uint16_t onMs = 0;
  uint16_t offMs = 0;
  uint32_t changedAt = 0;
  bool sounding = false;
} buzzer;

bool voiceWarningSounding = false;
bool deferredDoorWarning = false;
uint16_t deferredConfirmationMs = 0;

void startBuzzer(uint8_t pulses, uint16_t onMs, uint16_t offMs, uint32_t now) {
  if (voiceWarningSounding) return;
  buzzer = {pulses, onMs, offMs, now, true};
  digitalWrite(BUZZER_PIN, HIGH);
}

void warnDoorOpen(uint32_t now) {
  if (voiceWarningSounding) {
    deferredDoorWarning = true;
    return;
  }
  startBuzzer(2, 200, 150, now);
}

void soundUnlockConfirmation(uint16_t duration, uint32_t now) {
  if (voiceWarningSounding) deferredConfirmationMs = duration;
  else startBuzzer(1, duration, 0, now);
}

void soundWrongCode(uint32_t now) {
  if (voiceWarningSounding) {
    buzzer.pulses = min(255, buzzer.pulses + 5);
    return;
  }
  startBuzzer(5, WRONG_BEEP_MS, WRONG_BEEP_GAP_MS, now);
  voiceWarningSounding = true;
}

void updateBuzzer(uint32_t now) {
  if (!buzzer.pulses) {
    if (now - buzzer.changedAt < WRONG_BEEP_GAP_MS) return;
    if (deferredDoorWarning) {
      deferredDoorWarning = false;
      warnDoorOpen(now);
    } else if (deferredConfirmationMs) {
      const uint16_t duration = deferredConfirmationMs;
      deferredConfirmationMs = 0;
      soundUnlockConfirmation(duration, now);
    }
    return;
  }
  const uint16_t duration = buzzer.sounding ? buzzer.onMs : buzzer.offMs;
  if (now - buzzer.changedAt < duration) return;

  if (buzzer.sounding && --buzzer.pulses == 0) {
    digitalWrite(BUZZER_PIN, LOW);
    buzzer.sounding = false;
    voiceWarningSounding = false;
    buzzer.changedAt = now;
    return;
  }

  buzzer.sounding = !buzzer.sounding;
  buzzer.changedAt = now;
  digitalWrite(BUZZER_PIN, buzzer.sounding ? HIGH : LOW);
}

bool initServo(int initialAngle) {
  // MCPWM keeps the servo clock independent of the camera's LEDC clock.
  mcpwm_timer_config_t timerConfig = {};
  timerConfig.clk_src = MCPWM_TIMER_CLK_SRC_DEFAULT;
  timerConfig.resolution_hz = 1000000;
  timerConfig.period_ticks = SERVO_PERIOD_US;
  timerConfig.count_mode = MCPWM_TIMER_COUNT_MODE_UP;
  mcpwm_timer_handle_t timer = nullptr;
  if (mcpwm_new_timer(&timerConfig, &timer) != ESP_OK) return false;

  mcpwm_operator_config_t operatorConfig = {};
  mcpwm_oper_handle_t motorOperator = nullptr;
  if (mcpwm_new_operator(&operatorConfig, &motorOperator) != ESP_OK ||
      mcpwm_operator_connect_timer(motorOperator, timer) != ESP_OK) return false;

  mcpwm_comparator_config_t comparatorConfig = {};
  comparatorConfig.flags.update_cmp_on_tez = true;
  if (mcpwm_new_comparator(motorOperator, &comparatorConfig, &servoComparator) != ESP_OK ||
      mcpwm_comparator_set_compare_value(servoComparator, map(initialAngle, 0, 180, 500, 2400)) != ESP_OK) {
    return false;
  }

  mcpwm_generator_config_t generatorConfig = {};
  generatorConfig.gen_gpio_num = SERVO_PIN;
  mcpwm_gen_handle_t generator = nullptr;
  return mcpwm_new_generator(motorOperator, &generatorConfig, &generator) == ESP_OK &&
      mcpwm_generator_set_action_on_timer_event(
          generator, MCPWM_GEN_TIMER_EVENT_ACTION(MCPWM_TIMER_DIRECTION_UP, MCPWM_TIMER_EVENT_EMPTY,
                                                  MCPWM_GEN_ACTION_HIGH)) == ESP_OK &&
      mcpwm_generator_set_action_on_compare_event(
          generator, MCPWM_GEN_COMPARE_EVENT_ACTION(MCPWM_TIMER_DIRECTION_UP, servoComparator,
                                                    MCPWM_GEN_ACTION_LOW)) == ESP_OK &&
      mcpwm_timer_enable(timer) == ESP_OK &&
      mcpwm_timer_start_stop(timer, MCPWM_TIMER_START_NO_STOP) == ESP_OK;
}

bool writeServo(int angle) {
  return servoReady && mcpwm_comparator_set_compare_value(servoComparator, map(angle, 0, 180, 500, 2400)) == ESP_OK;
}

bool isDoorClosed() {
  return doorContact.active() && digitalRead(MC38_PIN) == LOW;
}

bool unlockDoor(uint32_t now) {
  if (doorUnlocked || !writeServo(SERVO_OPEN)) return false;
  doorUnlocked = true;
  openedSinceUnlock = !doorContact.active();
  waitingToLock = false;
  doorAlertSent = false;
  unlockedAt = now;
  doorOpenedAt = now;
  Serial.println("[CUA] Da mo chot.");
  return true;
}

DoorResult lockDoor(uint32_t now) {
  if (!isDoorClosed()) return DoorResult::DoorOpen;
  if (!servoReady) return DoorResult::ServoUnavailable;
  if (!doorUnlocked) return DoorResult::Ok;
  if (!writeServo(SERVO_LOCKED)) return DoorResult::ServoUnavailable;
  doorUnlocked = false;
  waitingToLock = false;
  startBuzzer(1, 150, 0, now);
  Serial.println("[CUA] Da khoa chot.");
  return DoorResult::Ok;
}

void updateDoor(uint32_t now) {
  if (doorContact.update(now)) {
    if (doorContact.active()) {
      if (doorUnlocked) {
        doorClosedAt = now;
        waitingToLock = true;
        Serial.printf("[MC-38] Cua da dong. Khoa lai sau %lu giay.\n",
                      static_cast<unsigned long>(LOCK_AFTER_CLOSE_MS / 1000));
      }
    } else {
      waitingToLock = false;
      openedSinceUnlock = true;
      doorAlertSent = false;
      doorOpenedAt = now;
      if (!doorUnlocked) {
        Serial.println("[MC-38] Canh bao: cua mo khi chot dang khoa.");
        startBuzzer(10, 200, 100, now);
      }
    }
  }

  if (doorUnlocked && isDoorClosed()) {
    if (waitingToLock && now - doorClosedAt >= LOCK_AFTER_CLOSE_MS) {
      lockDoor(now);
    } else if (!openedSinceUnlock && now - unlockedAt >= LOCK_IF_NOT_OPENED_MS) {
      lockDoor(now);
    }
  }
  if (doorUnlocked && !doorContact.active() && !doorAlertSent &&
      now - doorOpenedAt >= DOOR_OPEN_ALERT_MS) {
    doorAlertSent = true;
    startBuzzer(3, 300, 150, now);
    Serial.println("[CUA] Cua chua dong sau 30 giay.");
  }
}

void queueSound(Sound sound) {
  if (xQueueSend(sounds, &sound, 0) != pdTRUE) Serial.println("[AUDIO] Hang doi day.");
}

void publishDoorSnapshot() {
  const DoorSnapshot snapshot = {
    isDoorClosed(), doorUnlocked, servoReady, lockoutActive.load(), lockoutStartedAt
  };
  xQueueOverwrite(doorSnapshots, &snapshot);
}

DoorResult applyServerEvent(const ServerEvent &event, uint32_t now) {
  switch (event.type) {
    case DoorEvent::Unlock:
    case DoorEvent::FaceUnlock:
    case DoorEvent::VoiceUnlock:
      if (lockoutActive) return DoorResult::Lockout;
      if (doorUnlocked) return DoorResult::AlreadyUnlocked;
      if (!unlockDoor(now)) return DoorResult::ServoUnavailable;
      if (event.type == DoorEvent::VoiceUnlock) wrongAttempts = 0;
      if (event.type == DoorEvent::FaceUnlock || event.type == DoorEvent::VoiceUnlock) {
        soundUnlockConfirmation(event.type == DoorEvent::FaceUnlock ? 150 : 500, now);
        queueSound(event.type == DoorEvent::VoiceUnlock ? Sound::VoiceCorrect : Sound::Correct);
      }
      return DoorResult::Ok;
    case DoorEvent::Lock: {
      const DoorResult result = lockDoor(now);
      if (result == DoorResult::DoorOpen) warnDoorOpen(now);
      return result;
    }
    case DoorEvent::Presence:
      if (!personPresent && !buzzer.pulses && !deferredDoorWarning && !deferredConfirmationMs) {
        startBuzzer(1, 50, 0, now);
      }
      personPresent = true;
      lastPresenceAt = now;
      return DoorResult::Ok;
    case DoorEvent::VoiceRejected:
      if (lockoutActive) return DoorResult::Lockout;
      queueSound(Sound::Wrong);
      soundWrongCode(now);
      if (++wrongAttempts >= MAX_WRONG_ATTEMPTS) {
        lockoutStartedAt = now;
        lockoutActive = true;
        Serial.println("[MA GIONG NOI] Khoa tam 30 giay.");
      }
      return DoorResult::Ok;
  }
  return DoorResult::Busy;
}

void handleServerEvent(const ServerEvent &event, uint32_t now) {
  const DoorResult result = applyServerEvent(event, now);
  if (!event.commandId) return;
  publishDoorSnapshot();
  const DoorReply reply = {event.commandId, result};
  if (xQueueSend(doorReplies, &reply, 0) != pdTRUE) Serial.println("[WS] Hang doi phan hoi day.");
}

bool initCamera() {
  camera_config_t cfg = {};
  cfg.pin_pwdn = -1;
  cfg.pin_reset = -1;
  cfg.pin_xclk = 15;
  cfg.pin_sccb_sda = 4;
  cfg.pin_sccb_scl = 5;
  cfg.pin_d0 = 11;
  cfg.pin_d1 = 9;
  cfg.pin_d2 = 8;
  cfg.pin_d3 = 10;
  cfg.pin_d4 = 12;
  cfg.pin_d5 = 18;
  cfg.pin_d6 = 17;
  cfg.pin_d7 = 16;
  cfg.pin_vsync = 6;
  cfg.pin_href = 7;
  cfg.pin_pclk = 13;
  cfg.xclk_freq_hz = 20000000;
  cfg.ledc_timer = LEDC_TIMER_0;
  cfg.ledc_channel = LEDC_CHANNEL_0;
  cfg.pixel_format = PIXFORMAT_JPEG;
  const bool hasPsram = psramFound();
  cfg.frame_size = hasPsram ? FRAMESIZE_VGA : FRAMESIZE_QVGA;
  cfg.jpeg_quality = hasPsram ? 10 : 12;
  cfg.fb_count = hasPsram ? 2 : 1;
  cfg.grab_mode = hasPsram ? CAMERA_GRAB_LATEST : CAMERA_GRAB_WHEN_EMPTY;
  cfg.fb_location = hasPsram ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;

  const esp_err_t error = esp_camera_init(&cfg);
  if (error != ESP_OK) {
    Serial.printf("[CAM] Khoi tao that bai: 0x%x\n", error);
  } else {
    Serial.println(hasPsram ? "[CAM] VGA 640x480 JPEG" : "[CAM] QVGA 320x240 JPEG (khong co PSRAM)");
  }
  return error == ESP_OK;
}

void onSocketEvent(WStype_t type, uint8_t *payload, size_t length) {
  if (type == WStype_CONNECTED || type == WStype_DISCONNECTED) {
    socketOnline = type == WStype_CONNECTED;
    if (!socketOnline) {
      xQueueReset(authButtonRequests);
      xQueueReset(doorReplies);
    }
    Serial.println(socketOnline ? "[WS] Da ket noi SmartDoor." : "[WS] Mat ket noi.");
    return;
  }
  if (type != WStype_TEXT) return;
  JsonDocument message;
  if (deserializeJson(message, payload, length)) return;
  const String name = message["event"] | "";
  ServerEvent event = {};
  event.commandId = message["command_id"] | uint32_t{0};

  if (name == "DOOR_COMMAND") {
    const String action = message["action"] | "";
    if (action == "UNLOCK") {
      const String method = message["auth_method"] | "";
      const String user = message["user"] | "";
      if (method == "face") {
        event.type = DoorEvent::FaceUnlock;
      } else if (method == "voice_code" || (method.isEmpty() && user == "voice-code")) {
        event.type = DoorEvent::VoiceUnlock;
      } else {
        event.type = DoorEvent::Unlock;
      }
    } else if (action == "LOCK") {
      // A timer for an unopened door runs locally. A manual lock still uses MC-38.
      const String reason = message["reason"] | "";
      if (reason == "timeout") return;
      event.type = DoorEvent::Lock;
    } else {
      return;
    }
  } else if (name == "CAMERA_PRESENCE") {
    if (!(message["present"] | false)) return;
    event.type = DoorEvent::Presence;
  } else if (name == "VOICE_CODE_REJECTED") {
    event.type = DoorEvent::VoiceRejected;
  } else {
    return;
  }

  if (xQueueSend(commands, &event, 0) != pdTRUE) {
    Serial.println("[WS] Hang doi day.");
    if (event.commandId) {
      const DoorReply reply = {event.commandId, DoorResult::Busy};
      xQueueSend(doorReplies, &reply, 0);
    }
  }
}

bool discoverSmartDoor(ServerEndpoint &endpoint) {
  const uint32_t localIp = WiFi.localIP();
  const uint32_t mask = WiFi.subnetMask();
  if (!localIp || !mask) return false;

  WiFiUDP udp;
  if (!udp.begin(0)) return false;
  const uint32_t broadcastIp = localIp | ~mask;
  if (!udp.beginPacket(IPAddress(broadcastIp), DISCOVERY_PORT)) return false;
  udp.write(reinterpret_cast<const uint8_t *>(DISCOVERY_REQUEST), sizeof(DISCOVERY_REQUEST) - 1);
  if (!udp.endPacket()) return false;

  constexpr int prefixLength = sizeof(DISCOVERY_REPLY_PREFIX) - 1;
  char reply[sizeof(DISCOVERY_REPLY_PREFIX) + 5];
  const uint32_t started = millis();
  while (WiFi.status() == WL_CONNECTED && millis() - started < 800) {
    const int length = udp.parsePacket();
    if (length <= 0) {
      delay(15);
      continue;
    }
    const uint32_t sender = udp.remoteIP();
    if (udp.remotePort() != DISCOVERY_PORT || !sender || sender == broadcastIp ||
        (sender & mask) != (localIp & mask) ||
        length <= prefixLength || length >= static_cast<int>(sizeof(reply))) {
      udp.clear();
      continue;
    }

    const int received = udp.read(reply, length);
    if (received != length || memcmp(reply, DISCOVERY_REPLY_PREFIX, prefixLength) != 0) continue;
    uint32_t port = 0;
    for (int i = prefixLength; i < received; ++i) {
      if (reply[i] < '0' || reply[i] > '9') {
        port = 0;
        break;
      }
      port = 10 * port + (reply[i] - '0');
    }
    if (port && port <= UINT16_MAX) {
      endpoint = {sender, static_cast<uint16_t>(port)};
      return true;
    }
  }
  return false;
}

const char *doorResultName(DoorResult result) {
  switch (result) {
    case DoorResult::Ok: return "ok";
    case DoorResult::Lockout: return "lockout";
    case DoorResult::DoorOpen: return "door_open";
    case DoorResult::AlreadyUnlocked: return "already_unlocked";
    case DoorResult::ServoUnavailable: return "servo_unavailable";
    case DoorResult::Busy: return "busy";
  }
  return "busy";
}

void sendDoorStatus(const DoorSnapshot &snapshot, uint32_t now, const DoorReply *reply = nullptr) {
  JsonDocument message;
  message["event"] = reply ? "DOOR_COMMAND_RESULT" : "TELEMETRY";
  message["door"] = snapshot.closed ? "closed" : "open";
  if (snapshot.servoReady) message["locked"] = !snapshot.unlocked;
  else message["locked"] = nullptr;
  const uint32_t lockoutElapsed = now - snapshot.lockoutStartedAt;
  message["lockout_remaining_ms"] = snapshot.lockout && lockoutElapsed < LOCKOUT_MS
    ? LOCKOUT_MS - lockoutElapsed : 0;
  message["rssi"] = WiFi.RSSI();
  if (reply) {
    message["command_id"] = reply->commandId;
    message["result"] = doorResultName(reply->result);
  }
  String body;
  serializeJson(message, body);
  socket.sendTXT(body);
}

void runNetwork(void *) {
  const bool cameraReady = initCamera();
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  socket.onEvent(onSocketEvent);
  socket.setReconnectInterval(3000);
  bool haveEndpoint = false;
  uint32_t stationIp = 0;
  uint32_t lastDiscoveryAt = millis() - DISCOVERY_RETRY_MS;
  uint32_t lastSocketOkAt = 0;
  uint32_t lastFrameAt = 0;
  uint32_t lastWifiRetryAt = millis();
  uint32_t lastHeartbeatAt = millis() - HEARTBEAT_MS;
  DoorSnapshot lastSnapshot = {};
  bool reportedDoor = false;

  for (;;) {
    const uint32_t currentIp = WiFi.status() == WL_CONNECTED ? uint32_t(WiFi.localIP()) : 0;
    if (currentIp != stationIp) {
      stationIp = currentIp;
      if (haveEndpoint) {
        socket.disconnect();
        xQueueReset(serverEndpoint);
        haveEndpoint = false;
      }
      lastDiscoveryAt = millis() - DISCOVERY_RETRY_MS;
      if (stationIp) Serial.println("[LAN] Dang tim may tinh chay SmartDoor...");
    }
    if (!stationIp) {
      if (millis() - lastWifiRetryAt >= 5000) {
        lastWifiRetryAt = millis();
        WiFi.reconnect();
      }
      delay(60);
      continue;
    }

    if (!haveEndpoint) {
      if (millis() - lastDiscoveryAt >= DISCOVERY_RETRY_MS) {
        lastDiscoveryAt = millis();
        ServerEndpoint found;
        if (discoverSmartDoor(found)) {
          const IPAddress address(found.ipv4);
          xQueueOverwrite(serverEndpoint, &found);
          socket.begin(address, found.port, "/ws/esp32?door_state=1");
          socket.enableHeartbeat(15000, 3000, 2);
          haveEndpoint = true;
          lastSocketOkAt = millis();
          Serial.printf("[LAN] Tim thay SmartDoor: %s:%u\n", address.toString().c_str(), found.port);
        }
      }
      delay(25);
      continue;
    }

    socket.loop();
    if (!socketOnline && millis() - lastSocketOkAt >= REDISCOVER_AFTER_MS) {
      socket.disconnect();
      xQueueReset(serverEndpoint);
      haveEndpoint = false;
      lastDiscoveryAt = millis() - DISCOVERY_RETRY_MS;
      Serial.println("[LAN] Mat ket noi SmartDoor. Dang tim lai...");
    }

    if (!socketOnline) reportedDoor = false;
    if (socketOnline) {
      lastSocketOkAt = millis();
      AuthButtonEvent authEvent;
      while (xQueueReceive(authButtonRequests, &authEvent, 0) == pdTRUE) {
        const char *message = authEvent == AuthButtonEvent::ToggleMode
          ? R"({"event":"AUTH_MODE_TOGGLE"})"
          : R"({"event":"VOICE_CAPTURE_REQUEST"})";
        if (!socket.sendTXT(message)) Serial.println("[NUT GIONG NOI] Gui yeu cau that bai.");
      }

      const uint32_t now = millis();
      DoorReply reply;
      while (xQueueReceive(doorReplies, &reply, 0) == pdTRUE) {
        DoorSnapshot snapshot;
        if (xQueuePeek(doorSnapshots, &snapshot, 0) == pdTRUE) sendDoorStatus(snapshot, millis(), &reply);
      }

      DoorSnapshot snapshot;
      if (xQueuePeek(doorSnapshots, &snapshot, 0) == pdTRUE &&
          (!reportedDoor || now - lastHeartbeatAt >= HEARTBEAT_MS ||
           snapshot.closed != lastSnapshot.closed || snapshot.unlocked != lastSnapshot.unlocked ||
           snapshot.lockout != lastSnapshot.lockout || snapshot.servoReady != lastSnapshot.servoReady)) {
        sendDoorStatus(snapshot, millis());
        lastSnapshot = snapshot;
        reportedDoor = true;
        lastHeartbeatAt = now;
      }

      if (cameraReady && now - lastFrameAt >= FRAME_INTERVAL_MS) {
        lastFrameAt = now;
        camera_fb_t *frame = esp_camera_fb_get();
        if (frame) {
          socket.sendBIN(frame->buf, frame->len);
          esp_camera_fb_return(frame);
        }
      }
    }
    delay(5);
  }
}

String serverUrl(const ServerEndpoint &endpoint, const char *path) {
  return String("http://") + IPAddress(endpoint.ipv4).toString() + ":" + endpoint.port + path;
}

String pollMicCapture(const ServerEndpoint &endpoint) {
  HTTPClient http;
  http.setConnectTimeout(1000);
  http.setTimeout(1200);
  if (!http.begin(serverUrl(endpoint, "/api/voice/capture/poll?capture_ids=1"))) return "";
  JsonDocument result;
  String captureId;
  if (http.GET() == HTTP_CODE_OK && !deserializeJson(result, http.getString()) &&
      (result["capture"] | false)) {
    captureId = result["capture_id"] | "";
  }
  http.end();
  return captureId;
}

void captureAndSend(I2SClass &mic, int16_t *pcm, const ServerEndpoint &endpoint, const String &captureId) {
  if (lockoutActive) {
    Serial.println("[MIC] Dang khoa tam 30 giay sau nhieu lan doc sai.");
    return;
  }

  Serial.println("[MIC] Doc 6 chu so hien tren web. Dang thu trong 7 giay.");
  alignas(4) static int32_t frames[FRAMES_PER_BLOCK][2];
  const uint32_t started = millis();
  size_t samples = 0;
  while (samples < CAPTURE_SAMPLES && millis() - started < 8000 &&
         socketOnline && WiFi.status() == WL_CONNECTED && !lockoutActive) {
    const size_t wanted = min(FRAMES_PER_BLOCK, CAPTURE_SAMPLES - samples);
    const size_t received = mic.readBytes(reinterpret_cast<char *>(frames), wanted * sizeof(frames[0]));
    for (size_t i = 0; i < received / sizeof(frames[0]); ++i) {
      pcm[samples++] = static_cast<int16_t>(frames[i][0] >> 16);
    }
  }
  if (samples < SAMPLE_RATE || !socketOnline || WiFi.status() != WL_CONNECTED || lockoutActive) return;

  HTTPClient http;
  http.setConnectTimeout(1500);
  http.setTimeout(25000);
  if (!http.begin(serverUrl(endpoint, "/api/verify-voice-pcm?sample_rate=16000"))) return;
  http.addHeader("Content-Type", "application/octet-stream");
  http.addHeader("X-Capture-ID", captureId);
  const int status = http.POST(reinterpret_cast<uint8_t *>(pcm), samples * sizeof(int16_t));
  http.end();
  Serial.printf("[MIC] SmartDoor HTTP %d\n", status);
}

void playMessage(Sound sound) {
  const unsigned char *data;
  size_t length;
  switch (sound) {
    case Sound::Correct:
      data = mp3_data;
      length = sizeof(mp3_data);
      break;
    case Sound::VoiceCorrect:
      data = mp3_data_voice_correct;
      length = sizeof(mp3_data_voice_correct);
      break;
    case Sound::Wrong:
      data = mp3_data_wrong;
      length = sizeof(mp3_data_wrong);
      break;
    default:
      return;
  }
  AudioFileSourcePROGMEM file(data, length);
  AudioOutputI2S output;
  output.SetPinout(AMP_BCLK, AMP_WS, AMP_DATA);
  output.SetGain(1.5);
  AudioGeneratorMP3 player;
  if (!player.begin(&file, &output)) return;
  while (player.isRunning()) {
    if (!player.loop()) {
      player.stop();
      break;
    }
    delay(1);
  }
}

void runAudio(void *) {
  I2SClass mic;
  mic.setTimeout(180);
  mic.setPins(MIC_BCLK, MIC_WS, -1, MIC_SD);
  int16_t *pcm = static_cast<int16_t *>(
      heap_caps_malloc(CAPTURE_SAMPLES * sizeof(int16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  if (!pcm) {
    pcm = static_cast<int16_t *>(heap_caps_malloc(CAPTURE_SAMPLES * sizeof(int16_t), MALLOC_CAP_8BIT));
  }
  const bool micReady = pcm && mic.begin(I2S_MODE_STD, SAMPLE_RATE,
                                         I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO);
  if (!micReady) {
    heap_caps_free(pcm);
    Serial.println("[MIC] Loi I2S hoac thieu bo nho. Kiem tra PSRAM va day INMP441.");
  }
  uint32_t lastPollAt = 0;
  for (;;) {
    Sound sound;
    if (xQueueReceive(sounds, &sound, pdMS_TO_TICKS(30)) == pdTRUE) playMessage(sound);
    if (!micReady || !socketOnline || lockoutActive || millis() - lastPollAt < 700) continue;
    lastPollAt = millis();
    ServerEndpoint endpoint;
    if (xQueuePeek(serverEndpoint, &endpoint, 0) == pdTRUE) {
      const String captureId = pollMicCapture(endpoint);
      if (captureId.length()) captureAndSend(mic, pcm, endpoint, captureId);
    }
  }
}

void setup() {
  Serial.begin(115200);
  pinMode(LED_PIN, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  insideButton.begin();
  voiceButton.begin();
  doorContact.begin();

  doorUnlocked = !doorContact.active();
  openedSinceUnlock = doorUnlocked;
  doorOpenedAt = millis();
  servoReady = initServo(doorUnlocked ? SERVO_OPEN : SERVO_LOCKED);
  if (!servoReady) {
    Serial.println("[SERVO] Khoi tao PWM that bai.");
  }
  startBuzzer(1, 200, 0, millis());

  commands = xQueueCreate(12, sizeof(ServerEvent));
  authButtonRequests = xQueueCreate(4, sizeof(AuthButtonEvent));
  serverEndpoint = xQueueCreate(1, sizeof(ServerEndpoint));
  sounds = xQueueCreate(8, sizeof(Sound));
  doorSnapshots = xQueueCreate(1, sizeof(DoorSnapshot));
  doorReplies = xQueueCreate(12, sizeof(DoorReply));
  if (!commands || !authButtonRequests || !serverEndpoint || !sounds || !doorSnapshots || !doorReplies) {
    Serial.println("[SETUP] Thieu bo nho cho mang/am thanh.");
    return;
  }
  publishDoorSnapshot();
  if (xTaskCreate(runNetwork, "smartdoor-net", 8192, nullptr, 2, nullptr) != pdPASS ||
      xTaskCreate(runAudio, "smartdoor-audio", 12288, nullptr, 1, nullptr) != pdPASS) {
    Serial.println("[SETUP] Khong khoi dong duoc tac vu mang hoac am thanh.");
  }
}

void sendAuthButtonEvent(AuthButtonEvent event, uint32_t now) {
  if (event == AuthButtonEvent::StartCapture && lockoutActive) return;
  if (!socketOnline || !authButtonRequests ||
      xQueueSend(authButtonRequests, &event, 0) != pdTRUE) {
    startBuzzer(2, 100, 100, now);
  }
}

void updateAuthButtons(uint32_t now) {
  static bool modePressed = false;
  static bool captureRequested = false;
  const bool modeChanged = voiceButton.update(now);
  const bool insideChanged = insideButton.update(now);

  if (modeChanged && voiceButton.active()) {
    modePressed = true;
    captureRequested = false;
  }

  if (insideChanged && insideButton.active()) {
    if (modePressed && voiceButton.active()) {
      if (!captureRequested) {
        captureRequested = true;
        sendAuthButtonEvent(AuthButtonEvent::StartCapture, now);
      }
    } else if (!doorUnlocked) {
      if (unlockDoor(now)) startBuzzer(1, 80, 0, now);
    } else if (lockDoor(now) == DoorResult::DoorOpen) {
      warnDoorOpen(now);
    }
  }

  if (modeChanged && !voiceButton.active()) {
    if (modePressed && !captureRequested) sendAuthButtonEvent(AuthButtonEvent::ToggleMode, now);
    modePressed = false;
  }
}

void loop() {
  const uint32_t now = millis();
  updateBuzzer(now);
  updateDoor(now);
  if (lockoutActive && now - lockoutStartedAt >= LOCKOUT_MS) {
    lockoutActive = false;
    wrongAttempts = 0;
    startBuzzer(1, 100, 0, now);
  }
  updateAuthButtons(now);
  if (commands) {
    ServerEvent event;
    while (xQueueReceive(commands, &event, 0) == pdTRUE) handleServerEvent(event, now);
  }
  if (personPresent && now - lastPresenceAt >= PRESENCE_TIMEOUT_MS) personPresent = false;
  if (doorSnapshots) publishDoorSnapshot();
  digitalWrite(LED_PIN, (doorUnlocked || personPresent || (buzzer.pulses > 1 && buzzer.sounding)) ? HIGH : LOW);
  delay(5);
}
