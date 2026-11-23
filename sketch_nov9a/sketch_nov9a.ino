// ============================================================
//   HỆ THỐNG KHÓA CỬA THÔNG MINH - ESP32-S3
//   Phiên bản: 2.1 (Khóa servo sau khi cửa đóng 10 giây)
// ============================================================

#include <ESP32Servo.h>
#include <WiFi.h>
#include <WebSocketsClient.h>
#include <ArduinoJson.h>
#include "wifi_config.h"
#include "AudioFileSourcePROGMEM.h"
#include "AudioGeneratorMP3.h"
#include "AudioOutputI2S.h"
#include "sound_data.h"       // Âm thanh khi mật khẩu ĐÚNG
#include "sound_data_wrong.h" // Âm thanh khi mật khẩu SAI

// ============================================================
//   KHAI BÁO CHÂN (PIN DEFINITIONS)
// ============================================================
#define SERVO_PIN    18   // Dây cam/vàng của Servo
#define HC_TRIG_PIN  7    // Chân TRIG của HC-SR04
#define HC_ECHO_PIN  8    // Chân ECHO của HC-SR04
#define BUTTON_PIN   19   // Nút bấm mở cửa từ bên TRONG
#define LED_PIN      21   // Đèn LED báo hiệu
#define BUZZER_PIN   38   // Còi báo hiệu (Active Buzzer 2 dây)
#define MC38_PIN     20   // Cảm ứng từ MC-38 (kiểm tra cửa đóng/mở)

// I2S Loa phát MP3 (MAX98357A): BCLK=4, LRC=5, DIN=6
// I2S Micro thu âm (INMP441):   SCK=14, WS=15, SD=16 (VDD nối 3V3, L/R nối GND)
#define I2S_MIC_SCK_PIN  14  // SCK của INMP441
#define I2S_MIC_WS_PIN   15  // WS của INMP441
#define I2S_MIC_SD_PIN   16  // SD của INMP441

// ============================================================
//   CẤU HÌNH HỆ THỐNG
// ============================================================
const String CORRECT_PASSWORD   = "1234"; // Mật khẩu — đổi tại đây
const int    PERSON_DISTANCE_CM = 50;     // Khoảng cách phát hiện người (cm)
const int    PERSON_TIMEOUT_MS  = 3000;   // Thời gian mất phát hiện → tắt LED (ms)
const int    PASSWORD_TIMEOUT_MS= 15000;  // Timeout nhập mật khẩu (ms)
const int    DOOR_LOCK_DELAY_MS = 10000; // Thời gian chờ sau khi cửa đóng → mới khóa servo (ms)
const int    DOOR_OPEN_ALERT_MS = 30000; // Cảnh báo nếu cửa chưa đóng sau 30 giây (ms)
const int    MAX_WRONG_ATTEMPTS = 3;      // Số lần sai tối đa trước khi khóa
const int    LOCKOUT_TIME_MS    = 30000;  // Thời gian khóa sau nhiều lần sai (ms)
const int    SERVO_LOCKED       = 180;    // Góc Servo khi khóa cửa
const int    SERVO_OPEN         = 90;     // Góc Servo khi mở cửa

// ============================================================
//   TRẠNG THÁI HỆ THỐNG
// ============================================================
// Trạng thái cửa
enum DoorState {
  DOOR_LOCKED,     // Cửa đang khóa (bình thường)
  DOOR_OPENING,    // Đang mở cửa
  DOOR_OPEN,       // Cửa đang mở
  DOOR_CLOSING     // Đang đóng cửa
};

DoorState currentDoorState = DOOR_LOCKED;
WebSocketsClient smartDoorSocket;
volatile int pendingRemoteCommand = 0; // 1 = unlock, 2 = lock
unsigned long lastWifiAttempt = 0;
unsigned long lastSocketAttempt = 0;
unsigned long lastHeartbeat = 0;

// Biến cảm biến người
unsigned long lastSeenTime    = 0;
bool isPersonDetected         = false;

// Biến cửa
unsigned long doorOpenTime      = 0;   // Thời điểm servo mở
unsigned long doorClosedTime    = 0;   // Thời điểm MC-38 phát hiện cửa vừa đóng lại
bool doorAlertSent              = false;
bool waitingToLock              = false; // Đang đếm 10s sau khi cửa đóng để khóa servo

// Biến chống spam sai mật khẩu
int wrongAttempts             = 0;
unsigned long lockoutStartTime= 0;
bool isLockedOut              = false;

// Biến trạng thái cảm ứng từ
bool prevMC38State            = false; // Trạng thái MC38 trước đó (để phát hiện thay đổi)

// ============================================================
//   ĐỐI TƯỢNG
// ============================================================
Servo myServo;
AudioGeneratorMP3        *mp3;
AudioFileSourcePROGMEM   *file;
AudioOutputI2S           *out;

// ============================================================
//   KHAI BÁO HÀM
// ============================================================
void handleOutsideAccess();
void handleInsideButton();
void checkMC38Status();
void waitForDoorClosedThenLock();
void openDoor(String reason);
void closeDoor();
void handleCorrectPassword();
void handleWrongPassword(String input);
void playMP3Message();
void playMP3Wrong();
int  getDistance();
void beepBuzzer(int ms);
void beepPattern(int times, int onMs, int offMs);
void printDoorStatus();
void handleSmartDoorNetwork();
void handleSmartDoorSocketEvent(WStype_t type, uint8_t * payload, size_t length);
void processRemoteCommand();
const char *doorStateName();

// ============================================================
//   SETUP
// ============================================================
void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("\n========================================");
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  lastWifiAttempt = millis();
  smartDoorSocket.onEvent(handleSmartDoorSocketEvent);
  smartDoorSocket.setReconnectInterval(3000);
  Serial.println("[WiFi] Dang ket noi toi mang va SmartDoor server...");
  Serial.println("   HỆ THỐNG KHÓA CỬA THÔNG MINH v2.0  ");
  Serial.println("========================================");

  // --- Cấu hình các chân I/O ---
  pinMode(HC_TRIG_PIN, OUTPUT);
  pinMode(HC_ECHO_PIN, INPUT);
  pinMode(BUTTON_PIN,  INPUT_PULLUP);
  pinMode(LED_PIN,     OUTPUT);
  pinMode(BUZZER_PIN,  OUTPUT);
  pinMode(MC38_PIN,    INPUT_PULLUP); // MC-38 dùng điện trở kéo lên nội bộ

  digitalWrite(LED_PIN,    LOW);
  digitalWrite(BUZZER_PIN, LOW);

  // --- Khởi tạo Servo ---
  ESP32PWM::allocateTimer(0);
  myServo.setPeriodHertz(50);
  myServo.attach(SERVO_PIN, 500, 2400);
  myServo.write(SERVO_LOCKED); // Mặc định: KHÓA CỬA
  delay(1000);

  // --- Đọc trạng thái cảm ứng từ ban đầu ---
  prevMC38State = (digitalRead(MC38_PIN) == LOW); // LOW = cửa đóng

  // --- Thông báo khởi động ---
  Serial.println("\n[SETUP] Trạng thái ban đầu:");
  Serial.println("  > Servo: KHÓA (180°)");
  printDoorStatus();
  Serial.println("\n[SETUP] Hướng dẫn:");
  Serial.println("  > Từ NGOÀI: Lại gần sensor rồi nhấn nút, sau đó nhập MK vào Serial.");
  Serial.println("  > Từ TRONG: Chỉ cần nhấn nút — mở cửa ngay, không cần mật khẩu.");
  Serial.println("  > Mật khẩu hiện tại: " + CORRECT_PASSWORD);
  Serial.println("========================================\n");

  beepBuzzer(200); // Bíp báo hiệu khởi động xong
}

// ============================================================
//   LOOP CHÍNH
// ============================================================
void loop() {
  handleSmartDoorNetwork();
  processRemoteCommand();

  // ---- [1] KIỂM TRA KHÓA TẠM THỜI (Sau nhiều lần sai MK) ----
  if (isLockedOut) {
    if (millis() - lockoutStartTime >= LOCKOUT_TIME_MS) {
      isLockedOut    = false;
      wrongAttempts  = 0;
      Serial.println("[HT] Hết thời gian khóa. Hệ thống sẵn sàng lại.\n");
      beepBuzzer(100);
    } else {
      // Đang bị khóa — không xử lý gì cả, chỉ nhấp nháy LED cảnh báo nhẹ
      unsigned long remaining = (LOCKOUT_TIME_MS - (millis() - lockoutStartTime)) / 1000;
      static unsigned long lastPrint = 0;
      if (millis() - lastPrint > 5000) {
        Serial.println("[HT] Hệ thống đang bị khóa! Còn " + String(remaining) + " giây...");
        lastPrint = millis();
      }
      delay(50);
      return; // Bỏ qua toàn bộ loop khi đang bị khóa
    }
  }

  // ---- [2] CẢM BIẾN SIÊU ÂM: Phát hiện người bên ngoài ----
  int distance = getDistance();

  if (distance > 0 && distance < PERSON_DISTANCE_CM) {
    if (!isPersonDetected) {
      Serial.println("[SENSOR] Phát hiện người! (khoảng cách: " + String(distance) + " cm)");
      Serial.println("[SENSOR] Bật đèn LED báo hiệu.");
      digitalWrite(LED_PIN, HIGH);
      beepBuzzer(50);
      isPersonDetected = true;
    }
    lastSeenTime = millis();
  } else if (isPersonDetected && (millis() - lastSeenTime > PERSON_TIMEOUT_MS)) {
    Serial.println("[SENSOR] Người đã rời đi. Tắt đèn LED.");
    digitalWrite(LED_PIN, LOW);
    isPersonDetected = false;
  }

  // ---- [3] NÚT BẤM TỪ BÊN TRONG: Mở cửa ngay, không cần MK ----
  if (digitalRead(BUTTON_PIN) == LOW) {
    delay(50); // Chống rung (debounce)
    if (digitalRead(BUTTON_PIN) == LOW) {
      handleInsideButton();
      // Chờ thả nút
      while (digitalRead(BUTTON_PIN) == LOW) delay(10);
    }
  }

  // ---- [4] NẾU PHÁT HIỆN NGƯỜI → NHẮC NHẬP MẬT KHẨU ----
  // (Mở từ bên ngoài: lại gần sensor, hệ thống sẽ chờ nhập qua Serial)
  if (isPersonDetected && currentDoorState == DOOR_LOCKED) {
    if (Serial.available()) {
      handleOutsideAccess();
    }
  }

  // ---- [5] THEO DÕI CẢM ỨNG TỪ MC-38 ----
  checkMC38Status();

  // ---- [6] ĐẾM 10S SAU KHI CỬA ĐÓNG → KHÓA SERVO ----
  if (waitingToLock) {
    unsigned long elapsed = millis() - doorClosedTime;
    unsigned long remaining = (DOOR_LOCK_DELAY_MS - elapsed) / 1000;

    // In đếm ngược mỗi giây
    static unsigned long lastCountPrint = 0;
    if (millis() - lastCountPrint >= 1000) {
      Serial.println("[CỬA] Khóa servo sau: " + String(remaining + 1) + " giây...");
      lastCountPrint = millis();
    }

    // Nếu cửa bị mở lại trong lúc đang đếm → reset đếm ngược
    bool doorStillClosed = (digitalRead(MC38_PIN) == LOW);
    if (!doorStillClosed) {
      Serial.println("[CỬA] Cửa bị mở lại — hủy đếm ngược, chờ cửa đóng lại.");
      waitingToLock = false;
    }
    // Hết 10 giây → khóa servo
    else if (elapsed >= DOOR_LOCK_DELAY_MS) {
      waitingToLock = false;
      lockServo();
    }
  }

  // ---- [7] CẢNH BÁO CỬA CHƯA ĐÓNG SAU 30S ----
  if (currentDoorState == DOOR_OPEN && !waitingToLock && !doorAlertSent) {
    if (millis() - doorOpenTime > DOOR_OPEN_ALERT_MS) {
      Serial.println("[CỬA] ⚠ Cảnh báo: Cửa vẫn chưa được đóng sau " + String(DOOR_OPEN_ALERT_MS / 1000) + " giây!");
      beepPattern(3, 300, 150);
      doorAlertSent = true;
    }
  }

  delay(50);
}

const char *doorStateName() {
  return digitalRead(MC38_PIN) == LOW ? "closed" : "open";
}

void handleSmartDoorNetwork() {
  const unsigned long now = millis();
  if (WiFi.status() != WL_CONNECTED) {
    if (now - lastWifiAttempt >= 3000) {
      lastWifiAttempt = now;
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
      Serial.println("[WiFi] Dang thu ket noi lai...");
    }
    return;
  }

  if (!smartDoorSocket.isConnected() && now - lastSocketAttempt >= 3000) {
    lastSocketAttempt = now;
    smartDoorSocket.begin(SERVER_IP, SERVER_PORT, "/ws/esp32-control");
    smartDoorSocket.setReconnectInterval(3000);
  }
  smartDoorSocket.loop();

  if (smartDoorSocket.isConnected() && now - lastHeartbeat >= 3000) {
    lastHeartbeat = now;
    StaticJsonDocument<160> doc;
    doc["event"] = "HEARTBEAT";
    doc["door"] = doorStateName();
    doc["rssi"] = WiFi.RSSI();
    String payload;
    serializeJson(doc, payload);
    smartDoorSocket.sendTXT(payload);
  }
}

void handleSmartDoorSocketEvent(WStype_t type, uint8_t * payload, size_t length) {
  if (type == WStype_CONNECTED) {
    Serial.println("[SmartDoor] Da ket noi WebSocket.");
  } else if (type == WStype_DISCONNECTED) {
    Serial.println("[SmartDoor] Mat WebSocket, se tu ket noi lai.");
  } else if (type == WStype_TEXT) {
    StaticJsonDocument<256> doc;
    if (deserializeJson(doc, payload, length)) return;
    const char *event = doc["event"] | "";
    const char *action = doc["action"] | "";
    if (strcmp(event, "DOOR_COMMAND") == 0) {
      if (strcmp(action, "UNLOCK") == 0) pendingRemoteCommand = 1;
      else if (strcmp(action, "LOCK") == 0) pendingRemoteCommand = 2;
    }
  }
}

void processRemoteCommand() {
  int command = pendingRemoteCommand;
  if (!command) return;
  pendingRemoteCommand = 0;

  if (command == 1) {
    if (!isLockedOut && currentDoorState == DOOR_LOCKED) {
      openDoor("Lenh SmartDoor");
    } else {
      Serial.println("[SmartDoor] Tu choi mo: he thong dang khoa tam hoac cua khong o trang thai khoa.");
    }
  } else if (command == 2) {
    if (digitalRead(MC38_PIN) == LOW) {
      waitingToLock = false;
      if (currentDoorState != DOOR_LOCKED) lockServo();
    } else {
      Serial.println("[SmartDoor] Tu choi khoa vi cua chua dong.");
      beepPattern(2, 100, 100);
    }
  }
}

// ============================================================
//   XỬ LÝ: NÚT BẤM BÊN TRONG — TOGGLE (Mở ↔ Đóng)
//
//   Nhấn khi DOOR_LOCKED  → Mở servo (không cần MK)
//   Nhấn khi DOOR_OPEN    → Đóng & khóa servo ngay lập tức
//                           (chỉ khi MC-38 xác nhận cửa đã đóng vật lý)
// ============================================================
void handleInsideButton() {
  Serial.println("\n[NÚT TRONG] Nút bấm bên trong được nhấn!");
  beepBuzzer(80);

  // --- TRƯỜNG HỢP 1: Servo đang KHÓA → MỞ ---
  if (currentDoorState == DOOR_LOCKED) {
    Serial.println("[NÚT TRONG] Servo đang KHÓA → Mở cửa ngay.");
    openDoor("Nút bấm bên trong");
    return;
  }

  // --- TRƯỜNG HỢP 2: Servo đang MỞ → ĐÓNG ngay ---
  if (currentDoorState == DOOR_OPEN) {
    bool doorPhysicallyClosed = (digitalRead(MC38_PIN) == LOW);

    if (doorPhysicallyClosed) {
      // Cửa vật lý đã đóng → an toàn để khóa servo
      Serial.println("[NÚT TRONG] Servo đang MỞ + Cửa đã đóng → Khóa servo ngay!");
      waitingToLock = false; // Hủy đếm ngược nếu có
      lockServo();
    } else {
      // Cửa vật lý CHƯA đóng → cảnh báo, không khóa tránh kẹt servo
      Serial.println("[NÚT TRONG] ⚠ Cửa vật lý chưa đóng hẳn!");
      Serial.println("[NÚT TRONG] Hãy đóng cửa lại trước khi khóa.");
      beepPattern(2, 200, 150); // 2 bíp cảnh báo ngắn
    }
    return;
  }

  // --- TRƯỜNG HỢP 3: Đang đếm ngược 10s → Hủy đếm, khóa luôn ---
  if (waitingToLock) {
    bool doorPhysicallyClosed = (digitalRead(MC38_PIN) == LOW);
    if (doorPhysicallyClosed) {
      Serial.println("[NÚT TRONG] Đang đếm 10s → Nhấn nút: Khóa ngay!");
      waitingToLock = false;
      lockServo();
    } else {
      Serial.println("[NÚT TRONG] ⚠ Cửa chưa đóng hẳn, không thể khóa.");
      beepPattern(2, 200, 150);
    }
    return;
  }

  Serial.println("[NÚT TRONG] Hệ thống đang xử lý — bỏ qua.");
}

// ============================================================
//   XỬ LÝ: MỞ CỬA TỪ BÊN NGOÀI (Nhập mật khẩu)
// ============================================================
void handleOutsideAccess() {
  Serial.println("\n[NGOÀI] Nhận yêu cầu từ Serial Monitor.");
  Serial.println("[NGOÀI] Nhập mật khẩu rồi nhấn Enter (timeout 15s):");
  beepBuzzer(100);

  // Đọc mật khẩu từ Serial
  while (Serial.available()) Serial.read(); // Xóa buffer cũ

  unsigned long startWait = millis();
  String inputPassword = "";
  bool received = false;

  while (millis() - startWait < PASSWORD_TIMEOUT_MS) {
    if (Serial.available()) {
      inputPassword = Serial.readStringUntil('\n');
      inputPassword.trim();
      received = true;
      break;
    }
    delay(10);
  }

  if (!received) {
    Serial.println("[NGOÀI] Hết thời gian nhập mật khẩu!");
    beepPattern(2, 100, 200);
  } else if (inputPassword == CORRECT_PASSWORD) {
    wrongAttempts = 0; // Reset đếm sai
    handleCorrectPassword();
  } else {
    handleWrongPassword(inputPassword);
  }
}

// ============================================================
//   XỬ LÝ: MẬT KHẨU ĐÚNG
// ============================================================
void handleCorrectPassword() {
  Serial.println("\n[✔] MẬT KHẨU ĐÚNG! Bắt đầu mở cửa...");
  beepBuzzer(500);
  openDoor("Mật khẩu đúng từ bên ngoài");
}

// ============================================================
//   XỬ LÝ: MẬT KHẨU SAI
// ============================================================
void handleWrongPassword(String input) {
  wrongAttempts++;
  Serial.println("\n[✘] MẬT KHẨU SAI! (Nhập: \"" + input + "\")");
  Serial.println("[✘] Số lần sai: " + String(wrongAttempts) + "/" + String(MAX_WRONG_ATTEMPTS));

  // Phát âm thanh cảnh báo sai mật khẩu
  playMP3Wrong();

  // LED nháy cảnh báo 5 lần
  beepPattern(5, 150, 150);

  // Buzzer kêu 3 tiếng cảnh báo
  for (int i = 0; i < 3; i++) {
    beepBuzzer(300);
    delay(200);
  }

  digitalWrite(LED_PIN, LOW);

  // Kiểm tra có bị khóa không
  if (wrongAttempts >= MAX_WRONG_ATTEMPTS) {
    isLockedOut      = true;
    lockoutStartTime = millis();
    Serial.println("[✘] KHÓA HỆ THỐNG " + String(LOCKOUT_TIME_MS / 1000) + " giây do sai quá nhiều lần!");
    // Báo động mạnh
    for (int i = 0; i < 5; i++) {
      beepBuzzer(500);
      delay(100);
    }
  }

  Serial.println("[✘] Từ chối truy cập hoàn tất.\n");
}

// ============================================================
//   THỰC HIỆN MỞ CỬA
//   Logic mới: Servo mở → chờ người dùng tự đóng cửa vật lý
//              MC-38 phát hiện cửa đóng → đếm 10s → khóa servo
// ============================================================
void openDoor(String reason) {
  Serial.println("[CỬA] Mở cửa — Lý do: " + reason);
  currentDoorState = DOOR_OPENING;

  digitalWrite(LED_PIN, HIGH); // Bật LED báo hiệu OK

  // Servo mở cửa
  Serial.println("[CỬA] Servo → " + String(SERVO_OPEN) + "° (MỞ CHỐT)");
  myServo.write(SERVO_OPEN);
  delay(600); // Chờ servo di chuyển xong

  currentDoorState = DOOR_OPEN;
  doorOpenTime     = millis();
  doorAlertSent    = false;
  waitingToLock    = false;

  Serial.println("[CỬA] ✔ Servo đã MỞ. Hãy đẩy cửa ra và đóng lại khi xong.");
  Serial.println("[CỬA] Hệ thống chờ MC-38 xác nhận cửa đóng → đếm 10s → khóa servo.\n");

  // Phát MP3 chào mừng (chỉ khi mở từ bên ngoài có MK đúng)
  if (reason.indexOf("Mật khẩu") >= 0) {
    playMP3Message();
  }

  // KHÔNG delay, KHÔNG tự đóng — loop() sẽ theo dõi MC-38 và xử lý tiếp
}

// ============================================================
//   KHÓA SERVO (Gọi sau khi đã đếm đủ 10s)
// ============================================================
void lockServo() {
  Serial.println("\n[CỬA] ⏱ Đã 10 giây kể từ khi cửa đóng → Khóa servo!");
  Serial.println("[CỬA] Servo → " + String(SERVO_LOCKED) + "° (KHÓA)");

  myServo.write(SERVO_LOCKED);
  delay(600);

  digitalWrite(LED_PIN, LOW);
  currentDoorState = DOOR_LOCKED;

  beepBuzzer(150); // Bíp nhẹ xác nhận khóa
  Serial.println("[CỬA] ✔ Cửa đã KHÓA hoàn toàn. Sẵn sàng cho lần tiếp theo.\n");
}

// ============================================================
//   (Hàm placeholder — logic đã chuyển vào loop)
// ============================================================
void waitForDoorClosedThenLock() {
  // Xem phần [6] trong loop()
}

// ============================================================
//   THEO DÕI CẢM ỨNG TỪ MC-38
//   - Khi cửa đóng trong lúc DOOR_OPEN → bắt đầu đếm 10s
//   - Khi cửa mở trong lúc DOOR_LOCKED → báo xâm nhập
// ============================================================
void checkMC38Status() {
  bool doorClosed = (digitalRead(MC38_PIN) == LOW); // LOW = có nam châm = cửa ĐÓNG

  // Phát hiện thay đổi trạng thái
  if (doorClosed != prevMC38State) {
    if (doorClosed) {
      // Cửa vừa được đóng lại
      Serial.println("[MC-38] Cửa vừa ĐÓNG (nam châm tiếp xúc).");

      // Nếu servo đang mở → bắt đầu đếm 10s rồi khóa
      if (currentDoorState == DOOR_OPEN && !waitingToLock) {
        doorClosedTime = millis();
        waitingToLock  = true;
        doorAlertSent  = true; // Cửa đã đóng, không cần cảnh báo nữa
        Serial.println("[MC-38] ✔ Phát hiện cửa đóng. Bắt đầu đếm 10 giây → sẽ khóa servo.");
      }
    } else {
      // Cửa vừa mở ra
      Serial.println("[MC-38] Cửa vừa MỞ (nam châm rời xa).");

      // Nếu cửa mở mà servo vẫn đang ở vị trí KHÓA → xâm nhập trái phép!
      if (currentDoorState == DOOR_LOCKED) {
        Serial.println("[MC-38] ⚠⚠ CẢNH BÁO: Cửa bị mở trong khi hệ thống ĐANG KHÓA! ⚠⚠");
        Serial.println("[MC-38] Khả năng bị xâm nhập trái phép!");
        for (int i = 0; i < 10; i++) {
          beepBuzzer(200);
          delay(100);
        }
      }

      // Nếu đang đếm 10s mà cửa bị mở lại → reset (đã xử lý trong loop)
    }
    prevMC38State = doorClosed;
  }
}

// ============================================================
//   IN TRẠNG THÁI CỬA RA SERIAL
// ============================================================
void printDoorStatus() {
  bool doorClosed = (digitalRead(MC38_PIN) == LOW);
  Serial.print("  > MC-38 (Cảm ứng từ): Cửa đang ");
  Serial.println(doorClosed ? "ĐÓNG ✔" : "MỞ ⚠");
}

// ============================================================
//   PHÁT ÂM THANH MP3 — MẬT KHẨU ĐÚNG (I2S)
// ============================================================
void playMP3Message() {
  Serial.println("[AUDIO] Đang phát MP3 chào mừng...");
  out  = new AudioOutputI2S();
  out->SetPinout(4, 5, 6); // BCLK=4, LRC=5, DIN=6
  out->SetGain(1.5);

  file = new AudioFileSourcePROGMEM(mp3_data, sizeof(mp3_data));
  mp3  = new AudioGeneratorMP3();
  mp3->begin(file, out);

  while (mp3->isRunning()) {
    if (!mp3->loop()) {
      mp3->stop();
      break;
    }
    yield();
  }

  delete mp3;
  delete file;
  delete out;
  Serial.println("[AUDIO] Phát MP3 xong.");
}

// ============================================================
//   PHÁT ÂM THANH MP3 — MẬT KHẨU SAI (I2S)
//   Dữ liệu lấy từ file: sound_data_wrong.h
//   Biến array trong file đó phải tên là: mp3_data_wrong
// ============================================================
void playMP3Wrong() {
  Serial.println("[AUDIO] Đang phát MP3 cảnh báo sai mật khẩu...");
  out  = new AudioOutputI2S();
  out->SetPinout(4, 5, 6);
  out->SetGain(1.5);

  file = new AudioFileSourcePROGMEM(mp3_data_wrong, sizeof(mp3_data_wrong));
  mp3  = new AudioGeneratorMP3();
  mp3->begin(file, out);

  while (mp3->isRunning()) {
    if (!mp3->loop()) {
      mp3->stop();
      break;
    }
    yield();
  }

  delete mp3;
  delete file;
  delete out;
  Serial.println("[AUDIO] Phát MP3 cảnh báo xong.");
}

// ============================================================
//   ĐỌC KHOẢNG CÁCH SIÊU ÂM (cm)
// ============================================================
int getDistance() {
  digitalWrite(HC_TRIG_PIN, LOW);
  delayMicroseconds(2);
  digitalWrite(HC_TRIG_PIN, HIGH);
  delayMicroseconds(10);
  digitalWrite(HC_TRIG_PIN, LOW);

  long duration = pulseIn(HC_ECHO_PIN, HIGH, 20000);
  if (duration == 0) return 999;

  return (int)(duration * 0.034 / 2);
}

// ============================================================
//   KÊU CÒI ĐƠN GIẢN (Active Buzzer 2 dây)
// ============================================================
void beepBuzzer(int ms) {
  digitalWrite(BUZZER_PIN, HIGH);
  delay(ms);
  digitalWrite(BUZZER_PIN, LOW);
}

// ============================================================
//   KÊU CÒI THEO PATTERN (Active Buzzer 2 dây)
// ============================================================
void beepPattern(int times, int onMs, int offMs) {
  for (int i = 0; i < times; i++) {
    digitalWrite(BUZZER_PIN, HIGH);
    digitalWrite(LED_PIN,    HIGH);
    delay(onMs);
    digitalWrite(BUZZER_PIN, LOW);
    digitalWrite(LED_PIN,    LOW);
    if (i < times - 1) delay(offMs);
  }
}
