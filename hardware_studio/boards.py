"""Explicit, conservative board facts and deterministic assignment checks.

This is a planning check, not an electrical or real-time certification. It covers
the original DevKitC-1 (v1.0) with a WROOM-1-N8 module, without PSRAM.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from .avr_boards import AVR_BOARDS, UNO_BOARD, avr_board


FUNCTIONS = (
    "digital_in", "digital_out", "adc", "pwm", "i2c_sda", "i2c_scl",
    "spi_mosi", "spi_miso", "spi_sck", "spi_cs", "uart_tx", "uart_rx",
)
SOURCES = [
    "https://documentation.espressif.com/esp32_s3_datasheet_en.pdf",
    "https://docs.espressif.com/projects/esp-idf/en/v4.4.8/esp32s3/hw-reference/esp32s3/user-guide-devkitc-1.html",
    "https://docs.espressif.com/projects/esp-idf/en/v5.3/esp32s3/api-reference/peripherals/ledc.html",
]


ESP32_BOARD = "esp32-devkit-4mb"
S3_BOARD = "esp32-s3-devkitc-1-n8-v1.0"


def board_target(board=None):
    if isinstance(board, dict):
        board = board.get("board")
    if board in AVR_BOARDS: return "avr"
    if isinstance(board, str) and board.startswith("fqbn:"):
        return get_board(board)["target"]
    return "esp32" if board in (ESP32_BOARD, "esp32") else "esp32s3"


def board_catalog(framework="arduino"):
    ids = [*AVR_BOARDS, ESP32_BOARD, S3_BOARD] if framework == "arduino" else [ESP32_BOARD, S3_BOARD]
    rows = [{key: profile[key] for key in ("id", "label", "target", "package", "fqbn")} for profile in map(get_board, ids)]
    if framework == "arduino":
        from .embedded_packages import EmbeddedPackages
        known = {":".join(row["fqbn"].split(":")[:3]) for row in rows}
        for row in EmbeddedPackages().boards():
            if row["fqbn"] not in known:
                rows.append({"id": "fqbn:" + row["fqbn"], "fqbn": row["fqbn"], "label": row["name"], "package": row["package"], "target": row["package"].split(":")[1]})
    return rows


def get_board(board=None) -> dict:
    """Return a fresh JSON-compatible profile; GPIO46 is I/O on S3, not S2."""
    if isinstance(board, dict): board = board.get("board")
    if board in AVR_BOARDS: return avr_board(board)
    if isinstance(board, str) and board.startswith("fqbn:"):
        import re
        from .embedded_packages import EmbeddedPackages
        fqbn = board[5:]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+(?::[A-Za-z0-9_=,.-]+)?", fqbn):
            raise ValueError("Invalid Arduino FQBN")
        vendor, architecture, name = fqbn.split(":")[:3]
        label, target = name, architecture
        try:
            _, values, _ = EmbeddedPackages().board(fqbn)
            label = values["name"]; target = values.get("build.mcu", architecture) if architecture == "esp32" else architecture
        except ValueError: pass  # Portable projects can be opened before their package is installed.
        return {"id": board, "fqbn": fqbn, "package": vendor + ":" + architecture, "label": label, "name": label,
                "target": target, "generic": True, "pins": [], "pin_aliases": {},
                "description": "설치한 패키지의 보드입니다. 핀 자동 검사는 미지원이며 제작사 핀맵을 확인하세요.",
                "resources": {"pwm_channels": 0, "pwm_timers": 0, "i2c_buses": 0, "spi_buses": 0, "uart_buses": 0},
                "assumptions": ["빌드·업로드 설정은 보드 패키지를 따릅니다. 핀·전기적 호환성은 자동 검증하지 않습니다."], "sources": []}
    if board not in (None, ESP32_BOARD, S3_BOARD, "esp32", "esp32s3"):
        raise ValueError("지원하지 않는 보드입니다.")
    if board_target(board) == "esp32":
        return get_esp32_board()
    pins = []
    for number in [*range(22), *range(35, 49)]:
        warnings = []
        if number in (0, 3, 45, 46):
            warnings.append("부팅 설정 핀입니다. 리셋 시 외부 회로의 논리 레벨을 확인하세요.")
        if number in (19, 20):
            warnings.append("기본 USB 연결에 사용하므로 이 프로필에서는 예약되어 있습니다.")
        if number in (35, 36, 37):
            warnings.append("N8(no PSRAM)에서만 허용합니다. Octal PSRAM 모듈은 이 핀을 사용합니다.")
        if number == 38:
            warnings.append("보드 v1.1에서는 내장 RGB LED 핀입니다. 이 프로필은 v1.0 전용입니다.")
        if number in (39, 40, 41, 42):
            warnings.append("외부 JTAG 디버깅을 사용하면 핀 충돌 여부를 확인하세요.")
        if number in (43, 44):
            warnings.append("UART0/USB-UART 연결과 공유합니다. 업로드·시리얼 로그와 충돌할 수 있습니다.")
        if number == 48:
            warnings.append("v1.0 내장 주소 지정 RGB LED에 연결되어 있어 외부 배선용으로 예약합니다.")
        capabilities = [f for f in FUNCTIONS if f != "adc"]
        if 1 <= number <= 20:
            capabilities.insert(2, "adc")
        pins.append({"number": number, "label": f"GPIO{number}",
                     "capabilities": capabilities, "reserved": number in (19, 20, 48),
                     "warnings": warnings})
    return {
        "id": S3_BOARD, "target": "esp32s3", "label": "ESP32-S3", "flash_mb": 8,
        "package": "esp32:esp32", "fqbn": "esp32:esp32:esp32s3:FlashSize=8M,PartitionScheme=default_8MB,PSRAM=disabled,CPUFreq=240",
        "name": "ESP32-S3-DevKitC-1 v1.0 · N8 · no PSRAM",
        "description": "잠정 참조 보드: 3.3V GPIO, WROOM-1-N8 8MB Flash, PSRAM 없음. 실제 보드 표기를 확인하세요.",
        "pins": pins,
        "resources": {"pwm_channels": 8, "pwm_timers": 4, "pwm_max_resolution": 14,
                      "pwm_clock_hz": 80_000_000, "i2c_buses": 2, "spi_buses": 2,
                      "uart_buses": 3, "default_pwm_frequency": 5000,
                      "default_pwm_resolution": 8},
        "assumptions": ["보드 v1.0 / WROOM-1-N8 / no PSRAM을 사용자가 확인해야 합니다.",
                        "USB GPIO19/20 및 RGB GPIO48은 예약합니다.",
                        "GPIO46은 ESP32-S3 공식 데이터시트에서 I/O/T입니다.",
                        "핀·LEDC·I2C 기본 충돌만 검사하며 배선, 전압, 실행 타이밍과 라이브러리 내부 자원은 검증하지 않습니다."],
        "sources": SOURCES.copy(),
    }


def get_esp32_board():
    pins = []
    adc = {0, 2, 4, 12, 13, 14, 15, 25, 26, 27, 32, 33, 34, 35, 36, 39}
    for number in [*range(20), 21, 22, 23, 25, 26, 27, 32, 33, 34, 35, 36, 39]:
        capabilities = ["digital_in"] if number >= 34 else [f for f in FUNCTIONS if f != "adc"]
        if number in adc: capabilities.append("adc")
        warnings = []
        if number in (0, 2, 5, 12, 15): warnings.append("부팅 설정 핀입니다. 리셋 시 외부 회로의 논리 레벨을 확인하세요.")
        if 6 <= number <= 11: warnings.append("내장 Flash 통신에 사용하는 예약 핀입니다.")
        if number in (16, 17): warnings.append("PSRAM이 없는 모듈에서만 외부 GPIO로 사용하세요. PSRAM 모듈은 이 핀을 사용할 수 있습니다.")
        if number in (1, 3): warnings.append("업로드·시리얼 로그에 사용하는 UART0와 공유합니다.")
        if number >= 34: warnings.append("입력 전용 핀입니다. 내부 풀업·풀다운이 없어 필요하면 외부 저항을 사용하세요.")
        pins.append({"number": number, "label": f"GPIO{number}", "capabilities": capabilities,
                     "reserved": 6 <= number <= 11, "warnings": warnings})
    return {"id": ESP32_BOARD, "target": "esp32", "label": "ESP32", "flash_mb": 4,
            "package": "esp32:esp32", "fqbn": "esp32:esp32:esp32:FlashSize=4M,PartitionScheme=default,PSRAM=disabled,CPUFreq=240",
            "name": "ESP32 · 4MB · PSRAM 사용 안 함", "description": "ESP32 WROOM 계열 참조 핀. 실제 보드의 노출 핀과 모듈 표기를 확인하세요.",
            "pins": pins, "resources": {"pwm_channels": 8, "pwm_timers": 4, "pwm_max_resolution": 14,
                "pwm_clock_hz": 80_000_000, "i2c_buses": 2, "spi_buses": 2, "uart_buses": 3,
                "default_pwm_frequency": 5000, "default_pwm_resolution": 8},
            "assumptions": ["최소 4MB Flash, PSRAM 비활성 설정입니다. 칩 감지는 보드 배선/PSRAM 유무를 보장하지 않습니다.",
                "GPIO6~11은 Flash 예약, GPIO34~39는 입력 전용입니다. GPIO20·24·28~31은 없습니다.",
                "WROOM 참조 핀을 사용하며 모듈에서 노출되지 않은 GPIO37/38은 제외합니다.",
                "PWM은 공통 코드 호환을 위해 low-speed 8채널·4타이머·최대 14비트로 제한합니다."],
            "sources": ["https://docs.espressif.com/projects/esp-idf/en/v5.5.4/esp32/api-reference/peripherals/gpio.html",
                        "https://docs.espressif.com/projects/esp-idf/en/v5.5.4/esp32/api-reference/peripherals/ledc.html"]}


def _integer(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip(), 16 if value.strip().lower().startswith("0x") else 10)
        except ValueError:
            pass
    return None


def _bus(value) -> str:
    return str(value if value not in (None, "") else "0").strip()


def validate_assignments(assignments: list[dict], board_id=None) -> dict:
    """Validate user pin rows; bus labels are logical names, not driver indices.

    I2C rows may share a signal pin on the same bus. SDA/SCL rows describing one
    addressed device should share a name (or optional device_id); different
    devices on the same bus cannot claim the same address.
    """
    board = get_board(board_id)
    if board.get("generic"):
        # Never apply ESP32-S3 pin or resource claims to an unknown third-party board.
        return {"valid": not assignments, "errors": [{"code": "pinmap_unavailable", "message": "추가 보드의 자동 핀 검사는 준비되지 않았습니다. 연결 표를 비우고 제작사 핀맵에 맞춰 코드를 작성하세요."}] if assignments else [],
                "warnings": [{"code": "pinmap_unavailable", "message": board["description"]}], "resources": {}}
    pins = {p["number"]: p for p in board["pins"]}
    errors, warnings = [], []
    caps = board["resources"]
    avr = board["target"] == "avr"
    resources = {"pwm_channels_used": 0, "pwm_channels_total": caps["pwm_channels"],
                 "pwm_timers_used": 0, "pwm_timers_total": caps["pwm_timers"],
                 "pwm_groups": [], "i2c_buses_used": 0, "i2c_buses_total": caps["i2c_buses"],
                 "spi_buses_used": 0, "spi_buses_total": caps["spi_buses"],
                 "uart_buses_used": 0, "uart_buses_total": caps["uart_buses"]}

    def report(collection, code, message, assignment=None):
        collection.append({"code": code, "message": message, "assignment": assignment})

    if not isinstance(assignments, list):
        report(errors, "invalid_assignments", "핀 할당은 배열이어야 합니다.")
        return {"valid": False, "errors": errors, "warnings": warnings, "resources": resources}
    if len(assignments) > 256:
        report(errors, "too_many_assignments", "핀 할당은 최대 256개입니다.")
        return {"valid": False, "errors": errors, "warnings": warnings, "resources": resources}
    used_pins, ids = {}, set()
    pwm_groups = defaultdict(list)
    buses = {kind: defaultdict(list) for kind in ("i2c", "spi", "uart")}
    for index, row in enumerate(assignments):
        if not isinstance(row, dict):
            report(errors, "invalid_assignment", "각 핀 할당은 객체여야 합니다.", index)
            continue
        ref = row.get("id", index)
        if not isinstance(ref, (str, int)) or isinstance(ref, bool):
            report(errors, "invalid_id", "할당 ID는 문자열 또는 정수여야 합니다.", index)
            ref = index
        identity = str(ref)
        if identity in ids:
            report(errors, "duplicate_id", f"할당 ID {identity}가 중복됩니다.", ref)
        ids.add(identity)
        number, function = _integer(row.get("pin")), row.get("function")
        if not isinstance(function, str) or function not in FUNCTIONS:
            report(errors, "unknown_function", "지원하지 않는 핀 기능입니다.", ref)
            continue
        if number not in pins:
            report(errors, "unknown_pin", "이 보드 프로필에 없는 GPIO입니다.", ref)
            continue
        pin = pins[number]
        if function not in pin["capabilities"]:
            report(errors, "unsupported_function", f"GPIO{number}는 {function} 기능을 지원하지 않습니다.", ref)
        if row.get("device") == "dht11" and not {"digital_in", "digital_out"}.issubset(pin["capabilities"]):
            report(errors, "unsupported_function", f"DHT11 통신에는 입력과 출력이 모두 가능한 핀이 필요합니다. GPIO {number}의 연결을 확인해 주세요.", ref)
        if pin["reserved"]:
            report(errors, "reserved_pin", f"GPIO{number}는 보드 내부 연결에 사용하는 예약 핀입니다.", ref)
        for message in pin["warnings"]:
            report(warnings, "pin_caution", f"GPIO{number}: {message}", ref)
        bus_value = row.get("bus")
        if bus_value is not None and (not isinstance(bus_value, (str, int)) or isinstance(bus_value, bool)):
            report(errors, "invalid_bus", "버스 이름은 문자열 또는 정수여야 합니다.", ref)
            bus_value = None
        bus = _bus(bus_value)
        previous = used_pins.get(number)
        shareable = function in ("i2c_sda", "i2c_scl", "spi_mosi", "spi_miso", "spi_sck")
        if previous is not None and not (shareable and previous == (function, bus)):
            report(errors, "duplicate_pin", f"GPIO{number}에 서로 다른 기능 또는 장치가 중복 할당되었습니다.", ref)
        used_pins.setdefault(number, (function, bus))
        if function == "pwm":
            resources["pwm_channels_used"] += 1
            if avr:
                if row.get("frequency") not in (None, "", "default"):
                    report(errors, "avr_pwm_frequency", "AVR PWM은 기본 주파수를 사용합니다. 주파수 설정을 비워 주세요.", ref)
                if _integer(row.get("resolution", 8)) != 8:
                    report(errors, "avr_pwm_resolution", "AVR analogWrite 해상도는 8비트입니다.", ref)
                continue
            frequency = row.get("frequency", 5000)
            resolution = _integer(row.get("resolution", 8))
            try:
                frequency = float(frequency) if not isinstance(frequency, bool) else math.nan
            except (TypeError, ValueError, OverflowError):
                frequency = math.nan
            if not math.isfinite(frequency) or frequency <= 0:
                report(errors, "invalid_pwm_frequency", "PWM 주파수는 양의 유한한 숫자여야 합니다.", ref)
            elif resolution is None or not 1 <= resolution <= 14:
                report(errors, "invalid_pwm_resolution", "현재 보드 프로필의 LEDC 해상도는 1~14비트 범위로 지정하세요.", ref)
            else:
                pwm_groups[(frequency, resolution)].append(ref)
                if frequency * 2 ** resolution > 80_000_000:
                    report(errors, "pwm_clock_limit", "PWM 주파수×2^해상도가 80MHz 클록 한도를 넘습니다.", ref)
        for kind in buses:
            if function.startswith(kind + "_"):
                buses[kind][bus].append((row, ref, number))
    resources["pwm_timers_used"] = len(pwm_groups)
    resources["pwm_groups"] = [{"frequency": f, "resolution": r, "assignments": members}
                               for (f, r), members in sorted(pwm_groups.items())]
    if avr:
        resources["pwm_timers_used"] = len({board["pwm_timers_by_pin"].get(_integer(row.get("pin"))) for row in assignments if row.get("function") == "pwm"} - {None})
    if resources["pwm_channels_used"] > caps["pwm_channels"]:
        report(errors, "pwm_channels_exhausted", "LEDC PWM 채널은 최대 8개입니다.")
    if len(pwm_groups) > caps["pwm_timers"]:
        report(errors, "pwm_timers_exhausted", "서로 다른 PWM 주파수·해상도 조합은 최대 4개 타이머를 사용합니다.")
    if pwm_groups:
        report(warnings, "pwm_estimate", "PWM 자원 검사는 80MHz 공통 클록 가정입니다. 드라이버의 실제 타이머 배치와 주파수 설정 성공을 확인하세요.")
    for kind, mapping in buses.items():
        resources[f"{kind}_buses_used"] = len(mapping)
        if len(mapping) > resources[f"{kind}_buses_total"]:
            report(errors, f"{kind}_buses_exhausted", f"{kind.upper()} 하드웨어 버스 수를 초과했습니다.")
        for bus, members in mapping.items():
            signals = defaultdict(set)
            for row, ref, number in members:
                signals[row["function"]].add(number)
            for signal, numbers in signals.items():
                if len(numbers) > 1 and signal != "spi_cs":
                    report(errors, "bus_pin_mismatch", f"{kind.upper()} 버스 {bus}의 {signal} 핀이 일치하지 않습니다.")
            if kind == "i2c":
                if not signals["i2c_sda"] or not signals["i2c_scl"]:
                    report(errors, "i2c_pair_missing", f"I2C 버스 {bus}에는 SDA와 SCL을 함께 지정해야 합니다.")
                addresses = {}
                frequencies = set()
                for row, ref, _ in members:
                    if row.get("frequency") not in (None, ""):
                        freq = _integer(row["frequency"])
                        if freq is None or freq <= 0 or freq > 1_000_000:
                            report(errors, "invalid_i2c_frequency", "I2C 주파수는 1~1,000,000Hz 정수로 지정하세요.", ref)
                        else:
                            frequencies.add(freq)
                    if row.get("address") not in (None, ""):
                        address = _integer(row["address"])
                        if address is None or not 0x08 <= address <= 0x77:
                            report(errors, "invalid_i2c_address", "일반 7비트 I2C 주소는 0x08~0x77 범위로 지정하세요.", ref)
                            continue
                        device = str(row.get("device_id") or row.get("name") or ref)
                        previous_device = addresses.setdefault(address, device)
                        if previous_device != device:
                            report(errors, "i2c_address_conflict", f"I2C 버스 {bus}에서 주소 0x{address:02X}를 서로 다른 장치가 사용합니다.", ref)
                if len(frequencies) > 1:
                    report(errors, "i2c_frequency_mismatch", f"I2C 버스 {bus}의 주파수 지정이 일치하지 않습니다.")
    return {"valid": not errors, "errors": errors, "warnings": warnings, "resources": resources}


def assignment_to_context(assignments: list[dict], board_id=None) -> str:
    """Compact, explicit pin facts for local model prompts, with no hidden rewiring."""
    checked = validate_assignments(assignments, board_id)
    payload = {"board": get_board(board_id)["id"], "assignments": assignments,
               "validation": checked, "instruction": "지정한 핀을 임의로 변경하지 마세요. 오류가 있으면 생성 전에 해결해야 합니다."}
    return json.dumps(payload, ensure_ascii=False, indent=2)
