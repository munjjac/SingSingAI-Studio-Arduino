"""Replay request-derived I/O scenarios against the newly built ATmega328P ELF."""

from pathlib import Path

_SUPPORTED = {
    "arduino:avr:uno",
    "arduino:avr:nano:cpu=atmega328",
    "arduino:avr:nano:cpu=atmega328old",
}
# ATmega328P TCCRnA, COMnx1 bit and OCRnx low-byte addresses for the standard
# 8-bit analogWrite configuration in ArduinoCore-avr/wiring_analog.c.
_PWM = {
    3: (0xB0, 5, 0xB4),
    5: (0x44, 5, 0x48),
    6: (0x44, 7, 0x47),
    9: (0x80, 7, 0x88),
    10: (0x80, 5, 0x8A),
    11: (0xB0, 7, 0xB3),
}


class UnoSimulation:
    def __init__(self, elf):
        from yasimavr.device_library import load_device
        from yasimavr.lib import core
        from yasimavr.utils.uart import UART_IO

        self.device = load_device("atmega328p")
        self.device.logger().set_level(core.Logger.Level.Silent)
        self.clock = core.SimLoop(self.device)
        self.clock.set_fast_mode(True)
        firmware = core.Firmware.read_elf(str(elf))
        if not firmware:
            raise ValueError("컴파일된 ELF를 열 수 없습니다.")
        firmware.frequency = 16_000_000
        firmware.vcc = firmware.aref = 5.0
        self.device.load_firmware(firmware)
        self.probe = core.DeviceDebugProbe(self.device)
        self.uart = UART_IO(self.device, 0, "r")

    def run_ms(self, ms):
        self.clock.run(round(ms * 16_000))

    def pin(self, number):
        port, index = (
            ("D", number)
            if number < 8
            else ("B", number - 8)
            if number < 14
            else ("C", number - 14)
        )
        return self.device.find_pin(f"P{port}{index}")

    def duty(self, pin):
        wire = self.pin(pin)
        if not wire.gpio_controls().dir:
            return None
        control, bit, compare = _PWM[pin]
        # The probe addresses the I/O space; the datasheet lists data addresses.
        if self.probe.read_ioreg(control - 0x20) & (1 << bit):
            return self.probe.read_ioreg(compare - 0x20)
        return 255 if wire.digital_state() else 0

    def drain(self):
        return self.uart.read(self.uart.available()).decode("utf8", errors="replace")

    def close(self):
        self.uart.close()


def _output(sim, pin):
    wire = sim.pin(pin)
    return int(wire.digital_state()) if wire.gpio_controls().dir else None


def _drive_button(sim, case, pressed):
    level = case["active"] if pressed else 1 - case["active"]
    sim.pin(case["pin"]).set_external_state("H" if level else "L")


def _timeline(sim, case):
    kind, period = case["kind"], case["step_ms"]
    if kind == "led_sequence":
        pins = case["pins"]
        stages = [[int(a == b) for a in pins] for b in pins]
    elif kind == "led_group":
        pins = case["pins"]
        stages = [[value] * len(pins) for value in case["values"]]
    else:
        fixed = case.get("fixed", {})
        pins = [case["pin"], *map(int, fixed)]
        stages = [[v, *fixed.values()] for v in case["values"]]
    # Sample both sides of each boundary, allowing for startup and the AVR millis tick.
    margin = min(period / 4, max(2, min(15, period * 0.03)))
    previous = 0
    observed = []
    for step in range(len(stages) * (2 if case.get("repeat", True) else 1)):
        expected = stages[step % len(stages)]
        for offset in (margin, period / 2, period - margin):
            at = step * period + offset
            sim.run_ms(at - previous)
            previous = at
            values = [_output(sim, pin) for pin in pins]
            if kind == "pwm_sequence":
                values[0] = sim.duty(pins[0])
            observed.append({"ms": round(at, 2), "values": values})
            if values != expected:
                repair = (
                    "Apply the first stage at startup."
                    if step == 0
                    else "Advance one stage when its interval expires; reset the timestamp only on advance."
                )
                if kind == "pwm_sequence":
                    table = case["values"]
                    repair = (
                        f"Keep the duty table in this EXACT order {table}, including the initial duty at index 0. "
                        f"Start at index 0 and write {table[0]} at boot. The next index is 1 and must write {table[1]}."
                    )
                return (
                    False,
                    (
                        f"{at:g}ms, 핀 {pins} 기대 {expected}, 관측 {values}. "
                        f"단계 {step + 1}, 각 {period}ms. {repair}"
                    ),
                    observed,
                )
    return (
        True,
        f"핀 {pins}의 시작 출력과 {period}ms 간격의 단계 전환을 확인했습니다.",
        observed,
    )


def _press_pwm(sim, case):
    duty = case["initial"]
    events = [(False, duty)]
    for value in case["values"] + [case["values"][0]]:
        events.extend([(True, value), (False, value)])
    observations = []
    now = 0
    for index, (pressed, target) in enumerate(events):
        _drive_button(sim, case, pressed)
        wait = case.get("edge_wait_ms", 0)
        if index in (1, 3) and wait >= 30:
            # Pulse once entirely within the wait, then inject a bouncing press on the next edge.
            pulse = max(5, wait // 6)
            sim.run_ms(pulse)
            _drive_button(sim, case, False)
            sim.run_ms(pulse)
            if index == 3:
                _drive_button(sim, case, True)
            now += 2 * pulse
        for delay in (
            case["settle_ms"] + 15,
            case["settle_ms"] + 47,
            case["settle_ms"] + 31,
        ):
            sim.run_ms(delay)
            now += delay
            actual = sim.duty(case["output_pin"])
            stimulus = (
                "짧게 누르고 놓음"
                if wait >= 30 and index == 1
                else "바운스 후 누른 상태"
                if wait >= 30 and index == 3
                else "누른 상태"
                if pressed
                else "놓은 상태"
            )
            observations.append(dict(ms=now, input=stimulus, duty=actual))
            if actual != target:
                edge_hint = ""
                if wait and index in (1, 3):
                    edge_hint = (
                        f" A short press is intentional: accept the raw change immediately, update previousRaw, "
                        f"apply the new duty on a pressed edge, THEN wait {wait}ms. "
                        "A stability timer before accepting the press misses this pulse."
                    )
                    edge_hint += (
                        " Replace the pre-action debounce gate with an edge branch: "
                        "if raw differs from previous, store raw immediately, apply the next duty if active, "
                        f"then ignore inputs for {wait}ms. Otherwise leave the PWM unchanged."
                    )
                return (
                    False,
                    (
                        f"{now}ms, D{case['pin']} {stimulus}, "
                        f"D{case['output_pin']} PWM 기대 {target}, 관측 {actual}. "
                        f"Initialize both the physical PWM and the stored duty to {case['initial']}. "
                        f"The first press writes {case['values'][0]}. Advance once per press, never on hold or release.{edge_hint}"
                    ),
                    observations,
                )
    return (
        True,
        "누름·길게 유지·놓음과 다시 누름의 PWM 출력 순서를 확인했습니다.",
        observations,
    )


def _held_toggle(sim, case):
    period, initial = case["step_ms"], case["initial"]
    observations = {}
    if "labels" in case:
        observations["serial"] = []
    if "output_pin" in case:
        observations["gpio"] = []
    now = 0
    partial = ""
    tick = max(2, min(12, period // 20))

    def record(channel, value):
        events = observations[channel]
        if not events or events[-1]["state"] != value:
            events.append({"ms": now, "state": value})

    def run(pressed, duration):
        nonlocal now, partial
        _drive_button(sim, case, pressed)
        end = now + duration
        while now < end:
            advance = min(tick, end - now)
            sim.run_ms(advance)
            now += advance
            if "gpio" in observations:
                record("gpio", _output(sim, case["output_pin"]))
            if "serial" in observations:
                lines = (partial + sim.drain()).split("\n")
                partial = lines.pop()
                for line in lines:
                    line = line.removesuffix("\r")
                    if line in case["labels"]:
                        record("serial", case["labels"].index(line))

    run(False, max(120, period // 2))
    for channel, events in observations.items():
        if not events or events[-1]["state"] != initial:
            remedy = (
                f"While released at startup, print the exact line {case['labels'][initial]!r}. "
                "Move the current-state print outside the pressed-only branch so the idle state is also reported."
                if channel == "serial"
                else f"Drive D{case['output_pin']} to {initial} at startup."
            )
            if channel == "serial":
                remedy += (
                    f" Each loop: read D{case['pin']}; if active, toggle then wait {period}ms as requested. "
                    "After that conditional, send the current state line."
                )
            return (
                False,
                f"누르기 전 {now}ms {channel} 초기값 기대 {initial}, 관측 {events[-1:]}. {remedy}",
                observations,
            )
    state = initial
    for count in (4, 2):
        start = now
        cursors = {name: len(events) for name, events in observations.items()}
        run(True, round((count - 0.55) * period))
        run(False, round(1.8 * period))
        expected = [(state + i + 1) % 2 for i in range(count)]
        for name, events in observations.items():
            changes = events[cursors[name] :]
            times = [e["ms"] - start for e in changes]
            # A UART line can appear after a requested wait and after bytes already queued.
            tolerance = tick + max(4, round(period * 0.035))
            first_slack = tolerance + (min(100, period // 3) if name == "serial" else 0)
            starts = (0, period) if name == "serial" else (0,)
            timing_ok = (
                times
                and any(abs(times[0] - t) <= first_slack for t in starts)
                and all(
                    abs(b - a - period) <= tolerance for a, b in zip(times, times[1:])
                )
            )
            if [e["state"] for e in changes] != expected or not timing_ok:
                first_action = (
                    f"The first active read must toggle BEFORE the {period}ms wait. "
                    f"For a {round((count - 0.55) * period)}ms hold there are {count} actions, "
                    f"starting at press+0ms, not press+{period}ms."
                )
                if case.get("wait_after_toggle"):
                    first_action += (
                        f" Remove the elapsed-time gate around the first toggle. In the active branch "
                        f"invert the stored state and call delay({period}) AFTER the inversion. "
                        "Leave the current-state output after this branch."
                    )
                return (
                    False,
                    (
                        f"D{case['pin']} {start}ms부터 길게 누르고 놓음, {name}: "
                        f"{period}ms마다 기대 {expected}, 관측 {changes[:8]}. "
                        f"{first_action} Keep the state after release."
                    ),
                    observations,
                )
        state = expected[-1]
    return (
        True,
        "길게 누르는 두 구간의 반전 횟수·간격과 버튼을 놓은 동안의 상태 유지를 확인했습니다.",
        observations,
    )


def _long_press_message(sim, case):
    threshold = case["hold_ms"]
    tolerance = max(3, min(25, threshold // 20))
    line_ms = (len(case["message"].encode("utf8")) + 2) * 10_000 / max(1, case["baud"])
    delivery = tolerance + round(line_ms) + 3
    events = [
        (False, threshold, 0),
        (True, threshold // 2, 0),
        (False, threshold + delivery, 0),
    ]
    for _ in range(2):
        events.extend(
            [
                (True, threshold - tolerance, 0),
                (True, tolerance + delivery, 1),
                (True, threshold + delivery, 0),
                (False, threshold + delivery, 0),
            ]
        )
    partial, now, observations = "", 0, []
    for pressed, duration, expected in events:
        _drive_button(sim, case, pressed)
        sim.run_ms(duration)
        now += duration
        lines = (partial + sim.drain()).split("\n")
        partial = lines.pop()
        actual = sum(line.removesuffix("\r") == case["message"] for line in lines)
        observations.append(dict(end_ms=now, pressed=pressed, messages=actual))
        if actual != expected:
            return (
                False,
                (
                    f"D{case['pin']} {now - duration:g}~{now:g}ms {'누름' if pressed else '놓음'}, "
                    f"{case['message']!r} 기대 {expected}회, 관측 {actual}회. "
                    f"Wait for {threshold}ms of continuous press; reset only on release."
                ),
                observations,
            )
    return (
        True,
        "짧은 누름·장시간 유지·다시 누름에서 시리얼 메시지의 시점과 횟수를 확인했습니다.",
        observations,
    )


def _observe(sim, case):
    kind = case["kind"]
    if kind == "held_toggle":
        return _held_toggle(sim, case)
    if kind == "press_pwm":
        return _press_pwm(sim, case)
    if kind == "long_press_message":
        return _long_press_message(sim, case)
    if kind == "pwm_level":
        readings = []
        for delay in (100, 200, 300):
            sim.run_ms(delay)
            readings.append(sim.duty(case["pin"]))
        passed = all(value in case["accepted"] for value in readings)
        return (
            passed,
            f"GPIO {case['pin']} PWM 기대 {case['accepted']}, 관측 {readings}",
            readings,
        )
    if kind in ("pwm_sequence", "led_group", "led_sequence"):
        return _timeline(sim, case)
    button = sim.pin(case["pin"])
    if kind == "pullup":
        sim.run_ms(150)
        controls = button.gpio_controls()
        passed = not controls.dir and bool(controls.pull_up)
        return (
            passed,
            f"GPIO {case['pin']} 내부 풀업 · 기대 INPUT_PULLUP, 관측 "
            + ("INPUT_PULLUP" if passed else "OUTPUT" if controls.dir else "INPUT"),
            bool(passed),
        )
    observed = []
    active = case["active"]
    for pressed in (False, True, False, True):
        level = active if pressed else 1 - active
        button.set_external_state("H" if level else "L")
        if kind == "button_serial":
            # Let buffered bytes from the preceding level drain, then inspect
            # complete numeric lines produced while this level stays constant.
            wait = min(1500, max(150, case["sample_ms"] * 3))
            sim.run_ms(wait)
            sim.drain()
            sim.run_ms(wait)
            numbers = [
                int(line) for line in sim.drain().splitlines() if line in ("0", "1")
            ]
            actual = sorted(set(numbers))
            expected = [case["pressed"] if pressed else case["released"]]
        else:
            sim.run_ms(250)
            message = case["message"]
            actual = sum(line.strip() == message for line in sim.drain().splitlines())
            expected = int(pressed)
        observed.append(actual)
        if actual != expected:
            label = (
                f'"{case["message"]}" 출력 횟수'
                if kind == "press_message"
                else "시리얼 출력값"
            )
            return (
                False,
                f"GPIO {case['pin']} {'누름' if pressed else '놓음'}(입력 {level}) {label} 기대 {expected}, 관측 {actual}",
                observed,
            )
    return True, "누름과 놓음을 반복해 시리얼 출력을 확인했습니다.", observed


def io_repair_prompt(validation):
    failed = [
        c
        for c in (validation.get("behavior") or {}).get("checks", [])
        if not c["passed"]
    ]
    if not failed:
        return ""
    details = [f"- {c['expected']['kind']}: {c['message']}" for c in failed]
    return (
        "FIRMWARE I/O MISMATCH: The sketch compiled. Correct the state changes, pin values "
        "and timing that produced these measurements. The next build will replay the same inputs.\n"
        + "\n".join(details)
    )


def check_built_behavior(build, contract, validation):
    cases = contract.get("behavior", [])
    if not cases:
        return
    report = {"status": "passed", "physical_hardware_tested": False, "checks": []}
    validation["behavior"] = report
    if build.get("fqbn") not in _SUPPORTED:
        report.update(
            status="unsupported",
            message="이 보드는 Uno/Nano ATmega328P 가상 실행 대상에 포함되지 않습니다.",
        )
        validation["warnings"].append(
            {"code": "behavior_unsupported", "message": report["message"]}
        )
        return
    try:
        elf = Path(build["artifact_dir"]) / "sketch.ino.elf"
        for case in cases:
            sim = UnoSimulation(elf)
            try:
                passed, message, observed = _observe(sim, case)
            finally:
                sim.close()
            result = {
                "expected": case,
                "passed": passed,
                "message": message,
                "observed": observed,
            }
            report["checks"].append(result)
            if not passed:
                report["status"] = "failed"
                validation["errors"].append(
                    {"code": "requested_behavior_mismatch", "message": message}
                )
    except (ImportError, OSError, ValueError, RuntimeError, KeyError) as exc:
        report.update(
            status="unavailable",
            message=f"Uno 가상 동작 검사를 실행하지 못했습니다. {exc}",
        )
        validation["errors"].append(
            {"code": "behavior_unavailable", "message": report["message"]}
        )
    validation["valid"] = not validation["errors"]
