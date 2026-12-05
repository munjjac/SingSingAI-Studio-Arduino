"""Parse explicit Arduino wiring independently of the actions in a request."""

import re

from .boards import validate_assignments


_PIN = r"(?:(?<![A-Za-z0-9_])(?:[AD]|GPIO(?:_NUM_)?\s*|pin\s*)\d+(?![A-Za-z0-9_])|(?<!\d)\d+\s*번\s*핀)"
# Conjunctions between two pin tokens do not consume numeric action parameters.
_GROUP = re.compile(_PIN + r"(?:\s*(?:[,·/]|와|과|및|and)\s*" + _PIN + r")*", re.I)
_PIN_RE = re.compile(_PIN, re.I)
_JOIN = r"(?:\s|[():=]|의|에|는|은|을|를|로|연결된|연결한|연결|순서로|각각|해당|내부|풀업|핀|단자|번호|출력용|입력용)*"
# Each role describes one terminal, including library-managed wires that need
# no direct Arduino pin call (SoftwareSerial RX is not a hardware UART pin).
_ROLES = [
    ("button", r"(?:시작\s*)?버튼|스위치|buttons?|switch", "digital_in", "digitalRead"),
    (
        "led",
        r"(?:빨간색|파란색|빨강|빨간|파랑|파란|초록|녹색|적색|청색|RGB\s*적녹청|보행자?\s*적녹|차량\s*적황녹)(?:\s*LED)?|LEDs?",
        "digital_out",
        "digitalWrite",
    ),
    ("buzzer", r"(?:능동\s*)?부저|buzzer", "digital_out", "digitalWrite"),
    ("piezo", r"피에조|piezo", "digital_out", "tone"),
    ("relay", r"릴레이|relay", "digital_out", "digitalWrite"),
    ("potentiometer", r"가변저항|potentiometer|다이얼", "adc", "analogRead"),
    (
        "analog_sensor",
        r"조도|빗물|불꽃|마이크|가스센서|MQ[- ]?2|아날로그\s*입력|ADC|난수\s*시드",
        "adc",
        "analogRead",
    ),
    ("pir", r"PIR|인체감지", "digital_in", "digitalRead"),
    ("input", r"(?:(?:세|두|한|여러)\s*)?디지털\s*입력", "digital_in", "digitalRead"),
    ("motor", r"(?:팬\s*)?모터(?:\s*드라이버)?|motor", "digital_out", "digitalWrite"),
    ("pwm", r"PWM", "pwm", "analogWrite"),
    ("trig", r"Trig(?:ger)?|트리거", "digital_out", "digitalWrite"),
    ("echo", r"Echo|에코", "digital_in", "pulseIn"),
    ("servo", r"서보|servo", "digital_out", "attach"),
    ("dht11", r"DHT[- ]?11(?![A-Za-z0-9_])", "digital_in", "DHT"),
    ("ir", r"적외선(?:\s*리모컨)?|IRremote", "digital_in", None),
    ("cs", r"(?<![A-Za-z])(?:CS|SS)(?![A-Za-z])", "spi_cs", None),
    ("rst", r"RST|리셋", "digital_out", None),
    ("clk", r"CLK|클록", "digital_out", None),
    ("dat", r"DAT(?:A)?|DIO", "digital_out", None),
    ("rx", r"RX(?![A-Za-z])", "digital_in", None),
    ("tx", r"TX(?![A-Za-z])", "digital_out", None),
    ("key_row", r"(?:키패드\s*)?행", "digital_out", None),
    ("key_col", r"(?:키패드\s*)?열", "digital_in", None),
]
_ROLE = "|".join(f"(?P<{key}>{pattern})" for key, pattern, _, _ in _ROLES)
_PREFIX = re.compile(_JOIN + "(?:" + _ROLE + ")", re.I)
_SUFFIX = re.compile("(?:" + _ROLE + ")" + _JOIN + "$", re.I)
_TYPES = {key: (function, call) for key, _, function, call in _ROLES}
_PATTERNS = {key: pattern for key, pattern, _, _ in _ROLES}
_PULLUP = re.compile(
    r"내부\s*풀\s*업|풀\s*업|internal\s+pull[- ]?up|INPUT_PULLUP", re.I
)


def requested_input_mode(prompt):
    if re.search(
        r"외부\s*풀\s*(업|다운)|풀\s*업.{0,8}(?:없이|사용하지|끄)|without\s+(?:an?\s+)?pull[- ]?up",
        prompt,
        re.I,
    ):
        return "INPUT"
    modes = set(re.findall(r"\bINPUT(?:_PULLUP|_PULLDOWN)?\b", prompt))
    if len(modes) == 1:
        return modes.pop()
    return "INPUT_PULLUP" if _PULLUP.search(prompt) else None


def pin_number(token, board):
    token = token.upper()
    if token[0] in "AD":
        number = board["pin_aliases"].get(token)
        if number is None:
            raise ValueError(f"{board['label']}에 {token} 핀이 없습니다.")
        return number
    return int(re.search(r"\d+", token)[0])


def ordered_digital_pins(prompt, pins):
    """Prefer an explicitly ordered pin list over an earlier wiring declaration."""
    lists = []
    for group in _GROUP.finditer(prompt):
        tokens = _PIN_RE.findall(group[0])
        if any(t.upper().startswith("A") for t in tokens):
            continue
        numbers = [int(re.search(r"\d+", t)[0]) for t in tokens]
        if len(numbers) == len(pins) and set(numbers) == set(pins):
            explicit = bool(
                re.match(r"\s*(?:의\s*)?(?:순서|순으로|차례)", prompt[group.end() :])
            )
            lists.append((explicit, numbers))
    choices = [ns for marked, ns in lists if marked] or [ns for _, ns in lists]
    if choices and all(ns == choices[0] for ns in choices):
        return choices[0]
    return None


def parse_wiring(prompt, assignments, board):
    """Extract pin groups, bind adjacent device roles, then commit as a batch.

    Return None for ordinary single-device edits and unclear descriptions so
    the existing named-device/remap/clarification path retains its semantics.
    """
    # PIN in "demo PIN 0919" is a passcode. Keep offsets intact when masking it.
    prompt = re.sub(
        r"(?:비밀번호|패스코드|데모|password|passcode)\s+PIN\s*\d+",
        lambda m: " " * len(m[0]),
        prompt,
        flags=re.I,
    )
    groups = list(_GROUP.finditer(prompt))
    if not groups or re.search(
        r"옮기|옮겨|핀에서|사용하지|쓰지|말고|아니라|제외|금지|\b(?:not|without|avoid|instead|move)\b",
        prompt,
        re.I,
    ):
        return None
    # A comma can end a label-first pair and begin a pin-first one ("DIO D3,
    # A0 dial"). Split only at a comma with distinct terminal names on both sides.
    normalized = []
    for group in groups:
        tokens = list(_PIN_RE.finditer(prompt, group.start(), group.end()))
        if (
            len(tokens) == 2
            and "," in group[0]
            and _SUFFIX.search(prompt[: group.start()])
            and _PREFIX.match(prompt[group.end() :])
        ):
            normalized.extend(tokens)
        else:
            normalized.append(group)
    groups = normalized
    specs = {}
    unresolved = []
    previous_label = None
    for i, group in enumerate(groups):
        left_start = groups[i - 1].end() if i else 0
        left = prompt[left_start : group.start()]
        right = prompt[
            group.end() : groups[i + 1].start() if i + 1 < len(groups) else len(prompt)
        ]
        before, after = _SUFFIX.search(left), _PREFIX.match(right)
        if before and left_start + before.start(before.lastgroup) == previous_label:
            before = None
        # Label-first lists such as "RX D9 TX D10" bind TX to the next pin.
        if (
            before
            and after
            and i + 1 < len(groups)
            and _SUFFIX.fullmatch(right.strip())
        ):
            after = None
        pwm_terminal = (
            before
            and after
            and {before.lastgroup, after.lastgroup}
            in ({"led", "pwm"}, {"motor", "pwm"})
        )
        if (
            before
            and after
            and before.lastgroup != after.lastgroup
            and not pwm_terminal
        ):
            raise ValueError(
                f"{group[0]} 양쪽의 장치가 다릅니다. 이 핀에 연결된 부품을 확인해 주세요."
            )
        previous_label = group.end() + after.start(after.lastgroup) if after else None
        role = after or before
        if not role:
            unresolved.extend(
                pin_number(token, board) for token in _PIN_RE.findall(group[0])
            )
            continue
        key = role.lastgroup
        if pwm_terminal:
            role = before if before.lastgroup != "pwm" else after
            key = role.lastgroup
        # "D3 LED와 버튼" specifies two competing owners of one terminal.
        if after and re.match(
            r"\s*(?:와|과|또는|및|and|or|/)\s*(?:" + _ROLE + ")",
            right[after.end() :],
            re.I,
        ):
            raise ValueError(
                f"{group[0]}에 연결할 장치가 명확하지 않습니다. 장치별 핀을 알려 주세요."
            )
        function, call = _TYPES[key]
        label = role[key]
        if (
            pwm_terminal
            or key in ("led", "motor")
            and re.search(r"PWM|analogWrite|밝기", right[:75], re.I)
        ):
            function, call = "pwm", "analogWrite"
        if key == "led" and re.search(r"출력으로\s*준비", right):
            call = "pinMode"
        pin_tokens = _PIN_RE.findall(group[0])
        if len(pin_tokens) == 1 and len(groups) == 1:
            if (
                key in ("button", "led", "buzzer", "relay", "potentiometer", "dht11")
                and function != "pwm"
                and call != "pinMode"
            ):
                return None
        for token in pin_tokens:
            pin = pin_number(token, board)
            answer = key, label, function, call
            if pin in specs:
                prev_key, prev_label, prev_function, _ = specs[pin]
                if key == "pwm" and prev_key in ("led", "motor"):
                    answer = prev_key, prev_label, function, call
                elif (prev_key, prev_function) != (key, function):
                    raise ValueError(
                        f"GPIO {pin}의 역할이 두 가지입니다. 해당 핀의 장치와 기능을 확인해 주세요."
                    )
            specs[pin] = answer
    # A later clause can identify an earlier reference ("D4를 읽어. D4 버튼…").
    # Existing wired pins also retain their identity for action-only mentions.
    missing = set(unresolved) - specs.keys() - {int(row["pin"]) for row in assignments}
    if missing or not specs:
        if missing and specs and len(groups) > 1:
            names = ", ".join(f"GPIO {pin}" for pin in sorted(missing))
            raise ValueError(
                f"{names}의 연결을 확인해 주세요. 해당 핀에 연결된 부품이나 단자 이름이 필요합니다."
            )
        return None
    rows = [dict(row) for row in assignments]
    checks, changes = [], []
    for pin, (key, label, function, call) in specs.items():
        row = next((r for r in rows if int(r["pin"]) == pin), None)
        if row is None:
            row = {
                "id": f"chat-{key}-{pin}",
                "name": label,
                "pin": pin,
                "function": function,
                "device": key,
            }
            while any(x["id"] == row["id"] for x in rows):
                row["id"] += "-new"
            rows.append(row)
            changes.append(
                {"id": row["id"], "name": label, "before": None, "after": pin}
            )
        else:
            same_kind = row.get("device") == key or re.search(
                _PATTERNS[key], str(row.get("name", "")) + " " + str(row["id"]), re.I
            )
            if (
                not same_kind
                or row["function"] != function
                and not (
                    key == "led"
                    and {row["function"], function} == {"pwm", "digital_out"}
                )
            ):
                raise ValueError(
                    f"GPIO {pin}에는 이미 {row.get('name', row['id'])} 연결이 있습니다. 사용할 장치와 핀을 확인해 주세요."
                )
            if function == "pwm":
                row["function"] = function
        if call:
            item = {
                "id": row["id"],
                "name": row["name"],
                "pin": pin,
                "previous_pin": None,
                "call": call,
                "bindings": [],
            }
            if key == "dht11":
                item["methods"] = dht_methods(prompt)
            checks.append(item)
    result = validate_assignments(rows, board["id"])
    if result["errors"]:
        raise ValueError(
            "요청한 핀 설정을 적용할 수 없습니다. "
            + " / ".join(e["message"] for e in result["errors"])
        )
    return rows, checks, changes


def pin_bank_calls(nodes, text, resolve):
    """Expand direct GPIO calls in simple loops over literal pin arrays."""
    arrays = {}
    for node in nodes:
        if node.type != "init_declarator":
            continue
        decl = node.child_by_field_name("declarator")
        init = node.child_by_field_name("value")
        if (
            decl
            and init
            and decl.type == "array_declarator"
            and init.type == "initializer_list"
        ):
            name = text(decl.child_by_field_name("declarator"))
            values = [
                resolve(text(v)) for v in init.named_children if v.type != "comment"
            ]
            arrays[name] = values if name not in arrays and None not in values else []
    for node in nodes:
        if node.type != "call_expression":
            continue
        fn = text(node.child_by_field_name("function"))
        if fn not in ("pinMode", "digitalWrite", "digitalRead", "analogWrite"):
            continue
        args = node.child_by_field_name("arguments").named_children
        if not args:
            continue
        arg = text(args[0]).strip()
        index = re.fullmatch(r"(\w+)\s*\[\s*(\w+)\s*\]", arg)
        parent = node.parent
        while parent and parent.type not in (
            "for_statement",
            "for_range_loop",
            "function_definition",
        ):
            parent = parent.parent
        if not parent:
            continue
        if (
            parent.type == "for_range_loop"
            and text(parent.child_by_field_name("declarator")) == arg
        ):
            values = arrays.get(text(parent.child_by_field_name("right")), [])
        elif index and parent.type == "for_statement":
            name, counter = index.groups()
            values = arrays.get(name, [])

            def compact(field):
                return re.sub(r"\s+", "", text(parent.child_by_field_name(field)))

            if not re.fullmatch(
                r"(?:unsignedint|int|byte|uint8_t|size_t)"
                + re.escape(counter)
                + r"=0;",
                compact("initializer"),
            ):
                continue
            if compact("update") not in (counter + "++", "++" + counter):
                continue
            cond = compact("condition")
            if cond not in (
                f"{counter}<{len(values)}",
                f"{counter}<sizeof({name})/sizeof({name}[0])",
            ):
                continue
        else:
            continue
        for value in values:
            yield fn, value


def dht_methods(prompt):
    if not re.search(r"값|출력|측정|읽|read|print|measure", prompt, re.I):
        return []
    quantities = re.sub(r"온습도\s*센서", "", prompt)
    if not re.search(r"온도|습도|temperature|humidity", quantities, re.I):
        quantities = prompt
    methods = ["begin"]
    if re.search(r"온습도|온도|temperature", quantities, re.I):
        methods.append("readTemperature")
    if re.search(r"습도|humidity", quantities, re.I):
        methods.append("readHumidity")
    return methods
