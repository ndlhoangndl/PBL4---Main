#pragma once
#include <Arduino.h>
#include <AudioFileSourcePROGMEM.h>
#include <AudioGeneratorMP3.h>
#include <AudioOutputI2S.h>
#include "sound_data.h"
#include "sound_data_wrong.h"

constexpr int SERVO_PIN = 1;
constexpr uint32_t SERVO_PWM_HZ = 50;
constexpr uint32_t SERVO_PERIOD_US = 20000;
constexpr uint8_t SERVO_PWM_BITS = 14;
constexpr uint32_t SERVO_LOCKED_US = 2400;
constexpr uint32_t SERVO_OPEN_US = 1450;
constexpr int HC_TRIG_PIN = 39;
constexpr int HC_ECHO_PIN = 14;
constexpr int BUTTON_PIN = 19;
constexpr int LED_PIN = 21;
constexpr int BUZZER_PIN = 38;
constexpr int MC38_PIN = 20;
// MAX98357A: BCLK=41, LRC=42, DIN=47. GPIO38/39 are shared with the SD slot.
constexpr uint32_t SERVO_MOVE_MS = 600;
constexpr uint32_t DOOR_LOCK_MS = 10000;

enum LatchState { LOCKED, RELEASING, RELEASED, LOCKING };

bool latchAvailable = false;
AudioGeneratorMP3 audio;
AudioFileSourcePROGMEM audioFile;
AudioOutputI2S audioOut;
LatchState latch = LOCKED;
bool doorClosed = false;
bool rawDoorClosed = false;
bool buttonPressed = false;
bool rawButtonPressed = false;
bool openAlertSent = false;
uint32_t lastDoorChange = 0;
uint32_t lastButtonChange = 0;
uint32_t doorOpenedAt = 0;
uint32_t moveUntil = 0;
uint32_t relockAt = 0;
uint32_t unopenedHold = 5000;

uint8_t beepCount = 0;
bool buzzerOn = false;
uint32_t beepNext = 0;
uint32_t beepOnTime = 0;
uint32_t beepOffTime = 0;

bool reached(uint32_t now, uint32_t deadline) {
  return static_cast<int32_t>(now - deadline) >= 0;
}

bool closeConfirmed() {
  return doorClosed && digitalRead(MC38_PIN) == LOW;
}

bool latchMoving() {
  return latchAvailable && (latch == LOCKING || latch == RELEASING);
}

const char *latchName() {
  if (!latchAvailable) return "unknown";
  switch (latch) {
    case LOCKED: return "locked";
    case RELEASING: return "releasing";
    case RELEASED: return "released";
    case LOCKING: return "locking";
  }
  return "unknown";
}

void beep(uint8_t count, uint32_t onMs, uint32_t offMs = 150) {
  beepCount = count;
  beepOnTime = onMs;
  beepOffTime = offMs;
  buzzerOn = true;
  digitalWrite(BUZZER_PIN, HIGH);
  beepNext = millis() + onMs;
}

void play(bool granted) {
  if (audio.isRunning()) audio.stop();
  audioFile.close();
  if (granted) audioFile.open(mp3_data, sizeof(mp3_data));
  else audioFile.open(mp3_data_wrong, sizeof(mp3_data_wrong));
  if (!audio.begin(&audioFile, &audioOut)) audioFile.close();
}

void updateFeedback(uint32_t now, bool personPresent) {
  if (beepCount && reached(now, beepNext)) {
    if (buzzerOn) {
      buzzerOn = false;
      --beepCount;
      beepNext = now + beepOffTime;
    } else {
      buzzerOn = true;
      beepNext = now + beepOnTime;
    }
    digitalWrite(BUZZER_PIN, buzzerOn);
  }
  digitalWrite(LED_PIN, beepCount ? buzzerOn : personPresent || latch != LOCKED);
  if (audio.isRunning() && !audio.loop()) audio.stop();
}

bool setLatchPulse(uint32_t width) {
  if (!latchAvailable) return false;
  const uint32_t duty = (width * (1UL << SERVO_PWM_BITS) + SERVO_PERIOD_US / 2) / SERVO_PERIOD_US;
  if (!ledcWrite(SERVO_PIN, duty)) {
    latchAvailable = false;
    Serial.printf("[Servo] PWM failed on GPIO %d\n", SERVO_PIN);
    return false;
  }
  Serial.printf("[Servo] GPIO %d, %lu Hz, %lu us\n", SERVO_PIN,
                static_cast<unsigned long>(SERVO_PWM_HZ), static_cast<unsigned long>(width));
  return true;
}

bool releaseLatch(uint32_t now, uint32_t holdMs = 5000) {
  if (!setLatchPulse(SERVO_OPEN_US)) return false;
  latch = RELEASING;
  unopenedHold = holdMs;
  relockAt = 0;
  moveUntil = now + SERVO_MOVE_MS;
  return true;
}

bool lockLatch(uint32_t now) {
  if (!setLatchPulse(SERVO_LOCKED_US)) return false;
  latch = LOCKING;
  relockAt = 0;
  moveUntil = now + SERVO_MOVE_MS;
  return true;
}

void updateDoor(uint32_t now) {
  bool closed = digitalRead(MC38_PIN) == LOW;
  if (closed != rawDoorClosed) {
    rawDoorClosed = closed;
    lastDoorChange = now;
  }
  if (closed != doorClosed && now - lastDoorChange >= 40) {
    doorClosed = closed;
    if (doorClosed) {
      if (latch == RELEASED || latch == RELEASING) relockAt = now + DOOR_LOCK_MS;
    } else {
      relockAt = 0;
      doorOpenedAt = now;
      openAlertSent = false;
      if (latch == LOCKED) beep(10, 200, 100);
    }
  }
  if (latchAvailable && latch == LOCKING && !closeConfirmed()) {
    releaseLatch(now, unopenedHold);
  } else if (latchMoving() && reached(now, moveUntil)) {
    if (latch == LOCKING) {
      latch = LOCKED;
      beep(1, 120);
    } else {
      latch = RELEASED;
      if (closeConfirmed() && !relockAt) relockAt = now + unopenedHold;
    }
  }
  if (latchAvailable && latch == RELEASED && relockAt && reached(now, relockAt) && closeConfirmed()) {
    lockLatch(now);
  }
  if (!doorClosed && !openAlertSent && now - doorOpenedAt >= 30000) {
    openAlertSent = true;
    beep(3, 300);
  }
}

bool pressedInside(uint32_t now) {
  bool pressed = digitalRead(BUTTON_PIN) == LOW;
  if (pressed != rawButtonPressed) {
    rawButtonPressed = pressed;
    lastButtonChange = now;
  }
  if (pressed == buttonPressed || now - lastButtonChange < 40) return false;
  buttonPressed = pressed;
  return pressed;
}

int readDistance() {
  digitalWrite(HC_TRIG_PIN, LOW);
  delayMicroseconds(2);
  digitalWrite(HC_TRIG_PIN, HIGH);
  delayMicroseconds(10);
  digitalWrite(HC_TRIG_PIN, LOW);
  unsigned long duration = pulseIn(HC_ECHO_PIN, HIGH, 20000);
  return duration ? static_cast<int>(duration / 58) : -1;
}

void beginHardware() {
  pinMode(HC_TRIG_PIN, OUTPUT);
  pinMode(HC_ECHO_PIN, INPUT);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  pinMode(MC38_PIN, INPUT_PULLUP);
  pinMode(LED_PIN, OUTPUT);
  pinMode(BUZZER_PIN, OUTPUT);
  rawDoorClosed = doorClosed = digitalRead(MC38_PIN) == LOW;
  doorOpenedAt = millis();

  latchAvailable = ledcAttach(SERVO_PIN, SERVO_PWM_HZ, SERVO_PWM_BITS);
  latch = doorClosed ? LOCKED : RELEASED;
  if (latchAvailable) setLatchPulse(doorClosed ? SERVO_LOCKED_US : SERVO_OPEN_US);
  else Serial.println("[SmartDoor] Servo PWM setup failed");

  audioOut.SetPinout(41, 42, 47);
  audioOut.SetGain(0.8);
  beep(1, 120);
}
