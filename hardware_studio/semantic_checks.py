"""Bounded source/requirement checks, not a general C or hardware verifier.

Checks are deterministic and never execute native code. Concrete integer cases
use a deliberately small, loop-free signed-int C subset; unsupported constructs
are reported as untested rather than guessed. Hardware rules inspect only new
or changed functions so an unrelated edit does not rewrite legacy code.
"""
import re
from tree_sitter import Language, Parser
import tree_sitter_c
from .idf_codegen import source_without_comments


def tree(text):
    data=text.encode('utf8')
    return data, Parser(Language(tree_sitter_c.language())).parse(data).root_node


def walk(node):
    yield node
    for child in node.named_children:
        yield from walk(child)


def text(data,node):
    return data[node.start_byte:node.end_byte].decode('utf8') if node else ''


def functions(source):
    data,root=tree(source)
    return {text(data,n.child_by_field_name('declarator').child_by_field_name('declarator')):(data,n)
            for n in root.named_children if n.type=='function_definition' and n.child_by_field_name('declarator')}


def macro_errors(source):
    """Conflicting unconditional definitions; #undef resets a definition.

    Conditional branches are intentionally not evaluated. Identical repeated
    definitions and a deliberate #undef/redefine are valid C and are allowed.
    Files are checked independently, never concatenated translation units.
    """
    data,root=tree(source);seen={};errors=[]
    for node in root.named_children:
        if node.type=='preproc_call' and re.match(r'#\s*undef\b',text(data,node)):
            m=re.search(r'undef\s+(\w+)',text(data,node))
            if m:seen.pop(m[1],None)
        if node.type not in ('preproc_def','preproc_function_def'):continue
        name=text(data,node.child_by_field_name('name'))
        # Preserve literal contents and preprocessing-token boundaries. A space
        # inside "a b" must never become indistinguishable from "ab".
        value=tuple(re.findall(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|[A-Za-z_]\w*|\d+|##|<<=?|>>=?|\+\+|--|->|&&|\|\||[!<>=+*/%&|^-]=|[^\s]',source_without_comments(text(data,node))))
        if name in seen and seen[name]!=value:
            errors.append({'code':'conflicting_macro','message':f'CONFLICTING_MACRO {name}: 서로 다른 중복 정의가 있습니다. 기존 정의를 제자리에서 수정하고 새 중복 정의를 제거하세요. Do not append another #define; the last definition overrides the requested value.'})
        seen[name]=value
    return errors


class Unsupported(ValueError): pass
class Returned(Exception):
    def __init__(self,value):self.value=value


def scalar_call(data,fn,arg):
    """Evaluate only loop-free signed-int expressions/statements, with bounds."""
    forbidden={'call_expression','while_statement','for_statement','do_statement','switch_statement','goto_statement',
               'pointer_declarator','array_declarator','subscript_expression','field_expression','update_expression','sizeof_expression'}
    if any(n.type in forbidden for n in walk(fn)):raise Unsupported('unsupported C construct')
    if text(data,fn.child_by_field_name('type')) != 'int':raise Unsupported('requires signed int return')
    decl=fn.child_by_field_name('declarator');params=decl.child_by_field_name('parameters')
    params=[p for p in params.named_children if p.type=='parameter_declaration'] if params else []
    if len(params)!=1 or text(data,params[0].child_by_field_name('type'))!='int':raise Unsupported('requires one signed int argument')
    param=params[0].child_by_field_name('declarator')
    if param is None or param.type!='identifier':raise Unsupported('parameter shape')
    env={text(data,param):arg};steps=0
    def checked(value):
        if not -(2**31)<=value<2**31:raise Unsupported('signed integer overflow in evaluated expression')
        return value
    def expr(n):
        nonlocal steps
        steps+=1
        if steps>2048:raise Unsupported('evaluation bound')
        kind=n.type
        if kind=='number_literal':
            raw=text(data,n)
            if not re.fullmatch(r'(?:0[xX][0-9a-fA-F]+|0|[1-9]\d*)',raw):raise Unsupported('literal type')
            return checked(int(raw,16 if raw.lower().startswith('0x') else 10))
        if kind in ('true','false'):return int(kind=='true')
        if kind=='identifier':
            name=text(data,n)
            if name not in env:raise Unsupported('unknown/global identifier '+name)
            return env[name]
        if kind=='parenthesized_expression':return expr(n.named_children[0])
        if kind=='conditional_expression':return expr(n.child_by_field_name('consequence') if expr(n.child_by_field_name('condition')) else n.child_by_field_name('alternative'))
        if kind=='unary_expression':
            op=text(data,n.child_by_field_name('operator'));v=expr(n.child_by_field_name('argument'))
            if op=='!':return int(not v)
            if op=='-':return checked(-v)
            if op=='+':return v
            raise Unsupported('unary operator')
        if kind=='binary_expression':
            op=text(data,n.child_by_field_name('operator'));a=expr(n.child_by_field_name('left'))
            if op=='&&' and not a:return 0
            if op=='||' and a:return 1
            b=expr(n.child_by_field_name('right'))
            if op in ('==','!=','<','<=','>','>='):return int({'==':a==b,'!=':a!=b,'<':a<b,'<=':a<=b,'>':a>b,'>=':a>=b}[op])
            if op=='&&':return int(bool(a) and bool(b))
            if op=='||':return int(bool(a) or bool(b))
            if op=='+':return checked(a+b)
            if op=='-':return checked(a-b)
            if op=='*':return checked(a*b)
            if op in ('/','%'):
                if not b:raise Unsupported('division by zero')
                q=abs(a)//abs(b)*(1 if (a>=0)==(b>=0) else -1)
                return checked(q if op=='/' else a-q*b)
            raise Unsupported('binary operator')
        if kind=='assignment_expression':
            left=n.child_by_field_name('left');op=text(data,n.child_by_field_name('operator'))
            if left.type!='identifier' or text(data,left) not in env or op!='=':raise Unsupported('assignment')
            env[text(data,left)]=expr(n.child_by_field_name('right'));return env[text(data,left)]
        raise Unsupported(kind)
    def stmt(n):
        if n is None:return
        if n.type=='comment':return
        if n.type=='compound_statement':
            old_keys=set(env)
            for child in n.named_children:stmt(child)
            for key in set(env)-old_keys:env.pop(key)
        elif n.type=='return_statement':
            values=[c for c in n.named_children if c.type!='comment']
            if len(values)!=1:raise Unsupported('return without scalar value')
            raise Returned(expr(values[0]))
        elif n.type=='if_statement':stmt(n.child_by_field_name('consequence') if expr(n.child_by_field_name('condition')) else n.child_by_field_name('alternative'))
        elif n.type=='else_clause':
            for child in n.named_children:stmt(child)
        elif n.type=='expression_statement':
            for child in n.named_children:expr(child)
        elif n.type=='declaration':
            if any(c.type=='storage_class_specifier' for c in n.named_children):raise Unsupported('persistent/local storage')
            if text(data,n.child_by_field_name('type'))!='int':raise Unsupported('local type')
            for d in n.named_children:
                if d.type=='init_declarator':
                    name=text(data,d.child_by_field_name('declarator'))
                    if name in env:raise Unsupported('shadowed local')
                    env[name]=expr(d.child_by_field_name('value'))
                elif d.type not in ('primitive_type','type_qualifier'):raise Unsupported('uninitialized/local declaration')
        else:raise Unsupported(n.type)
    try:stmt(fn.child_by_field_name('body'))
    except Returned as result:return result.value
    raise Unsupported('no return')


def behavior_contracts(files,prompt):
    """Only unambiguous named-function numeric examples / interval clauses."""
    known={name for p,s in files.items() if p.endswith('.c') for name in functions(s)}
    named=[name for name in known if re.search(r'(?<![A-Za-z0-9_])'+re.escape(name)+r'(?![A-Za-z0-9_])',prompt)]
    if len(named)!=1:return []
    cases={}
    # A quoted counterexample is not an expected result.
    if re.search(r'예\s*:|example[s]?\s*:',prompt,re.I) and not re.search(r'잘못|오류|wrong|incorrect',prompt,re.I):
        for a,b in re.findall(r'(-?\d+)\s*(?:→|->)\s*(-?\d+)',prompt):cases[int(a)]=int(b)
    bounds=re.search(r'(-?\d+)\s*[~～]\s*(-?\d+)',prompt)
    multiple=re.search(r'(\d+)\s*(?:의\s*)?배수',prompt)
    special=re.search(r'(\d+)\s*(?:다음(?:에는?|은)?|이면)\s*(\d+)',prompt)
    subtract=re.search(r'(\d+)\s*(?:을|를)?\s*빼',prompt) or re.search(r'\b[A-Za-z_]\w*\s*-\s*(\d+)',prompt)
    outside=re.search(r'그\s*외[^.\n]{0,25}?(\d+)\s*(?:을|를)?\s*반환',prompt)
    if bounds and multiple and special and subtract:
        lo,hi=map(int,bounds.groups());m=int(multiple[1]);reset,value=map(int,special.groups());step=int(subtract[1])
        if 0<m<=100000 and 0<=hi-lo<=10000:
            valid=[x for x in range(lo,hi+1) if x%m==0]
            if len(valid)<=128:
                cases.update({x:value if x==reset else x-step for x in valid})
                if outside:
                    for x in (lo-1,lo+1,hi-1,hi+1,0,-1):
                        if not(lo<=x<=hi and x%m==0):cases[x]=int(outside[1])
    if not cases or len(cases)>128 or any(abs(x)>1000000 or abs(y)>1000000 for x,y in cases.items()):return []
    return [{'function':named[0],'cases':[{'input':x,'expected':y} for x,y in sorted(cases.items())],
             'scope':'explicit numeric examples / bounded interval conditions; signed-int scalar C subset'}]


def hardware_errors(source,prompt=''):
    """Narrow structural hazards found in real generation; no name-specific fix."""
    clean=source_without_comments(source);errors=[]
    encoded,syntax=tree(clean)
    for literal in sorted((n for n in walk(syntax) if n.type=='string_literal'),key=lambda n:n.start_byte,reverse=True):
        encoded=encoded[:literal.start_byte]+re.sub(rb'[^\r\n]',b' ',encoded[literal.start_byte:literal.end_byte])+encoded[literal.end_byte:]
    clean=encoded.decode('utf8')
    # A level-and-cooldown check repeats while held; it cannot implement a
    # requested debounced edge. Limit this rule to the observed single-if form.
    if re.search(r'상승\s*에지|rising\s*edge|길게[^.\n]*한\s*번',prompt,re.I):
        raw=re.search(r'\b(?:bool|int)\s+(\w+)\s*=\s*gpio_get_level\s*\([^;]+\)\s*;',clean)
        if raw and len(re.findall(r'\bif\s*\(',clean))==1:
            cooldown=re.search(r'\bif\s*\(\s*'+re.escape(raw[1])+r'\s*&&\s*\(*\s*(now\w*)\s*-\s*(\w+)\s*\)*\s*>=',clean)
            if cooldown and re.search(r'\b'+re.escape(cooldown[2])+r'\s*=\s*'+re.escape(cooldown[1])+r'\s*;',clean) and re.search(r'\breturn\s+true\s*;',clean):
                errors.append({'code':'level_repeats_edge','message':'LEVEL_REPEATS_EDGE: 현재 입력이 HIGH이고 시간이 지났다는 조건만으로는 누르는 동안 반복 발생합니다. Track previous raw level, stable level, and raw-change time. After the raw level stays unchanged for debounce_ms and differs from the stable level, update stable level and return true ONLY for the active edge. Update release state too; held input must not repeat.'})
    params=[text(encoded,n.child_by_field_name('declarator')) for n in walk(syntax) if n.type=='parameter_declaration']
    clock_args=[p for p in params if re.search(r'^(?:now|interval)(?:_ms)?$',p)]
    brightness_limit=re.search(r'(?:밝기|brightness)[^.\n]{0,30}?(\d+)\s*[~～-]\s*(\d+)[^.\n]{0,25}?(?:제한|limit|clamp)',prompt,re.I)
    if brightness_limit and 'led_strip_set_pixel' in clean:
        for param in params:
            if not re.fullmatch(r'(?:brightness|bright|level)',param,re.I):continue
            # Reject the observed unchecked pass-through only. More complex
            # clamps stay subject to executable boundary tests.
            guarded=re.search(r'\b'+re.escape(param)+r'\s*(?:[<>]=?|=(?!=))',clean)
            if not guarded:
                lo,hi=brightness_limit.groups()
                errors.append({'code':'unbounded_brightness','message':f'UNBOUNDED_BRIGHTNESS: the public pixel API passes {param} through without enforcing the requested {lo}..{hi} range. Clamp this argument inside the API before selecting RGB values, including inputs below {lo} and above {hi}. Caller scaling alone does not enforce the API boundary.'})
    if len(clock_args)==2 and 'gpio_set_level' in clean and all(len(re.findall(r'\b'+re.escape(p)+r'\b',clean))==1 for p in clock_args):
        errors.append({'code':'ignored_timer_arguments','message':'IGNORED_TIMER_ARGUMENTS: now/interval 인자를 받지만 사용하지 않고 매번 GPIO를 바꿉니다. Use both arguments to gate transitions with unsigned elapsed time >= interval, preserving last transition time. A call before the interval must not toggle the LED.'})
    if re.search(r'\b(?:now\w*|\w*time\w*|\w*tick\w*|\w+_ms)\s*%\s*\w+\s*\)*\s*==\s*0',clean,re.I) and re.search(r'\bgpio_set_level\s*\(',clean):
        errors.append({'code':'timestamp_modulo','message':'TIMESTAMP_MODULO: 타이머의 나머지가 0인 순간에만 GPIO를 바꾸면 늦은 호출에서 동작이 누락됩니다. Store the last transition time and compare unsigned elapsed time >= interval; update that time only on a transition. Preserve unrelated behavior.'})
    # String-to-int accumulation in an unbounded pointer loop must check the
    # range BEFORE multiplication. A final range test is too late.
    if re.search(r'\bchar\s*\*',clean) and re.search(r'\bwhile\s*\(',clean):
        match=re.search(r'\b(\w+)\s*=\s*\1\s*\*\s*10\s*\+[^;]+;',clean)
        if match and re.search(r"-\s*'0'",match[0]):
            accumulator=match[1];prefix=clean[:match.start()];loop=prefix[prefix.rfind('while'):]
            guarded=bool(re.search(r'\bif\s*\([^;{}]*\b'+re.escape(accumulator)+r'\s*(?:>|>=)[^;{}]*\)[\s\S]*?\breturn\b',loop))
            if re.search(r'\bint\s+'+re.escape(accumulator)+r'\b',clean) and not guarded:
                errors.append({'code':'decimal_overflow','message':f'DECIMAL_OVERFLOW {accumulator}: 범위를 마지막에만 확인하면 정수 오버플로가 먼저 발생합니다. Check the allowed maximum BEFORE accumulator*10+digit, including its final digit. Preserve NULL/empty/non-digit rejection and leading zero behavior. Inputs 4294967296 and 4294967297 must not wrap to 0 or 1.'})
    if 'adc_oneshot_read' in clean:
        recurrence=re.search(r'\b(\w+)\s*=\s*\(\s*\1\s*\*\s*\d+\s*\+\s*(\w+)\s*\)\s*/',clean)
        if recurrence:
            state,raw=recurrence.groups()
            data,root=tree(clean)
            for branch in (n for n in walk(root) if n.type=='if_statement' and n.start_byte<recurrence.start()):
                body=text(data,branch.child_by_field_name('consequence'))
                if re.search(r'\breturn\s+'+re.escape(raw)+r'\s*;',body) and not re.search(r'\b'+re.escape(state)+r'\s*=\s*'+re.escape(raw)+r'\s*;',body):
                    errors.append({'code':'filter_initial_state','message':f'FILTER_INITIAL_STATE: 첫 샘플 반환 전에 {state} = {raw}로 필터 상태도 초기화하세요. A constant nonzero input must remain constant on the second sample; update the initialized flag and return the initialized state.'})
                    break
    return errors


def inspect_semantics(before,after,prompt):
    errors=[];checks=[];untested=[]
    for path,source in after.items():
        if not path.endswith(('.c','.h')) or source==before.get(path):continue
        errors.extend({**e,'path':path} for e in macro_errors(source))
        old=functions(before.get(path,''))
        encoded,root=tree(source)
        seen=set()
        for fn in (n for n in root.named_children if n.type=='function_definition'):
            name=text(encoded,fn.child_by_field_name('declarator').child_by_field_name('declarator'))
            if name in seen:
                errors.append({'code':'duplicate_function','path':path,'message':f'EXISTING_FUNCTION {name}: 함수가 이미 존재합니다. REMOVE the duplicate function from additions. Keep its existing definition unchanged and replace only the requested existing function. Do not recreate initialization helpers.'})
            seen.add(name)
        for name,(data,fn) in functions(source).items():
            if name in old and text(data,fn)==text(*old[name]):continue
            errors.extend({**e,'path':path,'function':name} for e in hardware_errors(text(data,fn),prompt))
    for contract in behavior_contracts(after,prompt):
        matches=[(p,*functions(s)[contract['function']]) for p,s in after.items() if p.endswith('.c') and contract['function'] in functions(s)]
        if len(matches)!=1:continue
        path,data,fn=matches[0];observed=[]
        try:
            for case in contract['cases']:
                observed.append({**case,'actual':scalar_call(data,fn,case['input'])})
        except Unsupported as exc:
            untested.append({'function':contract['function'],'reason':str(exc)});continue
        bad=[row for row in observed if row['actual']!=row['expected']]
        checks.append({'function':contract['function'],'passed':not bad,'cases':observed})
        if bad:
            samples='; '.join(f"{contract['function']}({c['input']}) -> {c['actual']}, expected {c['expected']}" for c in bad[:5])
            errors.append({'code':'behavior_contract','path':path,'message':'BEHAVIOR_CONTRACT: '+samples+'. Preserve every requested range, multiple/divisibility, special case and fallback condition. Check special/reset cases BEFORE a general range branch returns: an else-if after that return is unreachable for values already included in the range. Correct the actual branches, not only comments.'})
    return {'valid':not errors,'errors':errors,'checks':checks,'untested':untested,
            'scope':'bounded source hazards and explicit scalar examples; not full C execution or physical hardware verification'}
