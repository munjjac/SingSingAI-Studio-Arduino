"""Extract only observable button and PWM expectations specified in the request."""

import re

from .arduino_wiring import ordered_digital_pins, requested_input_mode

_PRESS = r"(?:눌림|누름|누르면|눌리면|눌렀을\s*때|누를\s*때|pressed)"
_RELEASE = r"(?:놓음|뗌|떼면|떼었을\s*때|놓으면|해제|released)"
_VALUE = r"\s*(?:(?:을|를|은|는|이|가|의|값|레벨|입력|실제|시리얼(?:\s*모니터)?(?:에|로)?|print|output|is|=|:)\s*)*(LOW|HIGH|[01])(?![0-9])"
_INTERVAL = re.compile(
    r"(?<![\d.])(\d+(?:\.\d+)?)\s*(ms|밀리초|초|s)\s*(?:씩|마다|간격|동안|유지|대기|기다|(?=켜|켰|끄|꺼|점등))",
    re.I,
)
_DUTIES = re.compile(r"(?<![\d.])(\d{1,3}(?:\s*[,·→]\s*\d{1,3}){1,15})(?![\d.])")
_REPEAT = re.compile(r"반복|순환|계속|cycle|repeat|번갈아|교대", re.I)
_QUOTED = re.compile(r"""["'‘“]([^"'’”\r\n]{1,48})["'’”]""")
_HOLD_TIME = re.compile(
    r"(\d+(?:\.\d+)?)\s*(ms|밀리초|초|s)\s*(?:이상|동안|넘게)\s*(?:계속\s*|길게\s*)?(?:누르|누른|누를|누름|누르고|눌러|눌리)",
    re.I,
)


def _milliseconds(value, unit):
    return round(float(value) * (1 if unit.lower() in ("ms", "밀리초") else 1000))


def _long_press_message(prompt, button):
    hold = _HOLD_TIME.search(prompt)
    if not hold or len(hold[1]) > 10 or button.get("active_level") not in (0, 1):
        return None
    ms = _milliseconds(*hold.groups())
    labels = _QUOTED.findall(prompt)
    if not (
        50 <= ms <= 5000
        and len(labels) == 1
        and re.search(r"시리얼|serial", prompt, re.I)
        and re.search(r"한\s*번|1\s*번|once", prompt, re.I)
        and not re.search(r"떼면|놓으면|뗐을|on release", prompt, re.I)
    ):
        return None
    baud = re.search(r"(\d{3,7})\s*(?:baud|bps)", prompt, re.I)
    rate = int(baud[1]) if baud else 9600
    if rate < 300:
        return None
    return dict(
        kind="long_press_message",
        pin=button["pin"],
        active=button["active_level"],
        hold_ms=ms,
        message=labels[0],
        baud=rate,
    )


def _held_toggle(prompt, button, leds, ms):
    if not (ms and 80 <= ms <= 2500 and button.get("active_level") in (0, 1)):
        return None
    if not (
        re.search(
            r"길게\s*[누눌]|누른\s*(?:채|동안)|누르고\s*있|while\s+held", prompt, re.I
        )
        and _REPEAT.search(prompt)
        and re.search(r"반전|토글|toggle", prompt, re.I)
    ):
        return None
    initial = re.search(
        r"(?:초깃?값|초기(?:값|\s*상태)|initial(?:ly)?)\s*(?:은|는|이|가|=)?\s*(LOW|HIGH|[01])(?!\d)",
        prompt,
        re.I,
    )
    if not initial:
        return None
    case = dict(
        kind="held_toggle",
        pin=button["pin"],
        active=button["active_level"],
        step_ms=ms,
        initial=_level(initial),
    )
    if re.search(r"(?:반전|토글)[^.!?\n]{0,24}(?:기다|대기)", prompt) and not re.search(
        r"논블로킹|비차단|블로킹\s*없이|delay.{0,10}(?:금지|없이|말고)|millis|non.?blocking",
        prompt,
        re.I,
    ):
        case["wait_after_toggle"] = True
    labels = _QUOTED.findall(prompt)
    if len(labels) == 2 and re.search(r"시리얼|serial", prompt, re.I):
        # Map the stated labels to their logical states independently of mention order.
        for i, char in enumerate(labels[0]):
            if (
                char in "01"
                and labels[1] == labels[0][:i] + str(1 - int(char)) + labels[0][i + 1 :]
            ):
                case["labels"] = labels if char == "0" else labels[::-1]
                break
    if (
        len(leds) == 1
        and re.search(
            r"LED[^.\n]{0,18}(?:반전|토글)|(?:상태|state)[^.\n]{0,16}LED[^.\n]{0,8}(?:표시|출력)",
            prompt,
            re.I,
        )
        and not re.search(r"다른\s*모드|경우에만|반대로|active.low\s*LED", prompt, re.I)
    ):
        case["output_pin"] = leds[0]["pin"]
    return case if "labels" in case or "output_pin" in case else None


def _ordered_leds(prompt, leds, ms):
    if not (2 <= len(leds) <= 12 and ms and ms >= 5 and ms * len(leds) <= 16000):
        return None
    if re.search(
        r"버튼|스위치|센서|일\s*때|이면|이상|미만|초과|역순|반대로|active.low|button|sensor|\bif\b",
        prompt,
        re.I,
    ):
        return None
    pins = [led["pin"] for led in leds]  # pin_checks follows prompt order
    if re.search(r"한\s*개씩|하나씩|one at a time", prompt, re.I) and re.search(
        r"순서|순차|차례|sequence", prompt, re.I
    ):
        pins = ordered_digital_pins(prompt, pins)
        if not pins:
            return None
    elif len(leds) == 2 and re.search(r"번갈아|교대|alternate", prompt, re.I):
        first = re.search(
            r"(?:처음|먼저|시작|first)\s*(?:에는|은|는|is)?\s*([A-Za-z가-힣0-9]+)",
            prompt,
            re.I,
        )
        if not first:
            return None
        matches = [
            p
            for led, p in zip(leds, pins)
            if any(
                first[1].lower().startswith(name.lower())
                for name in [f"D{p}", *str(led["name"]).split()]
                if name.upper() != "LED"
            )
        ]
        if len(matches) != 1:
            return None
        if pins[0] != matches[0]:
            pins.reverse()
    else:
        return None
    return dict(
        kind="led_sequence", pins=pins, step_ms=ms, repeat=bool(_REPEAT.search(prompt))
    )


def _level(match):
    return int(match[1].upper() in ("1", "HIGH"))


def derive_expectations(prompt, rows, pin_checks):
    checks = []
    mentioned = {item["pin"] for item in pin_checks}
    led_rows = [
        item
        for item in pin_checks
        if item["call"] == "digitalWrite"
        and any(
            r["pin"] == item["pin"]
            and (
                r.get("device") == "led"
                or re.search(r"LED", str(r.get("name", "")), re.I)
            )
            for r in rows
        )
    ]
    buttons = [
        row
        for row in rows
        if row.get("function") == "digital_in"
        and (
            row.get("device") == "button"
            or re.search(
                r"버튼|스위치|button|switch",
                str(row.get("name", "")) + " " + str(row.get("id", "")),
                re.I,
            )
        )
    ]
    if mentioned:
        buttons = [row for row in buttons if row["pin"] in mentioned]
    periods = _INTERVAL.findall(prompt)
    ms = (
        _milliseconds(*periods[0])
        if len(periods) == 1 and len(periods[0][0]) <= 10
        else None
    )
    if len(buttons) == 1 and re.search(
        r"버튼|스위치|button|switch|digitalRead", prompt, re.I
    ):
        button = buttons[0]
        mode = requested_input_mode(prompt)
        if mode:
            button["input_mode"] = mode
        pullup = button.get("input_mode") == "INPUT_PULLUP"
        if pullup:
            button["active_level"] = 0
        elif re.search(r"외부\s*풀업", prompt):
            button["active_level"] = 0
        elif re.search(r"외부\s*풀다운", prompt):
            button["active_level"] = 1
        pressed = re.search(_PRESS + _VALUE, prompt, re.I)
        released = re.search(_RELEASE + _VALUE, prompt, re.I)
        # Explicit electrical level (pressed input=1) is separate from the
        # number to print (e.g. logical 1 for an active-low pull-up).
        if pressed and not pullup and not released:
            button["active_level"] = _level(pressed)
        if pullup:
            checks.append({"kind": "pullup", "pin": button["pin"]})
        held = _held_toggle(prompt, button, led_rows, ms)
        if held:
            checks.append(held)
        long_message = _long_press_message(prompt, button)
        if long_message:
            checks.append(long_message)
        if not long_message and not held and re.search(r"시리얼|serial", prompt, re.I):
            active = button.get("active_level")
            raw = re.search(r"원시|실제\s*입력값|raw", prompt, re.I)
            event_only = re.search(
                r"에지|변할\s*때|변화|반전|토글|상태가\s*변|edge|toggle", prompt, re.I
            )
            if (
                active in (0, 1)
                and not event_only
                and (pressed and released or raw)
                and (ms is None or ms <= 500)
            ):
                numbers = (
                    [_level(pressed), _level(released)]
                    if pressed and released
                    else [active, 1 - active]
                )
                checks.append(
                    {
                        "kind": "button_serial",
                        "pin": button["pin"],
                        "active": active,
                        "pressed": numbers[0],
                        "released": numbers[1],
                        "sample_ms": ms or 20,
                    }
                )
            elif active in (0, 1) and re.search(_PRESS, prompt, re.I):
                quoted = re.findall(r"""["'‘“]([^"'’”\r\n]{1,48})["'’”]""", prompt)
                click = re.search(r"(?<![A-Za-z])click(?![A-Za-z])", prompt, re.I)
                message = (
                    quoted[0]
                    if len(quoted) == 1
                    else click[0]
                    if not quoted and click
                    else None
                )
                if message and not re.search(
                    r"계속|누른\s*동안|길게|이상\s*누|while\s+held|long\s+press",
                    prompt,
                    re.I,
                ):
                    checks.append(
                        {
                            "kind": "press_message",
                            "pin": button["pin"],
                            "active": active,
                            "message": message,
                        }
                    )
    pwm = [
        r
        for r in rows
        if r.get("function") == "pwm" and (not mentioned or r["pin"] in mentioned)
    ]
    if len(pwm) == 1 and re.search(r"PWM|analogWrite|밝기", prompt, re.I):
        levels = _DUTIES.search(prompt)
        if levels and len(buttons) == 1 and buttons[0].get("active_level") in (0, 1):
            initial = re.search(
                r"(\d{1,3})\s*에서\s*시작|(?:시작값|초기값)\s*(?:은|는|=)?\s*(\d{1,3})",
                prompt,
            )
            if (
                initial
                and re.search(
                    r"누름\s*에지|눌릴\s*때마다|누를\s*때마다|press(?:ed)?\s+edge",
                    prompt,
                    re.I,
                )
                and _REPEAT.search(prompt)
            ):
                values = [int(n) for n in re.findall(r"\d+", levels[1])]
                start = int(initial[1] or initial[2])
                if (
                    max(start, *values) <= 255
                    and (ms is None or ms <= 2000)
                    and (len(values) + 2) * (ms or 50) <= 6000
                ):
                    case = dict(
                        kind="press_pwm",
                        pin=buttons[0]["pin"],
                        active=buttons[0]["active_level"],
                        output_pin=pwm[0]["pin"],
                        initial=start,
                        values=values,
                        settle_ms=ms or 50,
                    )
                    if ms and re.search(
                        r"(?:상태\s*)?(?:변화|변경|에지)\s*(?:후|시|뒤에?)\s*\d+(?:\.\d+)?\s*(?:ms|초|밀리초)\s*(?:대기|기다)",
                        prompt,
                        re.I,
                    ):
                        case["edge_wait_ms"] = ms
                    checks.append(case)
        if (
            levels
            and re.search(r"순서|순으로|단계|반복|cycle|sequence", prompt, re.I)
            and not re.search(r"버튼|누름|에지|button", prompt, re.I)
        ):
            values = [int(n) for n in re.findall(r"\d+", levels[1])]
            if (
                all(v <= 255 for v in values)
                and ms
                and 5 <= ms
                and ms * len(values) <= 16000
            ):
                case = {
                    "kind": "pwm_sequence",
                    "pin": pwm[0]["pin"],
                    "values": values,
                    "step_ms": ms,
                    "repeat": bool(_REPEAT.search(prompt)),
                }
                fixed = {}
                for item in pin_checks:
                    p = item["pin"]
                    level = re.search(
                        rf"(?<![A-Za-z0-9_])D{p}\s*(?:은|는|을|를)\s*(0|1|LOW|HIGH)\s*(?:으로|로)?\s*(?:두고|고정|유지)",
                        prompt,
                        re.I,
                    )
                    if p != case["pin"] and item["call"] == "digitalWrite" and level:
                        fixed[p] = _level(level)
                if fixed:
                    case["fixed"] = fixed
                checks.append(case)
        elif not levels and not re.search(
            r"버튼|센서|따라|마다|단계|순서|반복|변경|증가|감소|바꾸|범위|에서\s*\d|\d\s*[~→–-]\s*\d|button|sensor|sequence|toggle|ramp|fade",
            prompt,
            re.I,
        ):
            duty = re.search(
                r"(?:PWM(?:\s*(?:출력|밝기|값|듀티|duty(?:\s*cycle)?))?|밝기|듀티(?:비)?)"
                r"\s*(?:를|을|는|은|=|:)?\s*(\d{1,3})(?!\d|[.,]\d|\s*(?:Hz|kHz|ms|밀리초|초|번\s*핀))\s*(%|퍼센트)?",
                prompt,
                re.I,
            )
            if duty:
                value = int(duty[1])
                if duty[2] and value <= 100:
                    scaled = 255 * value
                    accepted = sorted({scaled // 100, (scaled + 99) // 100})
                else:
                    accepted = [value] if not duty[2] and value <= 255 else []
                if accepted:
                    checks.append(
                        {
                            "kind": "pwm_level",
                            "pin": pwm[0]["pin"],
                            "accepted": accepted,
                        }
                    )
    leds = [
        item["pin"]
        for item in pin_checks
        if item["call"] == "digitalWrite" and re.search(r"LED", str(item["name"]), re.I)
    ]
    phases = re.findall(r"켜|켰|끄|꺼|끈", prompt)
    ordered = _ordered_leds(prompt, led_rows, ms)
    if ordered:
        checks.append(ordered)
    if (
        len(leds) > 1
        and ms
        and 5 <= ms <= 2500
        and re.search(r"모두|동시에|함께", prompt)
        and len(phases) >= 2
    ):
        first = int(phases[0] in ("켜", "켰"))
        if first != int(phases[1] in ("켜", "켰")):
            checks.append(
                {
                    "kind": "led_group",
                    "pins": leds,
                    "values": [first, 1 - first],
                    "step_ms": ms,
                }
            )
    return checks


def behavior_instructions(checks):
    parts = []
    for c in checks:
        kind = c["kind"]
        if kind == "press_message":
            on, off = ("HIGH", "LOW") if c["active"] else ("LOW", "HIGH")
            parts.append(
                f"Button D{c['pin']}: released={off}, pressed={on}. Initialize previous to {off}. "
                f'Only previous=={off} AND current=={on} prints "{c["message"]}". Always update previous after testing.'
            )
        elif kind == "button_serial":
            parts.append(
                f"Read D{c['pin']}. When raw=={c['active']} print {c['pressed']}; otherwise print {c['released']}."
            )
        elif kind == "pwm_sequence":
            values, period = c["values"], c["step_ms"]
            timeline = ", ".join(
                f"{i * period}ms={v}"
                for i, v in enumerate(
                    values + ([values[0]] if c.get("repeat", True) else [])
                )
            )
            parts.append(
                f"D{c['pin']} PWM timeline: {timeline}. In setup write the first duty {values[0]}. "
                f"The first timer expiration MUST write {values[1]}, not {values[0]}. "
                f"Use a fixed table. In setup use the literal analogWrite({c['pin']}, {values[0]}). "
                "Start index at 0. On each timer expiration first advance the index, then write table[index]."
            )
            if c.get("fixed"):
                parts.append(
                    f"Keep these companion outputs driven at the specified levels throughout: {c['fixed']}."
                )
        elif kind == "led_sequence":
            parts.append(
                f"From startup immediately light ONLY D{c['pins'][0]}. Configure all {c['pins']} as outputs. "
                f"Every {c['step_ms']}ms advance one position in pin order {c['pins']}; drive all other LEDs LOW. "
                + (
                    "Wrap back to the first pin."
                    if c["repeat"]
                    else "Run the requested sequence."
                )
            )
        elif kind == "held_toggle":
            outputs = (
                f" Print the current state as a complete line, 0={c['labels'][0]!r}, 1={c['labels'][1]!r}."
                if "labels" in c
                else ""
            )
            if "output_pin" in c:
                outputs += f" Drive D{c['output_pin']} with the state."
            parts.append(
                f"Initial state {c['initial']}. When D{c['pin']} reads {c['active']}, toggle immediately, "
                f"and toggle again every {c['step_ms']}ms while it remains pressed. "
                "Release keeps the state; the next press starts toggling again. Use level-triggered repetition."
                + outputs
            )
            if c.get("wait_after_toggle"):
                parts.append(
                    f"The requested wait follows the toggle. While D{c['pin']} is active: invert state first, "
                    f"then wait {c['step_ms']}ms. The first toggle happens at the start of the press. "
                    "Keep any current-state reporting outside the button conditional, including at startup."
                )
        elif kind == "long_press_message":
            parts.append(
                f"D{c['pin']} is pressed at raw {c['active']}. Start timing on press, cancel on early release. "
                f"After {c['hold_ms']}ms continuously pressed, print {c['message']!r} once on its own line. "
                "A longer hold must stay silent until release re-arms the next press."
            )
        elif kind == "press_pwm":
            parts.append(
                f"Drive D{c['output_pin']} at duty {c['initial']} in setup. Each NEW press of D{c['pin']} "
                f"(raw={c['active']}) selects the next duty from {c['values']} with wraparound, starting with "
                f"{c['values'][0]}. Hold and release keep the duty unchanged. Re-arm on release."
            )
            if "edge_wait_ms" in c:
                parts.append(
                    f"Read the button continuously when idle; wait {c['edge_wait_ms']}ms ONLY after a change. "
                    "Accept each raw change immediately. Save raw as the new previous input before waiting. "
                    "On a pressed edge, write the next PWM duty before the wait. Even a short tap must register. "
                    "Ignore bounce during that wait. A baud setting alone does not request any new serial output."
                )
        elif kind == "pwm_level":
            parts.append(
                f"Initialize D{c['pin']} as OUTPUT and hold analogWrite({c['pin']}, {c['accepted'][0]})."
            )
        elif kind == "led_group":
            first, second = ("HIGH", "LOW") if c["values"][0] else ("LOW", "HIGH")
            parts.append(
                f"At startup set pins {c['pins']} to OUTPUT and immediately drive ALL {first} in setup. "
                f"After {c['step_ms']}ms set all {second}, then alternate, holding each state for that interval."
            )
        elif kind == "pullup":
            parts.append(
                f"Use pinMode({c['pin']}, INPUT_PULLUP) in setup for the internal resistor."
            )
    return "\n" + "\n".join(parts) if parts else ""
