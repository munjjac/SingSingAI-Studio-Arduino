"""Bounded, factual change descriptions from exact snapshots; never LLM output.

AST matches describe syntax, not behavior or whether a user's request was met.
This module does not modify files, grant edit permissions, or run checks.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import PurePosixPath
import re

from tree_sitter import Parser

from .code_index import CodeIndex, SOURCE_SUFFIXES

MAX_PAYLOAD_BYTES = 48 * 1024
MAX_REQUEST_CHARS = 1500
DETAIL_LIMITS = {"files": 64, "functions": 16, "other_changes": 16, "facts": 10}
SNIPPET_CHARS = 240
CHANGE_WORDS = {"added": "추가", "modified": "수정", "deleted": "삭제"}
KIND_WORDS = {"include": "include", "declaration": "선언", "macro": "매크로",
              "type": "타입", "namespace": "네임스페이스", "enum": "열거형"}


def _clip(text, limit):
    return text if len(text) <= limit else text[:max(0, limit - 1)] + "…"


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text is not None else None


def _walk(node):
    stack = [node]
    while stack:
        item = stack.pop()
        yield item
        stack.extend(reversed(item.children))


def _tokens(node, data, *, comments=False):
    """Tree-sitter terminal tokens preserve strings and ignore layout whitespace."""
    result = []
    for item in _walk(node):
        if item.type == "comment":
            if comments:
                result.append((item.type, data[item.start_byte:item.end_byte].decode("utf-8"),
                               item.start_byte, item.end_byte))
        elif not item.children:
            result.append((item.type, data[item.start_byte:item.end_byte].decode("utf-8"),
                           item.start_byte, item.end_byte))
    return result


def _values(tokens):
    return tuple((item[0], item[1]) for item in tokens)


def _content_kind(before, after, parser):
    if before == after:
        return "unchanged"
    old, new = before.encode("utf-8"), after.encode("utf-8")
    old_tree, new_tree = parser.parse(old), parser.parse(new)
    if _values(_tokens(old_tree.root_node, old)) != _values(_tokens(new_tree.root_node, new)):
        return "code"
    old_comments = [item[1] for item in _tokens(old_tree.root_node, old, comments=True) if item[0] == "comment"]
    new_comments = [item[1] for item in _tokens(new_tree.root_node, new, comments=True) if item[0] == "comment"]
    return "comments" if old_comments != new_comments else "formatting"


def _identity(block, parser):
    # Do not use the index's layout-sensitive IDs to pair overloads. Keep the
    # exact qualified name and tokenized signature, including parameter names.
    signature = ""
    if block["kind"] == "function" or block.get("function_declaration"):
        data = block["signature"].encode("utf-8")
        signature = _values(_tokens(parser.parse(data).root_node, data))
    return block["kind"], block["qualified_name"], signature


def _snippet_pair(before, after):
    """Expose the first changed lines, rather than the start of a long function."""
    old, new = before.splitlines(), after.splitlines()
    for tag, i, j, a, b in SequenceMatcher(None, old, new).get_opcodes():
        if tag != "equal":
            return (_clip("\n".join(old[max(0, i - 1):min(len(old), max(j, i + 1) + 1)]), SNIPPET_CHARS),
                    _clip("\n".join(new[max(0, a - 1):min(len(new), max(b, a + 1) + 1)]), SNIPPET_CHARS))
    return _clip(before, SNIPPET_CHARS), _clip(after, SNIPPET_CHARS)


def _features(text, parser):
    data = text.encode("utf-8")
    root = parser.parse(data).root_node
    returns, variables, calls, pins = [], defaultdict(list), Counter(), defaultdict(list)

    def value(node):
        return data[node.start_byte:node.end_byte].decode("utf-8") if node else ""

    def literal(node):
        if node is not None and node.type == "number_literal":
            return value(node)
        if node is not None and node.type == "unary_expression":
            argument = node.child_by_field_name("argument")
            operator = node.child_by_field_name("operator")
            if argument is not None and argument.type == "number_literal" and value(operator) in {"+", "-"}:
                return value(operator) + value(argument)
        return None

    pending = [root]
    while pending:
        node = pending.pop()
        # A lambda's returns do not describe the enclosing function's return.
        if node.type == "lambda_expression":
            continue
        if node.type == "return_statement":
            children = [child for child in node.named_children if child.type != "comment"]
            returns.append(literal(children[0]) if len(children) == 1 else None)
        elif node.type == "init_declarator":
            name = value(node.child_by_field_name("declarator"))
            item = literal(node.child_by_field_name("value"))
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) and item is not None:
                variables[name].append(item)
        elif node.type == "call_expression":
            function = node.child_by_field_name("function")
            target = "".join(item[1] for item in _tokens(function, data)) if function else ""
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:(?:::|\.|->)[A-Za-z_][A-Za-z0-9_]*)*", target):
                calls[_clip(target, 100)] += 1
            arguments = node.child_by_field_name("arguments")
            args = [child for child in arguments.named_children if child.type != "comment"] if arguments else []
            pin = literal(args[0]) if args else None
            if target in {"gpio_set_direction", "gpio_set_level", "gpio_get_level", "gpio_reset_pin"} and args:
                named_pin = re.fullmatch(r"GPIO_NUM_(\d+)", value(args[0]))
                if named_pin:
                    pin = named_pin[1]
            if target in {"pinMode", "digitalWrite", "digitalRead", "gpio_set_direction", "gpio_set_level",
                          "gpio_get_level", "gpio_reset_pin"} and pin is not None and re.fullmatch(r"\d+", pin):
                pins[target].append(pin)
        pending.extend(reversed(node.named_children))
    return {"returns": returns, "variables": variables, "calls": calls, "pins": pins,
            "tokens": _values(_tokens(root, data))}


def _facts(before, after, block, parser, label=None):
    if not before or not after:
        return []
    old, new = _features(before, parser), _features(after, parser)
    label = label or (_clip(block["qualified_name"], 120) + ("()" if block["kind"] == "function" else ""))
    prefix = label + ": " if block["kind"] == "function" else ""
    facts, covered = [], set()
    if len(old["returns"]) == len(new["returns"]) == 1:
        a, b = old["returns"][0], new["returns"][0]
        if a is not None and b is not None and a != b:
            facts.append(f"{label} 반환값 {a} → {b}")
            covered.add((a, b))
    for name in sorted(old["variables"].keys() & new["variables"].keys()):
        a, b = old["variables"][name], new["variables"][name]
        if len(a) == len(b) == 1 and a != b:
            facts.append(f"{prefix}{name} 값 {a[0]} → {b[0]}")
            covered.add((a[0], b[0]))
    for target in sorted(old["pins"].keys() & new["pins"].keys()):
        a, b = old["pins"][target], new["pins"][target]
        if len(a) == len(b) == 1 and a != b:
            facts.append(f"{prefix}{target}() 핀 인자 GPIO {a[0]} → GPIO {b[0]}")
            covered.add((a[0], b[0]))
    for target in sorted(old["calls"].keys() | new["calls"].keys()):
        difference = new["calls"][target] - old["calls"][target]
        if difference:
            facts.append(f"{prefix}{target}() 호출 코드 {abs(difference)}곳 {'추가' if difference > 0 else '제거'}")
    # Numeric literals are reported as literals, never inferred time, units, or
    # pins. Pair only a one-token substitution with unchanged token surroundings.
    for tag, i, j, a, b in SequenceMatcher(None, old["tokens"], new["tokens"]).get_opcodes():
        if tag == "replace" and j - i == b - a == 1:
            first, second = old["tokens"][i], new["tokens"][a]
            if first[0] == second[0] == "number_literal" and (first[1], second[1]) not in covered:
                facts.append(f"{label} 숫자 리터럴 {first[1]} → {second[1]}")
    return [_clip(fact, 260) for fact in dict.fromkeys(facts)][:6]


def _container_shell(block, blocks, parser):
    data = block["text"].encode("utf-8")
    spans = sorted((child["start_byte"] - block["start_byte"], child["end_byte"] - block["start_byte"])
                   for child in blocks if child is not block and child["start_byte"] >= block["start_byte"]
                   and child["end_byte"] <= block["end_byte"])
    tokens, index = [], 0
    for item in _tokens(parser.parse(data).root_node, data):
        while index < len(spans) and spans[index][1] <= item[2]:
            index += 1
        if index == len(spans) or not (spans[index][0] <= item[2] and item[3] <= spans[index][1]):
            tokens.append(item)
    return _values(tokens)


def _description(path, change, before, after, parser, *, overloaded=False):
    block = after or before
    old_text, new_text = (before or {}).get("text", ""), (after or {}).get("text", "")
    kind = _content_kind(old_text, new_text, parser) if before and after else "code"
    name = _clip(block["qualified_name"], 160)
    display_name = name + (" [" + _clip(" ".join(block["signature"].split()), 120) + "]" if overloaded else "()")
    if block["kind"] == "function":
        if change == "modified":
            detail = {"comments": "주석 변경", "formatting": "서식 변경"}.get(kind, "본문 수정")
            statement = f"{display_name} 함수 {detail}"
        else:
            statement = f"{display_name} 함수 정의 {CHANGE_WORDS[change]}"
    else:
        statement = f"{name} {KIND_WORDS.get(block['kind'], '코드')} {CHANGE_WORDS[change]}"
    old_snippet, new_snippet = _snippet_pair(old_text, new_text)
    return {"path": path, "change": change, "kind": block["kind"], "name": _clip(block["name"], 160),
            "qualified_name": name, "signature": _clip(block["signature"], 240), "content_kind": kind,
            "before_snippet": old_snippet, "after_snippet": new_snippet,
            "statement": statement, "facts": _facts(old_text, new_text, block, parser,
                display_name if block["kind"] == "function" else None) if kind == "code" else []}


def build_change_summary(before: dict, after: dict, request: str, indexer=None) -> dict:
    """Compare full immutable snapshots, with exact counts and bounded evidence.

    Parse errors and ambiguous duplicate signatures suppress uncertain symbol
    claims. Callers may treat this optional report as best effort; it is not a
    compile/test result. Added/deleted definitions are not inferred behaviors.
    """
    if not isinstance(before, dict) or not isinstance(after, dict) or not isinstance(request, str):
        raise ValueError("Snapshots must be dictionaries and request must be text.")
    if any(not isinstance(path, str) or not isinstance(text, str) for files in (before, after) for path, text in files.items()):
        raise ValueError("Snapshots must map text paths to text contents.")
    result = {"schema_version": 1, "request": _clip(request, MAX_REQUEST_CHARS),
              "request_truncated": len(request) > MAX_REQUEST_CHARS, "changed": before != after,
              "analysis_complete": True,
              "counts": {"files": {key: 0 for key in CHANGE_WORDS}, "lines": {"added": 0, "removed": 0},
                         "functions": {key: 0 for key in CHANGE_WORDS}},
              "files": [], "functions": [], "other_changes": [], "facts": [], "warnings": [],
              "truncated": False, "omitted": {key: 0 for key in DETAIL_LIMITS}}
    if not result["changed"]:
        result["facts"] = ["저장 전후 파일 내용이 같습니다."]
        return result
    indexer = indexer or CodeIndex()
    parser = Parser(indexer.language)
    try:
        old_index, new_index = indexer.build(before), indexer.build(after)
    except Exception:
        # Index failure must not manufacture function deletions or prevent a
        # factual line/file diff. No exception text or local paths are exposed.
        old_index = new_index = {"files": {}, "blocks": []}
        result["analysis_complete"] = False
        result["warnings"].append("구문 분석을 사용할 수 없어 파일·텍스트 차이만 표시합니다.")
    blocks_by_path = []
    for index in (old_index, new_index):
        groups = defaultdict(list)
        for block in index["blocks"]:
            groups[block["path"]].append(block)
        blocks_by_path.append(groups)
    for path in sorted(before.keys() | after.keys()):
        old_text, new_text = before.get(path), after.get(path)
        if old_text == new_text:
            continue
        change = "added" if old_text is None else "deleted" if new_text is None else "modified"
        added = removed = 0
        for tag, i, j, a, b in SequenceMatcher(None, (old_text or "").splitlines(keepends=True),
                                              (new_text or "").splitlines(keepends=True)).get_opcodes():
            if tag != "equal":
                removed += j - i
                added += b - a
        source = PurePosixPath(path).suffix.lower() in SOURCE_SUFFIXES
        parsed = source and all(text is None or index["files"].get(path, {}).get("parse_valid", False)
                                for text, index in ((old_text, old_index), (new_text, new_index)))
        analysis = "ast" if parsed else "unavailable" if source else "text_only"
        content_kind = ("code" if change != "modified" else _content_kind(old_text, new_text, parser)) if parsed else "unknown"
        result["files"].append({"path": path, "change": change, "added_lines": added, "removed_lines": removed,
                                "before_sha256": _sha(old_text), "after_sha256": _sha(new_text),
                                "analysis": analysis, "content_kind": content_kind})
        result["counts"]["files"][change] += 1
        result["counts"]["lines"]["added"] += added
        result["counts"]["lines"]["removed"] += removed
        if not parsed:
            if source:
                result["analysis_complete"] = False
                result["warnings"].append(f"{path}: 구문 분석이 불완전하여 함수 추가·삭제를 판단하지 않았습니다.")
            result["other_changes"].append({"path": path, "kind": "text", "change": change, "name": path,
                                             "before_snippet": _snippet_pair(old_text or "", new_text or "")[0],
                                             "after_snippet": _snippet_pair(old_text or "", new_text or "")[1],
                                             "statement": f"{path} {'코드' if source else '텍스트'} {CHANGE_WORDS[change]}", "facts": []})
            continue
        old_blocks, new_blocks = blocks_by_path[0][path], blocks_by_path[1][path]
        mappings = []
        for blocks in (old_blocks, new_blocks):
            mapping = defaultdict(list)
            for block in blocks:
                mapping[_identity(block, parser)].append(block)
            mappings.append(mapping)
        overload_counts = [Counter(block["qualified_name"] for block in blocks if block["kind"] == "function")
                           for blocks in (old_blocks, new_blocks)]
        removed_signatures = {key[1] for key in mappings[0].keys() - mappings[1].keys() if key[0] == "function"}
        added_signatures = {key[1] for key in mappings[1].keys() - mappings[0].keys() if key[0] == "function"}
        for name in sorted(removed_signatures & added_signatures):
            result["warnings"].append(f"{path}: {_clip(name, 100)}의 서명이 달라 이전 정의 삭제와 새 정의 추가로 표시했습니다. 기능 삭제 여부는 판단하지 않습니다.")
        emitted = False
        for identity in sorted(mappings[0].keys() | mappings[1].keys(), key=str):
            old_group, new_group = mappings[0].get(identity, []), mappings[1].get(identity, [])
            if len(old_group) > 1 or len(new_group) > 1:
                if [block["text"] for block in old_group] != [block["text"] for block in new_group]:
                    result["analysis_complete"] = False
                    result["warnings"].append(f"{path}: 중복 정의 {_clip(identity[1], 100)}의 변경 대상을 구분하지 못했습니다.")
                continue
            old_block, new_block = old_group[0] if old_group else None, new_group[0] if new_group else None
            if old_block and new_block and old_block["text"] == new_block["text"]:
                continue
            if old_block and new_block and old_block["kind"] in {"namespace", "type"} and (
                    _container_shell(old_block, old_blocks, parser) == _container_shell(new_block, new_blocks, parser)):
                continue  # Child edits do not also count as a namespace/type edit.
            operation = "added" if old_block is None else "deleted" if new_block is None else "modified"
            entry = _description(path, operation, old_block, new_block, parser,
                                 overloaded=any(counts[identity[1]] > 1 for counts in overload_counts))
            key = "functions" if entry["kind"] == "function" else "other_changes"
            result[key].append(entry)
            if key == "functions":
                result["counts"]["functions"][operation] += 1
            emitted = True
        if not emitted:
            text_kind = {"comments": "주석", "formatting": "서식"}.get(content_kind, "코드")
            old_snippet, new_snippet = _snippet_pair(old_text or "", new_text or "")
            result["other_changes"].append({"path": path, "kind": content_kind, "change": change, "name": path,
                                             "before_snippet": old_snippet, "after_snippet": new_snippet,
                                             "statement": f"{path} {text_kind} {CHANGE_WORDS[change]}", "facts": []})
    entries = result["functions"] + result["other_changes"]
    result["facts"] = list(dict.fromkeys([fact for entry in entries for fact in entry["facts"]] +
                                         [entry["statement"] for entry in entries]))
    totals = {key: len(result[key]) for key in DETAIL_LIMITS}
    for key, limit in DETAIL_LIMITS.items():
        result[key] = result[key][:limit]
    result["warnings"] = [_clip(warning, 320) for warning in dict.fromkeys(result["warnings"])][:12]
    while len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > MAX_PAYLOAD_BYTES - 256:
        for key in ("other_changes", "functions", "files", "facts"):
            if result[key]:
                result[key].pop()
                break
        else:
            break
    result["omitted"] = {key: totals[key] - len(result[key]) for key in DETAIL_LIMITS}
    result["truncated"] = result["request_truncated"] or any(result["omitted"].values())
    return result
