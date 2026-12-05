"""Conservative, executable checks for explicit device GPIO requests.

This is not a general natural-language verifier. Ambiguous pin changes fail
before editing; comments and unused constants cannot satisfy GPIO requirements.
"""
from copy import deepcopy
import re
from tree_sitter import Language, Parser
import tree_sitter_c
import tree_sitter_cpp

from .boards import get_board, validate_assignments
from .codecheck import code_only


_DEVICES = ((r"(?<![A-Za-z0-9_])LED(?![A-Za-z0-9_])|발광", "led", "LED", "digital_out"),
            (r"가변저항|potentiometer|\bpot\b", "potentiometer", "가변저항", "adc"),
            (r"네오픽셀|neopixel|WS2812", "neopixel", "네오픽셀", "digital_out"),
            (r"버튼|\bbutton\b|\bswitch\b|스위치", "button", "버튼", "digital_in"),
            (r"부저|buzzer", "buzzer", "부저", "digital_out"),
            (r"릴레이|relay", "relay", "릴레이", "digital_out"))
_ARDUINO_DEVICES = _DEVICES + ((r"(?<![a-zA-Z0-9_])DHT[ -]?11(?![a-zA-Z0-9_])", "dht11", "DHT11", "digital_in"),)
# Only wiring phrases may bind a pin to a device. Causal/action phrases such
# as "버튼으로 LED를 제어" must not remap every device mentioned in the request.
_PIN_LINK = re.compile(r"(?:\s|[-:=()]|에|의|은|는|을|를|이|가|으로|로|입력|출력|핀|"
                       r"연결된|연결한|연결할|연결|사용하는|사용할|달린|붙인|"
                       r"\b(?:on|at|to|for|the|a|an|connected|using|input|output)\b)*", re.I)


def _named_device(pattern, text):
    # Korean postpositions attach to names ("상태 LED를", "시작버튼은").
    return re.finditer(r"(?<!\w)" + re.escape(pattern) +
                       r"(?=$|[^\w]|(?:을|를|은|는|이|가|에|의|으로|로)(?:\s|$))", text, re.I)


def _pin_subject(prompt, mentions, rows, device_types, *, fallback=True):
    """Use a directly connected device phrase, never a nearby action's object.

    If no wiring phrase is recognizable, retain the conservative single-device
    fallback. Multiple device kinds then remain ambiguous instead of selecting
    whichever one happens to already exist in project metadata.
    """
    devices = [match for pattern, *_ in device_types for match in re.finditer(pattern, prompt, re.I)]
    for row in rows:
        for key in ("id", "name"):
            if row.get(key): devices.extend(_named_device(str(row[key]), prompt))
    linked = []
    for pin in mentions:
        candidates = []
        for device in devices:
            if device.end() <= pin.start():
                gap = prompt[device.end():pin.start()]
            elif pin.end() <= device.start():
                gap = prompt[pin.end():device.start()]
            else:
                continue
            if len(gap) <= 40 and _PIN_LINK.fullmatch(gap): candidates.append(device)
        # "GPIO15 LED와 버튼" does not identify a single wiring target.
        for device in list(candidates):
            for other in devices:
                if device.end() <= other.start(): gap = prompt[device.end():other.start()]
                elif other.end() <= device.start(): gap = prompt[other.end():device.start()]
                else: continue
                if re.fullmatch(r"\s*(?:와|과|및|또는|or|and|/|,|&)\s*|\s+", gap, re.I):
                    candidates.append(other)
        # Prefer a full existing name over the generic word inside that name.
        candidates = [item for item in candidates if not any(
            other.start() <= item.start() and item.end() <= other.end() and
            (other.start(), other.end()) != (item.start(), item.end()) for other in candidates)]
        linked.extend(item.group() for item in candidates)
    return " / ".join(dict.fromkeys(linked)) if linked else prompt if fallback else None


def prepare_request(prompt, assignments, *, framework="espidf", source="", board_id=None):
    board = get_board(board_id) if framework == 'arduino' else None
    if board and board['target'] == 'avr':
        from .arduino_wiring import parse_wiring
        from .arduino_expectations import derive_expectations
        wiring = parse_wiring(prompt, assignments, board)
        if wiring is not None:
            rows, pins, changes = wiring
            contract = {'framework':framework, 'board':board['id'], 'pins':pins,
                        'assignment_changes':changes, 'interval_ms':None,
                        'scope':'보드 핀 기능과 요청에 명시한 입출력을 검사합니다.'}
        else:
            rows, contract = _prepare_request(prompt, assignments, framework=framework, source=source, board_id=board_id)
        contract['behavior'] = derive_expectations(prompt, rows, contract['pins'])
        return rows, contract
    return _prepare_request(prompt, assignments, framework=framework, source=source, board_id=board_id)


def _prepare_request(prompt, assignments, *, framework, source, board_id):
    rows = deepcopy(assignments)
    contract = {"pins": [], "interval_ms": None, "assignment_changes": [], "framework": framework,
                "scope": "명시한 장치 GPIO 직접 호출·NeoPixel 설정과 단순 LED 대기 간격 검사. 임의 기능·실물 동작 검증은 아님."}
    if framework not in ("espidf", "arduino"):
        return rows, contract
    board = get_board(board_id)
    contract["board"] = board["id"]
    if framework == "arduino" and board["target"] == "avr":
        def expand_pin(match):
            symbol = match[0].upper()
            number = board["pin_aliases"].get(symbol)
            if number is None: raise ValueError(f"{board['label']}에 {symbol} 핀이 없습니다.")
            return f"GPIO{number}"
        prompt = re.sub(r"\b[AD]\d+(?![A-Za-z0-9_])", expand_pin, prompt, flags=re.I)
    # Accept the common shorthand "4번은 네오픽셀" only beside a recognized
    # device. Other numbers (counts, timings, revision IDs) are never GPIOs.
    device_types = _ARDUINO_DEVICES if framework == "arduino" else _DEVICES
    names = "|".join(pattern for pattern, *_ in device_types)
    prompt = re.sub(r"(?<!\d)(\d+)\s*번(?=\s*(?:은|는|에\s*연결[된한])?\s*(?:" + names + r"))", r"\1번핀", prompt, flags=re.I)
    mentions = list(re.finditer(r"\bGPIO(?:_NUM_)?\s*(\d+)(?![\dA-Za-z_])|(?<!\d)(\d+)\s*번\s*핀|\bpin\s*(\d+)(?![\dA-Za-z_])", prompt, re.I))
    pins = {int(next(value for value in match.groups() if value is not None)) for match in mentions}
    # A directional move names the old and new pin of ONE existing device,
    # not two separate wiring clauses (e.g. "3번핀에서 5번핀으로 바꿔줘").
    if len(mentions) == 2 and len(pins) == 2:
        old_match, new_match = mentions
        between = prompt[old_match.end():new_match.start()]
        after = prompt[new_match.end():]
        if re.fullmatch(r"\s*에서\s*", between) and re.match(r"\s*(?:으로|로)", after):
            old_pin = int(next(v for v in old_match.groups() if v is not None))
            targets = [row for row in rows if int(row.get('pin', -1)) == old_pin]
            if len(targets) != 1:
                raise ValueError("옮길 기존 핀에 연결된 장치를 확인하지 못했습니다. 장치 이름과 새 핀을 함께 알려 주세요. 기존 작업은 유지합니다.")
            target = targets[0]
            prefix = prompt[:old_match.start()]
            return _prepare_request(prefix + ' ' + str(target.get('name') or target['id']) + ' ' + prompt[new_match.start():],
                                   rows, framework=framework, source=source, board_id=board_id)
    if len(pins) > 1:
        # Separate explicit wiring clauses; never guess associations across
        # action phrases or silently apply only part of a multi-device request.
        clauses = re.split(r"[,;\n]", prompt)
        touched = set()
        combined = {**contract, "pins": [], "assignment_changes": []}
        for clause in clauses:
            count = len({int(next(v for v in m.groups() if v is not None)) for m in re.finditer(mentions[0].re, clause)})
            if not count: continue
            if count != 1:
                raise ValueError("여러 핀의 연결은 ‘GPIO16 LED, GPIO15 버튼’처럼 장치별로 구분해 주세요. 기존 작업은 유지합니다.")
            rows, part = _prepare_request(clause, rows, framework=framework, source=source, board_id=board_id)
            for item in part["pins"]:
                if item["id"] in touched:
                    raise ValueError("같은 장치에 서로 다른 핀이 지정되었습니다. 최종 연결을 명확히 알려 주세요. 기존 작업은 유지합니다.")
                touched.add(item["id"])
            combined["pins"].extend(part["pins"])
            combined["assignment_changes"].extend(part["assignment_changes"])
        return rows, combined
    if pins:
        board = get_board(board_id)
        board_pins = {item["number"]: item for item in board["pins"]}
        available = ", ".join(str(item["number"]) for item in board["pins"] if not item["reserved"])
        for number in sorted(pins):
            if number not in board_pins:
                raise ValueError(f"현재 보드({board['name']})에는 사용할 수 있는 GPIO {number} 핀이 없습니다. 사용 가능한 GPIO 번호는 {available}입니다. 사용할 GPIO와 장치 이름을 다시 말씀해 주세요. 코드는 변경하지 않았습니다.")
            if board_pins[number]["reserved"]:
                purpose = "Flash" if board.get("target") == "esp32" else ("USB 연결" if number in (19, 20) else "내장 RGB LED")
                raise ValueError(f"GPIO {number}은 현재 보드의 {purpose}용 예약 핀입니다. 외부 부품에는 다른 GPIO를 지정해 주세요. 사용 가능한 GPIO 번호는 {available}입니다. 코드는 변경하지 않았습니다.")
        excluded = any(re.search(r"사용하지|쓰지|금지|말고|아니라", prompt[match.end():match.end()+20]) for match in mentions)
        excluded = excluded or bool(re.search(r"\b(?:not|avoid|without)\s+(?:GPIO|pin)\s*\d", prompt, re.I))
        if len(pins) != 1 or excluded:
            raise ValueError("핀 요청의 대상이 여러 개이거나 제외 조건이 있습니다. 장치 이름과 최종 사용할 GPIO를 한 요청에 명확히 지정해 주세요. 기존 작업은 유지합니다.")
        pin = next(iter(pins))
        subject = _pin_subject(prompt, mentions, rows, device_types, fallback=False)
        known = [row for row in rows if int(row.get("pin",-1)) == pin]
        if subject is None and len(known) == 1 and any(re.search(r"값|레벨|상태|읽|read|level|state",prompt[max(0,m.start()-12):m.end()+32],re.I) for m in mentions):
            subject = str(known[0].get("name") or known[0]["id"])
        subject = subject or prompt
        exact = [row for row in rows if any(next(_named_device(str(row[key]), subject), None)
                 for key in ("id", "name") if row.get(key) and str(row[key]).lower() not in ("led", "button", "switch", "buzzer", "relay"))]
        devices = [(key, name, function) for pattern, key, name, function in device_types if re.search(pattern, subject, re.I)]
        matched = exact
        if not matched and not devices:
            matched = [row for row in rows if int(row.get("pin",-1)) == pin]
            # A short follow-up can refer to the single existing connection.
            # Never guess between several devices or interpret a new-device
            # request / a question about a pin as a remapping.
            if (not matched and len(rows) == 1 and not re.search(r"추가|새로|새로운|another|\badd\b|\bnew\b", prompt, re.I)
                    and re.search(r"수정|변경|바꿔|바꾸|옮겨|옮기|\b(?:change|move|switch)\b", prompt, re.I)):
                matched = [rows[0]]
        if len(devices) > 1:
            raise ValueError(f"GPIO {pin}에 연결할 장치가 명확하지 않습니다. 핀과 연결할 장치를 함께 말씀해 주세요(예: ‘GPIO {pin}에 연결된 버튼’). 기존 작업은 유지합니다.")
        if not matched and len(devices) == 1:
            pattern = next(pattern for pattern, key, *_ in device_types if key == devices[0][0])
            matched = [row for row in rows if re.search(pattern, str(row.get("id", "")) + " " + str(row.get("name", "")), re.I)]
        if framework == "arduino" and matched:
            same_pin = [row for row in matched if int(row["pin"]) == pin]
            if same_pin:
                matched = same_pin
            elif not exact and re.search(r'추가|하나\s*더|새로운|\b(?:add|another)\b', prompt, re.I) and not re.search(r'옮겨|옮기|핀\s*변경|\bmove\b', prompt, re.I):
                matched = []
        created = False
        if not matched:
            if len(devices) == 1:
                key, name, function = devices[0]
                identity = f"chat-{key}-{pin}"
                while any(str(item.get("id")) == identity for item in rows): identity += "-new"
                row = {"id": identity, "name": name, "function": function, "pin": pin}
                rows.append(row)
                matched = [row]
                created = True
        if len(matched) != 1:
            names = ", ".join(str(row.get("name") or row.get("id")) for row in matched)
            detail = f" 같은 종류의 연결이 여러 개입니다: {names}." if names else ""
            raise ValueError(f"GPIO {pin}을 사용할 장치를 하나로 확인하지 못했습니다.{detail} 장치 이름과 원하는 동작을 한 번에 말씀해 주세요(예: ‘GPIO 3에 연결한 LED를 켜줘’). 기존 작업은 유지합니다.")
        row = matched[0]
        old = None if created else int(row["pin"])
        row["pin"] = pin
        if len(devices) == 1 and devices[0][0] in ("neopixel", "dht11"):
            row["device"] = devices[0][0]
        if len(devices) == 1 and devices[0][0] == "button":
            level = re.search(r"(?:누르면|눌리면|눌렸을\s*때|pressed\s*=?)\s*([01])(?:이|\b)", prompt, re.I)
            if level: row["active_level"] = int(level[1])
        checked = validate_assignments(rows, board_id)
        if not checked["valid"]:
            raise ValueError("요청한 핀 설정을 적용할 수 없습니다: " + " / ".join(e["message"] for e in checked["errors"]))
        function = row.get("function")
        call = {"digital_out": "gpio_set_level", "digital_in": "gpio_get_level", "adc": "adc_oneshot_io_to_channel"}.get(function)
        if row.get("device") == "neopixel": call = "led_strip_new_rmt_device"
        if framework == "arduino":
            call = {"digital_out": "digitalWrite", "digital_in": "digitalRead", "adc": "analogRead", "pwm": "analogWrite" if board["target"] == "avr" else "ledcWrite"}.get(function)
            if row.get("device") == "neopixel":
                raise ValueError("Arduino NeoPixel 연결은 라이브러리와 초기화 방식 확인이 필요합니다. 먼저 라이브러리를 선택하고 기존 핀 설정을 확인하세요.")
            if row.get("device") == "dht11":
                call = "DHT"
        if not call:
            raise ValueError("요청한 장치의 핀 사용을 자동 검증할 수 없습니다. 현재 대화 핀 변경 검사는 디지털 입출력을 지원합니다.")
        clean = code_only(source)
        bindings = []
        declarations = re.findall(r"\b(?:gpio_num_t|int|uint\d+_t)\s+(\w+)\s*=\s*(GPIO_NUM_\d+|\d+)\s*;", clean)
        previous_pin = old
        if created:
            # Recover one clearly named, directly used pin from an existing C
            # example when its connection metadata is empty. Never infer from
            # comments, ambiguous names, or a pin owned by another device.
            candidates = [(name, int(value.removeprefix("GPIO_NUM_"))) for name, value in declarations
                if re.fullmatch(r"(?:PIN_)?" + re.escape(key) + r"(?:_PIN|_GPIO)?", name, re.I)
                and re.search(r"\b" + call + r"\s*\(\s*" + re.escape(name) + r"\s*[,)]", clean)]
            if len(candidates) == 1 and not any(item is not row and int(item["pin"]) == candidates[0][1] for item in rows):
                bindings = [candidates[0][0]]
                previous_pin = candidates[0][1]
        for name, value in declarations:
            if int(value.removeprefix("GPIO_NUM_")) == old and re.search(r"\b" + call + r"\s*\(\s*" + re.escape(name) + r"\s*[,)]", clean):
                bindings.append(name)
        contract["pins"].append({"id": row.get("id"), "name": row.get("name"), "pin": pin, "previous_pin": previous_pin, "call": call, "bindings": bindings})
        if call == "DHT":
            from .arduino_wiring import dht_methods
            contract["pins"][-1]["methods"] = dht_methods(prompt)
        if old != pin:
            contract["assignment_changes"].append({"id": row.get("id"), "name": row.get("name"), "before": old, "after": pin})
    if framework == "arduino":
        # The IDF fixed-wait verifier must never demand vTaskDelay in Arduino.
        return rows, contract
    # The fixed-wait verifier must not impose blocking sleeps on a cooperative
    # timer loop, or mistake another peripheral's sampling period for LED timing.
    cooperative = re.search(r"non.?block|비차단|블로킹|긴\s*대기|elapsed|now_ms|타이머|동시", prompt, re.I)
    led_timing = [clause for clause in re.split(r"(?<!\d)\.|\.(?!\d)|[;\n]", prompt)
                  if re.search(r"LED|깜빡|blink", clause, re.I) and not re.search(r"기존.*(?:보존|유지)|raw=|printf|가변저항|버튼|pot_read", clause, re.I)]
    if led_timing and not cooperative:
        timing_prompt = " ".join(led_timing)
        intervals = re.findall(r"(\d+(?:\.\d+)?)\s*(밀리초|ms|초|seconds?|s)\s*(?:마다|간격|씩)", timing_prompt, re.I)
        intervals += [(number, unit) for number, unit in re.findall(r"every\s+(\d+(?:\.\d+)?)\s*(milliseconds?|ms|seconds?|s)\b", timing_prompt, re.I)]
        values = {round(float(number) * (1 if unit.lower() in ("밀리초", "ms", "millisecond", "milliseconds") else 1000), 6) for number, unit in intervals}
        # A step size is not a fixed LED interval. Do not rewrite a variable
        # timing algorithm into a constant delay just because "0.1초씩" occurs.
        variable_interval = re.search(r"감소|증가|줄이|줄여|줄어|늘리|늘려|늘어|점점|단계|순환|"
                                      r"\b(?:decreas\w*|increas\w*|step\w*|cycl\w*)\b|[→⇒]", prompt, re.I)
        if len(values) == 1 and not variable_interval:
            contract["interval_ms"] = values.pop()
    return rows, contract


def inspect_contract(code, contract, *, dht_calls=None):
    """Inspect actual C call arguments, resolving simple numeric constant aliases."""
    if isinstance(code,dict):return inspect_project_contract(code,contract)
    if not contract["pins"] and contract["interval_ms"] is None:
        return {"valid": True, "errors": [], "checks": [], "scope": contract["scope"]}
    data = code.encode()
    grammar = tree_sitter_cpp if contract.get("framework") == "arduino" else tree_sitter_c
    tree = Parser(Language(grammar.language())).parse(data)
    def text(node):
        return data[node.start_byte:node.end_byte].decode() if node else ""
    nodes, pending = [], [tree.root_node]
    while pending:
        node = pending.pop(); nodes.append(node); pending.extend(reversed(node.named_children))
    definitions = {name: [str(value)] for name, value in get_board(contract.get("board")).get("pin_aliases", {}).items()}
    if any(item["call"] == "DHT" for item in contract["pins"]):
        definitions["DHT11"] = ["11"]  # Sensor type supplied by DHT.h
    for node in nodes:
        if node.type == "init_declarator":
            name = text(node.child_by_field_name("declarator"))
            definitions.setdefault(name, []).append(text(node.child_by_field_name("value")))
        elif node.type == "preproc_def":
            definitions.setdefault(text(node.child_by_field_name("name")), []).append(text(node.child_by_field_name("value")))
    def resolve(expression, seen=()):
        expression = code_only(expression).strip()
        expression = re.sub(r"^\(\s*(?:gpio_num_t|u?int\d*_t|int|unsigned)\s*\)\s*", "", expression)
        if expression.startswith("(") and expression.endswith(")"):
            return resolve(expression[1:-1], seen)
        gpio = re.fullmatch(r"GPIO_NUM_(\d+)", expression)
        if gpio: return int(gpio[1])
        if re.fullmatch(r"(?:0[xX][\da-fA-F]+|\d+)[uUlL]*", expression):
            return int(re.sub(r"[uUlL]+$", "", expression), 16 if expression.lower().startswith("0x") else 10)
        values = list(dict.fromkeys(definitions.get(expression, [])))
        if len(values) == 1 and expression not in seen:
            return resolve(values[0], (*seen, expression))
        return None
    calls = []
    bank_calls = []
    if contract.get("framework") == "arduino" and any(n.type=="array_declarator" for n in nodes):
        from .arduino_wiring import pin_bank_calls
        bank_calls = list(pin_bank_calls(nodes, text, resolve))
    for node in nodes:
        if node.type != "call_expression": continue
        arguments = node.child_by_field_name("arguments")
        args = [text(n) for n in arguments.named_children if n.type != "comment"] if arguments else []
        owner = node.parent
        while owner and owner.type != "function_definition": owner = owner.parent
        calls.append((text(node.child_by_field_name("function")), args, owner.start_byte if owner else None))
    checks, errors, target_functions = [], [], set()
    def configured_strip_pin(argument):
        name = argument.strip().removeprefix("&").strip()
        if not re.fullmatch(r"\w+", name): return None
        values = []
        for node in nodes:
            if node.type == "assignment_expression" and text(node.child_by_field_name("left")) == name + ".strip_gpio_num":
                values.append(text(node.child_by_field_name("right")))
            elif node.type == "init_declarator" and text(node.child_by_field_name("declarator")) == name:
                initializer = node.child_by_field_name("value")
                for pair in initializer.named_children if initializer else []:
                    if pair.type == "initializer_pair" and text(pair.child_by_field_name("designator")) == ".strip_gpio_num":
                        values.append(text(pair.child_by_field_name("value")))
        return resolve(values[0]) if len(values) == 1 else None
    for item in contract["pins"]:
        resolver = configured_strip_pin if item["call"] == "led_strip_new_rmt_device" else resolve
        relevant = [(resolver(args[0]), owner) for name, args, owner in calls if name == item["call"] and args]
        relevant.extend((number, None) for function, number in bank_calls if function == item["call"])
        missing_methods = []
        if item["call"] == "attach":
            servos=set(re.findall(r"\bServo\s+([A-Za-z_]\w*)", code_only(code)))
            relevant=[(resolve(args[0]),owner) for name,args,owner in calls if args and
                      name.endswith(".attach") and name.split(".")[0] in servos]
        if item["call"] == "DHT":
            # C++ can parse DHT sensor(PIN, TYPE) as a function declaration
            # before macro expansion. Inspect named objects in both initializer forms.
            constructors = re.finditer(r"\bDHT\s+([A-Za-z_]\w*)\s*(?:=\s*(?:DHT\s*)?)?[({]\s*(\w+)\s*,\s*(\w+)\s*(?=[,)}])", code_only(code))
            methods = dht_calls if dht_calls is not None else {re.sub(r"\s+", "", name) for name, _, owner in calls if owner is not None}
            sensors = [(resolve(match[2]), match[1]) for match in constructors if resolve(match[3]) == 11]
            relevant = [(pin, None) for pin, _ in sensors]
            missing_methods = min(([f"{name}.{method}()" for method in item.get("methods", [])
                                    if f"{name}.{method}" not in methods]
                                   for pin, name in sensors if pin == item["pin"]), key=len, default=[])
        passed = any(pin == item["pin"] for pin, _ in relevant) and not missing_methods
        if any(resolve(name) != item["pin"] for name in item.get("bindings", [])): passed = False
        # A wrong old output must not survive a remapping under another alias.
        if item["previous_pin"] is not None and item["previous_pin"] != item["pin"] and any(pin == item["previous_pin"] for pin, _ in relevant): passed = False
        target_functions.update(owner for pin, owner in relevant if pin == item["pin"])
        checks.append({"kind": "gpio", "expected": item["pin"], "actual": sorted({pin for pin, _ in relevant if pin is not None}), "passed": passed,
                       "message": f"{item.get('name') or item.get('id')} · GPIO {item['pin']} 사용 " + ("확인" if passed else "불일치 또는 확인 불가")})
        if not passed:
            reason = f"REQUEST_REQUIREMENT_MISMATCH: {item['call']} must use GPIO {item['pin']}. "
            if missing_methods:
                reason = ("REQUEST_REQUIREMENT_MISMATCH: The DHT11 is on the correct pin but the sketch never calls "
                          + ", ".join(missing_methods) + ". Implement the complete timed read and output inside loop(), including both measured values when requested. A call to an undefined helper is incomplete.")
            elif item["call"] == "DHT":
                reason += f"Declare the Adafruit DHT sensor object with pin {item['pin']} and sensor type DHT11. Call begin() in setup() and use its sensor read methods."
            elif not relevant:
                reason += f"The sketch has NO {item['call']} call. Implement the requested input/output behavior in loop() or a reachable helper; pinMode in setup() alone is not behavior. "
            if item.get('bindings'):
                reason += f"EDIT existing constants {item['bindings']} using their EDITABLE aliases; do not add duplicate declarations or bypass stale constants with literals."
            errors.append({"code": "request_pin_mismatch", "message": reason.strip()})
    if contract["interval_ms"] is not None:
        actual = []
        for name, args, owner in calls:
            if name == "vTaskDelay" and args and (not contract["pins"] or owner in target_functions):
                match = re.fullmatch(r"pdMS_TO_TICKS\s*\((.+)\)", args[0], re.S)
                if match: actual.append(resolve(match[1]))
        expected = contract["interval_ms"]
        passed = bool(actual) and all(value == expected for value in actual)
        checks.append({"kind": "interval", "expected": expected, "actual": actual, "passed": passed,
                       "message": f"LED 상태 변경 간격 {expected:g}ms " + ("확인" if passed else "불일치 또는 확인 불가")})
        if not passed:
            errors.append({"code": "request_interval_mismatch", "message": f"REQUEST_REQUIREMENT_MISMATCH: requested LED interval is {expected:g} ms. Use vTaskDelay(pdMS_TO_TICKS({expected:g})) in the function driving that LED; preserve other behavior."})
    return {"valid": not errors, "errors": errors, "checks": checks, "scope": contract["scope"]}


def inspect_project_contract(files,contract):
    """Resolve constants inside each translation unit, never across sibling C files."""
    import posixpath
    def expanded(path,seen):
        if path in seen:return ''
        seen.add(path)
        def include(match):
            relative=posixpath.normpath(posixpath.join(posixpath.dirname(path),match[1]))
            target=relative if relative in files else 'main/'+match[1]
            return expanded(target,seen) if target in files else match[0]
        return re.sub(r'^\s*#\s*include\s*"([^"]+)"[^\n]*',include,files[path],flags=re.M)
    suffixes = ('.ino', '.cpp', '.c') if contract.get('framework') == 'arduino' else ('.c',)
    units=[expanded(path,set()) for path in files if path.endswith(suffixes)]
    if not units:return inspect_contract('',contract)
    if len(units)==1:return inspect_contract(units[0],contract)
    if not contract['pins']:
        reports=[inspect_contract(unit,contract) for unit in units]
        relevant=[r for r in reports if any(c.get('actual') for c in r['checks'])] or reports
        errors=[e for r in relevant for e in r['errors']]
        return {'valid':not errors,'errors':errors,'checks':[c for r in relevant for c in r['checks']],'scope':contract['scope']}
    errors=[];checks=[]
    for pin in contract['pins']:
        dht_calls = None
        if pin["call"] == "DHT":
            dht_calls = {f"{name}.{method}" for unit in units for name, method in
                         re.findall(r"\b(\w+)\s*\.\s*(begin|readTemperature|readHumidity)\s*\(", code_only(unit))}
        reports=[inspect_contract(unit,{**contract,'pins':[pin]},dht_calls=dht_calls) for unit in units]
        actual={n for r in reports for c in r['checks'] if c['kind']=='gpio' for n in c['actual']}
        matches=[r for r in reports if any(c['kind']=='gpio' and pin['pin'] in c['actual'] for c in r['checks'])]
        passed=bool(matches) and all(r['valid'] for r in matches)
        old=pin.get('previous_pin')
        if old is not None and old!=pin['pin'] and old in actual:passed=False
        checks.append({'kind':'gpio','expected':pin['pin'],'actual':sorted(actual),'passed':passed,
                       'message':f"{pin.get('name') or pin.get('id')} · GPIO {pin['pin']} 사용 "+('확인' if passed else '불일치 또는 확인 불가')})
        if not passed:
            details=[e for r in matches or reports for e in r['errors']]
            errors.extend(details or [{'code':'request_pin_mismatch','message':f"REQUEST_REQUIREMENT_MISMATCH: {pin['call']} must use GPIO {pin['pin']}; a previous pin is still active."}])
    return {'valid':not errors,'errors':errors,'checks':checks,'scope':contract['scope']}
