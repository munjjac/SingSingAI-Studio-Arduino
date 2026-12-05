"""Generate only a feature's local state, initialization and polling statements.

The caller is assembled from AST insertion points. Earlier statements remain
byte-identical except explicitly selected module-call arguments.
"""
import json
import re
from .semantic_checks import tree,walk,text
from .idf_codegen import source_without_comments


def layout(plan):
    selected=[(alias,b) for alias,b in plan['aliases'].items() if b['kind']=='function' and b['qualified_name']=='app_main']
    if len(selected)!=1:return None
    alias,block=selected[0];source=block['text'];data,root=tree(source)
    functions=[n for n in root.named_children if n.type=='function_definition']
    if len(functions)!=1:return None
    body=functions[0].child_by_field_name('body')
    statements=[n for n in body.named_children if n.type!='comment']
    result={'alias':alias,'source':source,'data':data,'body':body,'bindings':{},'clock':'now_ms'}
    if not statements:return {**result,'empty':True,'state_context':'','loop_context':''}
    loops=[n for n in statements if n.type in ('while_statement','for_statement')]
    if len(loops)!=1:return None
    loop=loops[0];loop_body=loop.child_by_field_name('body')
    if not loop_body or loop_body.type!='compound_statement':return None
    condition=source_without_comments(text(data,loop.child_by_field_name('condition'))).strip('() \r\n\t')
    if condition not in ('','1','true'):return None
    waits=[n for n in loop_body.named_children if n.type=='expression_statement' and
           re.fullmatch(r'\s*vTaskDelay\s*\([\s\S]*\)\s*;\s*',text(data,n))]
    if len(waits)!=1:return None
    clock=None
    for n in walk(loop_body):
        if n.type=='init_declarator' and 'esp_timer_get_time' in text(data,n):
            clock=text(data,n.child_by_field_name('declarator'))
    if not clock:return None
    public={a['name'] for a in plan.get('public_apis',[])}
    for call in (n for n in walk(loop_body) if n.type=='call_expression'):
        name=text(data,call.child_by_field_name('function'))
        if name not in public:continue
        args=call.child_by_field_name('arguments')
        values=[text(data,n) for n in args.named_children if n.type!='comment']
        result['bindings']['C'+str(len(result['bindings'])+1)]={'name':name,'arguments':values,'start':call.start_byte,'end':call.end_byte}
    return {**result,'empty':False,'loop':loop,'poll_at':waits[0].start_byte,'clock':clock,
            'state_context':source_without_comments(data[body.start_byte+1:loop.start_byte].decode()),
            'loop_context':source_without_comments(data[loop_body.start_byte+1:waits[0].start_byte].decode())}


def periodic_interval(plan,request=None):
    frame=layout(plan)
    if frame is None:return None
    preserved={v['name'] for v in frame['bindings'].values()}
    if set(plan.get('timed_apis',[]))-preserved:return None
    request=request if request is not None else plan.get('implementation_request','')
    patterns=(r'(\d+)\s*(?:ms|밀리초)\s*(?:마다|간격)',r'매\s*(\d+)\s*(?:ms|밀리초)',r'every\s+(\d+)\s*(?:ms|milliseconds?)\b')
    values={int(value) for pattern in patterns for value in re.findall(pattern,request,re.I)}
    return next(iter(values)) if len(values)==1 and 0<next(iter(values))<=86400000 else None


def verified_periodic_poll(pieces,clock,period):
    """Reuse an already correct simple timer instead of wrapping it twice."""
    data,root=tree('void slot(void){'+pieces['poll']+'}')
    body=root.named_children[0].child_by_field_name('body')
    statements=[n for n in body.named_children if n.type!='comment']
    if len(statements)!=1 or statements[0].type!='if_statement':return False
    branch=statements[0]
    if branch.child_by_field_name('alternative'):return False
    def unwrap(node):
        while node and node.type=='parenthesized_expression':node=node.named_children[0]
        return node
    condition=unwrap(branch.child_by_field_name('condition'))
    if condition.type!='binary_expression' or text(data,condition.child_by_field_name('operator'))!='>=':return False
    right=unwrap(condition.child_by_field_name('right'))
    if not re.fullmatch(str(period)+r'[uUlL]*',text(data,right)):return False
    left=unwrap(condition.child_by_field_name('left'))
    if left.type=='cast_expression':
        if text(data,left.child_by_field_name('type'))!='uint32_t':return False
        left=unwrap(left.child_by_field_name('value'))
    if left.type!='binary_expression' or text(data,left.child_by_field_name('operator'))!='-':return False
    if text(data,left.child_by_field_name('left'))!=clock:return False
    timer=text(data,left.child_by_field_name('right'))
    if not re.fullmatch(r'[A-Za-z_]\w*',timer):return False
    state_data,state_root=tree('void slot(void){'+pieces['state']+'}')
    declarations=[n for n in walk(state_root) if n.type=='declaration' and text(state_data,n.child_by_field_name('type'))=='uint32_t']
    initialized=any(text(state_data,n.child_by_field_name('declarator'))==timer and re.fullmatch(r'0[uUlL]*',text(state_data,n.child_by_field_name('value')))
                    for d in declarations for n in d.named_children if n.type=='init_declarator')
    consequence=branch.child_by_field_name('consequence')
    statements=[n for n in consequence.named_children if n.type!='comment'] if consequence.type=='compound_statement' else []
    if not initialized or not statements:return False
    first=re.sub(r'\s+','',text(data,statements[0]))
    return first==timer+'='+clock+';' and len(re.findall(r'\b'+re.escape(clock)+r'\b',source_without_comments(pieces['poll'])))==2


def messages(model,plan,request,*,feedback=None,max_tokens=1200,comment_language='ko'):
    from .editing import fit_messages
    frame=layout(plan)
    if frame is None:raise ValueError('단계별 연결에 사용할 단일 폴링 루프를 확인하지 못했습니다.')
    system='''Write C statements to connect ONE prepared module. Output a JSON object with these keys:
{"state":"","init":"","poll":"","bindings":[]}
Fill the string fields with REAL C CODE, not descriptions or placeholders. For example a local counter is state:"uint32_t presses = 0;", and an update is poll:"presses++;". Use the actual required variables and APIs in this task.
state contains local variable declarations with initializers. init contains API calls that execute once. poll contains the actual C behavior that executes each iteration. API calls belong in init or poll, NOT bindings. If ALLOWED CALL BINDINGS is empty, bindings MUST be [].
Return code fragments, NOT a function, files, headers or an edits/additions patch. Empty fields are empty strings/arrays. The app inserts state+init BEFORE the existing loop and poll INSIDE it before its short task wait. Earlier code stays unchanged. Never recreate a driver or add a loop/task/delay/return. Use current-module APIs. Poll APIs that own timing/debounce on EVERY iteration. For a newly requested sampling/output period, use a separate unsigned elapsed-time check and persistent local timestamp. Initialize the module once. Reuse existing state and the supplied millisecond clock. Implement ALL conditions, counters, wrap/reset cases, output labels and intervals in the current task.
To let new state control an old module call, use bindings:[{"call":"C1","arguments":["existing_clock","new_interval"]}]. Only listed calls' arguments can change; preserve the callee. No other old statements can change. printf integer formats must match types: uint32_t uses %lu with (unsigned long)value, int uses %d. Use printf when requested, not an undeclared TAG.'''
    system+='\nWrite concise explanatory comments in '+('Korean.' if comment_language=='ko' else 'English.')
    available='\n'.join(f"{a['path']}: {a['signature']}" for a in plan.get('public_apis',[]))
    bindings={key:{k:v for k,v in value.items() if k in ('name','arguments')} for key,value in frame['bindings'].items()}
    preserved={value['name'] for value in frame['bindings'].values()}
    mandatory=('PREPARED READ-ONLY APIs:\n'+available+'\nEXISTING STATE/INITIALIZATION:\n'+frame['state_context']+
        '\nEXISTING LOOP STATEMENTS (preserved automatically):\n'+frame['loop_context']+
        '\nREAD-ONLY PROVIDED MILLISECOND CLOCK: uint32_t '+frame['clock']+' (already declared in the loop by the app; NEVER declare it again or assign it).'+
        '\nCURRENT APIs THAT OWN THEIR TIMING/DEBOUNCE: '+', '.join(n for n in plan.get('timed_apis',[]) if n not in preserved)+
        '. Call these every iteration; do NOT wrap them in another elapsed-time check. Change their interval argument to control timing.'+
        '\nALREADY EXECUTED BY THE PRESERVED LOOP (do not repeat in poll): '+', '.join(sorted(preserved))+
        '\nALLOWED CALL BINDINGS:\n'+json.dumps(bindings,ensure_ascii=False))
    final='CURRENT CONNECTION TASK:\n'+request
    mapping=re.search(r'(\d+)\s*[~～]\s*(\d+)\s*(?:를|을)[^.\n]{0,20}?(\d+)\s*[~～]\s*(\d+)[^.\n]{0,20}?변환',request)
    if mapping:
        lo,hi,out_lo,out_hi=map(int,mapping.groups())
        if lo==out_lo==0 and hi>0 and out_hi>0:
            final+=f'\nEXACT INTEGER SCALING: sample * {out_hi} / {hi}. Endpoint {hi} MUST map to {out_hi}; do not replace the denominator by an approximate power of two.'
    period=periodic_interval(plan,request)
    if period:
        final+=f'\nAPP-OWNED SCHEDULE: poll executes ONCE every {period} ms, using an unsigned elapsed-time timer inserted by the app. Write only the sampling/output work in poll. DO NOT add a timestamp, timer condition, modulo check or assignment using {frame["clock"]}. Do not repeat the schedule yourself. state contains only required feature values, not timing state.'
    cycle=re.search(r'(\d+)\s*(?:에서|부터)\s*(\d+)\s*(?:ms|밀리초)[^.\n]*?(?:줄|감소)[^.\n]*?(\d+)\s*다음[^\d]*(\d+)',request)
    if cycle:
        start,step,low,reset=map(int,cycle.groups())
        if 0<step<=start and low<=start and (start-low)%step==0 and (start-low)//step<30:
            sequence=list(range(start,low-1,-step))+[reset]
            final+='\nEXACT REQUESTED INTERVAL TRANSITIONS: '+' -> '.join(map(str,sequence))+f'. On EACH event subtract {step}; only when current is {low}, reset to {reset}. Do not jump directly from {start} to {low}.'
    if feedback:final+='\nFAILED ATTEMPT: correct these errors in your fragments:\n'+feedback[-1800:]
    return fit_messages(model,system,mandatory,[],max_tokens,final_section=final)


def fragment(source,kind):
    if not isinstance(source,str) or len(source)>12000:raise ValueError('연결 코드 조각의 형식 또는 길이를 확인하세요.')
    data,root=tree('void slot(void){\n'+source+'\n}')
    functions=[n for n in root.named_children if n.type=='function_definition']
    if root.has_error or len(functions)!=1 or len(root.named_children)!=1:
        raise ValueError('INTEGRATION_FRAGMENT: return valid statements only; no function definition or include.')
    body=functions[0].child_by_field_name('body')
    for n in walk(body):
        if n.type in ('function_definition','while_statement','do_statement','for_statement','goto_statement','return_statement','break_statement','continue_statement') or n.type.startswith('preproc_'):
            raise ValueError('INTEGRATION_FRAGMENT: no nested loop, function, preprocessor, return, goto, break or continue; the app owns the polling loop.')
        if n.type=='call_expression' and re.search(r'delay|sleep|vTaskDelay',text(data,n.child_by_field_name('function')),re.I):
            raise ValueError('INTEGRATION_FRAGMENT: use elapsed time checks; do not add a delay to the existing polling loop.')
    if kind=='state' and any(n.type not in ('declaration','comment') for n in body.named_children):
        raise ValueError('INTEGRATION_STATE: state contains only initialized local variable declarations; put API calls in init or poll.')
    if kind=='state':
        for n in body.named_children:
            if n.type=='declaration' and not any(c.type=='init_declarator' for c in n.named_children):
                raise ValueError('INTEGRATION_STATE: initialize every new state variable.')
    return source.strip()


def compose(plan,completed):
    from .editing import json_result
    frame=layout(plan)
    if frame is None:raise ValueError('현재 연결 함수의 구조가 바뀌었습니다. 기존 작업은 유지합니다.')
    value=json_result(completed)
    if set(value)-{'state','init','poll','bindings'} or not all(k in value for k in ('state','init','poll')):
        raise ValueError('INTEGRATION_FORMAT: return only state, init, poll and bindings. Do not return files, edits, additions or a full function.')
    pieces={key:fragment(value[key],key) for key in ('state','init','poll')}
    period=periodic_interval(plan)
    if period and verified_periodic_poll(pieces,frame['clock'],period):period=None
    if period and any(re.search(r'\b'+re.escape(frame['clock'])+r'\b',source_without_comments(piece)) for piece in pieces.values()):
        raise ValueError(f'INTEGRATION_APP_TIMER: the app already schedules poll every {period} ms. Return only the feature work. Remove ALL timing state/conditions/assignments and clock references from your fragments.')
    # A small model sometimes repeats an already wired timed API after the new
    # feature. The app owns those calls: omit only an exact standalone repeat,
    # never a conditional call, different argument, or arbitrary expression.
    from .comment_repair import code_tokens
    data,root=tree(pieces['poll']);duplicates=[]
    for statement in root.named_children:
        if statement.type!='expression_statement':continue
        calls=[n for n in statement.named_children if n.type=='call_expression']
        if len(calls)!=1:continue
        call=calls[0];name=text(data,call.child_by_field_name('function'))
        if name not in plan.get('timed_apis',[]):continue
        if any(v['name']==name and code_tokens(text(data,call))==code_tokens(name+'('+','.join(v['arguments'])+')') for v in frame['bindings'].values()):
            duplicates.append((statement.start_byte,statement.end_byte))
    for start,end in reversed(duplicates):data=data[:start]+data[end:]
    pieces['poll']=data.decode()
    if not pieces['poll']:raise ValueError('INTEGRATION_POLL_MISSING: connect the module behavior inside poll; initialization alone is not the feature.')
    for source in pieces.values():
        if re.search(r'\b'+re.escape(frame['clock'])+r'\s*%\s*\w+\s*\)*\s*==\s*0',source_without_comments(source)):
            raise ValueError('INTEGRATION_TIMESTAMP_MODULO: use a persistent timestamp and unsigned elapsed time >= period, then update the timestamp. Exact clock modulo equality misses work when a loop is late.')
        data,root=tree('void slot(void){'+source+'}')
        for node in walk(root):
            target=node.child_by_field_name('declarator') if node.type=='init_declarator' else node.child_by_field_name('left') if node.type=='assignment_expression' else None
            if target and text(data,target)==frame['clock']:
                raise ValueError('INTEGRATION_CLOCK: '+frame['clock']+' already exists and updates every loop. Remove its declaration/assignment; use the provided variable directly.')
            if node.type=='call_expression' and text(data,node.child_by_field_name('function')) in plan.get('timed_apis',[]):
                if any(v['name']==text(data,node.child_by_field_name('function')) for v in frame['bindings'].values()):
                    raise ValueError('INTEGRATION_DUPLICATE_POLL: this timed API is already called by the preserved loop. Remove its new duplicate call; update shared state or the listed call binding instead.')
                parent=node.parent
                while parent and parent.type!='function_definition':
                    if parent.type=='if_statement':
                        condition=parent.child_by_field_name('condition')
                        if not (condition.start_byte<=node.start_byte and node.end_byte<=condition.end_byte):
                            raise ValueError('INTEGRATION_DOUBLE_TIMER: this API already handles its own timing/debounce. Call it directly every iteration; do not gate it with another timer or condition. Keep the interval as its argument.')
                    parent=parent.parent
    bindings=value.get('bindings',[])
    if not isinstance(bindings,list) or len(bindings)>32:raise ValueError('INTEGRATION_BINDINGS: use a short array of listed call argument changes.')
    changes=[];seen=set()
    for binding in bindings:
        if isinstance(binding,dict) and binding.get('call') not in frame['bindings']:
            matches=[key for key,old in frame['bindings'].items() if old['name']==binding.get('call')]
            if len(matches)==1:binding={**binding,'call':matches[0]}
        if not isinstance(binding,dict) or binding.get('call') not in frame['bindings'] or binding['call'] in seen:
            raise ValueError('INTEGRATION_BINDINGS: each call ID must be listed and used once.')
        seen.add(binding['call']);old=frame['bindings'][binding['call']];args=binding.get('arguments')
        if not isinstance(args,list) or len(args)!=len(old['arguments']) or any(not isinstance(a,str) or len(a)>200 for a in args):
            raise ValueError('INTEGRATION_BINDINGS: preserve the number of call arguments.')
        for arg in args:
            encoded,root=tree('void check(void){use('+arg+');}')
            calls=[n for n in walk(root) if n.type=='call_expression']
            if root.has_error or len(calls)!=1 or any(n.type in ('assignment_expression','update_expression','comma_expression','return_statement') for n in walk(root)):
                raise ValueError('INTEGRATION_BINDINGS: arguments must be side-effect-free expressions, not statements or calls.')
            actual=calls[0].child_by_field_name('arguments')
            if len(actual.named_children)!=1:raise ValueError('INTEGRATION_BINDINGS: provide one expression per argument.')
        changes.append((old['start'],old['end'],old['name']+'('+', '.join(args)+')'))
    if period:
        timer='studio_last_poll_ms'
        occupied=frame['source']+'\n'+'\n'.join(pieces.values())
        while re.search(r'\b'+re.escape(timer)+r'\b',occupied):timer+='x'
        pieces['state']+='\nuint32_t '+timer+' = 0;'
        pieces['poll']=f'if ((uint32_t)({frame["clock"]} - {timer}) >= {period}) {{\n{timer} = {frame["clock"]};\n'+pieces['poll']+'\n}'
    prefix='\n'+pieces['state']+'\n'+pieces['init']+'\n'
    if frame['empty']:
        body=frame['body'];existing=frame['data'][body.start_byte+1:body.end_byte-1].decode()
        replacement=existing+prefix+'\nwhile (1) {\nuint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000);\n'+pieces['poll']+'\nvTaskDelay(1);\n}\n'
        changes.append((body.start_byte+1,body.end_byte-1,replacement))
    else:
        changes.extend([(frame['loop'].start_byte,frame['loop'].start_byte,prefix),
                        (frame['poll_at'],frame['poll_at'],'\n'+pieces['poll']+'\n')])
    data=frame['data']
    for start,end,replacement in sorted(changes,reverse=True):data=data[:start]+replacement.encode()+data[end:]
    patch={'edits':[{'block_id':frame['alias'],'replacement':data.decode()}],'additions':[]}
    return {**completed,'raw_text':json.dumps(patch,ensure_ascii=False)}


def link_probe(files,entry,paths):
    """Temporary build-only references expose header/link errors before callers.

    Nothing returned here is saved as project source or used for final upload.
    """
    from .code_index import CodeIndex
    import posixpath
    blocks=CodeIndex().build(files)['blocks']
    headers=[p for p in paths if p in files and p.endswith('.h')]
    definitions={b['name'] for b in blocks if b['kind']=='function' and b['path'] in paths}
    names=sorted({b['name'] for b in blocks if b['path'] in headers and b.get('function_declaration') and b['name'] in definitions})
    if not names:return files[entry]
    data,root=tree(files[entry]);body=None
    for node in root.named_children:
        if node.type=='function_definition' and re.search(r'\bapp_main\s*\(',text(data,node.child_by_field_name('declarator'))):body=node.child_by_field_name('body');break
    if body is None:raise ValueError('모듈 링크 검사에서 app_main을 찾지 못했습니다.')
    variable='__studio_link_probe'
    while variable in files[entry]:variable+='x'
    probe='\nvolatile uintptr_t '+variable+' = 0;\n'+''.join(variable+' = (uintptr_t)&'+name+';\n' for name in names)+'(void)'+variable+';\n'
    data=data[:body.start_byte+1]+probe.encode()+data[body.start_byte+1:]
    includes='#include <stdint.h>\n'+''.join('#include "'+posixpath.relpath(header,posixpath.dirname(entry))+'"\n' for header in headers)
    return includes+data.decode()
