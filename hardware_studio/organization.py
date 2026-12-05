"""Conversation proposals and byte-preserving C module extraction in memory.

This is deliberately separate from model-authored edits: existing function
bodies are relocated verbatim. Shared mutable state/conditional compilation
is not guessed. The normal compiler and revision transaction still gate commit.
"""
from collections import defaultdict
import difflib
import json
from pathlib import PurePosixPath
import re

from .code_index import CodeIndex, sha256, validate_files, validate_path

FAMILIES = {"led":r"LED|전등", "sensor":r"센서|sensor", "button":r"버튼|button",
            "motor":r"모터|motor", "display":r"화면|디스플레이|display", "wifi":r"와이파이|Wi-Fi|wifi",
            "network":r"통신|network", "timer":r"타이머|timer"}


def source_hash(files):
    return sha256(json.dumps(files, sort_keys=True, ensure_ascii=False))


def split_request(prompt):
    return bool(re.search(r"분리|나눠|나누|쪼개|\bsplit\b|\bextract\b|\bseparate\b",prompt,re.I) and
                re.search(r"파일|코드|기능|함수|모듈|제안|file|code|function|module",prompt,re.I))


def module_paths(files, source, module):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}",module): raise ValueError("모듈 이름을 확인하세요.")
    directory = str(PurePosixPath(source).parent)
    occupied = {p.casefold() for p in files}
    for suffix in ("", "_module", *[f"_module{i}" for i in range(2,100)]):
        paths = [f"{directory}/{module}{suffix}.{ext}" for ext in ("c","h")]
        if not any(p.casefold() in occupied for p in paths): return paths
    raise ValueError("새 모듈 파일 이름을 정하지 못했습니다.")


def propose(files, *, prompt=None):
    index = CodeIndex().build(files)
    if index.get("parser") != "tree-sitter-c" or not index["valid"]: return []
    groups = defaultdict(list)
    functions = [b for b in index["blocks"] if b["kind"]=="function" and b["editable"] and not b["scope"] and b["name"]!="app_main" and b["path"].endswith(".c")]
    if prompt:
        named = [b for b in functions if re.search(r"(?<![\w])"+re.escape(b["name"])+r"(?![\w])",prompt)]
        if named and len({b["path"] for b in named})==1:
            groups[(named[0]["path"],named[0]["name"].lower()[:30])]=named
    if not groups:
        for block in functions:
            name = block["name"].lower()
            family = next((key for key in FAMILIES if re.search(r"(?:^|_)"+key+r"(?:_|$)", name)),None)
            family = family or (name.split("_")[0] if "_" in name else None)
            if family: groups[(block["path"],family)].append(block)
    proposals=[]
    for (path,family),blocks in sorted(groups.items()):
        if not prompt:
            total = sum(b["kind"]=="function" and b["path"]==path for b in index["blocks"])
            if len(blocks)<2 or total==len(blocks) or (total<5 and len(files[path].splitlines())<160): continue
        elif len(groups)>1 and not (re.search(FAMILIES.get(family,re.escape(family)),prompt,re.I) or
                                                  any(b["name"] in prompt for b in blocks)):
            continue
        if len(blocks)>12: continue
        try:
            paths=module_paths(files,path,family)
            proposal={"key":sha256(path+"|"+"|".join(b["name"] for b in blocks))[:24],
                      "source_hash":source_hash(files), "source_file":path,"new_files":paths,
                      "block_ids":[b["id"] for b in blocks],"functions":[b["name"] for b in blocks],
                      "status":"pending", "request":f"{path}의 {', '.join(b['name'] for b in blocks)} 함수를 별도 파일로 분리해줘. 동작은 그대로 유지해.",
                      "reason":f"{path}에 함께 있는 {family} 관련 함수 {len(blocks)}개를 별도 파일로 묶을 수 있습니다."}
            # Only recommend a concrete extraction that passes structural checks.
            move_module(files,proposal)
            proposals.append(proposal)
        except ValueError:
            continue
    return proposals


def move_module(files, proposal):
    if proposal.get("source_hash") != source_hash(files):
        raise ValueError("분리 제안 이후 코드가 변경됐습니다. 현재 코드에서 다시 분리를 요청해 주세요.")
    index=CodeIndex().build(files)
    if index.get("parser")!="tree-sitter-c" or not index["valid"]: raise ValueError("C 문법을 먼저 확인하세요.")
    path=proposal["source_file"]
    if path not in files or re.search(r"^\s*#\s*(?:if|ifdef|ifndef|else|elif)\b",files[path],re.M):
        raise ValueError("조건부 컴파일이 있는 파일은 분리할 기능을 더 작게 지정해 주세요.")
    source_blocks=[b for b in index["blocks"] if b["path"]==path]
    # Moving code across translation units must not silently change macros
    # whose value depends on the location, or reorder include configuration.
    if re.search(r"\b__(?:FILE|LINE|COUNTER|BASE_FILE|INCLUDE_LEVEL)__\b|^\s*#\s*(?:pragma|undef)\b", files[path], re.M):
        raise ValueError("파일 위치나 전처리 순서에 의존하는 코드입니다. 분리할 범위를 먼저 정리해 주세요.")
    includes_at=[b["start_byte"] for b in source_blocks if b["kind"]=="include"]
    if includes_at and any(b["kind"]!="include" and b["start_byte"]<max(includes_at) for b in source_blocks):
        raise ValueError("헤더 앞의 설정에 의존하는 코드입니다. 헤더와 설정을 먼저 정리해 주세요.")
    by_id={b["id"]:b for b in source_blocks}
    roots=proposal.get("block_ids",[])
    if not roots or any(key not in by_id or by_id[key]["kind"]!="function" or by_id[key]["name"]=="app_main" for key in roots):
        raise ValueError("분리할 기존 함수를 확인하지 못했습니다.")
    selected=set(roots)
    while True:
        refs=set().union(*(set(by_id[key]["identifiers"])-set(by_id[key]["names"]) for key in selected))
        additions={b["id"] for b in source_blocks if b["id"] not in selected and b["kind"]!="include"
                   and not b.get("function_declaration") and refs.intersection(b["names"])}
        if not additions: break
        selected.update(additions)
        if len(selected)>32: raise ValueError("함께 옮길 의존성이 많습니다. 분리할 함수를 더 작게 지정해 주세요.")
    blocks=sorted((by_id[key] for key in selected),key=lambda b:b["start_byte"])
    if any(not b["editable"] or b["scope"] or b["name"]=="app_main" or re.search(r"\binline\b",b["signature"]) for b in blocks):
        raise ValueError("이 함수의 범위 또는 형식은 본문을 그대로 옮기는 분리에서 지원하지 않습니다.")
    moved_functions=[b for b in blocks if b["kind"]=="function"]
    names={b["name"] for b in moved_functions}
    if any(b["kind"]=="function" and b["path"]!=path and b["name"] in names for b in index["blocks"]):
        raise ValueError("다른 파일에 같은 이름의 함수가 있어 공개 함수로 연결할 수 없습니다.")
    outside=[b for b in source_blocks if b["id"] not in selected and not b.get("function_declaration")]
    for block in blocks:
        if block["kind"] not in ("function","macro") and any(set(block["names"]).intersection(b["identifiers"]) for b in outside):
            raise ValueError("다른 기능과 공유하는 상태 또는 자료형이 있습니다. 먼저 공유 상태를 전달하는 함수로 정리해 주세요.")
    # Preserve existing static forward declarations by replacing their role with
    # the generated public header. Function implementations are never recreated.
    prototypes=[b for b in source_blocks if b.get("function_declaration") and set(b["names"]).intersection(names)]
    moved=blocks+prototypes
    new_paths=proposal["new_files"]
    if len(new_paths)!=2 or {PurePosixPath(p).suffix for p in new_paths}!={".c",".h"}: raise ValueError("C/헤더 파일 쌍이 필요합니다.")
    for new in new_paths:
        validate_path(new,source_only=True)
        if new.casefold() in {p.casefold() for p in files} or PurePosixPath(new).parent!=PurePosixPath(path).parent:
            raise ValueError("새 모듈은 같은 폴더의 새로운 파일이어야 합니다.")
    c_path=next(p for p in new_paths if p.endswith(".c"));h_path=next(p for p in new_paths if p.endswith(".h"))
    includes="\n".join(b["text"].strip() for b in source_blocks if b["kind"]=="include")
    public=lambda text:re.sub(r"^\s*static\s+","",text,count=1)
    header="#pragma once\n"+includes+"\n\n"+"\n".join(public(b["signature"]).strip()+";" for b in moved_functions)+"\n"
    content=f'#include "{PurePosixPath(h_path).name}"\n\n'+"\n\n".join((b.get("comment","")+"\n" if b.get("comment") else "")+
               (public(b["text"]) if b["kind"]=="function" else b["text"]) for b in blocks)+"\n"
    data=files[path].encode();operations=[(0,0,f'#include "{PurePosixPath(h_path).name}"\n'.encode())]
    copied_macros={b["id"] for b in blocks if b["kind"]=="macro" and any(set(b["names"]).intersection(x["identifiers"]) for x in outside)}
    for block in moved:
        if block["id"] in copied_macros: continue
        start=block["start_byte"]
        comment=block.get("comment","").encode()
        prefix=data[:start].rstrip()
        if comment and prefix.endswith(comment): start=len(prefix)-len(comment)
        operations.append((start,block["end_byte"],b""))
    preserved=[];chunks=[];cursor=written=0
    for start,end,replacement in sorted(operations):
        if start<cursor: raise ValueError("분리 대상의 코드 범위가 겹칩니다.")
        segment=data[cursor:start]
        if segment: preserved.append({"path":path,"old_start_byte":cursor,"old_end_byte":start,"new_start_byte":written,"new_end_byte":written+len(segment)})
        chunks.extend((segment,replacement));written+=len(segment)+len(replacement);cursor=end
    if data[cursor:]: preserved.append({"path":path,"old_start_byte":cursor,"old_end_byte":len(data),"new_start_byte":written,"new_end_byte":written+len(data[cursor:])})
    chunks.append(data[cursor:])
    result={**files,path:b"".join(chunks).decode(),c_path:content,h_path:header}
    validate_files(result);after=CodeIndex().build(result)
    if not after["valid"]: raise ValueError("분리한 파일의 C 문법 검사에 실패했습니다.")
    for old in moved_functions:
        new=next((b for b in after["blocks"] if b["path"]==c_path and b["kind"]=="function" and b["name"]==old["name"]),None)
        if not new or new["text"]!=public(old["text"]): raise ValueError("이동한 함수 본문이 원본과 다릅니다.")
    for segment in preserved:
        if data[segment["old_start_byte"]:segment["old_end_byte"]]!=result[path].encode()[segment["new_start_byte"]:segment["new_end_byte"]]:
            raise ValueError("이동 범위 밖 코드가 변경됐습니다.")
    changed=[p for p in result if result[p]!=files.get(p)]
    diffs=[{"path":p,"diff":"".join(difflib.unified_diff(files.get(p,"").splitlines(keepends=True),result[p].splitlines(keepends=True),fromfile=p+" (before)" if p in files else "/dev/null",tofile=p+" (after)"))} for p in changed]
    unchanged=sorted(set(files)-{path})
    return {"files":result,"changed_files":changed,"diffs":diffs,"configuration_edits":[],
            "moved_functions":[b["name"] for b in moved_functions],
            "preservation":{"verified":True,"unchanged_files":unchanged,"unchanged_bytes":sum(s["old_end_byte"]-s["old_start_byte"] for s in preserved),
                            "scope":"unchanged_function_bodies_and_bytes_outside_moved_blocks","function_bodies_preserved":True},
            "report":{"untouched_bytes_verified":True,"preserved_segments":preserved,"unchanged_files":unchanged,
                      "operations":[{"kind":"move","path":path,"block_id":b["id"],"destination":c_path} for b in blocks]}}
