#pragma once

#include <ESPmDNS.h>
#include <HTTPClient.h>
#include <mbedtls/md.h>

struct ServerEndpoint {
  uint32_t address = 0;
  uint16_t port = 0;
};

portMUX_TYPE serverEndpointMux = portMUX_INITIALIZER_UNLOCKED;
ServerEndpoint currentServerEndpoint;

ServerEndpoint readServerEndpoint() {
  portENTER_CRITICAL(&serverEndpointMux);
  const ServerEndpoint endpoint = currentServerEndpoint;
  portEXIT_CRITICAL(&serverEndpointMux);
  return endpoint;
}

void setServerEndpoint(ServerEndpoint endpoint) {
  portENTER_CRITICAL(&serverEndpointMux);
  currentServerEndpoint = endpoint;
  portEXIT_CRITICAL(&serverEndpointMux);
}

void hexEncode(const uint8_t *input, size_t length, char *output) {
  constexpr char digits[] = "0123456789abcdef";
  for (size_t i = 0; i < length; ++i) {
    output[2 * i] = digits[input[i] >> 4];
    output[2 * i + 1] = digits[input[i] & 15];
  }
  output[2 * length] = '\0';
}

bool verifySmartDoorServer(IPAddress address, uint16_t port) {
  const uint32_t local = WiFi.localIP();
  const uint32_t mask = WiFi.subnetMask();
  const uint32_t target = address;
  if (!target || !port || !local || !mask || target == local ||
      (target & mask) != (local & mask)) return false;

  uint8_t randomBytes[16];
  esp_fill_random(randomBytes, sizeof(randomBytes));
  char nonce[33];
  hexEncode(randomBytes, sizeof(randomBytes), nonce);
  const String host = address.toString();
  const String message = "smartdoor-discovery-v1:" + host + ":" + String(port) + ":" + nonce;
  constexpr char key[] = SMARTDOOR_DEVICE_KEY;
  uint8_t digest[32];
  if (mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256),
                      reinterpret_cast<const uint8_t *>(key), sizeof(key) - 1,
                      reinterpret_cast<const uint8_t *>(message.c_str()), message.length(), digest)) {
    return false;
  }
  char expected[65];
  hexEncode(digest, sizeof(digest), expected);

  WiFiClient client;
  HTTPClient http;
  http.setConnectTimeout(900);
  http.setTimeout(900);
  if (!http.begin(client, host, port, String("/api/device-discovery?nonce=") + nonce) ||
      http.GET() != HTTP_CODE_OK || http.getSize() != 64) return false;

  char received[64];
  if (http.getStream().readBytes(received, sizeof(received)) != sizeof(received)) return false;
  unsigned diff = 0;
  for (size_t i = 0; i < sizeof(received); ++i) diff |= received[i] ^ expected[i];
  return diff == 0;
}

ServerEndpoint discoverSmartDoorServer() {
  static bool mdnsStarted = false;
  if (!mdnsStarted) {
    char hostname[32];
    snprintf(hostname, sizeof(hostname), "smartdoor-esp-%08lx", static_cast<unsigned long>(ESP.getEfuseMac()));
    mdnsStarted = MDNS.begin(hostname);
  }
  if (mdnsStarted) {
    const int count = MDNS.queryService("smartdoor", "tcp");
    for (int i = 0; i < count; ++i) {
      const IPAddress address = MDNS.address(i);
      const uint16_t port = MDNS.port(i);
      if (verifySmartDoorServer(address, port)) {
        Serial.printf("[Discovery] SmartDoor mDNS: %s:%u\n", address.toString().c_str(), port);
        return {static_cast<uint32_t>(address), port};
      }
    }
  }

  IPAddress fallback;
  if (fallback.fromString(SERVER_IP) && verifySmartDoorServer(fallback, SERVER_PORT)) {
    Serial.printf("[Discovery] SmartDoor fallback: %s:%u\n", SERVER_IP, SERVER_PORT);
    return {static_cast<uint32_t>(fallback), SERVER_PORT};
  }
  Serial.println("[Discovery] No verified SmartDoor server. Retrying.");
  return {};
}
