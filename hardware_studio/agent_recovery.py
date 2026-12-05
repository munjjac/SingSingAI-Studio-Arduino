"""Bounded, in-memory recovery of a failed local-agent edit.

Every stage stays within the original plan, is compiled, and preserves the
current workspace. The HTTP integration alone commits the complete result.
"""
from copy import deepcopy
import difflib
from pathlib import PurePosixPath
import re
import time

from .code_index import CodeIndex
from .editing import (apply_model_patch, completion, make_edit_messages,
                      validate_module_connection, ContextBudgetError)
from .idf_codegen import inspect_comment_language

MAX_STAGES = 6
MAX_PLANNED_STAGES = 12
MAX_STAGE_ATTEMPTS = 2
RECOVERY_SECONDS = 480


class RecoveryNeedsInput(ValueError):
    def __init__(self, diagnostic, recovery):
        self.diagnostic = str(diagnostic)
        self.recovery = {**recovery, 'state': 'needs_input'}
        super().__init__(help_message(self.diagnostic))


def failure_kind(error):
    text = str(error)
    if 'COMMENT_REPAIR_FAILED' in text or 'COMMENT_LANGUAGE_MISMATCH' in text:
        return 'comments'
    if isinstance(error, ContextBudgetError) or any(x in text for x in ('크기를 넘', '끝까지 생성', 'context')):
        return 'context'
    if any(x in text for x in ('컴파일', 'undefined reference', 'undeclared', 'No such file')):
        return 'compile'
    if '기존 기능 검사' in text:
        return 'regression'
    return 'patch'


def help_message(error):
    kind = failure_kind(error)
    if kind == 'comments':
        return ('설명 주석 보완을 완료하지 못했습니다. 동작 코드 재생성을 멈추고 기존 파일을 유지했습니다.\n'
                '수정할 함수 범위를 줄여 다시 요청하거나 설명 언어 설정을 확인해 주세요.')
    question = ('필요한 라이브러리나 함수가 프로젝트에 빠져 있지는 않은지 확인해 주세요.' if kind == 'compile' else
                '기존 동작 중 유지해야 하는 조건과 바꾸려는 조건을 조금 더 구체적으로 알려 주세요.' if kind == 'regression' else
                '요청한 기능 중 먼저 완성할 기능이나 정확한 동작 조건을 알려 주세요.')
    return ('자동 처리를 완료하지 못했습니다. 현재 코드와 파일은 그대로 유지했습니다.\n'
            + question + '\n“이어서 진행해줘. 추가 설명…”이라고 답하거나, 코드를 직접 보완한 뒤 “수정했어. 이어서 진행해줘”라고 말하면 최신 코드에서 다시 처리합니다.')


def resume_request(prompt, messages):
    """Explicit conversational continuation only; never absorb a new request."""
    if not re.match(r'^\s*(?:(?:코드(?:를)?\s*)?수정했어[.。!\s]*)?(?:이어서|계속|다시\s*시도|재시도)', prompt):
        return prompt, None
    assistant = next((m for m in reversed(messages) if m.get('role') == 'assistant'), None)
    if not assistant or assistant.get('status') != 'needs_input':
        return prompt, None
    recovery = assistant.get('recovery') or {}
    original = recovery.get('request')
    if not isinstance(original, str) or not original.strip():
        return prompt, None
    # Keep clarification history, but never silently truncate a requirement.
    followup = re.sub(r'^\s*(?:(?:코드(?:를)?\s*)?수정했어[.。!\s]*)?(?:이어서|계속|다시\s*시도|재시도)\s*(?:진행|처리|작성|시도)?\s*(?:해\s*줘|해주세요|해줘요)?[.。!\s]*', '', prompt).strip()
    resolved = original + ('\n추가 설명(이전 조건과 충돌하면 이 설명을 우선): ' + followup if followup else '')
    if len(resolved) > 6000:
        raise ValueError('이어갈 요청이 길어졌습니다. 필요한 조건을 한 요청으로 정리해 주세요. 기존 작업은 유지합니다.')
    return resolved, assistant.get('request_id')


def should_stage(plan):
    modules={str(PurePosixPath(p).with_suffix('')) for p in plan.get('new_files',[])}
    functions=[b for b in plan.get('blocks',[]) if b['kind']=='function']
    return plan.get('framework')=='espidf' and (len(modules)>1 or len(functions)>1)


def module_request(request,paths):
    """Use complete module paragraphs when the request supplies separate ones.

    Retain the full request when boundaries are ambiguous. The final integration
    always receives the entire request and every prepared public API.
    """
    names={PurePosixPath(p).name for p in paths}
    paragraphs=[p.strip() for p in re.split(r'\n+',request) if p.strip()]
    owned=[p for p in paragraphs if any(name in p for name in names)]
    selected=[p for p in paragraphs if p in owned or not re.search(r'\b[\w/-]+\.(?:c|h)\b',p)]
    return '\n'.join(selected) if owned and len(selected)<len(paragraphs) else request


def function_focus(request,plan,stage):
    """Repeat unambiguous target clauses without discarding shared requirements."""
    selected={b['name'] for b in stage['targets'] if b['kind']=='function'}
    others={b['name'] for b in plan['blocks'] if b['kind']=='function'}-selected
    if not selected or not others:return ''
    def mentions(clause,names):return any(re.search(r'\b'+re.escape(name)+r'\b',clause) for name in names)
    clauses=[c for c in re.split(r'\n+|(?<=[.!?。])\s+',request) if mentions(c,selected) and not mentions(c,others)]
    return ('\nCURRENT FUNCTION: '+', '.join(sorted(selected))+'. Requirements explicitly assigned to '+', '.join(sorted(others))+
            ' do NOT apply to this function. Preserve its original behavior for inputs outside its requested change.'+
            ('\nFOCUS ON THESE TARGET CLAUSES (shared requirements above still apply):\n'+'\n'.join(clauses) if clauses else ''))


def function_request(request,plan,stage):
    """Separate explicitly named independent function clauses and continuations."""
    selected={b['name'] for b in stage['targets'] if b['kind']=='function'}
    others={b['name'] for b in plan['blocks'] if b['kind']=='function'}-selected
    if not selected or not others:return request
    mentions=lambda clause,names:any(re.search(r'(?<![A-Za-z0-9_])'+re.escape(name)+r'(?![A-Za-z0-9_])',clause) for name in names)
    clauses=[c for c in re.split(r'\n+|(?<=[.!?。])\s+',request) if c.strip()]
    if not any(mentions(c,selected) for c in clauses) or any(mentions(c,selected) and mentions(c,others) for c in clauses):return request
    selected_clauses=[];owner=None
    for clause in clauses:
        mine,foreign=mentions(clause,selected),mentions(clause,others)
        if mine:owner='selected'
        elif foreign:owner='other'
        shared=not mine and not foreign and re.search(r'시그니처|함수\s*이름|그\s*밖|나머지|모든\s*함수|다른\s*함수|새\s*파일|\b(?:signature|all|every|other functions|new files)\b',clause,re.I)
        if owner!='other' or shared:selected_clauses.append(clause)
    return '\n'.join(selected_clauses) or request


def integration_request(request,paths):
    focused=module_request(request,paths)
    names={PurePosixPath(p).name for p in paths}
    # API creation clauses are fulfilled, but may contain behavior requirements.
    # Rephrase their imperative rather than silently dropping those requirements.
    clauses=re.split(r'(?<=[.!?。])\s+',focused)
    caller_index=next((i for i,c in enumerate(clauses) if re.search(r'(?<![A-Za-z0-9_])app_main(?![A-Za-z0-9_])',c)),None)
    if caller_index is not None and caller_index>0:
        # Keep the feature intent and caller-specific instructions. Driver/API
        # construction between them belongs to the already completed module.
        clauses=[clauses[0],*clauses[caller_index:]]
    caller=[]
    for clause in clauses:
        if any(name in clause for name in names) and re.search(r'create|implement|만들|작성|추가',clause,re.I):
            clause=re.sub(r'\b(?:create|implement)\b','Already implemented',clause,flags=re.I)
            clause='PREPARED READ-ONLY MODULE CONTRACT: '+clause+' (Its source/header are complete; only connect its APIs here.)'
        caller.append(clause)
    return 'CURRENT CALLER TASK (the module APIs are already implemented):\n'+'\n'.join(caller)


def split_plan(plan, *, max_stages=MAX_STAGES, incremental=True):
    """Build modules before their callers, then edit one original function at a time."""
    stages = []
    modules = {}
    for path in plan.get('new_files', []):
        modules.setdefault(str(PurePosixPath(path).with_suffix('')), []).append(path)
    # Keep a C/header pair together so each temporary project can compile.
    dependencies=plan.get('module_dependencies',{})
    if not isinstance(dependencies,dict) or any(k not in modules or not isinstance(v,list) or any(d not in modules for d in v) for k,v in dependencies.items()):
        raise ValueError('새 모듈의 의존 관계가 계획한 파일과 맞지 않습니다.')
    ordered=[];remaining=list(modules)
    while remaining:
        ready=[stem for stem in remaining if set(dependencies.get(stem,[]))<=set(ordered)]
        if not ready:raise ValueError('새 모듈의 의존 관계가 순환합니다. 서로 독립적인 부분과 연결 부분을 나누어 주세요.')
        for stem in ready:ordered.append(stem);remaining.remove(stem)
    for stem in ordered:
        paths=modules[stem]
        stages.append({'label': PurePosixPath(stem).name + ' 모듈 작성', 'new_files': paths, 'targets': []})
    declarations = [b for b in plan['blocks'] if b['kind'] != 'function']
    functions = [b for b in plan['blocks'] if b['kind'] == 'function']
    functions.sort(key=lambda b: (b['qualified_name'] == 'app_main', b['path'], b['start_byte']))
    used = set()
    for block in functions:
        deps = [b for b in declarations if b['path'] == block['path'] and b['id'] not in used]
        used.update(b['id'] for b in deps)
        if incremental and block['qualified_name']=='app_main' and len(modules)>1:
            active=[]
            for number,stem in enumerate(ordered):
                active.extend(modules[stem])
                stages.append({'label':PurePosixPath(stem).name+' 연결', 'new_files':[],
                    'targets':(deps if number==0 else [])+[block],
                    'integration_module':modules[stem], 'integration_files':list(active)})
        else:
            stages.append({'label': block['qualified_name'] + ' 수정', 'new_files': [], 'targets': deps + [block]})
    remaining = [b for b in declarations if b['id'] not in used]
    if remaining:
        stages.insert(len(modules), {'label': '공유 설정 수정', 'new_files': [], 'targets': remaining})
    # An addition-only request still has a bounded, original set of paths.
    if not stages:
        stages.append({'label': '새 선언 추가', 'new_files': [], 'targets': [], 'addition_only': True})
    if len(stages) > max_stages:
        raise ValueError(f'단계별 작업이 {max_stages}단계를 넘습니다. 먼저 처리할 기능을 지정해 주세요.')
    return stages


def stage_keys(stages):
    return [{'new_files':s['new_files'],'targets':[(b['path'],b['kind'],b['qualified_name'],b['signature']) for b in s['targets']],
             'integration_module':s.get('integration_module',[]),
             **({'caller_format':'state-init-poll-v1'} if s.get('integration_module') else {})} for s in stages]


def resume_layout(checkpoint,plan,stages):
    """Keep the shared verified prefix when a former final step is subdivided."""
    import json
    current=stage_keys(stages)
    previous=checkpoint.get('layout')
    if previous is None:
        previous=stage_keys(split_plan(plan,max_stages=MAX_PLANNED_STAGES,incremental=False))
    # JSON round-trip normalizes tuples in old disk and new in-memory records.
    current=json.loads(json.dumps(current));previous=json.loads(json.dumps(previous))
    cursor=checkpoint.get('cursor')
    if not isinstance(cursor,int) or not 0<=cursor<=len(previous) or len(checkpoint.get('results',[]))!=cursor:
        raise ValueError('보관한 단계의 순서가 현재 계획과 맞지 않습니다.')
    prefix=0
    for a,b in zip(previous,current):
        if a!=b:break
        prefix+=1
    work=deepcopy(checkpoint)
    if cursor>prefix:
        base=work.get('last_base')
        if not base or base.get('cursor')!=prefix or len(base.get('results',[]))!=prefix:
            return None
        work=deepcopy(base)
    if previous!=current:
        work.pop('failed_step',None);work.pop('diagnostic',None)
    work['layout']=current
    return work


def validate_workflow_connections(files,plan):
    """Require each generated module to be referenced from a selected caller.

    Identifier reachability also permits registered callbacks; this is a source
    connection check, not proof that a branch executes on physical hardware.
    """
    if not plan.get('new_files'):return
    blocks=[b for b in CodeIndex().build(files)['blocks'] if b['kind']=='function']
    selected={(b['path'],b['qualified_name']) for b in plan['blocks'] if b['kind']=='function'}
    if not selected:return
    reachable={i for i,b in enumerate(blocks) if (b['path'],b['qualified_name']) in selected}
    while True:
        names={name for i in reachable for name in blocks[i].get('identifiers',[])}
        expanded=reachable|{i for i,b in enumerate(blocks) if b['name'] in names}
        if expanded==reachable:break
        reachable=expanded
    for stem in dict.fromkeys(str(PurePosixPath(p).with_suffix('')) for p in plan['new_files']):
        module={i for i,b in enumerate(blocks) if str(PurePosixPath(b['path']).with_suffix(''))==stem}
        if module and not module&reachable:
            raise ValueError(f'NEW_MODULE_NOT_CONNECTED {stem}: 이 모듈이 기존 실행 코드에 연결되지 않았습니다. Call its public API from the selected integration function, preserving the other modules.')


def validate_incremental_connections(before,after,stage,plan,request=''):
    validate_workflow_connections(after,{**plan,'new_files':stage['integration_files']})
    previous=set(stage['integration_files'])-set(stage['integration_module'])
    old=CodeIndex().build(before)['blocks'];new=CodeIndex().build(after)['blocks']
    apis={b['name'] for b in old if b['path'] in previous and b.get('function_declaration')}
    callers={(b['path'],b['qualified_name']) for b in stage['targets'] if b['kind']=='function'}
    refs=lambda blocks:{name for b in blocks if b['kind']=='function' and (b['path'],b['qualified_name']) in callers for name in b.get('identifiers',[])}
    missing=(apis&refs(old))-refs(new)
    if missing:
        raise ValueError('PREVIOUS_INTEGRATION_LOST: restore the existing module calls '+', '.join(sorted(missing))+'. Add the current feature while preserving previously connected initialization and repeated behavior.')
    task=integration_request(request or plan.get('implementation_request',''),stage['integration_module'])
    current_apis={b['name'] for b in old if b['path'] in stage['integration_module'] and b.get('function_declaration')}
    required={name for name in current_apis if re.search(r'(?<![A-Za-z0-9_])'+re.escape(name)+r'(?![A-Za-z0-9_])',task) or name.endswith('_init')}
    missing=required-refs(new)
    if missing:
        raise ValueError('INTEGRATION_API_MISSING: call '+', '.join(sorted(missing))+' from the selected caller. Initialization goes before the loop; repeated polling goes inside it. Declarations alone do not connect the feature.')
    from .semantic_checks import tree,walk,text
    def logs(blocks):
        output=[]
        for b in blocks:
            if b['kind']!='function' or (b['path'],b['qualified_name']) not in callers:continue
            data,root=tree(b['text'])
            for call in (n for n in walk(root) if n.type=='call_expression'):
                name=text(data,call.child_by_field_name('function'))
                if name=='printf' or name.startswith('ESP_LOG'):
                    output.extend(text(data,n) for n in walk(call) if n.type=='string_literal')
        return output
    old_logs,new_logs=logs(old),logs(new)
    if set(old_logs)-set(new_logs):
        raise ValueError('PREVIOUS_OUTPUT_LOST: preserve the existing logging format and its event branch while adding the new feature.')
    clauses=re.split(r'(?<=[.!?。])\s+|\n+',task)
    labels={label for clause in clauses if re.search(r'printf|print|출력',clause,re.I) for label in re.findall(r'\b([A-Za-z_]\w*)\s*=(?!=)',clause)}
    absent=[label for label in labels if not any(re.search(r'\b'+re.escape(label)+r'\s*=\s*%[-+0 #]*\d*(?:\.\d+)?[a-zA-Z]',log) for log in new_logs)]
    if absent:
        raise ValueError('REQUESTED_OUTPUT_MISSING: use printf with dynamic value labels '+', '.join(label+'=%...' for label in sorted(absent))+'. Maintain the requested counter/state and print it in the requested event or timed branch.')


def stage_plan(original, files, stage):
    indexer = CodeIndex(); index = indexer.build(files)
    blocks = []
    for old in stage['targets']:
        matches = [b for b in index['blocks'] if b['path'] == old['path'] and b['kind'] == old['kind']
                   and b['qualified_name'] == old['qualified_name'] and b['signature'] == old['signature']]
        if len(matches) != 1:
            raise ValueError('복구 중 원래 선택한 함수의 경계를 확인할 수 없습니다. 원본을 유지합니다.')
        blocks.append(matches[0])
    paths = sorted({b['path'] for b in blocks} | set(stage['new_files']))
    if stage.get('addition_only'):
        paths = list(original['addition_paths'])
    allowed = set(original['addition_paths'])
    if not set(paths) <= allowed:
        raise ValueError('자동 복구가 원래 수정 범위를 벗어났습니다.')
    refs = indexer.retrieve(index, original.get('implementation_request', ''), max_chars=18000,
                           max_blocks=8, block_ids=[b['id'] for b in blocks])['reference_blocks'] if blocks else []
    aliases = {f'B{i+1}': b for i,b in enumerate(blocks)}
    # Existing module declarations are authoritative at the integration step.
    apis = [{'path': b['path'], 'signature': b['text'], 'name': b['name']}
            for b in index['blocks'] if b['path'].endswith('.h') and b.get('function_declaration')]
    timed={b['name'] for b in index['blocks'] if b['kind']=='function' and re.search(r'\bnow\w*\s*-',b['text']) and '>=' in b['text']}
    if stage.get('integration_files'):
        future=set(original['new_files'])-set(stage['integration_files'])
        apis=[a for a in apis if a['path'] not in future]
        refs=[b for b in refs if b['path'] not in future]
    return index, {**original, 'blocks': blocks, 'aliases': aliases, 'chosen': list(aliases),
                   'block_ids': [b['id'] for b in blocks], 'reference_blocks': refs,
                   'new_files': stage['new_files'], 'addition_paths': paths, 'public_apis': apis[:32],
                   'files': [{'path': p, 'symbols': [b['qualified_name'] for b in blocks if b['path']==p]} for p in paths],
                   'empty_starter': False, 'history': {'items': []},
                   'integration_files':stage.get('integration_files',[]),
                   'integration_module':stage.get('integration_module',[]),
                   'timed_apis':[a['name'] for a in apis if a['name'] in timed],
                   **({'request_contract':{}} if stage.get('integration_files') else {})}


def aggregate_result(before, after, results, plan):
    validate_module_connection(after, plan)
    changed = [p for p in after if before.get(p) != after[p]]
    if not changed:
        raise ValueError('단계별 복구가 실제 변경을 만들지 못했습니다.')
    unchanged = [p for p in before if before[p] == after.get(p)]
    if not all(r['preservation']['verified'] for r in results):
        raise ValueError('복구 단계의 원본 보존 검사를 통과하지 못했습니다.')
    diffs = [{'path': p, 'diff': ''.join(difflib.unified_diff(before.get(p, '').splitlines(True), after[p].splitlines(True),
                fromfile=p+' (before)', tofile=p+' (after)', n=3))} for p in changed]
    return {'files': after, 'changed_files': changed, 'diffs': diffs,
            'configuration_edits': [e for r in results for e in r.get('configuration_edits', [])],
            'preservation': {'verified': True, 'unchanged_files': unchanged,
                'unchanged_bytes': sum(len(before[p].encode()) for p in unchanged),
                'changed_blocks': sum(r['preservation']['changed_blocks'] for r in results),
                'scope': 'each_staged_AST_transaction_verified; unchanged_bytes_counts_whole_files_only'},
            'report': {'untouched_bytes_verified': True, 'step_reports': [r['report'] for r in results]}}


def recover_staged(model, files, plan, prompt, assignments, library_context, *,
                   check_stage, attempts, start, seed=42, comment_language='ko', diagnostic='',
                   mode='recovery', checkpoint=None, on_checkpoint=None, final_check=None, validate_stage=None, max_attempts=MAX_STAGE_ATTEMPTS, job_id=None):
    """Yield progress/tokens, return one complete candidate; never write workspace."""
    state = {'state': 'working', 'request': prompt, 'reason': 'planned' if mode=='planned' else failure_kind(diagnostic), 'mode':mode,'steps': []}
    if job_id:state['job_id']=job_id
    work={'cursor':0,'draft':dict(files),'results':[],'completed':None}
    def publish():
        state['completed_steps']=work['cursor']
        if on_checkpoint:
            on_checkpoint(deepcopy(work),deepcopy(state))
            state['checkpoint']=True
    try:
        stages = split_plan(plan,max_stages=MAX_PLANNED_STAGES if plan.get('allow_staged') else MAX_STAGES)
        layout=stage_keys(stages);work['layout']=layout
        state['steps'] = [{'label': s['label'], 'status': 'pending'} for s in stages]
        if checkpoint:
            restored=resume_layout(checkpoint,plan,stages)
            if restored is None:
                yield {'type':'status','message':'보관한 단계 순서가 새 계획과 맞지 않아 현재 프로젝트에서 다시 시작합니다.'}
            else:work=restored
            cursor=work['cursor']
            from .code_index import validate_files
            validate_files(work['draft'])
            if cursor:
                yield {'type':'status','stage':'resume_validation','message':f'보관한 {cursor}개 단계의 작업본을 현재 환경에서 다시 검사합니다.'}
                try:
                    if validate_stage:
                        for retained in stages[:cursor]:validate_stage(work['draft'],retained)
                    checked=check_stage(work['draft'])
                except ValueError:checked={'build':{'success':False},'function_tests':{'status':'not_run'}}
                if not checked['build']['success'] or checked['function_tests']['status'] not in ('passed','not_configured'):
                    retained=None
                    module_count=next((i for i,s in enumerate(stages) if not s['new_files']),len(stages))
                    for count in range(min(cursor-1,module_count),0,-1):
                        kept=[p for s in stages[:count] for p in s['new_files']]
                        candidate={**files,**{p:work['draft'][p] for p in kept}}
                        try:
                            if validate_stage:
                                for s in stages[:count]:validate_stage(candidate,s)
                            checked=check_stage(candidate)
                            valid=checked['build']['success'] and checked['function_tests']['status'] in ('passed','not_configured')
                        except ValueError:valid=False
                        if valid:
                            retained={'cursor':count,'draft':candidate,'results':work['results'][:count],'completed':None,'layout':layout};break
                    work=retained or {'cursor':0,'draft':dict(files),'results':[],'completed':None,'layout':layout}
                    yield {'type':'status','message':f"보관본 후반부가 현재 검사를 통과하지 못했습니다. 통과한 앞 {work['cursor']}개 모듈을 유지하고 나머지를 다시 작성합니다."}
            for i in range(work['cursor']):
                state['steps'][i].update(status='verified',function_tests=work['results'][i].get('function_tests','not_configured'),reused=True)
        publish()
        yield {'type': 'recovery', 'recovery': deepcopy(state), 'message': f'작업을 {len(stages)}단계로 나눠 생성하고 검사합니다.'}
        draft=work['draft'];results=work['results'];completed=work['completed']
        for number in range(work['cursor'],len(stages)):
            stage=stages[number]
            index, subplan = stage_plan(plan, draft, stage)
            request=plan.get('implementation_request') or prompt
            if stage['new_files']:request=module_request(request,stage['new_files'])
            if stage.get('integration_module'):request=integration_request(request,stage['integration_module'])
            if not stage['new_files'] and not plan.get('new_files'):
                request=function_request(request,plan,stage)
                if plan.get('implementation_request')!=prompt:
                    original_focus=function_request(prompt,plan,stage)
                    if original_focus!=prompt and request==plan.get('implementation_request'):
                        request=original_focus
                    else:request+='\nAUTHORITATIVE ORIGINAL REQUIREMENTS:\n'+original_focus
                selected_names={b['name'] for b in stage['targets'] if b['kind']=='function'}
                other_names={b['name'] for b in plan['blocks'] if b['kind']=='function'}-selected_names
                called={name for b in stage['targets'] for name in b.get('identifiers',[])}
                subplan['reference_blocks']=[b for b in subplan['reference_blocks'] if b['kind']!='function' or b['name'] not in other_names-called]
            if stage.get('integration_module') and plan.get('implementation_request')!=prompt:
                request+='\nAUTHORITATIVE ORIGINAL REQUIREMENTS (take precedence over the translation):\n'+integration_request(prompt,stage['integration_module'])
            instruction = request + '\n\nCURRENT RECOVERY STEP: ' + stage['label']
            instruction += ('\nCreate ONLY these independent module files: '+', '.join(stage['new_files'])+
                            '. Implement only the APIs owned by this module, with complete declarations in its header and implementations in its source. Caller behavior described in the request will be implemented in a later integration step. Do not create or edit the caller or other modules now.' if stage['new_files'] else
                            '\nChange ONLY the listed original blocks to implement their part of the request. Existing modules are ready; call their declared APIs. Preserve unrelated behavior. Do not duplicate modules or create other files.')
            if not stage['new_files']:instruction+=function_focus(request,plan,stage)
            if stage.get('integration_module'):
                instruction+='\nINCREMENTAL INTEGRATION: connect only the current prepared module API. Preserve all previously connected behavior, state, timing and output. Other modules have their own later steps. Reuse existing polling state and initialize this module once. Do not rewrite drivers or introduce another loop. Keep comments concise.'
            elif not stage['new_files'] and plan.get('new_files'):
                instruction+='\nKeep integration compact: initialize each existing module once, then use one cooperative polling loop. Add only state needed by requested features. Do not create redundant constants, repeated declarations, or driver implementations; call the prepared module APIs. Explain each logical section with a concise comment.'
            subplan['implementation_request'] = instruction; subplan['original_request'] = prompt
            if stage['new_files']:subplan['stage_api_query']=' '.join(stage['new_files'])
            state['steps'][number]['status'] = 'working'
            feedback = work.get('diagnostic') if work.get('failed_step')==number else None
            for retry in range(max_attempts):
                if time.perf_counter()-start > RECOVERY_SECONDS:
                    raise ValueError('자동 복구 시간 한도에 도달했습니다. 현재 작업은 보존했습니다.')
                attempt_no = len(attempts)+1
                yield {'type': 'reset', 'stage': 'patch', 'attempt': attempt_no,
                       'message': f'단계 {number+1}/{len(stages)} · {stage["label"]}'+ (' · 오류를 반영해 재검사' if retry else '')}
                yield {'type': 'recovery', 'recovery': deepcopy(state), 'message': f'{stage["label"]} · 임시 작업본 검사 중'}
                record = {'attempt': attempt_no, 'phase': 'planned_stage' if mode=='planned' else 'staged_recovery', 'step': number+1, 'metrics': {}}
                attempts.append(record)
                try:
                    subplan['edit_strategy'] = 'full' if retry or feedback or stage['new_files'] else None
                    if stage['new_files']: subplan['edit_strategy'] = 'full'
                    if stage.get('integration_files') and len(stage['integration_files'])>len(stage['integration_module']):
                        subplan['edit_strategy']='snippets'
                    from . import integration_codegen
                    slots=bool(stage.get('integration_files') and integration_codegen.layout(subplan))
                    if slots:
                        subplan['edit_strategy']='full'
                        messages,budget=integration_codegen.messages(model,subplan,instruction,feedback=feedback,max_tokens=1200,comment_language=comment_language)
                        budget['integration_strategy']='state_init_poll'
                    else:
                        messages, budget = make_edit_messages(model, subplan, prompt, assignments, library_context,
                            feedback=feedback, max_tokens=1536, comment_language=comment_language, prefer_compact=True)
                    record['context'] = budget
                    completed = yield from completion(model, messages, max_tokens=1200 if slots else 1536, stage='patch', seed=seed+attempt_no)
                    record['metrics'] = completed['metrics']
                    if slots:completed=integration_codegen.compose(subplan,completed)
                    from .comment_repair import repair_patch_comments
                    apply_model_patch(draft,index,subplan,completed,comment_language=comment_language)
                    if max_attempts>1:
                        completed = yield from repair_patch_comments(model, completed, subplan, comment_language,
                            metrics=record.setdefault('comment_repair_metrics', []))
                    # Comment repair expands already-preflighted snippet edits
                    # into full blocks and verifies unchanged executable tokens.
                    candidate = apply_model_patch(draft, index, subplan, completed, comment_language=comment_language,expanded_snippets=max_attempts>1)
                    if plan.get('framework') == 'espidf':
                        errors = [e for p in candidate['changed_files'] if p.endswith(('.c','.h'))
                                  for e in inspect_comment_language(candidate['files'][p],comment_language,original_code=draft.get(p))]
                        if errors: raise ValueError('\n'.join(e['message'] for e in errors))
                    if validate_stage:validate_stage(candidate['files'],stage)
                    if stage.get('integration_files'):
                        validate_incremental_connections(draft,candidate['files'],stage,plan,prompt)
                    if number==len(stages)-1:
                        validate_workflow_connections(candidate['files'],plan)
                        if final_check:final_check(candidate['files'])
                    yield {'type': 'status', 'stage': 'recovery_compile', 'message': f'단계 {number+1}/{len(stages)} · 전체 프로젝트 컴파일과 기존 기능 검사'}
                    checked = check_stage(candidate['files'])
                    record.update(checked)
                    if not checked['build']['success']:
                        from .codecheck import compiler_feedback
                        raise ValueError('컴파일 실패:\n'+compiler_feedback(checked['build'].get('stdout','')+'\n'+checked['build'].get('stderr','')))
                    if checked['function_tests']['status'] not in ('passed','not_configured'):
                        raise ValueError('기존 기능 검사 실패: '+str(checked['function_tests'])[:1000])
                    last_base={'cursor':number,'draft':draft,'results':list(results),'completed':work.get('completed'),'layout':layout}
                    draft = candidate['files']
                    receipt={key:candidate[key] for key in ('configuration_edits','preservation','report')}
                    receipt['function_tests']=checked['function_tests']['status']
                    results.append(receipt)
                    work={'cursor':number+1,'draft':draft,'results':results,'completed':completed,'last_base':last_base,'layout':layout}
                    state['steps'][number]['status'] = 'verified'
                    state['steps'][number]['function_tests'] = checked['function_tests']['status']
                    publish()
                    break
                except ValueError as exc:
                    record['error'] = str(exc); feedback = str(exc)
                    work['failed_step']=number
                    work['diagnostic']=str(exc)[-2400:]
                    from .comment_repair import CommentRepairError
                    if isinstance(exc, CommentRepairError): raise
                    if retry+1 == max_attempts: raise
            yield {'type': 'recovery', 'recovery': deepcopy(state), 'message': f'단계 {number+1}/{len(stages)} 검사 통과 · 아직 프로젝트에 적용하지 않았습니다.'}
        result = aggregate_result(files, draft, results, plan)
        validate_workflow_connections(draft,plan)
        if final_check:final_check(draft)
        state['state'] = 'validated_stages'
        return {**result, 'recovery': state, '_completed': completed}
    except (ValueError,RuntimeError,OSError) as exc:
        for step in state['steps']:
            if step['status'] == 'working': step['status'] = 'failed'
        try:publish()
        except ValueError:state['checkpoint']=False
        raise RecoveryNeedsInput(exc, state) from exc
