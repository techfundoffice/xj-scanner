// TRX CAN bridge: USB serial <-> MCP2515, for a 2023 Ram 1500 on ISO 15765-4.
//
// The PC (pc/trx_obd.py) speaks ISO-TP. This sketch only moves 11-bit CAN frames.
// It accepts 0x7E8..0x7EF, the OBD response range (engine and other ECUs),
// so the powertrain bus does not flood the serial port.
//
// Bit timing for 500 kbit/s is the 8 MHz and 16 MHz tables from Cory Fowler's
// MCP_CAN library (LGPL). The common blue module is 8 MHz. Send "CLOCK 16" if
// the crystal on the board says 16.000.
//
// Wiring (Nano, 5 V USB, MCP2515 module):
//   D13 SCK, D12 MISO, D11 MOSI, D10 CS. INT is unused; the sketch polls.
//   Module VCC to Nano 5V, grounds together.
//   Module CANH to OBD pin 6, CANL to OBD pin 14, module GND to OBD pin 5.
//   Do NOT connect OBD pin 16 (12 V) to the module. Power comes from USB.
//   Open the module's 120 ohm jumper. The truck already terminates the bus.
//
// USB 115200. On reset: "TRXCAN 1.0 OK 8MHz" or "TRXCAN 1.0 FAIL".
//   CLOCK 8|16          switch crystal and re-init
//   C 7E0 <16 hex chars> send an 8-byte standard frame
//   R 7E8 <16 hex chars> a received frame, one per line

#include <SPI.h>

const uint8_t CS_PIN = 10;

// OBD response range: engine controller 0x7E8, other ECUs 0x7E9..0x7EF.
const uint16_t OBD_RESP_MIN = 0x7E8;
const uint16_t OBD_RESP_MAX = 0x7EF;

// CNF3, CNF2, CNF1. 500 kbit/s, sample point about 75%.
// Bit 7 of CNF3 is the SOF (start-of-frame) signal pin; keep it 0 (disabled).
const uint8_t CNF_8MHZ[3]  = {0x01, 0xD1, 0x00};
const uint8_t CNF_16MHZ[3] = {0x03, 0xE5, 0x40};

char line[48];
uint8_t llen = 0;

void mcpStart() {
  digitalWrite(CS_PIN, LOW);
}

void mcpEnd() {
  digitalWrite(CS_PIN, HIGH);
}

uint8_t mcpRead(uint8_t reg) {
  mcpStart();
  SPI.transfer(0x03);
  SPI.transfer(reg);
  uint8_t v = SPI.transfer(0x00);
  mcpEnd();
  return v;
}

void mcpWrite(uint8_t reg, uint8_t val) {
  mcpStart();
  SPI.transfer(0x02);
  SPI.transfer(reg);
  SPI.transfer(val);
  mcpEnd();
}

bool setMode(uint8_t mode) {
  mcpWrite(0x0F, mode);  // CANCTRL
  for (uint8_t i = 0; i < 25; i++) {
    if ((mcpRead(0x0E) & 0xE0) == mode) return true;
    delay(1);
  }
  return false;
}

void writeStdId(uint8_t reg, uint16_t id) {
  mcpWrite(reg, id >> 3);
  mcpWrite(reg + 1, (id & 0x07) << 5);
  mcpWrite(reg + 2, 0);
  mcpWrite(reg + 3, 0);
}

bool beginCan(uint8_t mhz) {
  const uint8_t *cnf = mhz == 16 ? CNF_16MHZ : CNF_8MHZ;
  mcpStart();
  SPI.transfer(0xC0);  // reset
  mcpEnd();
  delay(10);
  if (!setMode(0x80)) return false;  // config mode
  mcpWrite(0x28, cnf[0]);  // CNF3 — bit 7 (SOF) is 0
  mcpWrite(0x29, cnf[1]);  // CNF2
  mcpWrite(0x2A, cnf[2]);  // CNF1
  // Mask: 0x7F8 matches 0x7E8..0x7EF (11-bit IDs, low 3 bits ignored).
  // Program all six RXFn filters with 0x7E8 so the hardware pre-filters the
  // OBD response range on both RX buffers.
  writeStdId(0x20, 0x7F8);  // RXM0
  writeStdId(0x24, 0x7F8);  // RXM1
  writeStdId(0x00, 0x7E8);  // RXF0 (RXB0)
  writeStdId(0x04, 0x7E8);  // RXF1 (RXB0)
  writeStdId(0x08, 0x7E8);  // RXF2 (RXB1)
  writeStdId(0x10, 0x7E8);  // RXF3 (RXB1)
  writeStdId(0x14, 0x7E8);  // RXF4 (RXB1)
  writeStdId(0x18, 0x7E8);  // RXF5 (RXB1)
  mcpWrite(0x60, 0x04);  // RXB0CTRL: filters on, rollover to RXB1
  mcpWrite(0x70, 0x00);  // RXB1CTRL: filters on
  mcpWrite(0x2B, 0x00);  // no interrupts; the loop polls
  mcpWrite(0x2C, 0x00);  // clear CANINTF
  return setMode(0x00);  // normal mode
}

uint8_t hexNibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return 0xFF;
}

void printHexByte(uint8_t b) {
  if (b < 16) Serial.print('0');
  Serial.print(b, HEX);
}

void emitFrame(uint16_t id, const uint8_t *data) {
  Serial.print(F("R "));
  Serial.print(id, HEX);
  Serial.print(' ');
  for (uint8_t i = 0; i < 8; i++) printHexByte(data[i]);
  Serial.print('\n');
}

void drainCan() {
  uint8_t status = 0;
  mcpStart();
  SPI.transfer(0xA0);  // READ STATUS
  status = SPI.transfer(0x00);
  mcpEnd();
  if (status & 0x01) readBuffer(0x90);
  if (status & 0x02) readBuffer(0x94);
}

void readBuffer(uint8_t inst) {
  uint8_t buf[13];
  mcpStart();
  SPI.transfer(inst);  // also clears the matching RX flag
  for (uint8_t i = 0; i < 13; i++) buf[i] = SPI.transfer(0x00);
  mcpEnd();
  uint16_t id = ((uint16_t)buf[0] << 3) | (buf[1] >> 5);
  // Software filter: drop extended-ID frames and anything outside the OBD
  // response range 0x7E8..0x7EF (the hardware mask passes that range).
  if (buf[1] & 0x08) return;  // extended ID, not OBD
  if (id < OBD_RESP_MIN || id > OBD_RESP_MAX) return;  // unexpected ID
  uint8_t data[8];
  uint8_t dlc = buf[4] & 0x0F;
  for (uint8_t i = 0; i < 8; i++) data[i] = i < dlc ? buf[5 + i] : 0;
  emitFrame(id, data);
}

// Returns false and prints an error line if TXB0 is still transmitting.
bool sendFrame(uint16_t id, const uint8_t data[8]) {
  if (mcpRead(0x30) & 0x08) {
    Serial.println(F("ERR tx busy"));
    return false;
  }
  uint8_t buf[13];
  buf[0] = id >> 3;
  buf[1] = (id & 0x07) << 5;
  buf[2] = 0;
  buf[3] = 0;
  buf[4] = 8;
  for (uint8_t i = 0; i < 8; i++) buf[5 + i] = data[i];
  mcpStart();
  SPI.transfer(0x40);  // LOAD TXB0
  for (uint8_t i = 0; i < 13; i++) SPI.transfer(buf[i]);
  mcpEnd();
  mcpStart();
  SPI.transfer(0x81);  // RTS TXB0
  mcpEnd();
  return true;
}

void handleLine() {
  line[llen] = 0;
  if (strncmp(line, "CLOCK ", 6) == 0) {
    uint8_t mhz = (uint8_t)atoi(line + 6);
    if ((mhz == 8 || mhz == 16) && beginCan(mhz)) {
      Serial.print(F("OK "));
      Serial.print(mhz);
      Serial.println(F("MHz"));
    } else {
      Serial.println(F("ERR clock"));
    }
    return;
  }
  // "C 7E0 " then 16 hex digits.
  if (llen >= 8 && line[0] == 'C' && line[1] == ' ') {
    uint16_t id = 0;
    uint8_t i = 2;
    while (line[i] && line[i] != ' ') {
      uint8_t n = hexNibble(line[i++]);
      if (n == 0xFF) return;
      id = (id << 4) | n;
    }
    if (line[i] != ' ') return;
    i++;
    uint8_t data[8];
    for (uint8_t b = 0; b < 8; b++) data[b] = 0;
    for (uint8_t b = 0; b < 8 && line[i] && line[i + 1]; b++) {
      uint8_t hi = hexNibble(line[i]);
      uint8_t lo = hexNibble(line[i + 1]);
      if (hi == 0xFF || lo == 0xFF) return;
      data[b] = (hi << 4) | lo;
      i += 2;
    }
    if (!sendFrame(id, data)) {
      // Error already printed by sendFrame.
    }
  }
}

void setup() {
  pinMode(CS_PIN, OUTPUT);
  digitalWrite(CS_PIN, HIGH);
  Serial.begin(115200);
  SPI.begin();
  bool ok = beginCan(8);
  Serial.print(F("TRXCAN 1.0 "));
  Serial.println(ok ? F("OK 8MHz") : F("FAIL"));
}

void loop() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (llen) handleLine();
      llen = 0;
    } else if (llen < sizeof(line) - 1) {
      line[llen++] = c;
    }
  }
  drainCan();
}
