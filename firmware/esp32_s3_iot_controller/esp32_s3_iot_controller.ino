/*
  PBL4 Smart Door - ESP32-S3 WROOM CAM (Freenove FNK0085)
  Standalone hardware test firmware. No Wi-Fi or server connection.

  Libraries in project/libraries:
    - ESP32Servo
    - ESP8266Audio
  Audio data headers are in the project root and included by relative path.

  Serial Monitor: 115200 baud. Commands: o=open, l=lock, s=status,
  1=play success audio, 2=play wrong audio, b=buzzer test.
*/
#include <Arduino.h>
#include <ESP32Servo.h>
#include <AudioFileSourcePROGMEM.h>
#include <AudioGeneratorMP3.h>
#include <AudioOutputI2S.h>
#include "../../sound_data.h"
#include "../../sound_data_wrong.h"

// Pinout from the user's latest wiring table.
namespace Pins {
constexpr uint8_t INSIDE_BUTTON = 1;  // momentary button to GND
constexpr uint8_t VOICE_BUTTON  = 2;  // momentary button to GND
constexpr uint8_t DOOR_SENSOR   = 39; // MC-38 to GND
constexpr uint8_t SERVO         = 14; // PWM signal; servo power from external 5 V
constexpr uint8_t MIC_SCK       = 41; // INMP441 SCK
constexpr uint8_t MIC_WS        = 42; // INMP441 WS
constexpr uint8_t MIC_SD        = 40; // INMP441 SD
constexpr uint8_t SPK_BCLK      = 19; // MAX98357A BCLK
constexpr uint8_t SPK_LRC       = 20; // MAX98357A LRC/WS
constexpr uint8_t LED            = 21; // LED through 330 ohm resistor
constexpr uint8_t SPK_DIN       = 47; // MAX98357A DIN
constexpr uint8_t BUZZER_GATE   = 38; // MOSFET gate through 100 ohm resistor
}

namespace Settings {
constexpr int SERVO_LOCKED_DEG = 180;
constexpr int SERVO_OPEN_DEG = 90;
constexpr uint32_t AUTO_LOCK_DELAY_MS = 10000;
constexpr uint32_t DOOR_OPEN_ALARM_MS = 30000;
constexpr uint32_t DEBOUNCE_MS = 35;
}

Servo doorServo;
AudioGeneratorMP3 *mp3 = nullptr;
AudioFileSourcePROGMEM *audioFile = nullptr;
AudioOutputI2S *audioOut = nullptr;

bool latchReleased = false;
bool doorIsClosed = false;
bool voiceModeSelected = false;
bool buzzerOn = false;
uint32_t relockDeadline = 0;
uint32_t openSince = 0;
uint32_t lastStatusPrint = 0;
bool previousDoorClosed = false;
bool previousInsideButton = HIGH;
bool previousVoiceButton = HIGH;
uint32_t insideButtonChangedAt = 0;
uint32_t voiceButtonChangedAt = 0;

bool reached(uint32_t now, uint32_t deadline) {
  return static_cast<int32_t>(now - deadline) >= 0;
}

bool readDoorClosed() {
  // Per wiring table: MC-38 between GPIO39 and GND, INPUT_PULLUP.
  return digitalRead(Pins::DOOR_SENSOR) == LOW;
}

void beep(uint16_t durationMs = 90) {
  digitalWrite(Pins::BUZZER_GATE, HIGH);
  delay(durationMs);
  digitalWrite(Pins::BUZZER_GATE, LOW);
}

void beepPattern(uint8_t count, uint16_t onMs = 80, uint16_t offMs = 100) {
  for (uint8_t i = 0; i < count; ++i) {
    digitalWrite(Pins::BUZZER_GATE, HIGH);
    digitalWrite(Pins::LED, HIGH);
    delay(onMs);
    digitalWrite(Pins::BUZZER_GATE, LOW);
    digitalWrite(Pins::LED, LOW);
    if (i + 1 < count) delay(offMs);
  }
}

void printStatus() {
  Serial.printf("[STATE] latch=%s, door=%s, voice_mode=%s, Wi-Fi/server=disabled\n",
                latchReleased ? "released" : "locked",
                doorIsClosed ? "closed" : "open",
                voiceModeSelected ? "selected" : "off");
}

void lockDoor(const char *reason) {
  doorIsClosed = readDoorClosed();
  if (!doorIsClosed) {
    Serial.printf("[LOCK] Deferred: MC-38 says door is open (%s).\n", reason);
    beepPattern(2, 120, 100);
    return;
  }
  doorServo.write(Settings::SERVO_LOCKED_DEG);
  latchReleased = false;
  relockDeadline = 0;
  digitalWrite(Pins::LED, LOW);
  Serial.printf("[LOCK] Servo moved to %d degrees (%s).\n",
                Settings::SERVO_LOCKED_DEG, reason);
  beep(100);
}

void unlockDoor(const char *reason) {
  doorServo.write(Settings::SERVO_OPEN_DEG);
  latchReleased = true;
  openSince = millis();
  relockDeadline = 0; // Start relock delay only after MC-38 sees door close.
  digitalWrite(Pins::LED, HIGH);
  Serial.printf("[UNLOCK] Servo moved to %d degrees (%s). Close the door to start relock timer.\n",
                Settings::SERVO_OPEN_DEG, reason);
  beep(120);
}

void playAudio(const uint8_t *data, size_t length, const char *label) {
  if (mp3) {
    mp3->stop();
    delete mp3;
    mp3 = nullptr;
  }
  if (audioFile) { delete audioFile; audioFile = nullptr; }
  if (audioOut) { delete audioOut; audioOut = nullptr; }

  Serial.printf("[AUDIO] Playing %s...\n", label);
  audioOut = new AudioOutputI2S();
  audioOut->SetPinout(Pins::SPK_BCLK, Pins::SPK_LRC, Pins::SPK_DIN);
  audioOut->SetGain(0.7);
  audioFile = new AudioFileSourcePROGMEM(data, length);
  mp3 = new AudioGeneratorMP3();
  if (!mp3->begin(audioFile, audioOut)) {
    Serial.println("[AUDIO] Could not start decoder. Check MP3 data and I2S wiring.");
    mp3->stop(); delete mp3; mp3 = nullptr;
    delete audioFile; audioFile = nullptr;
    delete audioOut; audioOut = nullptr;
    return;
  }
  while (mp3->isRunning()) {
    if (!mp3->loop()) mp3->stop();
    yield();
  }
  delete mp3; mp3 = nullptr;
  delete audioFile; audioFile = nullptr;
  delete audioOut; audioOut = nullptr;
  Serial.println("[AUDIO] Done.");
}

void handleSerial() {
  while (Serial.available()) {
    const char command = static_cast<char>(Serial.read());
    switch (command) {
      case 'o': case 'O': unlockDoor("Serial command"); break;
      case 'l': case 'L': lockDoor("Serial command"); break;
      case 's': case 'S': printStatus(); break;
      case '1': playAudio(mp3_data, sizeof(mp3_data), "success prompt"); break;
      case '2': playAudio(mp3_data_wrong, sizeof(mp3_data_wrong), "failure prompt"); break;
      case 'b': case 'B': beepPattern(3); break;
      case '\r': case '\n': break;
      default: Serial.println("Commands: o=open, l=lock, s=status, 1/2=audio, b=buzzer"); break;
    }
  }
}

void handleButtons(uint32_t now) {
  const bool inside = digitalRead(Pins::INSIDE_BUTTON);
  if (inside != previousInsideButton) {
    previousInsideButton = inside;
    insideButtonChangedAt = now;
  }
  if (inside == LOW && now - insideButtonChangedAt >= Settings::DEBOUNCE_MS) {
    unlockDoor("inside button GPIO1");
    while (digitalRead(Pins::INSIDE_BUTTON) == LOW) delay(5);
    previousInsideButton = HIGH;
    insideButtonChangedAt = millis();
  }

  const bool voice = digitalRead(Pins::VOICE_BUTTON);
  if (voice != previousVoiceButton) {
    previousVoiceButton = voice;
    voiceButtonChangedAt = now;
  }
  if (voice == LOW && now - voiceButtonChangedAt >= Settings::DEBOUNCE_MS) {
    voiceModeSelected = !voiceModeSelected;
    Serial.printf("[VOICE BUTTON] Mode selection is now %s. Mic is wired, but capture/recognition is not part of this hardware test.\n",
                  voiceModeSelected ? "ON" : "OFF");
    beepPattern(voiceModeSelected ? 2 : 1);
    while (digitalRead(Pins::VOICE_BUTTON) == LOW) delay(5);
    previousVoiceButton = HIGH;
    voiceButtonChangedAt = millis();
  }
}

void handleDoorSensor(uint32_t now) {
  doorIsClosed = readDoorClosed();
  if (doorIsClosed != previousDoorClosed) {
    previousDoorClosed = doorIsClosed;
    Serial.printf("[MC-38] Door is %s.\n", doorIsClosed ? "CLOSED" : "OPEN");
    if (doorIsClosed && latchReleased) {
      relockDeadline = now + Settings::AUTO_LOCK_DELAY_MS;
      Serial.println("[MC-38] Door closed; 10 second relock countdown started.");
    } else if (!doorIsClosed) {
      relockDeadline = 0;
      if (!latchReleased) {
        Serial.println("[ALERT] Door opened while latch is locked.");
        beepPattern(5, 160, 120);
      }
    }
  }

  if (latchReleased && relockDeadline != 0 && reached(now, relockDeadline)) {
    lockDoor("10 second door-close timer");
  }
  if (latchReleased && !doorIsClosed && now - openSince >= Settings::DOOR_OPEN_ALARM_MS) {
    static uint32_t lastAlarmAt = 0;
    if (now - lastAlarmAt >= 5000) {
      lastAlarmAt = now;
      Serial.println("[ALERT] Door has remained open for 30 seconds.");
      beepPattern(3, 250, 180);
    }
  }
}

void setup() {
  Serial.begin(115200);
  delay(400);
  pinMode(Pins::INSIDE_BUTTON, INPUT_PULLUP);
  pinMode(Pins::VOICE_BUTTON, INPUT_PULLUP);
  pinMode(Pins::DOOR_SENSOR, INPUT_PULLUP);
  pinMode(Pins::LED, OUTPUT);
  pinMode(Pins::BUZZER_GATE, OUTPUT);
  digitalWrite(Pins::LED, LOW);
  digitalWrite(Pins::BUZZER_GATE, LOW);

  ESP32PWM::allocateTimer(0);
  doorServo.setPeriodHertz(50);
  doorServo.attach(Pins::SERVO, 500, 2400);
  doorIsClosed = readDoorClosed();
  previousDoorClosed = doorIsClosed;
  if (doorIsClosed) {
    doorServo.write(Settings::SERVO_LOCKED_DEG);
    latchReleased = false;
  } else {
    // Do not move the latch while the door is physically open at boot.
    latchReleased = true;
    doorServo.write(Settings::SERVO_OPEN_DEG);
  }

  previousInsideButton = digitalRead(Pins::INSIDE_BUTTON);
  previousVoiceButton = digitalRead(Pins::VOICE_BUTTON);
  insideButtonChangedAt = millis();
  voiceButtonChangedAt = millis();

  Serial.println("\n=== PBL4 ESP32-S3 standalone hardware test ===");
  Serial.println("No Wi-Fi/server. Serial: o=open, l=lock, s=status, 1/2=audio, b=buzzer.");
  Serial.printf("Boot sensor: door %s; servo %s.\n",
                doorIsClosed ? "closed" : "open",
                latchReleased ? "left released" : "locked");
  Serial.println("MC-38 and both buttons use INPUT_PULLUP to GND.");
  Serial.println("Mic pins are wired per schematic; audio capture is not implemented here.");
  beep(100);
  printStatus();
}

void loop() {
  const uint32_t now = millis();
  handleSerial();
  handleButtons(now);
  handleDoorSensor(now);
  if (now - lastStatusPrint >= 5000) {
    lastStatusPrint = now;
    printStatus();
  }
  delay(5);
}
