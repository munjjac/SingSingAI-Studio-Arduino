"""Classic AVR profiles. Pin numbers are Arduino numbers, never MCU pad numbers."""

UNO_BOARD = "arduino-uno-r3"
AVR_BOARDS = {
    UNO_BOARD: ("Arduino Uno R3", "arduino:avr:uno", "328p"),
    "arduino-nano": ("Arduino Nano · ATmega328P", "arduino:avr:nano:cpu=atmega328", "nano"),
    "arduino-nano-old": ("Arduino Nano · Old Bootloader", "arduino:avr:nano:cpu=atmega328old", "nano"),
    "arduino-mega2560": ("Arduino Mega 2560", "arduino:avr:mega:cpu=atmega2560", "mega"),
    "arduino-leonardo": ("Arduino Leonardo", "arduino:avr:leonardo", "32u4"),
    "arduino-micro": ("Arduino Micro", "arduino:avr:micro", "32u4"),
    "sparkfun-promicro-5v": ("Pro Micro · 5V / 16MHz", "SparkFun:avr:promicro:cpu=16MHzatmega32U4", "promicro"),
    "sparkfun-promicro-3v3": ("Pro Micro · 3.3V / 8MHz", "SparkFun:avr:promicro:cpu=8MHzatmega32U4", "promicro"),
}


def avr_board(board_id):
    label, fqbn, family = AVR_BOARDS[board_id]
    if family in ("328p", "nano"):
        numbers = list(range(22 if family == "nano" else 20))
        analog = {f"A{i}": 14 + i for i in range(8 if family == "nano" else 6)}
        pwm, timers = {3: 2, 5: 0, 6: 0, 9: 1, 10: 1, 11: 2}, 3
        buses = {"i2c_sda": [18], "i2c_scl": [19], "spi_mosi": [11], "spi_miso": [12], "spi_sck": [13], "uart_tx": [1], "uart_rx": [0]}
        ram, uart = 2048, 1
    elif family == "mega":
        numbers = list(range(70))
        analog = {f"A{i}": 54 + i for i in range(16)}
        pwm = {2: 3, 3: 3, 4: 0, 5: 3, 6: 4, 7: 4, 8: 4, 9: 2, 10: 2, 11: 1, 12: 1, 13: 0, 44: 5, 45: 5, 46: 5}
        timers, ram, uart = 6, 8192, 4
        buses = {"i2c_sda": [20], "i2c_scl": [21], "spi_mosi": [51], "spi_miso": [50], "spi_sck": [52], "uart_tx": [1, 18, 16, 14], "uart_rx": [0, 19, 17, 15]}
    else:
        numbers = [*range(11), 14, 15, 16, 18, 19, 20, 21] if family == "promicro" else list(range(24))
        analog = {f"A{i}": 18+i for i in range(4 if family == "promicro" else 6)}
        analog.update({f"A{i}": p for i, p in enumerate([4, 6, 8, 9, 10, 12], 6) if p in numbers})
        pwm = {p: t for p, t in {3: 0, 5: 3, 6: 4, 9: 1, 10: 1, 11: 0, 13: 4}.items() if p in numbers}
        timers, ram, uart = 4, 2560, 1
        buses = {"i2c_sda": [2], "i2c_scl": [3], "spi_mosi": [16], "spi_miso": [14], "spi_sck": [15], "uart_tx": [1], "uart_rx": [0]}
    pins = []
    for n in numbers:
        aliases = [a for a, p in analog.items() if p == n]
        caps = ["digital_in", "digital_out", "spi_cs"]
        if n in analog.values(): caps.append("adc")
        if n in pwm: caps.append("pwm")
        caps += [function for function, values in buses.items() if n in values]
        if family == "nano" and n in (20, 21): caps = ["adc"]
        warnings = []
        if n in (0, 1): warnings.append("하드웨어 UART 핀입니다. 시리얼 장치 연결과 충돌하지 않게 사용하세요.")
        if family != "promicro" and n == 13: warnings.append("내장 LED와 공유합니다.")
        pins.append({"number": n, "label": f"D{n}" + (" / " + " / ".join(aliases) if aliases else ""), "aliases": aliases,
                     "capabilities": caps, "reserved": family == "32u4" and n == 17, "warnings": warnings})
    aliases = {**analog, **{f"D{n}": n for n in numbers}}
    if family != "promicro": aliases["LED_BUILTIN"] = 13
    return {"id": board_id, "target": "avr", "architecture": "avr", "label": label, "name": label,
            "fqbn": fqbn, "package": ":".join(fqbn.split(":")[:2]), "flash_mb": 0.25 if family == "mega" else 0.03125,
            "ram_bytes": ram, "pins": pins, "pin_aliases": aliases, "pwm_timers_by_pin": pwm,
            "description": label + " · analogRead 10비트 · analogWrite 8비트. 보드에 인쇄된 D/A 핀 번호를 사용합니다.",
            "resources": {"pwm_channels": len(pwm), "pwm_timers": timers, "pwm_max_resolution": 8,
                          "pwm_clock_hz": None, "i2c_buses": 1, "spi_buses": 1, "uart_buses": uart,
                          "default_pwm_frequency": None, "default_pwm_resolution": 8},
            "assumptions": ["AVR analogWrite의 기본 타이머 주파수를 사용합니다. 임의 주파수 변경·Servo/tone 타이머 충돌은 별도 확인이 필요합니다.",
                            "Pro Micro는 보드 전압과 클록에 맞는 항목을 선택하세요. 일반 D13 LED 대신 외부 LED를 지정하세요." if family == "promicro" else "이 프로필은 클래식 AVR 보드용입니다. Uno R4 / Nano Every는 별도 코어가 필요합니다."],
            "sources": ["https://github.com/arduino/ArduinoCore-avr/tree/master/variants", "https://github.com/sparkfun/Arduino_Boards/tree/main/sparkfun/avr"]}


def arduino_guidance(board_id):
    from .boards import get_board
    board = get_board(board_id)
    initialization = "Every digital LED/relay output MUST have pinMode(pin, OUTPUT) in setup() before digitalWrite. Fix missing initialization in existing code too. A pin change must update setup, loop and the original pin constant together. Serial.print/println needs Serial.begin(baud) in setup. "
    initialization += "Explicitly call pinMode for each digital input in setup before its first digitalRead, including when adding a button to an existing sketch. For an externally driven active-HIGH button use INPUT and treat HIGH (1) as pressed. Use INPUT_PULLUP for a button wired to ground when an internal pull-up is needed. "
    if board.get("target") != "avr":
        return initialization + f"Target: {board['label']}; Arduino-ESP32 3.3.12. PWM: ledcAttach(pin, freq, bits) once, ledcWrite(pin, duty). No ledcSetup/ledcAttachPin. ADC default 12-bit."
    aliases = ", ".join(f"{k}={v}" for k, v in board["pin_aliases"].items() if k.startswith("A"))
    pwm = ",".join(str(p["number"]) for p in board["pins"] if "pwm" in p["capabilities"])
    bus = ", ".join(f"{f}={p['number']}" for p in board["pins"] for f in p["capabilities"] if f in ("i2c_sda", "i2c_scl"))
    return (initialization + f"Target: {board['label']}; classic Arduino AVR C++11, SRAM {board['ram_bytes']} bytes. "
            f"No ESP32/LEDC/FreeRTOS/WiFi APIs; no INPUT_PULLDOWN. PWM: pinMode(pin,OUTPUT), analogWrite(pin,duty), duty 0..255; PWM pins {pwm}. "
            f"analogRead is 0..1023. Pin aliases: {aliases}. Use A-names for analogRead, especially shared ATmega32U4 pins. "
            f"Wire.begin() has NO pin arguments; fixed {bus}. Include <Wire.h> for I2C, <SPI.h> for SPI. "
            "Serial.begin(baud) is host logging; on ATmega32U4 Serial is USB, Serial1 is UART D0/D1. Never block forever waiting for Serial. "
            "Avoid dynamic String/large buffers. Timing uses unsigned long or uint32_t subtraction, never int (16-bit on AVR). "
            "Multiply ADC/scaled values using 32-bit casts before multiplication to prevent overflow. "
            "When timing is requested, an action is due at elapsed >= interval, including equality. For active-LOW buttons, logical pressed means raw==LOW; map that condition to the requested output level.")
