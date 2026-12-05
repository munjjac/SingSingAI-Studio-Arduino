"""Bounded checks of direct Arduino API initialization in reachable functions.

This follows named helper calls and literal/constant arguments. It does not
prove conditional paths, callbacks, library internals or electrical behavior.
"""
import re
from tree_sitter import Language, Parser
import tree_sitter_cpp


def inspect_initialization(clean, constants, assignments):
    data = clean.encode()
    tree = Parser(Language(tree_sitter_cpp.language())).parse(data)
    def text(node): return data[node.start_byte:node.end_byte].decode() if node else ''
    def descend(node):
        yield node
        for child in node.named_children:
            yield from descend(child)
    nodes = list(descend(tree.root_node))
    definitions = {}
    for node in nodes:
        if node.type == 'init_declarator':
            name = text(node.child_by_field_name('declarator'))
            definitions.setdefault(name, []).append(text(node.child_by_field_name('value')))
        elif node.type == 'preproc_def':
            definitions.setdefault(text(node.child_by_field_name('name')), []).append(text(node.child_by_field_name('value')))
    def resolve(value, bindings, seen=()):
        value = value.strip()
        if value in bindings: return bindings[value]
        if re.fullmatch(r'(?:0x[\da-fA-F]+|\d+)[uUlL]*', value):
            return int(re.sub(r'[uUlL]+$', '', value), 16 if value.startswith('0x') else 10)
        if value.startswith('(') and value.endswith(')'): return resolve(value[1:-1], bindings, seen)
        values = set(definitions.get(value, []))
        if len(values) == 1 and value not in seen: return resolve(values.pop(), bindings, (*seen, value))
        if not values: return {'OUTPUT':1, 'INPUT':0, 'INPUT_PULLUP':2, **constants}.get(value)
        return None
    functions = {}
    for node in nodes:
        if node.type != 'function_definition': continue
        declarator = node.child_by_field_name('declarator')
        if declarator is None: continue
        fn = next((n for n in descend(declarator) if n.type == 'function_declarator'), None)
        if fn is None: continue
        name = text(fn.child_by_field_name('declarator'))
        parameters = fn.child_by_field_name('parameters')
        names = [text(p.child_by_field_name('declarator')) for p in parameters.named_children if p.type == 'parameter_declaration'] if parameters else []
        functions.setdefault(name, []).append((names, node.child_by_field_name('body')))
    def events(name, bindings=None, stack=()):
        if name in stack or len(stack) >= 16 or len(functions.get(name, [])) != 1: return
        _, body = functions[name][0]
        if body is None: return
        bindings = bindings or {}
        for node in descend(body):
            if node.type != 'call_expression': continue
            called = text(node.child_by_field_name('function'))
            arguments = node.child_by_field_name('arguments')
            args = [text(n) for n in arguments.named_children if n.type != 'comment'] if arguments else []
            if len(functions.get(called, [])) == 1:
                parameters, _ = functions[called][0]
                local = {p: resolve(a, bindings) for p, a in zip(parameters, args)}
                yield from events(called, local, (*stack, name))
            else:
                yield called, [resolve(a, bindings) for a in args]
    outputs = {int(row['pin']) for row in assignments if row.get('function') in ('digital_out', 'pwm', 'spi_cs')}
    # Without typed metadata, preserve compatibility while checking direct
    # writes to known pins. Explicit input pullup writes are not outputs.
    outputs.update(int(row['pin']) for row in assignments if not row.get('function') and 'pin' in row)
    modes, serial_ready, errors = {}, set(), {}
    for called, args in [*events('setup'), *events('loop')]:
        pin = args[0] if args else None
        if called == 'pinMode' and len(args) > 1 and pin is not None: modes[pin] = args[1]
        elif called == 'analogWrite' and pin is not None: modes[pin] = 1
        elif called == 'digitalWrite' and pin in outputs and modes.get(pin) != 1:
            errors[('output', pin)] = {'code':'missing_output_initialization', 'message':f'GPIO {pin} 출력 초기화가 없습니다. Initialize pinMode({pin}, OUTPUT) in setup() BEFORE digitalWrite; update setup and loop together.'}
        serial = re.fullmatch(r'(Serial\d*)\.(begin|print|println|printf|write|available|read|peek|readBytes|readString|readStringUntil)', called)
        if serial:
            port, action = serial.groups()
            if action == 'begin': serial_ready.add(port)
            elif port not in serial_ready:
                errors[('serial', port)] = {'code':'missing_serial_initialization', 'message':f'{port} 초기화가 없습니다. Call {port}.begin(the requested baud rate) in setup() before receiving or printing.'}
    return list(errors.values())
