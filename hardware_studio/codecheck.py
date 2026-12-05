"""Conservative checks of direct Arduino pin calls, not a C++ verifier."""
import re



def code_only(code: str) -> str:
    # Match string/character literals together with comments, so URLs and fake
    # declarations inside literals cannot change the static pin observations.
    pattern = r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*.*?\*/'
    return re.sub(pattern, lambda match: "\n" * match[0].count("\n") or " ", code, flags=re.DOTALL)


def inspect_code(code: str, assignments: list[dict], *, framework="arduino", board_id=None) -> dict:
    if framework == "espidf":
        from .idf_codegen import inspect_idf_code
        return inspect_idf_code(code, assignments)
    if framework != "arduino":
        raise ValueError("Unsupported project framework")
    errors = []
    warnings = []
    clean = code_only(code)
    if not re.search(r"\bvoid\s+setup\s*\(", clean) or not re.search(r"\bvoid\s+loop\s*\(", clean):
        errors.append({"code": "incomplete_sketch", "message": "setup()과 loop()가 모두 필요합니다."})
    from .boards import get_board
    board = get_board(board_id)
    constants = dict(board.get("pin_aliases", {}))
    for name, number in re.findall(r"(?:\b(?:const|constexpr)\s+(?:(?:unsigned|signed)\s+)?(?:int|uint8_t|uint16_t|uint32_t|auto)\s+([A-Za-z_]\w*)\s*=\s*(\d+))", clean):
        constants[name] = int(number)
    for name, number in re.findall(r"^\s*#define\s+([A-Za-z_]\w*)\s+(\d+)\b", clean, re.MULTILINE):
        constants[name] = int(number)
    for name, symbol in re.findall(r"\b(?:int|uint8_t|uint16_t|uint32_t|auto)\s+([A-Za-z_]\w*)\s*=\s*(A\d+|LED_BUILTIN)\s*;", clean):
        if symbol in constants: constants[name] = constants[symbol]
    if board["target"] == "avr" and re.search(r"\b(?:ledcAttach|ledcWrite|INPUT_PULLDOWN|analogReadResolution)\b", clean):
        errors.append({"code": "wrong_board_api", "message": "선택한 AVR 보드에서 지원하지 않는 ESP32 API입니다."})
    allowed = {int(item["pin"]) for item in assignments if str(item.get("pin", "")).isdigit()}
    pin_functions = {}
    for item in assignments:
        if str(item.get("pin", "")).isdigit() and item.get("function"):
            pin_functions.setdefault(int(item["pin"]), set()).add(item["function"])
    requirements = {"digitalWrite": {"digital_out", "pwm", "spi_cs"}, "digitalRead": {"digital_in", "digital_out"},
                    "analogRead": {"adc"}, "analogWrite": {"pwm"}, "ledcAttach": {"pwm"}, "ledcWrite": {"pwm"},
                    "attachInterrupt": {"digital_in"}}
    for call, arg, tail in re.findall(r"\b(pinMode|digitalWrite|digitalRead|analogRead|analogWrite|ledcAttach|ledcWrite|attachInterrupt)\s*\(\s*([^,)]+)([^;]*)", clean):
        value = int(arg.strip()) if arg.strip().isdigit() else constants.get(arg.strip())
        if value is not None and value not in allowed:
            errors.append({"code": "unassigned_pin", "message": f"{call}에서 설정에 없는 GPIO {value}를 사용합니다."})
        elif value is None:
            warnings.append({"code": "unresolved_pin", "message": f"{call}의 핀 표현식 '{arg.strip()}'은 정적으로 확인하지 못했습니다."})
        if value in pin_functions:
            required = requirements.get(call)
            if call == "pinMode":
                mode = re.match(r"\s*,\s*(OUTPUT|INPUT_PULLUP|INPUT_PULLDOWN|INPUT)\b", tail)
                if mode:
                    required = {"digital_out", "pwm", "spi_cs"} if mode[1] == "OUTPUT" else {"digital_in", "adc"}
            if required and not required.intersection(pin_functions[value]):
                errors.append({"code": "pin_function_mismatch", "message": f"GPIO {value}의 설정 기능과 {call} 호출이 일치하지 않습니다."})
    if re.search(r"\bdelay\s*\(", clean):
        warnings.append({"code": "blocking_delay", "message": "delay()가 있어 다른 작업의 응답을 지연시킬 수 있습니다."})
    if re.search(r"\b(ledcSetup|ledcAttachPin)\s*\(", clean):
        errors.append({"code": "removed_api", "message": "Arduino-ESP32 3.x에서 제거된 PWM API를 사용했습니다."})
    from .arduino_initialization import inspect_initialization
    errors.extend(inspect_initialization(clean, constants, assignments))
    return {"valid": not errors, "errors": errors, "warnings": warnings,
            "scope": "직접 호출한 일부 Arduino 핀 API만 검사합니다. 라이브러리 내부와 동적 핀 배치는 미확인입니다."}


def inspect_request_constraints(code: str, prompt: str, *, framework="arduino") -> list[dict]:
    """Check only explicit non-blocking requests, not arbitrary natural-language correctness."""
    lower = prompt.lower()
    nonblocking = "비차단" in lower or "nonblocking" in lower or "non-blocking" in lower or "millis" in lower
    nonblocking = nonblocking or bool(re.search(r"delay[^\n]{0,25}(?:쓰지|사용하지|없이|금지)", lower))
    nonblocking = nonblocking or bool(re.search(r"(?:no|without)\s+delay", lower))
    if framework == "espidf":
        if nonblocking and re.search(r"\b(?:esp_rom_delay_us|ets_delay_us)\s*\(", code_only(code)):
            return [{"code": "nonblocking_requirement", "message": "명시한 비차단 요청에 CPU busy-wait 지연을 사용했습니다. FreeRTOS 대기나 타이머를 사용하세요."}]
        return []  # vTaskDelay yields the calling task; it is not a CPU busy wait.
    if nonblocking and re.search(r"\bdelay(?:Microseconds)?\s*\(", code_only(code)):
        return [{"code": "nonblocking_requirement", "message": "요청한 비차단/millis 방식과 달리 delay 호출을 사용했습니다. 주기를 millis 차이로 비교하세요."}]
    from .arduino_behavior import debounce_errors, polarity_errors
    return debounce_errors(code, prompt)+polarity_errors(code,prompt)


def compiler_feedback(stderr: str) -> str:
    """Keep primary diagnostics, not long include stacks or absolute paths."""
    primary, notes = [], []
    for line in stderr.splitlines():
        found = re.search(r"\b(fatal error|error|note):\s*(.*)", line)
        if not found:
            linked=re.search(r"\b(multiple definition of|undefined reference to)\s+(.+?)(?:;|$)",line)
            if linked:
                item='linker: '+linked[0]
                if item not in primary:primary.append(item)
            continue
        item = found[1] + ": " + found[2]
        destination = notes if found[1] == "note" else primary
        if item not in destination:
            destination.append(item)
    hints = []
    for error in primary:
        match = re.search(r"'[^']*\b([A-Za-z_]\w*)' redeclared as different kind of entity", error)
        if match:
            hints.append(f"Rename the conflicting user identifier '{match[1]}' to a unique name and update all its uses.")
    diagnostics = "\n".join((primary[:8] + notes[:2] + hints))
    return diagnostics[:2200] or stderr[:1800]
