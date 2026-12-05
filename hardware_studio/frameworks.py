"""Start a framework workspace while preserving the previous project in history."""
from copy import deepcopy
import secrets

from fastapi import HTTPException
from .workspace import entrypoint

def start_framework(body, service):
    s = service
    framework = body.get("framework")
    if framework != "espidf":
        raise HTTPException(422, "새 작업은 ESP-IDF C 형식만 지원합니다.")
    from .idf_codegen import initial_idf_code
    try:
        initial_code = initial_idf_code(body.get("comment_language", "ko"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with s.revision_mutation():
        current = s.read_project()
        s.ensure_revision_history()
        state = s.check_revision_guard(body, current)
        project = s.default_project()
        project.update(framework=framework, language="c", code=initial_code,
                       model=current["model"], board=current["board"], prompt=current.get("prompt", ""))
        from .boards import board_target, S3_BOARD
        if board_target(project) == "avr":
            project["board"] = S3_BOARD
        metadata = {key: deepcopy(project[key]) for key in ("board", "assignments", "library_ids", "model", "framework", "language")}
        desired = {"files": {entrypoint(project): project["code"]}, "metadata": metadata}
        s.REVISIONS.validate_snapshot(s.WORKSPACE, desired)
        label = "새 C 프로젝트"
        record = s.REVISIONS.create(desired, kind="checkpoint", parent_id=None, label=label)
        try:
            restored, checkpoint = s.REVISIONS.restore(record["id"], s.WORKSPACE, current, s.PROJECT_PATH,
                                                       s.save_project, checkpoint_label="코드 형식 변경 전 작업")
        except BaseException:
            if s.REVISIONS.state()["current_revision_id"] != record["id"]:
                s.REVISIONS.discard_unactivated_candidate(record["id"])
            raise
        s.LATEST_BUILD = None
        warnings = []
        try:
            s.append_chat("system", label + "를 시작했습니다. 이전 파일과 설정은 버전 기록의 체크포인트에 보관했습니다.",
                          secrets.token_hex(12), content_type="framework", status="completed", framework=framework,
                          revision_id=record["id"], checkpoint_revision_id=checkpoint["id"],
                          previous_revision_id=state["current_revision_id"])
        except Exception:
            warnings.append("새 작업은 준비되었지만 대화 기록을 남기지 못했습니다.")
        try:
            status = s.REVISIONS.status(s.WORKSPACE, restored)
        except Exception:
            status = {"current_revision_id": record["id"], "workspace_revision": None, "has_uncommitted_changes": False}
            warnings.append("새 작업 상태를 새로고침하세요.")
        return {"started": True, "project": s.project_view(restored), "entrypoint": entrypoint(restored),
                "revision": record, "checkpoint_revision": checkpoint, "warnings": warnings, **status}
