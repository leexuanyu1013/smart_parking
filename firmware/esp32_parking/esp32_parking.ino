// ESP32: Wi-Fi bridge between the Nios II (UART) and the laptop dashboard (HTTP)
#include <WiFi.h>
#include <HTTPClient.h>

#include <mbedtls/md.h>
#include <esp_system.h>
#include "parking_secrets.h"  // local only, see README

const int RX_PIN = 16;   // from DE1 header pin 2 (GPIO_0[1])
const int TX_PIN = 17;   // to   DE1 header pin 1 (GPIO_0[0])

String rxLine;
String latest;           // newest P: packet not yet uploaded

void readNios() {
  while (Serial2.available()) {
    char c = Serial2.read();
    if (c == '\n') {
      if (rxLine.startsWith("P:")) latest = rxLine;
      rxLine = "";
    } else if (rxLine.length() < 40) {
      rxLine += c;
    } else {
      rxLine = "";
    }
  }
}

String signMessage(const String &message) {
  unsigned char out[32];
  auto md = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
  if (!md || mbedtls_md_hmac(md, (const unsigned char*)ESP_KEY, strlen(ESP_KEY),
                             (const unsigned char*)message.c_str(), message.length(), out)) return "";
  char hex[65];
  for (size_t i = 0; i < 32; ++i) snprintf(hex + i*2, 3, "%02x", out[i]);
  return String(hex);
}

void upload(const String &packet) {
  const uint32_t start = millis();
  HTTPClient http;
  http.setConnectTimeout(750);
  http.setTimeout(750);
  if (!http.begin(SERVER_URL)) return;
  int code = http.GET();
  String nonce;
  if (code == 200) nonce = http.getString();
  http.end();
  if (nonce.length() != 32) {
    Serial.printf("Check ESP listener, address and hotspot (%d)\n", code);
    return;
  }
  char client[33];
  for (int i=0; i<4; i++) snprintf(client+i*8, 9, "%08x", (unsigned)esp_random());
  String prefix = nonce + ":" + client + ":";
  String mac = signMessage("request:" + prefix + packet);
  if (mac.length() != 64 || millis()-start > 700 || !http.begin(SERVER_URL)) return;
  const char *headers[] = {"X-Signature"};
  http.collectHeaders(headers, 1);
  http.addHeader("Content-Type", "text/plain");
  http.addHeader("X-Nonce", nonce);
  http.addHeader("X-Client", client);
  http.addHeader("X-Signature", mac);
  code = http.POST(packet);
  if (code == 200) {
    String reply = http.getString();
    String expected = signMessage("reply:" + prefix + reply);
    if (expected.length() == 64 && expected == http.header("X-Signature")
        && millis()-start < 1000 && !Serial2.available()
        && (reply == "C:IN_OK" || reply == "PAY:OK" || reply == "C:IN_OK\nPAY:OK")) {
      Serial2.print(reply + "\n");
      Serial.println("To Nios: " + reply);
    }
  } else {
    Serial.printf("Upload failed: %d\n", code);
  }
  http.end();
}

void setup() {
  Serial.begin(115200);
  Serial2.begin(115200, SERIAL_8N1, RX_PIN, TX_PIN);
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }
  Serial.printf("\nConnected, ESP32 IP %s\n", WiFi.localIP().toString().c_str());
}

void loop() {
  readNios();
  if (WiFi.status() != WL_CONNECTED) {
    latest = "";
    delay(10);
    return;
  }
  if (latest.length() && WiFi.status() == WL_CONNECTED) {
    String packet = latest;
    latest = "";
    upload(packet);
    // Discard buffered readings after a slow network transaction.
    while (Serial2.available()) Serial2.read();
    rxLine = "";
  }
}
