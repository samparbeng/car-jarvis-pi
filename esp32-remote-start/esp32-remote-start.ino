// Car Jarvis remote-start bridge (Phase 2).
//
// An ESP32 on home Wi-Fi presses the LOCK button of a spare Mazda key fob
// through a relay or optocoupler, in the sequence the Start-X remote starter
// listens for (by default lock 3 times). Open http://car-start.local on your
// phone and tap Start. Range is the fob's range from where the ESP32 sits.
//
// Wiring (see README.md in this folder): the relay/optocoupler output goes
// across the fob's LOCK button only. Never wire the unlock button. Power the
// fob from the ESP32's 3.3 V instead of its coin cell.
//
// Settings live in secrets.h (copy secrets.example.h; it's git-ignored).
// Board: any ESP32 with the Arduino core (Tools > Board > ESP32 Dev Module).

#include <WiFi.h>
#include <WebServer.h>
#include <ESPmDNS.h>
#include "secrets.h"

#ifndef PRESS_PIN
#define PRESS_PIN 25          // drives the relay / optocoupler on the fob's LOCK button
#endif
#ifndef PRESS_ACTIVE_HIGH
#define PRESS_ACTIVE_HIGH 1
#endif
#ifndef START_PRESSES
#define START_PRESSES 3       // Start-X: lock, lock, lock
#endif
#ifndef PRESS_MS
#define PRESS_MS 350
#endif
#ifndef GAP_MS
#define GAP_MS 450
#endif
#ifndef MIN_SECONDS_BETWEEN_STARTS
#define MIN_SECONDS_BETWEEN_STARTS 60
#endif

WebServer server(80);
unsigned long lastStart = 0;
bool everStarted = false;

void release() { digitalWrite(PRESS_PIN, PRESS_ACTIVE_HIGH ? LOW : HIGH); }
void press() { digitalWrite(PRESS_PIN, PRESS_ACTIVE_HIGH ? HIGH : LOW); }

void pressLock(int times) {
  for (int i = 0; i < times; i++) {
    press();
    delay(PRESS_MS);
    release();
    if (i < times - 1) delay(GAP_MS);
  }
}

bool authorized() {
  // The token can come as ?token=... or an "X-Token" header.
  String t = server.hasArg("token") ? server.arg("token") : server.header("X-Token");
  return t.length() > 0 && t == String(ACCESS_TOKEN);
}

const char PAGE[] PROGMEM = R"HTML(<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Car start</title>
<style>body{font-family:system-ui,sans-serif;background:#0b0f14;color:#eef;display:flex;flex-direction:column;
align-items:center;gap:16px;padding:32px}button{font-size:28px;padding:22px 40px;border-radius:16px;border:0;
background:#2f7cf6;color:#fff;width:100%;max-width:360px}input{font-size:18px;padding:10px;border-radius:10px;
width:100%;max-width:340px}#m{min-height:1.5em}</style></head><body>
<h2>Mazda remote start</h2>
<input id="t" type="password" placeholder="Access token">
<button onclick="go('/start')">Start the car</button>
<button style="background:#394654;font-size:20px" onclick="go('/lock')">Lock (one press)</button>
<div id="m"></div>
<script>
const t=document.getElementById('t');t.value=localStorage.getItem('tok')||'';
async function go(p){localStorage.setItem('tok',t.value);document.getElementById('m').textContent='Sending...';
const r=await fetch(p+'?token='+encodeURIComponent(t.value),{method:'POST'});
document.getElementById('m').textContent=await r.text();}
</script></body></html>)HTML";

void handleStart() {
  if (!authorized()) { server.send(401, "text/plain", "Wrong token."); return; }
  unsigned long now = millis();
  if (everStarted && now - lastStart < MIN_SECONDS_BETWEEN_STARTS * 1000UL) {
    server.send(429, "text/plain", "Already sent a start request in the last minute.");
    return;
  }
  lastStart = now;
  everStarted = true;
  pressLock(START_PRESSES);
  server.send(200, "text/plain", "Start sequence sent. The Pi will message you once the engine is running.");
}

void handleLock() {
  if (!authorized()) { server.send(401, "text/plain", "Wrong token."); return; }
  pressLock(1);
  server.send(200, "text/plain", "Lock pressed.");
}

void setup() {
  pinMode(PRESS_PIN, OUTPUT);
  release();
  Serial.begin(115200);
  WiFi.mode(WIFI_STA);
  WiFi.setHostname("car-start");
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  while (WiFi.status() != WL_CONNECTED) { delay(500); Serial.print("."); }
  Serial.printf("\nconnected: http://%s/\n", WiFi.localIP().toString().c_str());
  MDNS.begin("car-start");
  const char* headers[] = {"X-Token"};
  server.collectHeaders(headers, 1);
  server.on("/", HTTP_GET, []() { server.send_P(200, "text/html", PAGE); });
  server.on("/start", HTTP_POST, handleStart);
  server.on("/lock", HTTP_POST, handleLock);
  server.begin();
}

void loop() {
  server.handleClient();
  if (WiFi.status() != WL_CONNECTED) WiFi.reconnect();
  delay(2);
}
