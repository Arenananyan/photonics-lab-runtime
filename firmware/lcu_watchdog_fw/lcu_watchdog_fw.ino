// IPS LCU firmware + communication-loss watchdog. Keep the original sketch as a backup.
// Heartbeat is 'W' (original: '1') so the PC can tell this firmware is installed.
const int ledPin = 5;               // laser PWM pin
const byte MIN_PWM = 25;            // vendor slider minimum
const byte MAX_PWM = 25;            // hard cap; raise only after supervisor review
const unsigned long TIMEOUT_MS = 500;

unsigned long lastByte = 0;

void setup() {
  pinMode(ledPin, OUTPUT);
  analogWrite(ledPin, 0);
  Serial.begin(9600);
}

void loop() {
  while (Serial.available()) {      // use the newest byte
    byte v = Serial.read();
    if (v < MIN_PWM) v = 0;
    if (v > MAX_PWM) v = MAX_PWM;
    analogWrite(ledPin, v);
    lastByte = millis();
  }
  if (millis() - lastByte > TIMEOUT_MS) analogWrite(ledPin, 0);
  Serial.print('W');
}
