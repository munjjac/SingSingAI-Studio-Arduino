"""Arduino-specific context: wiring is data, source is code, behavior is state.

These are generation instructions, not sketch templates or candidate rewrites.
Keep task-specific algorithms and all firmware implementation in the model.
"""
import json
import re


def debounce_requested(prompt):
    return bool(re.search(r'디바운|deboun',prompt,re.I) or (
        re.search(r'button|버튼|눌림',prompt,re.I) and
        re.search(r'입력[^.\n]{0,30}(?:안정|연속\s*유지)|(?:stable|continuous).*input|input.*(?:stable|continuous)',prompt,re.I)))


def wiring_context(assignments, board_id):
    from .boards import get_board
    board = get_board(board_id)
    aliases = board.get('pin_aliases', {})
    rows = []
    for row in assignments:
        pin = row['pin']
        literal = str(pin)
        if row.get('function') == 'adc' and board.get('target') == 'avr':
            literal = next((name for name, number in aliases.items() if name.startswith('A') and number == pin), literal)
        device = {'device_label': row.get('name') or row.get('id'), 'pin_value': literal, 'role': row.get('function')}
        if row.get('device') == 'dht11':
            device['role'] = 'DHT11 sensor data pin (Adafruit DHT.h)'
        elif row.get('function') == 'digital_in' and row.get('active_level') in (0, 1):
            device['pressed_level'] = 'HIGH' if row['active_level'] else 'LOW'
        if row.get('input_mode'):
            device['input_mode'] = row['input_mode']
        rows.append(device)
    return ('WIRING DATA (device_label is NOT a declared C++ identifier):\n' + json.dumps(rows, ensure_ascii=False) +
            '\nUse pin_value directly in Arduino calls, or explicitly declare your own pin constant in additions before use. '
            'Only variables actually shown in the source exist. Do not use a device label as a variable unless the source declares it.')


def pin_reminder(assignments, prompt):
    """Keep named pin bindings beside the final request, in its mention order."""
    rows=[]
    for row in assignments:
        name=str(row.get('name') or row.get('id') or '')
        match=re.search(r'(?<![\w])'+re.escape(name)+r'(?![\w])',prompt,re.I) if name else None
        if match:rows.append((match.start(),name,row['pin']))
    if not rows:return ''
    return '\nFINAL PHYSICAL PIN BINDINGS (metadata, not declarations): '+', '.join(f'{name} uses pin {pin}' for _,name,pin in sorted(rows))+'. Match each requested device to its own pin; NEVER assign pins by list/phase order.'


def input_setup_reminder(assignments, request):
    """Keep pin-specific setup and read instructions next to the final user request."""
    inputs = [row['pin'] for row in assignments if row.get('function') == 'digital_in' and row.get('device') != 'dht11']
    if not inputs or not re.search(r'버튼|스위치|디지털\s*입력|digitalRead|\b(?:button|switch|digital input)\b', request, re.I):
        return ''
    if len(inputs) == 1:
        from .arduino_wiring import requested_input_mode
        existing = next((r.get('input_mode') for r in assignments if r['pin']==inputs[0]), None)
        mode = requested_input_mode(request) or existing or 'INPUT'
        pin = inputs[0]
        setup = f'For digitalRead({pin}), include pinMode({pin}, {mode}); in setup(). Use the existing pin constant if declared.'
    else:
        setup = ('Pair every new digitalRead with an explicit pinMode for the same pin in setup(). '
                 'Assigned digital inputs: ' + ', '.join(map(str, inputs)) + '.')
    lines = [setup, 'Use the input mode specified by the circuit; preserve already configured inputs.']
    if re.search(r'시리얼|직렬\s*통신|\bserial\b', request, re.I):
        lines.append('Initialize the requested serial port in setup() before printing. Keep the existing baud rate or use the requested one; default to Serial.begin(9600) if neither is specified.')
    lines.append('When adding a button to existing code, include the updated setup() as well as loop() in the response. '
                 'Keep other pin setup and timing. Electrical pressed level and requested serial output are distinct. '
                 'An internal pull-up reads LOW while pressed; map that reading to the requested printed value. '
                 'For one message per press, detect the transition to the specified level, then re-arm on release.')
    return '\n' + '\n'.join(lines)


def dht11_guidance(assignments, request):
    pins = [str(row['pin']) for row in assignments if row.get('device') == 'dht11']
    if not pins or not re.search(r'DHT[ -]?11|온습도|온도|습도|humidity|temperature', request, re.I):
        return ''
    return ('\nDHT11 on pin ' + ', '.join(pins) + ': use the installed Adafruit <DHT.h>. '
            'Place the include and a global DHT object before setup, e.g. DHT dht(' + pins[0] + ', DHT11); '
            'DHT11 is the sensor type defined in DHT.h. In setup call dht.begin(); the library configures its data pin. '
            'Read humidity (%) with dht.readHumidity() and temperature (C) with dht.readTemperature(). '
            'For serial readings initialize Serial once and print the requested measured values only when valid (check isnan). '
            'Schedule sensor samples at least 2000 ms apart with a separate millis() timestamp so existing loop tasks keep running. '
            'Extend the existing loop() body: put the complete timed sensor read and Serial.print block directly after its existing calls. '
            'If the user requests a separate helper, supply its entire definition in the same response. '
            'Keep existing pin setup, loop calls, and other device behavior. Only DHT.h is needed.')


def helper_extraction_guidance(request, loop_alias=None, loop_source=''):
    if not re.search(r'함수(?:로|화|\s*(?:분리|추출))|(?:분리|나누|나눠|추출).{0,18}함수|'
                     r'\b(?:refactor|extract|split|factor out)\b[^.\n]{0,65}\b(?:functions?|helpers?)\b', request, re.I):
        return ''
    placement = (f'Put the new helper definitions in additions with after_block_id:"{loop_alias}" (after loop()). '
                 if loop_alias else 'Define the new helper functions after loop(). ')
    clock = re.search(r'\b(?:unsigned\s+long|uint32_t|auto)\s+(\w+)\s*=\s*millis\s*\(\s*\)\s*;', loop_source)
    timing = (' Keep ' + clock[1] + ' = millis() with its declaration in loop(). Pass ' + clock[1] +
              ' in each helper call that needs it. Start the corresponding definition with void helperName(unsigned long ' +
              clock[1] + '), using the same actual helper name as the call.' if clock else '')
    return ('\nFUNCTION EXTRACTION: Keep the original pin constants and setup in place. ' + placement +
            'This puts the definitions after the globals they use; Arduino supplies function prototypes in the .ino. '
            'Move each entire feature into its own helper, including its static state, timing and condition. '
            'The resulting loop should only obtain shared inputs and call the helpers. '
            'Keep pin numbers, pressed polarity, intervals, serial text and startup behavior exactly as in the source.' + timing)


def behavior_guidance(prompt):
    """Select short general rules without supplying code or fixed task answers."""
    rules = [
        'Implement every requested condition, boundary, initial state and preserved behavior. Do not invent extra thresholds, logging or features.',
        'A state needed on later loop() calls must persist (static local or file scope). Only transient readings belong in ordinary local variables.',
        'For .ino, Arduino.h is automatically supplied; do not add it. Keep required library includes. New declarations/includes go in additions, never a duplicate setup/loop.',
    ]
    for number, comparator in re.findall(r'(\d+(?:\.\d+)?)\s*(이상|이하|초과|미만)', prompt):
        rules.append(f'Original boundary {number} {comparator} means { {"이상": ">=", "이하": "<=", "초과": ">", "미만": "<"}[comparator]} {number}; preserve that exact comparison.')
    if re.search(r'매\s*loop|every\s+loop', prompt, re.I):
        rules.append('EVERY loop call means read and update immediately on each call. Do not add a timer, sampling interval or debounce unless explicitly requested.')
    if re.search(r'millis|타이머|간격|주기|interval|timer|period|\d\s*(?:ms|초|second|millisecond)', prompt, re.I):
        rules.append('Use unsigned elapsed-time subtraction >= interval. Each independently scheduled action needs its own last-action timestamp; update it only when that action runs. Preserve other timers during an interval change.')
    if re.search(r'켰다\s*껐다|켜졌다\s*꺼졌다',prompt):
        rules.append('Periodic ON/OFF alternation means toggle the persistent output state at each requested interval and HOLD it until the next interval. It does not mean a one-loop HIGH pulse followed by LOW in the timer else branch. Initialize the requested starting levels in setup.')
    if debounce_requested(prompt):
        rules.append('Debounce needs THREE distinct persistent values: previousRaw (input level), stableState (input level), rawChangedAt (unsigned time). Initialize both input states to the released level.\n  1. Read raw input. If raw != previousRaw, immediately update BOTH previousRaw and rawChangedAt. Never compare an input level to a timestamp.\n  2. If elapsed >= debounce AND raw != stableState, update stableState. Only here, if stableState equals the requested PRESSED level, toggle the output once.\n  3. Held input causes no further action; released input updates stableState without toggling. Do not restart rawChangedAt while raw remains unchanged.')
    elif re.search(r'button|버튼|눌', prompt, re.I) and re.search(r'토글|toggle|한\s*번|once|edge|(?:누르면|눌리면)\s*시리얼', prompt, re.I):
        rules.append('An action once per button press is an input transition, not a held level. Track previous input, update it on release, and act only on the requested active edge.')
    if re.search(r'히스테리|hyster|그\s*사이.*상태', prompt, re.I):
        rules.append('Hysteresis uses an upper ON boundary and lower OFF boundary. At/above the upper boundary set ON; at/below the lower set OFF. Between them leave the previous output unchanged. Never toggle based on sample delta or introduce a third threshold. Respect inclusive/exclusive comparisons exactly as requested.')
    if re.search(r'램프|fade|ramp|triangle|올리고.*내려|증가.*감소', prompt, re.I):
        rules.append('For a bidirectional ramp, persist both value and SIGNED step/direction. Apply the requested step magnitude, clamp at endpoints, and reverse there without an extra endpoint hold. Do not replace a multi-unit step with 1.')
    if re.search(r'이동\s*평균|moving\s*average|rolling\s*average', prompt, re.I):
        rules.append('A moving average keeps a circular sample buffer, running sum, bounded sample count and independent write index. After filling the window, keep overwriting the oldest sample on EVERY new sample; do not stop when count reaches the window size. Subtract the old sample before replacing it. When output must wait for a full window, guard Serial.println with count >= window size, NOT write index == 0. Never print a partial average during warm-up.')
    if re.search(r'정수[^.\n]{0,35}출력|integer[^.\n]{0,35}(?:print|output)|(?:print|output)[^.\n]{0,35}integer',prompt,re.I):
        rules.append('The requested output is an INTEGER. Print an integer-typed result (integer division for an integer average), not float/double or decimal text. Output the requested values on their own lines; do not add labels unless the request specifies labels.')
    if re.search(r'누르는\s*동안|while.*(?:held|pressed)', prompt, re.I) and not re.search(r'디바운|deboun|토글|toggle', prompt, re.I):
        rules.append('A held-level action reads input and applies the requested output each loop. Do not add edge detection, debounce or timing gates that delay release unless explicitly requested.')
        if re.search(r'\bHIGH\b',prompt) and re.search(r'led|출력',prompt,re.I):
            rules.append('Separate physical raw input from logical pressed. When pressed=LOW and output ON=HIGH, the output must be the OPPOSITE of the raw level: test raw==LOW, output HIGH while pressed and LOW when released. Never copy that active-LOW raw level directly to an active-HIGH LED.')
    if re.search(r'신호등|traffic', prompt, re.I):
        rules.append('A sequential phase machine needs a persistent CURRENT PHASE and ONE common phaseStarted timestamp. Do NOT use independent per-color timers. In each phase check only that phase duration; when it expires advance ONCE to the next phase, set its outputs and reset phaseStarted. Initialize the first phase outputs immediately in setup. Pin values must follow the WIRING labels, not their order in the list; declare named pin constants to avoid swapping colors. Check the sequence from time zero against every requested duration before returning the patch.')
    if re.search(r'숫자만|주소만|only.*(?:number|address)', prompt, re.I):
        rules.append('Output ONLY the requested values. Do not print labels, prefixes, headings, startup messages or completion messages.')
    if re.search(r'Serial\.(?:read|available)|시리얼.*명령|serial.*command', prompt, re.I):
        rules.append('Serial.read() returns a character code: compare character literals for textual commands, not numeric values. Only recognized commands change outputs; ignored input preserves state. Check availability without waiting in a blocking loop.')
        rules.append('Serial input ALSO requires Serial.begin(the exact requested baud rate) in setup before available/read. Receiving-only sketches still need this initialization; do not omit it because nothing is printed.')
    if re.search(r'서보|\bServo\b', prompt, re.I):
        rules.append('A Servo instance is an object, distinct from its numeric pin. Declare the object before setup and attach it to the configured pin; do not pass the object as the pin. Use the selected library interface.')
        rules.append('Servo.write(int) accepts the requested angle. Servo.h does NOT define MIN_ANGLE or MAX_ANGLE. Use the exact numeric angle range from the request, or declare your own bounds explicitly. Do not invent library constants.')
    return '\nARDUINO IMPLEMENTATION RULES:\n' + '\n'.join('- '+rule for rule in rules)


def repair_guidance(feedback, assignments):
    if not feedback: return ''
    missing = set(re.findall(r"'([A-Za-z_]\w*)' was not declared", feedback))
    labels = {str(row.get(key)) for row in assignments for key in ('name', 'id')}
    if missing & labels:
        return ('\nUNDECLARED WIRING LABEL: replace those labels with their pin_value from WIRING DATA, '
                'or add explicit pin declarations in additions. The device metadata does not declare C++ variables. '
                'Resubmit all needed edits against the ORIGINAL source; a rejected candidate was not saved.')
    if missing:
        return ('\nUNDECLARED SYMBOLS: '+', '.join(sorted(missing))+'. Check declaration order AND function scope: put new helpers after the original globals and pass any caller-local values as parameters. '
                'Check the supplied header API. Numeric bounds must be request values or explicitly declared constants, never invented library macros. '
                'Fix every unresolved name and resubmit the complete candidate against the original source.')
    return ''


def remap_guidance(contract):
    moves = [p for p in (contract or {}).get('pins', []) if p.get('previous_pin') is not None and p['previous_pin'] != p['pin']]
    if not moves: return ''
    return ('\nPIN MOVE REQUIRED: ' + '; '.join(f"{p.get('name') or p['id']}: {p['previous_pin']} -> {p['pin']}" for p in moves) +
            '. Update EVERY affected pin reference: setup initialization, loop reads/writes and ALL command/conditional branches, '
            'or the existing shared pin constant. Changing setup alone leaves the old output active. Preserve other devices and timing.')
