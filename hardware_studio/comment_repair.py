"""Bounded comment-only repair. Model output can never replace C tokens."""
import json
import re
from .idf_codegen import inspect_comment_language, add_api_explanations
from .semantic_checks import tree, walk, text


class CommentRepairError(ValueError):
    pass


def code_tokens(source):
    data, root = tree(source)
    def leaves(node):
        if node.type == 'comment': return
        if not node.children:
            yield (node.type, text(data, node))
        else:
            for child in node.children: yield from leaves(child)
    # Preserve line boundaries too: preprocessor and // semantics depend on them.
    return list(leaves(root))


def repair_comments(model, source, language, *, metrics=None, include_globals=False):
    from .editing import completion, fit_messages, json_result
    if not inspect_comment_language(source, language, include_globals=include_globals):
        return source
    data, root = tree(source)
    if root.has_error:
        return source  # syntax repair belongs to the ordinary code pipeline
    tasks = {}; replacements = {}; serial = 0
    def add(node, instruction, start=None):
        nonlocal serial
        key = 'C'+str(serial); serial += 1
        tasks[key] = instruction
        replacements[key] = (node.start_byte, node.end_byte) if start is None else (start, start)
    for fn in (n for n in walk(root) if n.type == 'function_definition'):
        fragment = text(data, fn)
        if not inspect_comment_language(fragment, language): continue
        comments = [n for n in walk(fn) if n.type == 'comment']
        for comment in comments:
            add(comment, {'translate': text(data, comment)})
        if not comments:
            add(fn, {'explain_function': fragment[:1800]}, fn.child_by_field_name('body').start_byte+1)
    if include_globals:
        for node in root.named_children:
            if node.type == 'comment' and inspect_comment_language(text(data,node),language,include_globals=True):
                add(node, {'translate': text(data, node)})
    if not tasks:
        raise CommentRepairError('COMMENT_REPAIR_FAILED: 설명 주석의 위치를 안전하게 찾지 못했습니다. 기존 코드는 유지합니다.')
    if len(tasks) > 64:
        raise CommentRepairError('COMMENT_REPAIR_FAILED: 한 번에 번역할 주석 범위를 초과했습니다. 수정 범위를 줄여 주세요.')
    translated = {}
    keys = list(tasks)
    target = 'Korean (한국어)' if language == 'ko' else 'English'
    for offset in range(0, len(keys), 4):
        batch = {key: tasks[key] for key in keys[offset:offset+4]}
        error = ''
        for retry in range(2):
            yield {'type':'status', 'stage':'comment_repair',
                   'message':'동작 코드는 유지하고 설명 주석만 '+('한국어' if language == 'ko' else '영어')+'로 보완합니다.'}
            try:
                if metrics is not None and len(metrics)>=24:
                    raise CommentRepairError('COMMENT_REPAIR_FAILED: 주석 전용 요청 24회 한도에 도달했습니다. 수정 범위를 줄여 주세요.')
                system = ('You translate C documentation only. Return a JSON object mapping each supplied C id to a plain prose string. '
                          'Required format example: {"C0":"설명 문장입니다.","C1":"다른 설명 문장입니다."}. Values must be STRINGS, never objects or arrays. '
                          'No C source, no markdown, no comment delimiters. Preserve ALL information in translations. '
                          'For explain_function describe its actual input, output, conditions and purpose in 1-3 sentences. '
                          'Use '+target+' exclusively except API names. Do not claim tested behavior.')
                messages, _ = fit_messages(model, system, json.dumps(batch,ensure_ascii=False), [], 768, final_section=error)
                generated = completion(model, messages, max_tokens=768, stage='comment_repair', seed=142+retry)
                while True:
                    try: next(generated)  # translation JSON is not a C draft
                    except StopIteration as done:
                        complete = done.value
                        break
                if metrics is not None: metrics.append(complete.get('metrics', {}))
                values = json_result(complete)
                if set(values) != set(batch): raise ValueError('Return exactly the supplied C ids.')
                for key, value in values.items():
                    if not isinstance(value, str) or not 4 <= len(value.strip()) <= 4000:
                        raise ValueError('Each value must be a complete explanatory sentence.')
                    if any(c in value for c in ('/*','*/','\\','\x00')):
                        raise ValueError('Plain prose only; no comment delimiters or escapes.')
                    if (language == 'ko' and not re.search('[가-힣]',value)) or (language == 'en' and re.search('[가-힣]',value)):
                        raise ValueError('Use '+target+' for every comment.')
                    if inspect_comment_language('void note(void){ /* '+value+' */ }', language):
                        raise ValueError('Use complete prose only in '+target+'.')
                translated.update(values)
                break
            except CommentRepairError:
                raise
            except ValueError as exc:
                error = str(exc)
                if retry == 1:
                    raise CommentRepairError('COMMENT_REPAIR_FAILED: 주석 전용 보완 2회 실패. 동작 코드를 반복 재생성하지 않고 기존 파일을 유지합니다. '+error) from exc
    for key in sorted(translated, key=lambda k: replacements[k], reverse=True):
        start, end = replacements[key]
        value = translated[key].strip()
        # A single-line block preserves preprocessor line structure. New notes
        # are inserted only at a function body opening, never inside a directive.
        line_endings = b''.join(re.findall(rb'\r\n|\n|\r',data[start:end]))
        replacement = (' /* '+' '.join(value.splitlines())).encode('utf8') + line_endings + b' */ '
        data = data[:start]+replacement+data[end:]
    result = data.decode('utf8')
    if code_tokens(source) != code_tokens(result) or tree(result)[1].has_error:
        raise CommentRepairError('COMMENT_REPAIR_FAILED: 주석 보완에서 코드 토큰 또는 구조가 바뀌어 적용하지 않았습니다.')
    if inspect_comment_language(result, language, include_globals=include_globals):
        raise CommentRepairError('COMMENT_REPAIR_FAILED: 보완한 설명 언어가 설정과 일치하지 않습니다.')
    return result


def repair_patch_comments(model, completed, plan, language, *, metrics=None):
    from .editing import json_result, expand_snippet_edits
    if plan.get('framework') != 'espidf': return completed
    patch = json_result(completed)
    expand_snippet_edits(patch, plan)
    for operation, field in (('edits','replacement'),('additions','code')):
        rows = patch.get(operation, [])
        for row in rows if isinstance(rows,list) else []:
            if isinstance(row,dict) and isinstance(row.get(field),str):
                source = add_api_explanations(row[field], language)
                row[field] = yield from repair_comments(model, source, language, metrics=metrics, include_globals=True)
    return {**completed, 'raw_text':json.dumps(patch,ensure_ascii=False)}
