"""Narrow deterministic Arduino bug checks, not general behavior verification."""
import re
from tree_sitter import Language, Parser
import tree_sitter_cpp


def polarity_errors(source,prompt):
    """Only a direct raw-input copy with explicitly opposite requested levels."""
    active_low=re.search(r'(?:누르면|눌림은|눌림이)[^.\n]{0,12}LOW|LOW\s*(?:when\s+pressed|일\s*때.*눌)|pressed\s*(?:=|is)\s*LOW',prompt,re.I)
    output_high=re.search(r'(?:led|LED|출력)[^.\n]{0,40}HIGH|누르는\s*동안[^.\n]{0,30}HIGH',prompt,re.I)
    if not(active_low and output_high):return []
    from .codecheck import code_only
    clean=code_only(source)
    direct=re.search(r'void\s+loop\s*\(\s*(?:void)?\s*\)\s*\{\s*(?:int|bool|byte|uint8_t)\s+(\w+)\s*=\s*digitalRead\s*\([^()]+\)\s*;\s*digitalWrite\s*\([^,]+,\s*\1\s*\)\s*;\s*\}',clean)
    if direct:
        return [{'code':'button_output_polarity','message':'BUTTON_OUTPUT_POLARITY: copying the raw button level reverses the requested behavior. The request says pressed=LOW but LED on=HIGH. Test raw == LOW and output HIGH when pressed, LOW when released. Do not directly write the raw level to the LED.'}]
    return []


def debounce_errors(source, prompt):
    """Detect a reset-on-every-unstable-read timer that can never expire.

    Restrict the rule to a top-level raw != previous branch with a sole time
    assignment, no unconditional previous update, and the same comparison
    nested in a subsequent elapsed-time gate. Other algorithms are untested.
    """
    from .arduino_prompt import debounce_requested
    if not debounce_requested(prompt):return []
    data=source.encode();root=Parser(Language(tree_sitter_cpp.language())).parse(data).root_node
    if root.has_error:return []  # Syntax/compiler diagnostics handle these candidates.
    def text(n):return data[n.start_byte:n.end_byte].decode() if n else ''
    def walk(n):
        yield n
        for c in n.named_children:yield from walk(c)
    errors=[]
    time_names=set()
    for n in walk(root):
        if n.type not in ('assignment_expression','init_declarator'):continue
        rhs=n.child_by_field_name('right') or n.child_by_field_name('value')
        lhs=n.child_by_field_name('left') or n.child_by_field_name('declarator')
        if rhs and re.fullmatch(r'millis\s*\(\s*\)',text(rhs)):time_names.add(text(lhs))
    if not re.search(r'초과|strictly|greater than|more than|(?<![<>=])>(?!=)',prompt,re.I):
        for n in walk(root):
            if n.type!='binary_expression' or text(n.child_by_field_name('operator'))!='>':continue
            left=text(n.child_by_field_name('left'))
            right=text(n.child_by_field_name('right'))
            # Do not change an unrelated timer elsewhere in the same sketch.
            if not re.search(r'deboun|stable|filter',right,re.I):continue
            if '-' in left and (re.search(r'\bmillis\s*\(',left) or any(re.search(r'\b'+re.escape(t)+r'\b',left) for t in time_names)):
                errors.append({'code':'debounce_boundary','message':'DEBOUNCE_BOUNDARY: the requested stable interval is reached at equality. Use elapsed >= debounceInterval, not elapsed > debounceInterval. Preserve the raw/stable state algorithm, pins and pressed-edge behavior.'})
                break
    for fn in root.named_children:
        if fn.type!='function_definition':continue
        body=fn.child_by_field_name('body')
        if body is None:continue
        statements=[n for n in body.named_children if n.type!='comment']
        raw_names=set()
        for n in walk(body):
            if n.type not in ('assignment_expression','init_declarator'):continue
            rhs=n.child_by_field_name('right') or n.child_by_field_name('value')
            lhs=n.child_by_field_name('left') or n.child_by_field_name('declarator')
            if rhs and re.fullmatch(r'digitalRead\s*\([^()]*\)',text(rhs)):raw_names.add(text(lhs))
        for branch in statements:
            if branch.type!='if_statement':continue
            pair=re.fullmatch(r'\(\s*(\w+)\s*!=\s*(\w+)\s*\)',text(branch.child_by_field_name('condition')))
            if not pair:continue
            previous=set(pair.groups())-raw_names
            if len(previous)!=1 or not set(pair.groups()).intersection(raw_names):continue
            action=branch.child_by_field_name('consequence')
            assignments=[n for n in walk(action) if n.type=='assignment_expression']
            if len(assignments)!=1:continue
            timer=text(assignments[0].child_by_field_name('left'))
            if timer in previous and re.fullmatch(r'millis\s*\(\s*\)',text(assignments[0].child_by_field_name('right'))):
                return errors+[{'code':'debounce_state_time_mix','message':f'DEBOUNCE_STATE_TIME_MIX: digitalRead returns HIGH/LOW but the comparison uses {timer}, a millis timestamp. Compare raw input to a separate previousRaw initialized to the released level, not a timestamp. Use distinct previousRaw, stableState and rawChangedAt; update previousRaw immediately when raw changes, then after elapsed >= debounce accept stableState. Toggle only when the accepted state equals the active/pressed level.'}]
            if timer in pair.groups():continue
            # An immediate raw-state update anywhere at loop scope makes this
            # pattern valid; leave more elaborate control flow unclassified.
            outer_updates=[n for n in statements if n.type=='expression_statement' and any(
                x.type=='assignment_expression' and text(x.child_by_field_name('left')) in previous for x in walk(n))]
            if outer_updates:continue
            for gate in statements:
                if gate.start_byte<=branch.end_byte or gate.type!='if_statement':continue
                condition=text(gate.child_by_field_name('condition'))
                if not re.search(r'-\s*'+re.escape(timer)+r'\b',condition) or not re.search(r'>=?',condition):continue
                for inner in walk(gate.child_by_field_name('consequence')):
                    if inner.type!='if_statement':continue
                    again=re.fullmatch(r'\(\s*(\w+)\s*!=\s*(\w+)\s*\)',text(inner.child_by_field_name('condition')))
                    if again and set(again.groups())==set(pair.groups()):
                        return errors+[{'code':'debounce_timer_reset','message':f'DEBOUNCE_TIMER_RESET: {timer} is reset on every unstable read, so the elapsed-time gate never opens. Use separate persistent previousRaw and stableState. Immediately update previousRaw in the raw-change branch with the timestamp; only update stableState after elapsed >= debounce. Toggle only on the accepted pressed edge, never on release. Resubmit the complete corrected loop.'}]
    return errors
