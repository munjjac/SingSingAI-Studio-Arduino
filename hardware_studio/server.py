from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from urllib.parse import urlparse

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .boards import get_board, validate_assignments, assignment_to_context, board_target, board_catalog, UNO_BOARD
from .board_packages import BoardPackages
from .library_registry import LibraryRegistry
from .build import BuildManager
from .espidf import EspIdfBuildManager
from .idf_codegen import DEFAULT_CODE, initial_idf_code, validate_comment_language, inspect_comment_language, add_api_explanations
from .libraries import LibraryManager
from .model import ModelManager, MODELS, gpu_snapshot, gpu_capability, detect_gpus, build_messages
from .model_catalog import model_directory, model_installed, cpu_runtime, cuda_runtime_available
from .model_downloads import ModelDownloads, DownloadError
from .codecheck import inspect_code, inspect_request_constraints, compiler_feedback
from .workspace import Workspace, WorkspaceError, entrypoint, project_framework, is_c_project, is_editable_project
from .ai_connection import ConnectionStore, APIModel, RoutingModelManager, reported_token_total
from .arduino_project import initial_arduino_code, board_fqbn
from .revisions import RevisionStore, digest
from .memory import ProjectMemory
from .code_index import CodeIndex
from .change_summary import build_change_summary
from . import project_archive, project_changes
from .request_contract import prepare_request, inspect_contract
from .library_workspace import dht11_libraries, generation_library_context
from . import organization
from . import conversation_commands
from . import projects
from .uploading import capture_upload_request, finish_generation_upload, outcome as upload_outcome, selected_identity
from .serial_monitor import SerialMonitor
from .sketch_naming import next_sketch_name

ROOT = Path(__file__).resolve().parents[1]
DATA_HOME = Path(os.environ.get("HARDWARE_STUDIO_DATA_ROOT", ROOT / ".runtime"))
DATA = project_archive.active_data(DATA_HOME)
DATA.mkdir(parents=True, exist_ok=True)
PROJECT_PATH = DATA / "project.json"
STATE_LOCK = threading.RLock()
BUILD_LOCK = threading.Lock()
SERIAL_MONITOR = SerialMonitor()
LIBRARIES = LibraryManager(DATA / "libraries")
LIBRARY_STORE = LibraryManager(DATA_HOME / "library-store")
WORKSPACE = Workspace(DATA / "workspace", LIBRARIES)
CHAT_PATH = DATA / "chat.json"
REVISIONS = RevisionStore(DATA / "revisions")
BUILDER = BuildManager(DATA / "builds", fqbn="esp32:esp32:esp32s3:FlashSize=8M,PartitionScheme=default_8MB,PSRAM=disabled,CPUFreq=240")
BOARD_PACKAGES = BoardPackages(BUILDER)
LIBRARY_REGISTRY = LibraryRegistry()
IDF_BUILDER = EspIdfBuildManager(DATA / "idf-builds")
AI_CONNECTION = ConnectionStore(DATA_HOME / "ai-connection")
MODEL = RoutingModelManager(ROOT, AI_CONNECTION, port=int(os.environ.get("HARDWARE_STUDIO_MODEL_PORT", "8181")))
MODEL_DOWNLOADS = ModelDownloads(ROOT)
LATEST_BUILD = None
PORTS_CACHE = []
PORTS_SCANNED = False
ARDUINO_CACHE = None
IDF_CACHE = None
MEMORY_STORES = OrderedDict()
CODE_INDEX = CodeIndex()


def builder_for(project):
    global IDF_BUILDER, IDF_CACHE, ARDUINO_CACHE
    if project_framework(project) != "espidf":
        fqbn = board_fqbn(project)
        if getattr(BUILDER, "fqbn", None) != fqbn:
            BUILDER.fqbn = fqbn
            BUILDER._last_build = None
            ARDUINO_CACHE = None
        return BUILDER
    target = board_target(project)
    if target == "avr":
        raise HTTPException(422, "AVR 보드는 Arduino 프로젝트에서 사용하세요.")
    if getattr(IDF_BUILDER, "target", "esp32s3") != target:
        IDF_BUILDER = EspIdfBuildManager(DATA / "idf-builds", target=target)
        IDF_CACHE = None
    return IDF_BUILDER


def project_view(project):
    archived = not is_editable_project(project)
    return {**project, "preferences": project_archive.preferences(CHAT_PATH.parent), "entrypoint": entrypoint(project), "read_only": archived,
            "read_only_reason": "이전 ESP-IDF C++ 작업은 열람 전용입니다. 새 Arduino 프로젝트를 시작하세요." if archived else ""}


def ensure_c_project(project, path=None):
    if not is_editable_project(project):
        raise HTTPException(409, project_view(project)["read_only_reason"])
    if project_framework(project) == "arduino":
        return
    names = [name for name, _ in WORKSPACE._main_files()]
    if path is not None:
        if not isinstance(path, str):
            raise HTTPException(422, "파일 경로가 필요합니다.")
        names.append(path)
    if any(Path(name).suffix.lower() in {".ino", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx"} for name in names):
        raise HTTPException(422, "ESP-IDF C 프로젝트의 소스 파일은 .c와 .h만 지원합니다.")


def capture_generation_upload(body, project):
    try:
        return capture_upload_request(body.get("upload"), builder_for(project), BUILD_LOCK)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def generation_upload(intent, **kwargs):
    return finish_generation_upload(sys.modules[__name__], intent, **kwargs)


def reconnect_serial(builder, port, baud, identity):
    if identity is None:
        raise ValueError("기존 장치를 확인할 수 없습니다. 포트를 다시 선택해 연결하세요.")
    deadline = time.monotonic() + 4
    while True:
        current = selected_identity(builder.ports(), port)
        if current is not None:
            if current != identity:
                raise ValueError("장치 연결이 변경됐습니다. 포트를 다시 선택해 연결하세요.")
            try:
                SERIAL_MONITOR.connect(port, baud)
                return
            except ValueError:
                if time.monotonic() >= deadline:
                    raise
        elif time.monotonic() >= deadline:
            raise ValueError(f"{port} 포트가 다시 나타나지 않았습니다.")
        time.sleep(.25)


@contextmanager
def serial_access(builder, port):
    """Caller owns BUILD_LOCK. Release the monitor for flash/probe, then resume."""
    state = SERIAL_MONITOR.snapshot()
    resume = state["connected"] and state["port"] == port
    identity = selected_identity(builder.ports(), port) if resume else None
    if resume: SERIAL_MONITOR.disconnect("보드 작업을 위해 잠시 연결 해제")
    try:
        yield
    finally:
        if resume:
            try:
                reconnect_serial(builder, port, state["baud"], identity)
            except Exception as exc:
                SERIAL_MONITOR.error = "보드 작업은 종료됐지만 시리얼 재연결에 실패했습니다. " + str(exc)
                SERIAL_MONITOR._append("status", SERIAL_MONITOR.error + "\n")


@contextmanager
def serial_mutation():
    if not BUILD_LOCK.acquire(blocking=False):
        raise HTTPException(409, "보드 작업이 끝난 뒤 시리얼 연결을 변경하세요.")
    try:
        yield
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        BUILD_LOCK.release()


def summarize_candidate(before, after, prompt):
    """Receipts must describe the actual request-start files and never block a save."""
    try:
        return summary_status(build_change_summary(before, after, prompt, indexer=CODE_INDEX), "proposed")
    except Exception:
        # Missing evidence is preferable to invented counts; the UI retains its diff fallback.
        return None


def summary_status(summary, status):
    return {**summary, "applied": status == "applied", "status": status} if summary is not None else None


def candidate_diffs(before, after):
    changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
    return {"changed_files": changed, "diffs": [{"path":path, "diff": "".join(difflib.unified_diff(
        before.get(path, "").splitlines(keepends=True), after.get(path, "").splitlines(keepends=True),
        fromfile="a/" + path, tofile="b/" + path))} for path in changed]}


def project_memory():
    # Derive from the chat store so isolated test/project workspaces never share
    # an archive merely because they reuse this Python module.
    path = CHAT_PATH.parent / "project-memory.sqlite3"
    key = str(path.resolve())
    if key not in MEMORY_STORES:
        MEMORY_STORES[key] = ProjectMemory(path)
    MEMORY_STORES.move_to_end(key)
    while len(MEMORY_STORES) > 8:
        MEMORY_STORES.popitem(last=False)
    return MEMORY_STORES[key]

def default_project():
    return {"id": "default", "framework": "arduino", "language": "cpp", "board": UNO_BOARD, "assignments": [],
       "name": next_sketch_name(DATA_HOME), "untitled": True, "library_ids": [], "code": initial_arduino_code(), "prompt": "",
       "model": "auto"}


def read_project():
    with STATE_LOCK:
        REVISIONS.recover(WORKSPACE, PROJECT_PATH)
        if PROJECT_PATH.exists():
            project = json.loads(PROJECT_PATH.read_text(encoding="utf-8"))
        else:
            project = default_project()
        needs_name = project_framework(project) == "arduino" and project.get("untitled") and project.get("name") in (None, "", "이름 없음")
        if needs_name: project["name"] = next_sketch_name(DATA_HOME)
        WORKSPACE.initialize(project)
        project["code"] = WORKSPACE.read(entrypoint(project), project)["content"]
        project["workspace_revision"] = WORKSPACE.revision(WORKSPACE.source_files(project))
        if needs_name or not PROJECT_PATH.exists():
            from .revisions import atomic_json
            atomic_json(PROJECT_PATH, project)
        return project


def save_project(project):
    with STATE_LOCK:
        WORKSPACE.sync_project(project)
        project["workspace_revision"] = WORKSPACE.revision(WORKSPACE.source_files(project))
        temporary = PROJECT_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(PROJECT_PATH)


def fingerprint(project):
    fields = {key: project.get(key) for key in ("board", "assignments", "library_ids", "code", "workspace_revision")}
    fields.update(framework=project_framework(project), entrypoint=entrypoint(project))
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def generation_revision(project):
    return hashlib.sha256(json.dumps(project, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def journal(event):
    event = {"timestamp_utc": datetime.now(timezone.utc).isoformat(), **event}
    with STATE_LOCK:
        with (DATA / "events.jsonl").open("a", encoding="utf-8") as output:
            output.write(json.dumps(event, ensure_ascii=False) + "\n")


def read_chat():
    with STATE_LOCK:
        if not CHAT_PATH.exists():
            return []
        if CHAT_PATH.stat().st_size > 2_000_000:
            raise HTTPException(413, "대화 기록 크기를 확인하세요.")
        return json.loads(CHAT_PATH.read_text(encoding="utf-8"))["messages"]


def save_chat(messages):
    with STATE_LOCK:
        project_memory().archive(messages)
        messages = messages[-200:]
        encoded = json.dumps({"messages": messages}, ensure_ascii=False, indent=2)
        while len(encoded.encode("utf-8")) > 2_000_000 and messages:
            messages = messages[1:]
            encoded = json.dumps({"messages": messages}, ensure_ascii=False, indent=2)
        temporary = CHAT_PATH.with_suffix(".tmp")
        temporary.write_text(encoded, encoding="utf-8")
        temporary.replace(CHAT_PATH)


def append_chat(role, content, request_id, **metadata):
    with STATE_LOCK:
        item = {"id": secrets.token_hex(12), "role": role, "content": content,
                "request_id": request_id, "timestamp_utc": datetime.now(timezone.utc).isoformat(), **metadata}
        save_chat([*read_chat(), item])
        return item


def reject_pin_request(prompt, message, parent_revision_id):
    """Keep actionable board guidance in the project conversation, without inference."""
    request_id = secrets.token_hex(12)
    with STATE_LOCK:
        timestamp = datetime.now(timezone.utc).isoformat()
        common = {"request_id": request_id, "timestamp_utc": timestamp,
                  "parent_revision_id": parent_revision_id, "content_type": "text"}
        save_chat([*read_chat(),
            {**common, "id": secrets.token_hex(12), "role": "user", "content": prompt, "status": "submitted"},
            {**common, "id": secrets.token_hex(12), "role": "assistant", "content": message,
             "status": "needs_input", "saved": False, "source": "board_validation"}])
    raise HTTPException(422, {"message": message, "request_recorded": True, "request_id": request_id})


def organization_for_request(body, files):
    """A button selects a stored concrete proposal; plain chat can select one too."""
    prompt=body.get("prompt", "")
    identity=body.get("organization_id")
    if identity is not None:
        if not isinstance(identity,str): raise HTTPException(422,"분리 제안 번호를 확인하세요.")
        item=next((m for m in reversed(read_chat()) if m.get("id")==identity and m.get("organization")),None)
        if not item or item["organization"].get("status")!="pending": raise HTTPException(409,"이 분리 제안은 이미 처리됐거나 찾을 수 없습니다. 대화로 다시 분리를 요청해 주세요.")
        proposal={**item["organization"],"message_id":item["id"]}
        if proposal["source_hash"]!=organization.source_hash(files): raise HTTPException(409,"제안 이후 코드가 변경됐습니다. 현재 코드에서 다시 분리를 요청해 주세요.")
        return proposal
    if not isinstance(prompt,str) or not organization.split_request(prompt): return None
    if re_search_proposal_reference(prompt):
        item=next((m for m in reversed(read_chat()) if m.get("organization",{}).get("status")=="pending"),None)
        if item and item["organization"]["source_hash"]==organization.source_hash(files):
            return {**item["organization"],"message_id":item["id"]}
    choices=organization.propose(files,prompt=prompt)
    return choices[0] if len(choices)==1 else None


def re_search_proposal_reference(prompt):
    return any(term in prompt for term in ("제안", "추천", "그대로 분리", "그렇게 분리"))


def mark_organization(identity, status):
    if not identity: return
    with STATE_LOCK:
        messages=read_chat()
        for item in messages:
            if item.get("id")==identity and item.get("organization"):
                item["organization"]["status"]=status
        save_chat(messages)


def ensure_revision_history():
    messages = read_chat()
    if REVISIONS._path("state.json").exists() and not any(
        item.get("role")=="assistant" and item.get("saved") and item.get("status")=="completed"
        and not item.get("revision_id") for item in messages
    ):
        return
    if REVISIONS.migrate_chat(messages, WORKSPACE):
        save_chat(messages)


def valid_model_selection(value):
    return isinstance(value, str) and (value == "auto" or value in MODELS)


def generation_environment():
    """One GPU probe for both the status display and installed model choices."""
    detection = detect_gpus()
    capability = gpu_capability(detection=detection)
    selected_gpu = capability.get("selected_gpu") or {}
    gpu = gpu_snapshot(selected_gpu.get("uuid"), detection=detection)
    cuda_available = cuda_runtime_available(ROOT)
    cpu_available = cpu_runtime(ROOT).is_file()
    runtime_available = cuda_available or cpu_available
    cpu_default = cpu_available and not (cuda_available and capability["model_support"]["qwen1_5b"]["supported"])
    if cpu_default:
        capability = {**capability, "status": "supported", "reason": "cpu_runtime", "recommended_model": "qwen1_5b",
                      "message": "이 PC에서는 소형 모델을 CPU로 실행합니다."}
    choices = []
    for model_id, model in MODELS.items():
        support = capability["model_support"][model_id]
        downloaded = model_installed(ROOT, model_id)
        cpu_supported = cpu_available and model_id == "qwen1_5b"
        supported = support["supported"] or cpu_supported
        has_runtime = (support["supported"] and cuda_available) or cpu_supported
        available = bool(has_runtime and downloaded)
        reason = ""
        if not supported:
            reason = support.get("message") or capability["message"]
        elif not downloaded:
            reason = "모델 보관함에서 사용할 모델을 다운로드하세요."
        elif not has_runtime:
            reason = "로컬 AI 실행기가 준비되지 않았습니다. Studio를 다시 열어 설치를 재시도하세요."
        choices.append({"id": model_id, "name": model["name"], "size_label": model["size_label"], "downloaded": downloaded,
                        "supported": bool(supported), "available": available,
                        "min_vram_mib": support["min_vram_mib"], "reason": reason,
                        "recommended": capability.get("recommended_model") == model_id})
    eligible = [item for item in choices if item["available"]]
    auto_choice = max(eligible, key=lambda item: item["min_vram_mib"], default=None)
    if auto_choice:
        automatic_message = f"자동 선택: {auto_choice['name']}"
        if not auto_choice["recommended"]:
            automatic_message += " · 설치된 모델 중 이 PC에서 사용할 수 있는 가장 큰 모델입니다."
    elif capability["status"] != "supported":
        automatic_message = capability["message"]
    else:
        automatic_message = next((item["reason"] for item in choices if item["supported"]),
                                 "실행 가능한 로컬 모델이 없습니다.")
    hardware = {**capability, "runtime_available": runtime_available, "cpu_default": cpu_default,
                "policy": {**capability.get("policy", {}), "cpu_fallback": cpu_available},
                "generation_available": bool(eligible), "auto_model": auto_choice["id"] if auto_choice else None,
                "automatic_message": automatic_message}
    return {"gpu": gpu, "hardware": hardware, "models": choices}


def resolve_generation_model(selection):
    """Fail before recording a request or spawning an LLM if this PC cannot run it."""
    connection = AI_CONNECTION.public()
    if connection["mode"] == "api":
        if not connection["configured"]:
            raise HTTPException(422, "AI 연결 설정에서 API 서버와 모델을 저장하세요.")
        return "api:" + connection["api_model"]
    return resolve_local_model(selection)


def resolve_local_model(selection):
    if not valid_model_selection(selection):
        raise HTTPException(422, "알 수 없는 모델입니다.")
    environment = generation_environment()
    hardware = environment["hardware"]
    selected = hardware["auto_model"] if selection == "auto" else selection
    choice = next((item for item in environment["models"] if item["id"] == selected), None)
    if choice is None or not choice["available"]:
        code = ("gpu_unavailable" if hardware["status"] != "supported" else
                "model_gpu_unsupported" if choice and not choice["supported"] else
                "runtime_missing" if not hardware["runtime_available"] else "model_not_installed")
        message = choice["reason"] if choice else hardware["automatic_message"]
        raise HTTPException(503, {"code": code, "message": message, "model": selection})
    return selected


@contextmanager
def revision_mutation():
    if not MODEL.lock.acquire(blocking=False):
        raise HTTPException(409, "코드 생성이 끝난 뒤 버전을 복원하거나 보관하세요.")
    try:
        if not BUILD_LOCK.acquire(blocking=False):
            raise HTTPException(409, "빌드 또는 업로드가 끝난 뒤 버전을 복원하거나 보관하세요.")
        try:
            with STATE_LOCK:
                yield
        finally:
            BUILD_LOCK.release()
    finally:
        MODEL.lock.release()


def check_revision_guard(body, project):
    expected = body.get("expected_workspace_revision")
    if not isinstance(expected, str) or not expected:
        raise HTTPException(422, "현재 작업 상태를 확인한 뒤 복원하세요.")
    status = REVISIONS.status(WORKSPACE, project)
    if expected != status["workspace_revision"]:
        raise HTTPException(409, "파일 또는 설정이 변경되었습니다. 최신 상태를 확인한 뒤 다시 복원하세요.")
    return status


def project_snapshot():
    with STATE_LOCK:
        project = read_project()
        sources = WORKSPACE.source_files(project)
        project["workspace_revision"] = WORKSPACE.revision(sources)
        return project, sources


@asynccontextmanager
async def lifespan(app):
    yield
    SERIAL_MONITOR.disconnect()
    MODEL_DOWNLOADS.close()
    MODEL.close()


app = FastAPI(title="SingSingAI Studio", version="0.2.0", lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])


@app.exception_handler(WorkspaceError)
async def workspace_error(request: Request, exc: WorkspaceError):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)


@app.middleware("http")
async def local_only(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
        return JSONResponse({"detail": "외부 페이지에서의 요청은 허용하지 않습니다."}, status_code=403)
    if request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "교차 사이트 요청이 차단되었습니다."}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if not request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
    return response


@app.get("/api/models")
def model_library():
    environment = generation_environment()
    return {"directory": str(model_directory(ROOT)), "hardware": environment["hardware"],
            "models": [{**MODELS[item["id"]], **item,
                        "source_url": f"https://huggingface.co/{MODELS[item['id']]['repo']}/tree/{MODELS[item['id']]['revision']}",
                        "download": MODEL_DOWNLOADS.status(item["id"])} for item in environment["models"]]}


@app.get("/api/ai-connection")
def ai_connection_settings():
    return AI_CONNECTION.public()


@app.post("/api/ai-connection/models")
def list_api_models(body: dict):
    try:
        settings = AI_CONNECTION.draft({**body, "mode": "api"}, require_model=False)
        return APIModel(settings).list_models()
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.put("/api/ai-connection")
def save_ai_connection(body: dict):
    if not MODEL.lock.acquire(blocking=False):
        raise HTTPException(409, "진행 중인 AI 작업이 끝난 뒤 연결 설정을 변경하세요.")
    try:
        return AI_CONNECTION.save(body)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        MODEL.lock.release()


@app.post("/api/ai-connection/test")
def test_ai_connection(body: dict):
    if not MODEL.lock.acquire(blocking=False):
        raise HTTPException(409, "진행 중인 AI 작업이 끝난 뒤 연결을 검사하세요.")
    try:
        settings = AI_CONNECTION.draft(body)
        if settings["mode"] == "api":
            return APIModel(settings).test()
        selected = resolve_local_model(body.get("local_model", read_project()["model"]))
        MODEL.ensure(selected)
        return {"success": True, "mode": "local", "model": selected,
                "message": "로컬 모델을 GPU에 적재하고 실행 준비를 확인했습니다."}
    except (ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        MODEL.lock.release()


@app.get("/api/models/downloads")
def model_download_status():
    return {"downloads": {model_id: MODEL_DOWNLOADS.status(model_id) for model_id in MODELS}}


@app.post("/api/models/{model_id}/download")
def download_model(model_id: str):
    try:
        return MODEL_DOWNLOADS.start(model_id)
    except DownloadError as exc:
        raise HTTPException(409 if model_id in MODELS else 404, str(exc)) from exc


@app.post("/api/models/{model_id}/cancel")
def cancel_model_download(model_id: str):
    try:
        return MODEL_DOWNLOADS.cancel(model_id)
    except DownloadError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/status")
def status():
    global IDF_CACHE, ARDUINO_CACHE
    project = read_project()
    framework = project_framework(project)
    builder = builder_for(project)
    cache = IDF_CACHE if framework == "espidf" else ARDUINO_CACHE
    if cache is None:
        try:
            cache = {**builder.toolchain_info(), "available": True}
        except Exception as exc:
            cache = {"available": False, "setup_error": str(exc), "framework": framework}
        if framework == "espidf": IDF_CACHE = cache
        else: ARDUINO_CACHE = cache
    detected_ports = list(PORTS_CACHE)
    connection = AI_CONNECTION.public()
    return {**generation_environment(), "model": MODEL.status(),
            "framework": framework, "language": project.get("language", "cpp"), framework: cache,
            "ai_connection": connection, "ports": detected_ports, "ports_scanned": PORTS_SCANNED, "offline": connection["mode"] == "local",
            "board_testing": ("not_scanned" if not PORTS_SCANNED else
                              "not_run_no_device" if not detected_ports else "device_detected_not_tested")}


@app.get("/api/board")
def board():
    return get_board(read_project())


@app.post("/api/project/board")
def select_project_board(body: dict):
    from .board_selection import select_board
    return select_board(body, sys.modules[__name__])


@app.get("/api/boards")
def supported_boards():
    return {"boards": board_catalog(project_framework(read_project()))}


@app.get("/api/board-packages")
def board_packages():
    try:
        return {"packages": BOARD_PACKAGES.catalog(), "progress": BOARD_PACKAGES.progress(), "indexes": BOARD_PACKAGES.store.indexes(), "engine": "hardware-studio-native"}
    except Exception as exc:
        raise HTTPException(503, "보드 패키지를 확인하지 못했습니다: " + str(exc)) from exc


@app.get("/api/board-packages/progress")
def board_package_progress():
    return BOARD_PACKAGES.progress()


@app.post("/api/board-packages/install")
def install_board_package(body: dict):
    def invalidate():
        global ARDUINO_CACHE, LATEST_BUILD
        ARDUINO_CACHE = None
        LATEST_BUILD = None
        BUILDER._last_build = None
    try:
        return BOARD_PACKAGES.install(body.get("package"), version=body.get("version"), build_lock=BUILD_LOCK, model_lock=MODEL.lock, invalidate=invalidate)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/board-packages/indexes")
def refresh_board_indexes(body: dict):
    try:
        return {"packages": BOARD_PACKAGES.refresh_indexes(body.get("url")), "indexes": BOARD_PACKAGES.store.indexes()}
    except (ValueError, OSError) as exc: raise HTTPException(422, str(exc)) from exc


@app.get("/api/boards/options")
def board_options(fqbn: str):
    try:
        _, values, menus = BOARD_PACKAGES.store.board(fqbn)
        return {"name": values["name"], "fqbn": fqbn, "menus": menus}
    except ValueError as exc: raise HTTPException(422, str(exc)) from exc


@app.post("/api/board/detect")
def detect_board(body: dict):
    # Serial probing resets the board, so it is explicit, never a status poll.
    with revision_mutation():
        if board_target(read_project()) == "avr":
            return {"success": False, "message": "AVR 보드는 USB 식별만으로 전압·클록·부트로더를 확정할 수 없습니다. 보드 표기를 확인해 상단 목록에서 직접 선택하세요."}
        builder = builder_for(read_project())
        with serial_access(builder, body.get("port")):
            detector = builder if hasattr(builder, "detect_chip") else IDF_BUILDER
            return detector.detect_chip(body.get("port"))


@app.get("/api/serial")
def serial_status(after: int = 0):
    if after < 0: raise HTTPException(422, "잘못된 수신 위치입니다.")
    return SERIAL_MONITOR.snapshot(after)


@app.post("/api/serial/connect")
def serial_connect(body: dict):
    with serial_mutation():
        port = body.get("port")
        automatic = body.get("auto_connect") is True
        with STATE_LOCK:
            project = read_project()
            builder = builder_for(project)
        default_baud = 9600 if automatic and project_framework(project) == "arduino" else 115200
        if automatic and port and port == SERIAL_MONITOR.port:
            current = SERIAL_MONITOR.snapshot()
            if current["connected"]:
                return current
            default_baud = current["baud"]
        if not isinstance(port, str) or selected_identity(builder.ports(), port) is None:
            raise ValueError("현재 연결된 시리얼 포트를 선택하세요.")
        return SERIAL_MONITOR.connect(port, body.get("baud", default_baud))


@app.post("/api/serial/disconnect")
def serial_disconnect():
    with serial_mutation():
        return SERIAL_MONITOR.disconnect()


@app.post("/api/serial/baud")
def serial_baud(body: dict):
    with serial_mutation():
        return SERIAL_MONITOR.change_baud(body.get("port"), body.get("baud"))


@app.post("/api/serial/send")
def serial_send(body: dict):
    with serial_mutation():
        return SERIAL_MONITOR.send(body.get("text"), body.get("ending", "lf"))


@app.post("/api/serial/clear")
def serial_clear():
    return SERIAL_MONITOR.clear()


@app.get("/api/build-progress")
def build_progress():
    builder = builder_for(read_project())
    return builder.progress() if hasattr(builder, "progress") else {"active": False}


@app.get("/api/identity")
def identity():
    return {"app": "hardware-studio", "project_root": str(ROOT.resolve()), "pid": os.getpid(), "version": "0.2.0"}


@app.get("/api/workspace")
def workspace():
    with STATE_LOCK:
        return WORKSPACE.listing(read_project())


@app.post("/api/project/save")
def save_project_document(body: dict):
    with revision_mutation():
        project = read_project()
        ensure_revision_history()
        status = check_revision_guard(body, project)
        try:
            language = validate_comment_language(body.get("comment_language", "ko"))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        snapshot = REVISIONS.capture(WORKSPACE, project)
        existing = next((record for record in reversed(REVISIONS.list())
                         if record["snapshot_sha256"] == digest(snapshot)), None)
        if existing is None:
            existing = REVISIONS.create(snapshot, kind="checkpoint", parent_id=status["current_revision_id"], label="프로젝트 저장")
        if status["current_revision_id"] is None or status["has_uncommitted_changes"]:
            REVISIONS.activate(existing["id"])
        project_archive.atomic_json(CHAT_PATH.parent / "project-settings.json", {
            "comment_language": language, "show_changes": body.get("show_changes") is True})
        memory = project_memory()
        memory.archive(read_chat())
        memory.sync_revisions(REVISIONS.iter_records())
        return {"saved": True, "checkpoint": existing, "includes": ["code", "chat", "versions", "board", "libraries", "preferences"]}


@app.get("/api/project/archive")
def export_project_document(profile: str | None = None):
    with revision_mutation():
        if profile is not None and profile != projects.profile_id(sys.modules[__name__]):
            raise HTTPException(409,"저장 중 프로젝트가 변경됐습니다. 현재 프로젝트에서 다시 저장하세요.")
        data = project_archive.export_project(sys.modules[__name__])
    return Response(data, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="HardwareStudio.hwstudio"'})


@app.post("/api/project/open")
async def open_project_document(request: Request):
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > project_archive.MAX_ARCHIVE:
            raise HTTPException(413, "프로젝트 파일은 128MB 이하만 열 수 있습니다.")
    with revision_mutation():
        destination = project_archive.import_project(bytes(payload), DATA_HOME)
        project_archive.activate_project(sys.modules[__name__], destination)
        return {"opened": True, "profile":projects.profile_id(sys.modules[__name__]), "project": project_view(read_project())}


@app.get("/api/projects")
def list_projects():
    with STATE_LOCK:
        return {"projects":projects.listing(sys.modules[__name__])}


@app.get("/api/project/document")
def project_document_identity():
    with STATE_LOCK:
        project = read_project()
        return {"profile":projects.profile_id(sys.modules[__name__]),"name":project.get("name") or "이름 없음",
                "untitled": project.get("untitled", not bool(project.get("name"))),
                "workspace_revision": project["workspace_revision"],
                "document_key": hashlib.sha256(str(DATA.resolve()).encode()).hexdigest()}


@app.post("/api/project/name")
def name_project_document(body: dict):
    with revision_mutation():
        if body.get("profile") != projects.profile_id(sys.modules[__name__]):
            raise HTTPException(409, "저장 중 프로젝트가 변경되었습니다. 현재 스케치에서 다시 저장하세요.")
        name = projects.project_name(body.get("name"))
        project = read_project()
        if body.get("saved_workspace_revision") is not None:
            if body["saved_workspace_revision"] != project["workspace_revision"]:
                raise HTTPException(409, "파일 저장 후 코드가 변경되었습니다. 최신 스케치를 다시 저장하세요.")
            project["saved_workspace_revision"] = body["saved_workspace_revision"]
        project.update(name=name, untitled=False)
        save_project(project)
        return project_view(project)


@app.post("/api/projects/new")
def new_project(body: dict):
    return projects.create(sys.modules[__name__],body)


@app.post("/api/projects/arduino-workspace")
def arduino_workspace():
    """Enter the Arduino edition without rewriting an existing legacy project."""
    with STATE_LOCK:
        project = read_project()
        if project_framework(project) == "arduino": return {"changed": False}
        ensure_revision_history()
        guard = REVISIONS.status(WORKSPACE, project)["workspace_revision"]
        candidates = [p for p in projects.listing(sys.modules[__name__]) if p["framework"] == "arduino"]
    if candidates:
        return {"changed": True, **projects.switch(sys.modules[__name__], {"profile": candidates[0]["profile"], "expected_workspace_revision": guard})}
    return {"changed": True, **projects.create(sys.modules[__name__], {"expected_workspace_revision": guard})}


@app.get("/api/project/sketch")
def export_arduino_sketch(profile: str | None = None):
    from .sketch_files import export_sketch
    with STATE_LOCK:
        if profile is not None and profile != projects.profile_id(sys.modules[__name__]):
            raise HTTPException(409, "프로젝트가 변경되었습니다. 다시 내보내세요.")
        return export_sketch(WORKSPACE, read_project())


@app.get("/api/project/sketch.zip")
def export_arduino_sketch_zip(name: str | None = None, profile: str | None = None):
    import io
    import zipfile
    payload = export_arduino_sketch(profile)
    if name is not None:
        from .sketch_files import sketch_name
        if sketch_name(name) != name: raise HTTPException(422, "스케치 이름은 영문·숫자·밑줄을 사용하세요.")
        old = payload["entrypoint"]; new = name + ".ino"
        if any(path.casefold() == new.casefold() and path != old for path in payload["files"]):
            raise HTTPException(422, "스케치 이름이 추가 탭과 겹칩니다.")
        payload["files"][new] = payload["files"].pop(old)
        payload.update(name=name, entrypoint=new)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in payload["files"].items():
            archive.writestr(payload["name"] + "/" + path, content)
    return Response(buffer.getvalue(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="Arduino-sketch.zip"'})


@app.post("/api/project/sketch/open")
def import_arduino_sketch(body: dict):
    from .sketch_files import import_sketch
    return import_sketch(sys.modules[__name__], body)


@app.get("/api/revisions/{revision_id}/preview")
def preview_revision(revision_id: str):
    with STATE_LOCK:
        project = read_project()
        revision, snapshot = REVISIONS.load(revision_id)
        current = REVISIONS.capture(WORKSPACE, project)
        return {"revision": revision, "files": snapshot["files"], **candidate_diffs(current["files"], snapshot["files"])}


@app.post("/api/projects/duplicate")
def duplicate_project(body: dict):
    return projects.create(sys.modules[__name__],body,clone=True)


@app.post("/api/projects/switch")
def switch_project(body: dict):
    return projects.switch(sys.modules[__name__],body)


@app.post("/api/project/changes")
def preview_project_changes(body: dict):
    with STATE_LOCK:
        project = read_project()
        ensure_revision_history()
        before, label = project_changes.baseline(sys.modules[__name__], project)
        path = body.get("path", entrypoint(project))
        file = WORKSPACE.read(path, project)
        content = body.get("content", file["content"])
        WORKSPACE._validate_content(content)
        return {**project_changes.line_changes(before.get(path, ""), content, path), "label": label}


@app.get("/api/code-index")
def code_index():
    import psutil
    with STATE_LOCK:
        project = read_project()
        ensure_revision_history()
        files = REVISIONS.capture(WORKSPACE, project)["files"]
        index = CODE_INDEX.build(files)
        memory = project_memory()
        memory.archive(read_chat())
        memory.sync_revisions(REVISIONS.iter_records())
        statistics = {**memory.stats(), "project_bytes":sum(len(v.encode("utf-8")) for v in files.values()),
                      "index_cache_bytes":CODE_INDEX.cache_bytes, "index_cache_measurement":"estimated_payload_bytes_not_total_RAM",
                      "ram_process_mib":round(psutil.Process().memory_info().rss/(1024*1024),2),
                      "context_tokens":4096}
        rows = []
        for path, metadata in index["files"].items():
            if not metadata.get("source"):
                continue
            symbols = [{key:block[key] for key in ("id","name","qualified_name","signature","start_line","end_line","kind","editable")}
                       for block in index["blocks"] if block["path"]==path]
            rows.append({"path":path,"lines":len(files[path].splitlines()),"bytes":metadata["bytes"],
                         "sha256":metadata["sha256"],"parse_valid":metadata["parse_valid"],"symbols":symbols})
        return {"files":rows,"memory":statistics,"workspace_revision":REVISIONS.status(WORKSPACE,project)["workspace_revision"]}


@app.get("/api/files")
def get_file(path: str):
    with STATE_LOCK:
        return WORKSPACE.read(path, read_project())


def change_file(body, *, create):
    global LATEST_BUILD
    with STATE_LOCK:
        project = read_project()
        ensure_c_project(project, body.get("path"))
        result = WORKSPACE.write(body.get("path"), body.get("content"), create=create,
                                 expected_sha256=body.get("expected_sha256"))
        if result["path"] == entrypoint(project):
            project["code"] = result["content"]
            save_project(project)
        LATEST_BUILD = None
        return result


@app.put("/api/files")
def update_file(body: dict):
    return change_file(body, create=False)


@app.post("/api/files", status_code=201)
def create_file(body: dict):
    return change_file(body, create=True)


@app.get("/api/chat")
def chat_history(before: str | None = None, limit: int = 200):
    with STATE_LOCK:
        project=read_project()
        ensure_revision_history()
        memory = project_memory()
        memory.archive(read_chat())
        try:
            page=memory.page(before, limit)
            from .staged_jobs import StagedJobStore,context_guard,matches_conversation,public_job
            try:job=StagedJobStore(CHAT_PATH.parent/'staged-work').read()
            except ValueError:job=None
            if job and matches_conversation(job,read_chat()):
                snapshot=REVISIONS.capture(WORKSPACE,project)
                revision=REVISIONS.status(WORKSPACE,project)['current_revision_id']
                if job['guard']==context_guard(snapshot,revision,job.get('language','ko')):
                    page['workflow']=public_job(job)
            return page
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


@app.get("/api/revisions")
def list_revisions():
    with STATE_LOCK:
        project = read_project()
        ensure_revision_history()
        return {"revisions": REVISIONS.list(), **REVISIONS.status(WORKSPACE, project)}


@app.post("/api/revisions/checkpoint")
def checkpoint_revision(body: dict):
    with revision_mutation():
        project = read_project()
        ensure_revision_history()
        status = check_revision_guard(body, project)
        label = body.get("label", "보관한 작업 상태")
        if not isinstance(label, str) or len(label) > 120:
            raise HTTPException(422, "작업 상태 이름은 120자 이하 문자열이어야 합니다.")
        checkpoint = REVISIONS.create(REVISIONS.capture(WORKSPACE, project), kind="checkpoint",
                                      parent_id=status["current_revision_id"], label=label)
        return {"checkpoint_revision": checkpoint, **status}


@app.post("/api/revisions/{revision_id}/restore")
def restore_revision(revision_id: str, body: dict):
    global LATEST_BUILD
    with revision_mutation():
        project = read_project()
        ensure_revision_history()
        before = check_revision_guard(body, project)
        return restore_revision_locked(revision_id, project, before)


def restore_revision_locked(revision_id, project, before):
    """Caller owns revision_mutation locks and has checked the workspace guard."""
    global LATEST_BUILD
    revision, snapshot = REVISIONS.load(revision_id)
    if revision["metadata_available"]:
        available = {item["id"] for item in LIBRARIES.list_libraries()}
        if any(item not in available for item in snapshot["metadata"]["library_ids"]):
            raise HTTPException(409, "이 버전에 필요한 라이브러리를 먼저 다시 가져오세요.")
        if not valid_model_selection(snapshot["metadata"]["model"]):
            raise HTTPException(409, "이 버전의 모델 설정을 현재 앱에서 지원하지 않습니다.")
    LATEST_BUILD = None
    restored, checkpoint = REVISIONS.restore(revision_id, WORKSPACE, project, PROJECT_PATH, save_project)
    # Files and revision head are committed now. Receipt persistence and a
    # status refresh may fail independently without undoing that outcome.
    warnings = []
    label = (f"대화 {revision['version_number']} 버전으로 코드를 복원했습니다."
             if revision["version_number"] is not None else "보관한 작업 상태로 복원했습니다.")
    try:
        append_chat("system", label, secrets.token_hex(12), content_type="restore", status="completed",
                revision_id=revision_id, version_number=revision["version_number"],
                checkpoint_revision_id=checkpoint["id"], previous_revision_id=before["current_revision_id"])
    except Exception:
        warnings.append("복원은 완료되었지만 대화 기록을 남기지 못했습니다.")
    try:
        status = REVISIONS.status(WORKSPACE, restored)
    except Exception:
        status = {"current_revision_id": revision_id, "workspace_revision": None,
                  "has_uncommitted_changes": False}
        warnings.append("복원은 완료되었지만 현재 작업 상태를 다시 읽지 못했습니다. 새로고침하세요.")
    return {"restored": True, "revision": revision, "checkpoint_revision": checkpoint,
            "project": project_view(restored), "entrypoint": entrypoint(restored), "warnings": warnings, **status}


@app.post("/api/conversation/command")
def conversation_command(body: dict):
    return conversation_commands.execute(body, sys.modules[__name__])


@app.post("/api/chat/clear")
def clear_chat():
    with STATE_LOCK:
        if MODEL.lock.locked():
            raise HTTPException(409, "코드 생성이 끝난 뒤 대화를 지울 수 있습니다.")
        read_project()
        ensure_revision_history()
        project_memory().archive(read_chat())
        project_memory().new_session()
        save_chat([])
        return {"messages": []}


@app.post("/api/organization/suggest")
def suggest_organization():
    with STATE_LOCK:
        if MODEL.lock.locked(): return {"suggestion":None}
        project=read_project()
        if not is_c_project(project): return {"suggestion":None}
        files=REVISIONS.capture(WORKSPACE,project)["files"]
        messages=read_chat()
        previous=[m["organization"] for m in messages if m.get("organization")]
        for proposal in organization.propose(files):
            if any(old["key"]==proposal["key"] and (old.get("status")=="dismissed" or old["source_hash"]==proposal["source_hash"]) for old in previous): continue
            message=append_chat("assistant",proposal["reason"]+" 함수 본문을 유지하면서 C 파일과 헤더로 나누고 컴파일을 확인할 수 있습니다.",
                                secrets.token_hex(12),status="suggestion",content_type="text",organization=proposal)
            return {"suggestion":message}
        return {"suggestion":None}


@app.post("/api/organization/{message_id}/dismiss")
def dismiss_organization(message_id: str):
    with STATE_LOCK:
        if MODEL.lock.locked(): raise HTTPException(409,"진행 중인 작업이 끝난 뒤 선택하세요.")
        item=next((m for m in read_chat() if m.get("id")==message_id and m.get("organization")),None)
        if not item: raise HTTPException(404,"분리 제안을 찾지 못했습니다.")
        if item["organization"]["status"]=="pending": mark_organization(message_id,"dismissed")
        return {"dismissed":True}


@app.get("/api/project")
def get_project():
    return project_view(read_project())


@app.put("/api/project")
def update_project(body: dict):
    if len(json.dumps(body)) > 120000:
        raise HTTPException(413, "프로젝트가 너무 큽니다.")
    with STATE_LOCK:
        base = read_project()
        ensure_c_project(base)
        for key in ("assignments", "library_ids", "code", "prompt", "model"):
            if key in body:
                base[key] = body[key]
        if not isinstance(base["assignments"], list) or len(base["assignments"]) > 64 or not all(isinstance(a, dict) for a in base["assignments"]):
            raise HTTPException(422, "핀 설정은 최대 64개 행입니다.")
        if not isinstance(base["library_ids"], list) or not all(isinstance(x, str) for x in base["library_ids"]):
            raise HTTPException(422, "라이브러리 ID 목록이 필요합니다.")
        if not isinstance(base["code"], str) or not isinstance(base["prompt"], str) or not valid_model_selection(base["model"]):
            raise HTTPException(422, "프로젝트 형식이 올바르지 않습니다.")
        if project_framework(base) == "arduino" and "library_ids" in body:
            from .library_workspace import snapshot
            try: base["library_ids"] = snapshot(sys.modules[__name__], LIBRARIES, base["library_ids"])
            except (ValueError, OSError) as exc: raise HTTPException(422, str(exc)) from exc
        available = {lib["id"] for lib in LIBRARIES.list_libraries()}
        if any(lib_id not in available for lib_id in base["library_ids"]):
            raise HTTPException(422, "가져오지 않은 라이브러리입니다.")
        selected = [item for item in LIBRARIES.list_libraries() if item["id"] in base["library_ids"]]
        if is_c_project(base) and any(item.get("framework") != "espidf" for item in selected):
            raise HTTPException(422, "ESP-IDF C 컴포넌트만 사용할 수 있습니다.")
        if project_framework(base) == "arduino" and any(item.get("framework", "arduino") != "arduino" for item in selected):
            raise HTTPException(422, "이 프로젝트에는 Arduino 라이브러리를 선택하세요.")
        save_project(base)
        return project_view(base)


@app.post("/api/validate")
def validate(body: dict):
    assignments = body.get("assignments", [])
    if not isinstance(assignments, list) or not all(isinstance(a, dict) for a in assignments):
        raise HTTPException(422, "핀 설정 목록이 필요합니다.")
    return validate_assignments(assignments, read_project().get("board"))


@app.post("/api/project/framework-start")
def start_project_framework(body: dict):
    from .frameworks import start_framework
    return start_framework(body, sys.modules[__name__])


@app.get("/api/libraries")
def list_libraries():
    from .library_workspace import inventory
    project = read_project(); framework = project_framework(project)
    architecture = board_fqbn(project).split(":")[1] if framework == "arduino" else "esp32"
    result = []
    for manager, item in inventory(sys.modules[__name__]).values():
        if item.get("framework", "arduino") != framework: continue
        declared = item.get("architectures", [])
        compatibility = "unknown" if "unknown" in declared else "declared" if "*" in declared or architecture in declared else "not_declared"
        result.append({**item, "compatibility": compatibility, "target_architecture": architecture,
                       "storage": "project" if manager is LIBRARIES else "shared"})
    return {"libraries": result, "storage": {"shared": str(LIBRARY_STORE.root), "project": str(LIBRARIES.root)}}


@app.get("/api/libraries/storage")
def library_storage():
    return {"shared": str(LIBRARY_STORE.root), "project": str(LIBRARIES.root)}


@app.get("/api/libraries/examples")
def library_examples(library_id: str):
    from .library_workspace import inventory, examples
    try:
        source, item = inventory(sys.modules[__name__])[library_id]
        return {"library": item, "examples": examples(source, library_id)}
    except KeyError as exc: raise HTTPException(404, "설치된 라이브러리를 선택하세요.") from exc
    except (ValueError, OSError) as exc: raise HTTPException(422, str(exc)) from exc


@app.post("/api/libraries/examples/open")
def open_library_example(body: dict):
    from .library_workspace import inventory, read_example
    from .sketch_files import import_sketch
    try:
        library_id = body.get("library_id")
        if not isinstance(library_id, str): raise ValueError("라이브러리를 선택하세요.")
        source, _ = inventory(sys.modules[__name__])[library_id]
        payload = read_example(source, library_id, body.get("path"))
        payload["expected_workspace_revision"] = body.get("expected_workspace_revision")
        return import_sketch(sys.modules[__name__], payload, example_library=library_id)
    except KeyError as exc: raise HTTPException(404, "설치된 라이브러리를 선택하세요.") from exc
    except (ValueError, OSError) as exc: raise HTTPException(422, str(exc)) from exc


@app.get("/api/libraries/search")
def search_libraries(q: str, refresh: bool = False):
    try: return {"libraries": LIBRARY_REGISTRY.search(q, refresh)}
    except (ValueError, OSError) as exc: raise HTTPException(422, str(exc)) from exc


@app.get("/api/libraries/install-progress")
def library_install_progress(): return LIBRARY_REGISTRY.progress()


@app.post("/api/libraries/install")
def install_registry_library(body: dict):
    ensure_c_project(read_project())
    if project_framework(read_project()) != "arduino": raise HTTPException(422, "Arduino 프로젝트에서 설치하세요.")
    try:
        return LIBRARY_REGISTRY.install(body.get("name"), body.get("version"), LIBRARIES,
            build_lock=BUILD_LOCK, model_lock=MODEL.lock, project_id=projects.profile_id(sys.modules[__name__]), shared=LIBRARY_STORE)
    except ValueError as exc: raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc: raise HTTPException(409, str(exc)) from exc


@app.post("/api/libraries/import")
async def import_library(file: UploadFile = File(...)):
    ensure_c_project(read_project())
    data = await file.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024:
        raise HTTPException(413, "ZIP 파일은 16MB 이하여야 합니다.")
    try:
        with revision_mutation():
            item = LIBRARIES.import_zip(data, file.filename or "library.zip", c_only=is_c_project(read_project()))
            if item.get("framework", "arduino") == "arduino": LIBRARY_STORE.copy_from(LIBRARIES, item["id"])
            return item
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/libraries/import-path")
def import_library_path(body: dict):
    ensure_c_project(read_project())
    path = body.get("path")
    if not isinstance(path, str) or not path.strip():
        raise HTTPException(422, "라이브러리 폴더 경로를 입력하세요.")
    try:
        with revision_mutation():
            item = LIBRARIES.import_directory(path, c_only=is_c_project(read_project()))
            if item.get("framework", "arduino") == "arduino": LIBRARY_STORE.copy_from(LIBRARIES, item["id"])
            return item
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/generate")
def generate(body: dict):
    if conversation_commands.recognize(body.get("prompt")):
        return conversation_commands.execute(body, sys.modules[__name__])
    try:
        comment_language = validate_comment_language(body.get("comment_language", "ko"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if body.get("mode") == "patch":
        from .partial import generate_partial
        return generate_partial(body, sys.modules[__name__])
    if body.get("mode") not in (None, "whole"):
        raise HTTPException(422, "지원하지 않는 생성 모드입니다.")
    if not MODEL.lock.acquire(blocking=False):
        raise HTTPException(409, "다른 코드 생성이 진행 중입니다.")
    try:
        with STATE_LOCK:
            project, source_files = project_snapshot()
            ensure_c_project(project)
            entry = entrypoint(project)
            framework = project_framework(project)
            builder = builder_for(project)
            ensure_revision_history()
            starting_files = REVISIONS.capture(WORKSPACE, project)["files"]
            revision_status = REVISIONS.status(WORKSPACE, project)
            parent_revision_id = revision_status["current_revision_id"]
            recent = REVISIONS.recent_prompts(parent_revision_id)
            prompt = body.get("prompt", project["prompt"])
            model_selection = body.get("model", project["model"])
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 6000:
                raise HTTPException(422, "요청을 1~6000자로 입력하세요.")
            try:
                requested_assignments, contract = prepare_request(prompt, project["assignments"], framework=framework, board_id=project.get("board"),
                    source="\n".join(text for path,text in starting_files.items() if Path(path).suffix.lower() in {".c", ".h", ".cpp", ".hpp", ".ino"}))
            except ValueError as exc:
                reject_pin_request(prompt, str(exc), parent_revision_id)
            validation = validate_assignments(requested_assignments, project.get("board"))
            if not validation["valid"]:
                reject_pin_request(prompt, "연결을 확인해 주세요: " + " / ".join(item["message"] for item in validation["errors"]) + " 올바른 GPIO와 장치 이름을 대화로 알려 주세요. 기존 작업은 유지합니다.", parent_revision_id)
            model_id = resolve_generation_model(model_selection)
            original_fingerprint = generation_revision(project)
        upload_intent = capture_generation_upload(body, project)
    except BaseException:
        MODEL.lock.release()
        raise
    request_id = secrets.token_hex(12)

    def events():
        global LATEST_BUILD
        start = time.perf_counter()
        assistant_recorded = False
        candidate = None
        receipt = None
        build_locked = False
        upload_result = generation_upload(upload_intent, saved=False)
        change_summary = None
        diff_details = {}
        warnings = []
        def emit(value):
            return json.dumps(value, ensure_ascii=False) + "\n"
        def record_best_effort(action, message):
            try:
                action()
            except Exception:
                warnings.append(message)
        try:
            append_chat("user", prompt, request_id, status="submitted", model=model_id, content_type="text",
                        parent_revision_id=parent_revision_id)
            library_ids = project["library_ids"]
            if any(pin["call"] == "DHT" for pin in contract["pins"]):
                yield emit({"type": "status", "message": "DHT11 센서 라이브러리와 의존성을 준비하고 있습니다."})
                library_ids = dht11_libraries(sys.modules[__name__], library_ids)
            yield emit({"type": "status", "message": "선택한 AI 연결을 준비하고 있습니다."})
            load_seconds = MODEL.ensure(model_id)
            library_context = generation_library_context(LIBRARIES, prompt, library_ids, contract, max_chars=5000)
            source_context = WORKSPACE.source_context(prompt, project["code"], source_files, max_chars=3500)
            prior_context = ""
            if recent:
                prior_context = "RECENT USER REQUESTS (context for references like 'that'; the latest request takes priority):\n" + "\n".join(
                    "- " + item[:600] for item in recent)
            library_context = "\n\n".join(part for part in (library_context, source_context, prior_context) if part)
            limit = min(max(int(body.get("max_tokens", 1536)), 128), 1536)
            attempts = []
            candidate = project["code"]
            error_context = None
            first_token_request = None
            validate_compile = body.get("validate_compile", True) is not False
            attempt_limit = 3 if body.get("auto_repair", True) is not False else 1
            for attempt in range(1, attempt_limit + 1):
                if attempt > 1:
                    change_summary = None
                    diff_details = {}
                    yield emit({"type": "reset", "attempt": attempt, "message": f"검사 오류를 반영해 코드를 수정합니다 ({attempt - 1}/2)."})
                else:
                    yield emit({"type": "status", "message": "지정한 핀과 로컬 라이브러리로 코드를 생성합니다."})
                messages = build_messages(prompt, candidate, assignment_to_context(requested_assignments, project.get("board")),
                                          library_context, compiler_error=error_context, assignments=requested_assignments, framework=framework, comment_language=comment_language, board_id=project.get("board"))
                if contract.get("behavior"):
                    from .arduino_expectations import behavior_instructions
                    messages[-1]["content"] += behavior_instructions(contract["behavior"])
                completed = None
                for event in MODEL.stream(messages, max_tokens=limit, seed=int(body.get("seed", 42))):
                    if event["type"] == "complete":
                        completed = event
                    else:
                        if event["type"] == "token" and first_token_request is None:
                            first_token_request = time.perf_counter() - start
                        yield emit(event)
                if completed is None:
                    raise RuntimeError("완료된 코드를 받지 못했습니다.")
                candidate = completed["code"]
                if framework == "arduino":
                    from .arduino_project import compact_sketch_spacing
                    candidate = compact_sketch_spacing(candidate)
                if framework == "espidf":
                    candidate = add_api_explanations(candidate, comment_language)
                    from .comment_repair import repair_comments
                    repair_metrics = []
                    repair = repair_comments(MODEL, candidate, comment_language, metrics=repair_metrics, include_globals=True)
                    while body.get('auto_repair',True) is not False:
                        try:
                            event = next(repair)
                            if event.get('type') != 'token': yield emit(event)
                        except StopIteration as done:
                            candidate = done.value
                            break
                candidate_files = {**starting_files, entry: candidate}
                change_summary = summarize_candidate(starting_files, candidate_files, prompt)
                diff_details = candidate_diffs(starting_files, candidate_files)
                yield emit({"type": "patch", "change_summary": change_summary, **diff_details})
                checks = inspect_code(candidate, requested_assignments, framework=framework, board_id=project.get("board"))
                checks["errors"].extend(inspect_request_constraints(candidate, prompt, framework=framework))
                requirements = inspect_contract(candidate_files, contract)
                checks["requirements"] = requirements
                checks["errors"].extend(requirements["errors"])
                checks["warnings"].extend(validation["warnings"])
                from .semantic_checks import inspect_semantics
                checks['semantic'] = inspect_semantics(starting_files, candidate_files, prompt)
                checks['errors'].extend(checks['semantic']['errors'])
                if change_summary is not None:
                    change_summary["requirements"] = requirements
                    change_summary["assignment_changes"] = contract["assignment_changes"]
                if framework == "espidf":
                    checks["errors"].extend(inspect_comment_language(candidate, comment_language, include_globals=True))
                if completed["truncated"]:
                    checks["errors"].append({"code": "truncated", "message": "출력 길이 제한으로 코드가 중단되었습니다. 요청을 나누세요."})
                checks["valid"] = not checks["errors"]
                build = None
                if checks["valid"] and contract.get("behavior") and not validate_compile:
                    checks["behavior"] = {"status": "not_run", "message": "컴파일을 생략하여 펌웨어 동작을 검사하지 않았습니다."}
                if checks["valid"] and validate_compile:
                    yield emit({"type": "status", "stage": "compile", "message": "선택한 보드용 툴체인으로 실제 컴파일을 확인합니다."})
                    if not BUILD_LOCK.acquire(blocking=False):
                        raise RuntimeError("다른 빌드가 진행 중입니다. 완료 후 다시 생성하세요.")
                    build_locked = True
                    try:
                        LATEST_BUILD = None
                        build = builder.compile(candidate, LIBRARIES.library_paths(library_ids), source_files=source_files)
                        if build["success"] and contract.get("behavior"):
                            from .uno_behavior import check_built_behavior
                            yield emit({"type":"status","message":"컴파일된 펌웨어의 요청 동작을 가상 보드에서 검사합니다."})
                            check_built_behavior(build, contract, checks)
                    finally:
                        if not (build and build.get("success") and checks["valid"]):
                            BUILD_LOCK.release()
                            build_locked = False
                    if not build["success"]:
                        checks["errors"].append({"code": "compile_failed", "message": "선택한 보드의 컴파일에 실패했습니다."})
                        checks["valid"] = False
                record = {"attempt": attempt, "metrics": completed["metrics"], "validation": checks, "build": build,
                          "comment_repair_metrics": repair_metrics if framework == 'espidf' else [],
                          "code_sha256": hashlib.sha256(candidate.encode()).hexdigest()}
                attempt_dir = DATA / "attempts"
                attempt_dir.mkdir(exist_ok=True)
                attempt_file = attempt_dir / f"{time.time_ns()}-{attempt}{Path(entry).suffix}"
                attempt_file.write_text(candidate, encoding="utf-8")
                record["source_file"] = str(attempt_file)
                attempts.append(record)
                if checks["valid"] or attempt == attempt_limit or completed["truncated"]:
                    break
                from .uno_behavior import io_repair_prompt
                error_context = io_repair_prompt(checks) or "\n".join(item["message"] for item in checks["errors"])
                if build and not build["success"]:
                    error_context += "\n" + compiler_feedback("\n".join([build.get("stdout") or "", build.get("stderr") or ""]))
            if upload_intent["mode"] == "auto" and checks["valid"] and build and build.get("success"):
                yield emit({"type": "status", "stage": "upload", "message": "검증한 코드를 저장하고 선택한 보드에 업로드합니다."})
            metrics = dict(completed["metrics"])
            metrics.update(model=model_id, model_selection=model_selection,
                           model_load_seconds=load_seconds, request_total_seconds=time.perf_counter() - start,
                           first_token_request_seconds=first_token_request, attempt_count=len(attempts),
                           generation_seconds_total=sum(m.get("total_seconds", 0) for a in attempts for m in [a['metrics'],*a.get('comment_repair_metrics',[])]),
                           completion_tokens_total=reported_token_total(m for a in attempts for m in [a['metrics'],*a.get('comment_repair_metrics',[])]))
            with STATE_LOCK:
                current = read_project()
                if (generation_revision(current) != original_fingerprint or
                        REVISIONS.status(WORKSPACE, current)["workspace_revision"] != revision_status["workspace_revision"]):
                    raise RuntimeError("생성 중 프로젝트가 변경되어 자동 저장하지 않았습니다. 다시 생성하세요.")
                saved_revision = None
                if checks["valid"]:
                    history = DATA / "history"
                    history.mkdir(exist_ok=True)
                    (history / f"{time.time_ns()}.ino").write_text(current["code"], encoding="utf-8")
                    current.update(code=candidate, prompt=prompt, model=model_selection, assignments=requested_assignments, library_ids=library_ids)
                    try:
                        save_project(current)
                        saved_revision = REVISIONS.create(REVISIONS.capture(WORKSPACE, current), kind="generation",
                                                          parent_id=parent_revision_id, user_prompt=prompt, request_id=request_id)
                        REVISIONS.activate(saved_revision["id"])
                    except BaseException:
                        save_project(project)
                        REVISIONS.activate(parent_revision_id)
                        raise
                    change_summary = summary_status(change_summary, "applied")
                    receipt = {"type": "done", "code": candidate, "saved": True, "metrics": metrics,
                               "validation": checks, "build": build, "attempts": attempts,
                               "request_id": request_id, "revision_id": saved_revision["id"],
                               "version_number": saved_revision["version_number"],
                               "change_summary": change_summary, **diff_details,
                               "upload": upload_outcome(upload_intent, "skipped", "post_save_error", "코드는 저장되었지만 업로드를 시작하지 못했습니다.")
                               if upload_intent["mode"] == "auto" else upload_result}
                    if build and build["success"]:
                        LATEST_BUILD = fingerprint(current)
                else:
                    change_summary = summary_status(change_summary, "not_applied")
                upload_result = generation_upload(upload_intent, saved=checks["valid"], build=build,
                    expected_fingerprint=fingerprint(current) if saved_revision else None,
                    revision_id=saved_revision["id"] if saved_revision else None, build_lock_held=build_locked, builder=builder)
                if receipt is not None:
                    receipt["upload"] = upload_result
                record_best_effort(lambda:append_chat("assistant", candidate, request_id, status="completed" if checks["valid"] else "validation_failed",
                            content_type="code", model=model_id, saved=checks["valid"], metrics=metrics,
                            change_summary=change_summary, validation=checks, build=build, upload=upload_result, **diff_details,
                            revision_id=saved_revision["id"] if saved_revision else None,
                            version_number=saved_revision["version_number"] if saved_revision else None,
                            revision_scope="workspace" if saved_revision else None,
                            code_sha256=hashlib.sha256(candidate.encode()).hexdigest(), elapsed_seconds=time.perf_counter() - start),
                            "작업 결과의 대화 기록을 남기지 못했습니다. 파일과 버전 기록을 확인하세요.")
                assistant_recorded = True
            record_best_effort(lambda:journal({"event": "generation", "metrics": metrics, "code_validation": checks,
                                "attempts": attempts, "change_summary": change_summary, "upload": upload_result}), "작업 로그를 남기지 못했습니다.")
            yield emit({"type": "done", "code": candidate, "metrics": metrics, "validation": checks,
                        "saved": checks["valid"], "build": build, "attempts": attempts,
                        "change_summary": change_summary, "upload": upload_result, **diff_details, "warnings": warnings,
                        "pipeline_seconds": metrics["request_total_seconds"], "request_id": request_id,
                        "revision_id": saved_revision["id"] if saved_revision else None,
                        "version_number": saved_revision["version_number"] if saved_revision else None})
        except Exception as exc:
            if receipt is not None:
                warnings.append("코드는 저장되었지만 완료 상태의 일부를 표시하지 못했습니다. 파일과 버전 기록을 새로고침하세요.")
                assistant_recorded = True
                yield emit({**receipt, "warnings": warnings})
                return
            change_summary = summary_status(change_summary, "not_applied")
            record_best_effort(lambda:journal({"event": "generation_error", "message": str(exc),
                                               "change_summary": change_summary}), "작업 실패 로그를 남기지 못했습니다.")
            record_best_effort(lambda:append_chat("assistant", str(exc), request_id, status="error", content_type="error", model=model_id,
                        saved=False, change_summary=change_summary, upload=upload_result, **diff_details,
                        elapsed_seconds=time.perf_counter() - start,
                        code_sha256=hashlib.sha256(candidate.encode()).hexdigest() if candidate else None),
                        "작업 실패의 대화 기록을 남기지 못했습니다.")
            assistant_recorded = True
            yield emit({"type": "error", "message": str(exc), "saved": False, "change_summary": change_summary,
                        "upload": upload_result, **diff_details, "warnings": warnings})
        finally:
            try:
                if not assistant_recorded:
                    append_chat("assistant", "", request_id, status="cancelled", content_type="status", model=model_id,
                                elapsed_seconds=time.perf_counter() - start)
            finally:
                if build_locked:
                    BUILD_LOCK.release()
                MODEL.lock.release()
    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@app.post("/api/compile")
def compile_project(body: dict):
    global LATEST_BUILD
    if not BUILD_LOCK.acquire(blocking=False):
        raise HTTPException(409, "다른 빌드 또는 업로드가 진행 중입니다.")
    try:
        with STATE_LOCK:
            project = read_project()
            ensure_c_project(project)
            if "code" in body:
                if not isinstance(body["code"], str):
                    raise HTTPException(422, "코드 문자열이 필요합니다.")
                project["code"] = body["code"]
                save_project(project)
            source_files = WORKSPACE.source_files(project)
            project["workspace_revision"] = WORKSPACE.revision(source_files)
        hardware = validate_assignments(project["assignments"], project.get("board"))
        checks = inspect_code(project["code"], project["assignments"], framework=project_framework(project), board_id=project.get("board"))
        LATEST_BUILD = None
        # Manual Arduino sketches use the selected core's compiler as the
        # authority. AI pin-assignment checks remain enforced during generation.
        if project_framework(project) == "arduino":
            checks["advisory_only"] = True
            hardware["advisory_only"] = True
        elif not hardware["valid"] or not checks["valid"]:
            raise HTTPException(422, {"message": "설정 또는 코드 검사를 통과하지 못했습니다.", "hardware": hardware, "code": checks})
        result = builder_for(project).compile(project["code"], LIBRARIES.library_paths(project["library_ids"]), source_files=source_files)
        result["code_validation"] = checks
        result["hardware_validation"] = hardware
        if result["success"] and fingerprint(read_project()) == fingerprint(project):
            LATEST_BUILD = fingerprint(project)
        journal({"event": "compile", "success": result["success"], "elapsed_seconds": result.get("elapsed_seconds"),
                 "flash_bytes": result.get("flash_bytes"), "ram_bytes": result.get("ram_bytes")})
        return result
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        BUILD_LOCK.release()


@app.get("/api/ports")
def ports():
    global PORTS_CACHE, PORTS_SCANNED
    PORTS_CACHE = builder_for(read_project()).ports()
    PORTS_SCANNED = True
    return {"ports": PORTS_CACHE}


@app.post("/api/upload")
def upload(body: dict):
    if not MODEL.lock.acquire(blocking=False):
        raise HTTPException(409, "코드 생성이 끝난 뒤 수동 업로드하세요.")
    try:
        if not BUILD_LOCK.acquire(blocking=False):
            raise HTTPException(409, "다른 빌드 또는 업로드가 진행 중입니다.")
        try:
            with STATE_LOCK:
                project = read_project()
                ensure_c_project(project)
                builder = builder_for(project)
                if LATEST_BUILD is None or LATEST_BUILD != fingerprint(project):
                    raise HTTPException(409, "현재 설정과 코드로 먼저 컴파일하세요.")
                port = body.get("port")
                if not isinstance(port, str) or selected_identity(builder.ports(), port) is None:
                    raise HTTPException(422, "연결된 시리얼 포트를 선택하세요.")
                with serial_access(builder, port):
                    return builder.upload(port)
        finally:
            BUILD_LOCK.release()
    finally:
        MODEL.lock.release()


@app.get("/api/benchmarks")
def benchmarks():
    reports = {}
    for filename in ("benchmark-results.json", "behavior-results.json", "build-verification.json", "ui-verification.json",
                     "benchmark-baseline.json", "behavior-baseline.json"):
        file = ROOT / "artifacts" / filename
        if file.exists():
            reports[filename.removesuffix(".json")] = json.loads(file.read_text(encoding="utf-8"))
    return {"reports": reports, "hardware_note": "GPU 측정은 이 PC의 RTX 4060 Laptop입니다. RTX 3060 속도와 보드 실기 성능을 대체하지 않습니다."}


app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
