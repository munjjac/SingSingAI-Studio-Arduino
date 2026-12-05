"""Explicit conversation commands resolve stored revisions without an LLM."""
import re
import secrets

from fastapi import HTTPException
from .workspace import WorkspaceError

ACTION = r"(?:되돌려\s*(?:줘|주세요|주십시오)?|되돌아가\s*(?:줘|주세요)?|돌아가\s*(?:줘|주세요)?|복원\s*(?:해\s*(?:줘|주세요)?|해주세요)|롤백\s*(?:해\s*(?:줘|주세요)?|해주세요))"


def recognize(prompt):
    if not isinstance(prompt, str): return None
    text = re.sub(r"\s+", " ", prompt.strip()).rstrip(".!。")
    text = re.sub(r"^(?:코드(?:를)?|프로젝트(?:를)?)\s+", "", text)
    numbered_ui = re.fullmatch(r"[vV](\d{1,9})\s*(?:버전)?\s*(?:의\s*)?(?:코드|상태)?\s*(?:으?로)?\s*" + ACTION, text)
    if numbered_ui: return {"kind":"sequence", "number":int(numbered_ui.group(1))}
    if re.fullmatch(r"(?:이전|직전|바로 전|한 단계 전)(?:\s*(?:상태|코드|버전|프로젝트))?(?:으?로)?\s*"+ACTION, text):
        return {"kind":"previous"}
    if re.fullmatch(ACTION, text) or text.lower() == "undo" or re.fullmatch(r"방금(?: 한)?\s*(?:변경|수정|작업)(?:을)?\s*취소\s*해\s*(?:줘|주세요)",text):
        return {"kind":"previous"}
    numbered = re.fullmatch(r"(?:(대화|버전|체크포인트)\s*(\d{1,9})\s*(?:번|번째)?|(\d{1,9})\s*(?:번|번째)\s*(대화|버전))\s*(?:의\s*)?(?:코드|상태|프로젝트)?\s*(?:으?로)?\s*"+ACTION,text)
    if numbered:
        label, first, second, suffix = numbered.group(1,2,3,4)
        return {"kind":"checkpoint" if label == "체크포인트" else "version", "number":int(first or second)}
    # An otherwise explicit command with an unclear target gets guidance, never
    # an inferred destructive action. Requests to implement/describe undo remain code requests.
    if re.fullmatch(r"(?:그때|예전|원래)(?:\s*(?:상태|코드|버전))?(?:으?로)?\s*"+ACTION,text):
        return {"kind":"unclear"}
    if (re.match(r"(?:\d+\s*(?:번|번째)\s*(?:대화|버전)|(?:대화|버전|체크포인트)\s*\d+|이전 상태)",text)
        and re.search(r"되돌리|되돌려|돌아가|복원",text)
        and not re.search(r"버튼|함수|기능|구현|설명|예시|문구|말아|지\s*마|않",text)):
        return {"kind":"unclear"}
    return None


def previous_revision(s, project, status, records):
    by_id={r["id"]:r for r in records}
    current=by_id.get(status["current_revision_id"])
    if not current: return None
    if status["has_uncommitted_changes"]: return current
    def predecessor(record):
        # Partial commits create the candidate and then the pre-commit
        # checkpoint consecutively under STATE_LOCK, preserving manual edits.
        if record["kind"] == "generation":
            checkpoint=next((r for r in records if r["sequence"]==record["sequence"]+1
                and r["kind"]=="checkpoint" and r.get("parent_id")==record.get("parent_id")
                and r.get("label")=="부분 수정 전 작업 상태"),None)
            if checkpoint:
                parent=by_id.get(checkpoint.get("parent_id"))
                return parent if parent and parent["snapshot_sha256"]==checkpoint["snapshot_sha256"] else checkpoint
        return by_id.get(record.get("parent_id"))
    original=current["snapshot_sha256"]
    seen=set()
    while current and current["id"] not in seen:
        seen.add(current["id"])
        current=predecessor(current)
        if current and current["snapshot_sha256"]!=original: return current
    return None


def execute(body, s):
    command=recognize(body.get("prompt"))
    if command is None: return {"handled":False}
    with s.revision_mutation():
        project=s.read_project();s.ensure_revision_history()
        status=s.check_revision_guard(body,project)
        records=s.REVISIONS.list()
        target=None
        if command["kind"]=="previous": target=previous_revision(s,project,status,records)
        elif command["kind"]=="checkpoint":
            target=next((r for r in records if r["sequence"]==command["number"] and r["kind"]=="checkpoint"),None)
        elif command["kind"]=="version":
            target=next((r for r in records if r["version_number"]==command["number"]),None)
        elif command["kind"]=="sequence":
            target=next((r for r in records if r["sequence"]==command["number"]),None)
        request_id=secrets.token_hex(12)
        s.append_chat("user",body["prompt"],request_id,status="submitted",content_type="text",source="conversation_command")
        def reply(message, **extra):
            s.append_chat("assistant",message,request_id,content_type="text",source="conversation_command",
                          status="completed" if extra.get("restored") else "needs_input",**extra)
            return {"handled":True,"message":message,**extra}
        if not target:
            versions=[r["version_number"] for r in records if r["version_number"] is not None]
            available=" 저장된 대화 번호: "+", ".join(map(str,versions[-12:]))+"." if versions else " 아직 저장된 대화 버전이 없습니다."
            return reply(("현재 작업 흐름에 돌아갈 이전 상태가 없습니다." if command["kind"]=="previous" else
                          f"대화 {command['number']}번의 저장된 코드를 찾지 못했습니다." if command["kind"]=="version" else
                          "복원할 버전을 확인하지 못했습니다. ‘29번 대화의 코드로 되돌려줘’처럼 말씀해 주세요.")+available)
        if target["scope"]=="code_only":
            return reply("이 버전은 초기 형식으로 코드만 보관되어 있어 파일 구조 전체를 복원할 수 없습니다. 버전 기록에서 보관된 코드를 열어 확인해 주세요.")
        if target["id"]==status["current_revision_id"] and not status["has_uncommitted_changes"]:
            return reply("이미 해당 대화 버전의 코드와 파일 구조를 사용 중입니다.")
        try:
            result=s.restore_revision_locked(target["id"],project,status)
        except (HTTPException, WorkspaceError) as exc:
            return reply(str(getattr(exc,"detail",str(exc)))+" 기존 작업은 유지했습니다.")
        label=f"v{target['sequence']}" if command["kind"]=="sequence" else f"대화 {target['version_number']}번" if target["version_number"] is not None else f"체크포인트 {target['sequence']}"
        message=f"{label}의 코드와 파일 구조로 복원했습니다. 복원 전 작업도 보관했으며 이후 대화와 버전 기록은 남아 있습니다."
        result.update(handled=True,message=message)
        try:
            reply(message,restored=True,revision_id=target["id"],version_number=target["version_number"],
                  checkpoint_revision_id=result["checkpoint_revision"]["id"],revision_scope="workspace")
        except Exception:
            result["warnings"].append("복원은 완료했지만 대화 결과를 기록하지 못했습니다. 버전 기록을 새로고침하세요.")
        return result
