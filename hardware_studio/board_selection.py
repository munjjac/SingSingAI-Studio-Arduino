"""Explicit board selection with full project history and no source rewriting."""
import secrets
from fastapi import HTTPException
from .boards import board_catalog, get_board, validate_assignments


def select_board(body, s):
    board_id = body.get("board")
    if isinstance(board_id, str) and board_id.startswith("fqbn:"):
        known = next((b for b in board_catalog() if not b["id"].startswith("fqbn:") and b["fqbn"] == board_id[5:]), None)
        if known: board_id = known["id"]
    if isinstance(board_id, str) and board_id.startswith("fqbn:"):
        from .embedded_packages import EmbeddedPackages
        try: EmbeddedPackages().board(board_id[5:])
        except ValueError as exc: raise HTTPException(422, str(exc)) from exc
    elif board_id not in {item["id"] for item in board_catalog()}:
        raise HTTPException(422, "목록에 있는 지원 보드를 선택하세요.")
    with s.revision_mutation():
        current = s.read_project()
        s.ensure_c_project(current)
        if s.project_framework(current) == "espidf" and (get_board(board_id).get("generic") or get_board(board_id)["target"] == "avr"):
            raise HTTPException(422, "AVR 보드는 Arduino 프로젝트에서 사용하세요.")
        s.ensure_revision_history()
        before = s.check_revision_guard(body, current)
        if current["board"] == board_id:
            return {"changed": False, "project": s.project_view(current), "board": get_board(board_id)}
        desired = s.REVISIONS.capture(s.WORKSPACE, current)
        desired["metadata"]["board"] = board_id
        label = get_board(board_id)["label"]
        record = s.REVISIONS.create(desired, kind="checkpoint", parent_id=before["current_revision_id"], label=label + " 보드 선택")
        try:
            restored, checkpoint = s.REVISIONS.restore(record["id"], s.WORKSPACE, current, s.PROJECT_PATH,
                s.save_project, checkpoint_label="보드 변경 전 작업")
        except BaseException:
            if s.REVISIONS.state()["current_revision_id"] != record["id"]:
                s.REVISIONS.discard_unactivated_candidate(record["id"])
            raise
        s.LATEST_BUILD = None
        s.IDF_CACHE = None
        validation = validate_assignments(restored["assignments"], board_id)
        message = label + "를 선택했습니다. 코드와 대화는 유지했습니다. 업로드 전에 다시 컴파일하세요."
        if not validation["valid"]:
            message += " 현재 연결에서 확인할 내용: " + " / ".join(e["message"] for e in validation["errors"])
        warnings = []
        try:
            s.append_chat("system", message, secrets.token_hex(12), content_type="text", status="completed", revision_id=record["id"])
        except Exception:
            warnings.append("보드를 변경했지만 대화 기록을 추가하지 못했습니다.")
        return {"changed": True, "project": s.project_view(restored), "board": get_board(board_id),
                "validation": validation, "revision": record, "checkpoint_revision": checkpoint,
                "message": message, "warnings": warnings}
