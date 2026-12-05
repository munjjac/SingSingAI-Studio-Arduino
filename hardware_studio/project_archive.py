"""Portable project documents: source, all chat, immutable versions and libraries.

Models, SDKs, compiler caches and machine-specific paths are not project data.
Opening creates an isolated profile; it never overwrites the previous project.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import secrets
import sqlite3
import stat
import tempfile
import zipfile

from .revisions import atomic_json, REVISION_ID, RevisionStore
from .workspace import Workspace, WorkspaceError, WINDOWS_RESERVED, _link
from .libraries import LibraryManager

MAX_ARCHIVE = 128 * 1024 * 1024
MAX_ENTRIES = 20000
PLAIN = {"project.json", "chat.json", "project-memory.sqlite3", "project-settings.json"}


def active_data(home):
    home = Path(home).resolve()
    pointer = home / "active-project.json"
    if not pointer.exists():
        return home
    name = json.loads(pointer.read_text(encoding="utf-8")).get("profile", "")
    if name == "default": return home
    if not isinstance(name, str) or not name.startswith("opened-") or not name[7:].isalnum():
        raise ValueError("프로젝트 위치 기록이 올바르지 않습니다.")
    path = home / "projects" / name
    if _link(path) or not (path / "project.json").is_file():
        raise ValueError("마지막 프로젝트 폴더를 찾을 수 없습니다.")
    return path


def preferences(data):
    path = Path(data) / "project-settings.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def safe_name(name):
    parts = PurePosixPath(name).parts
    if not parts or PurePosixPath(name).as_posix() != name or any(c in name for c in '\\:<>|?*\x00') or name.startswith("/"):
        return False
    if any(p in (".", "..") or p.endswith((".", " ")) or p.split(".")[0].upper() in WINDOWS_RESERVED for p in parts):
        return False
    return name in PLAIN or (len(parts) > 2 and parts[:2] == ("workspace", "main")) or (
        len(parts) > 1 and parts[0] == "libraries") or name == "revisions/state.json" or (
        len(parts) == 3 and parts[0] == "revisions" and REVISION_ID.fullmatch(parts[1]) and parts[2] in ("revision.json", "snapshot.json"))


def export_project(s):
    project = s.read_project()
    s.ensure_revision_history()
    memory = s.project_memory()
    memory.archive(s.read_chat())
    memory.sync_revisions(s.REVISIONS.iter_records())
    entries = {"project.json": json.dumps(project, ensure_ascii=False).encode(),
               "chat.json": json.dumps({"messages": s.read_chat()}, ensure_ascii=False).encode(),
               "project-settings.json": json.dumps(preferences(s.CHAT_PATH.parent), ensure_ascii=False).encode()}
    for prefix, root in (("workspace", s.WORKSPACE.root), ("revisions", s.REVISIONS.root), ("libraries", s.LIBRARIES.root)):
        for path in Path(root).rglob("*"):
            if _link(path):
                raise WorkspaceError(422, "프로젝트의 링크 파일은 저장할 수 없습니다.")
            if not path.is_file():
                continue
            name = prefix + "/" + path.relative_to(root).as_posix()
            if safe_name(name):
                if path.stat().st_size > MAX_ARCHIVE:
                    raise WorkspaceError(413, "프로젝트 파일이 128MB 제한을 넘습니다.")
                entries[name] = path.read_bytes()
            if len(entries) > MAX_ENTRIES or sum(map(len, entries.values())) > MAX_ARCHIVE:
                raise WorkspaceError(413, "프로젝트 기록이 저장 크기 제한을 넘습니다.")
    with tempfile.TemporaryDirectory(prefix="studio-archive-") as temporary:
        database = Path(temporary) / "history.sqlite3"
        with memory.connection() as source, closing(sqlite3.connect(database)) as target:
            source.backup(target)
        entries["project-memory.sqlite3"] = database.read_bytes()
    if sum(map(len, entries.values())) > MAX_ARCHIVE:
        raise WorkspaceError(413, "프로젝트 기록이 128MB 제한을 넘습니다.")
    manifest = {"format": "hardware-studio-project", "version": 1,
                "created_utc": datetime.now(timezone.utc).isoformat(),
                "files": {name: hashlib.sha256(data).hexdigest() for name, data in entries.items()}}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for name, data in entries.items():
            archive.writestr(name, data)
    return output.getvalue()


def import_project(payload, home):
    if len(payload) > MAX_ARCHIVE:
        raise WorkspaceError(413, "프로젝트 파일은 128MB 이하만 열 수 있습니다.")
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            items = archive.infolist()
            if len(items) > MAX_ENTRIES or sum(item.file_size for item in items) > MAX_ARCHIVE:
                raise ValueError("프로젝트의 압축 해제 크기가 제한을 넘습니다.")
            seen = set()
            for item in items:
                if (item.filename.casefold() in seen or item.is_dir() or
                    stat.S_ISLNK(item.external_attr >> 16) or
                    (item.filename != "manifest.json" and not safe_name(item.filename))):
                    raise ValueError("프로젝트에 허용되지 않는 경로가 있습니다.")
                seen.add(item.filename.casefold())
            manifest = json.loads(archive.read("manifest.json"))
            if manifest.get("format") != "hardware-studio-project" or manifest.get("version") != 1:
                raise ValueError("지원하지 않는 프로젝트 파일입니다.")
            expected = manifest["files"]
            if not isinstance(expected, dict) or set(expected) != {i.filename for i in items} - {"manifest.json"} or not PLAIN.issubset(expected):
                raise ValueError("프로젝트의 파일 목록이 올바르지 않습니다.")
            data = {name: archive.read(name) for name in expected}
            if any(hashlib.sha256(content).hexdigest() != expected[name] for name, content in data.items()):
                raise ValueError("프로젝트 파일의 무결성 검사에 실패했습니다.")
        # All paths and hashes are verified before any files are written.
        parent = Path(home).resolve() / "projects"
        if _link(parent) or not parent.resolve().is_relative_to(Path(home).resolve()):
            raise ValueError("프로젝트 저장 위치에 링크가 있습니다.")
        destination = parent / ("opened-" + secrets.token_hex(12))
        destination.mkdir(parents=True)
        for name, content in data.items():
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        project = json.loads(data["project.json"])
        libraries = LibraryManager(destination / "libraries")
        workspace = Workspace(destination / "workspace", libraries)
        revisions = RevisionStore(destination / "revisions")
        revisions.validate_snapshot(workspace, revisions.capture(workspace, project))
        for record in revisions.iter_records():
            _, snapshot = revisions.load(record["id"])
            revisions.validate_snapshot(workspace, snapshot, code_only=not record["metadata_available"])
        head = revisions.state()["current_revision_id"]
        if head:
            revisions.get(head)
        with closing(sqlite3.connect(destination / "project-memory.sqlite3")) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("대화 저장소를 읽을 수 없습니다.")
            for table in ("messages", "revisions", "settings"):
                db.execute("SELECT * FROM " + table + " LIMIT 1").fetchall()
        prefs = preferences(destination)
        if prefs.get("comment_language", "ko") not in ("ko", "en"):
            raise ValueError("지원하지 않는 주석 언어입니다.")
        return destination
    except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile, sqlite3.DatabaseError) as exc:
        # A rejected staged folder is never activated; the prior project stays intact.
        raise WorkspaceError(422, "프로젝트를 열지 못했습니다: " + str(exc)) from exc


def activate_project(s, destination):
    from .build import BuildManager
    from .espidf import EspIdfBuildManager
    from .code_index import CodeIndex
    libraries = LibraryManager(destination / "libraries")
    replacement = {"DATA": destination, "PROJECT_PATH": destination / "project.json",
                   "CHAT_PATH": destination / "chat.json", "LIBRARIES": libraries,
                   "WORKSPACE": Workspace(destination / "workspace", libraries),
                   "REVISIONS": RevisionStore(destination / "revisions"),
                   "BUILDER": BuildManager(destination / "builds"),
                   "IDF_BUILDER": EspIdfBuildManager(destination / "idf-builds"),
                   "CODE_INDEX": CodeIndex(), "LATEST_BUILD": None, "IDF_CACHE": None, "ARDUINO_CACHE": None}
    # Validate before switching the durable pointer. Rejected import staging
    # folders must never become selectable projects in the recent list.
    project=json.loads((destination/"project.json").read_text(encoding="utf-8"))
    revisions=replacement["REVISIONS"];workspace=replacement["WORKSPACE"]
    revisions.recover(workspace,destination/"project.json")
    project=json.loads((destination/"project.json").read_text(encoding="utf-8"))
    revisions.validate_snapshot(workspace,revisions.capture(workspace,project))
    head=revisions.state()["current_revision_id"]
    if head: revisions.load(head)
    atomic_json(destination/".project-ready.json",{"ready":True})
    if (s.DATA/"project.json").is_file(): atomic_json(s.DATA/".project-ready.json",{"ready":True})
    profile="default" if destination.resolve()==s.DATA_HOME.resolve() else destination.name
    atomic_json(s.DATA_HOME / "active-project.json", {"profile": profile})
    for key, value in replacement.items():
        setattr(s, key, value)
