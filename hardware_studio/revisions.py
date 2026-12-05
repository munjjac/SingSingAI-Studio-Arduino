"""Durable workspace versions. Callers serialize mutations with STATE_LOCK.

Committed revision directories are immutable and independent of chat retention.
Restore swaps a staged main directory and journals the metadata transaction so
an interrupted or failed restore can roll back on the next project access.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import time

from .workspace import ENTRYPOINT, MAX_FILES, MAX_TOTAL_BYTES, WorkspaceError, _inside, _link, entrypoint, project_framework

METADATA_FIELDS = ("board", "assignments", "library_ids", "model")
REVISION_ID = re.compile(r"rev-[0-9]{8,}-[a-f0-9]{12}\Z")
MAX_RECORD_BYTES = 16 * 1024 * 1024


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def atomic_json(path, value):
    temporary = path.with_name("." + path.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        with temporary.open("xb") as output:
            output.write(encoded(value))
            output.flush()
            os.fsync(output.fileno())
        for attempt in range(8):
            try:
                temporary.replace(path)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 7:
                    raise
                # Windows scanners/read handles can briefly prevent replacement.
                # Keep the fully written temporary file for this bounded retry.
                time.sleep(min(0.025 * (2 ** attempt), 0.2))
    finally:
        temporary.unlink(missing_ok=True)


class RevisionStore:
    def __init__(self, root):
        root = Path(root).absolute()
        if _link(root):
            raise WorkspaceError(422, "버전 폴더는 링크일 수 없습니다.")
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, *pieces):
        return _inside(self.root, pieces)

    def _read(self, path):
        if not path.is_file():
            raise WorkspaceError(404, "저장한 버전을 찾을 수 없습니다.")
        if path.stat().st_size > MAX_RECORD_BYTES:
            raise WorkspaceError(413, "버전 기록이 허용 크기를 넘었습니다.")
        return json.loads(path.read_text(encoding="utf-8"))

    def state(self):
        path = self._path("state.json")
        return self._read(path) if path.exists() else {"current_revision_id": None}

    def activate(self, revision_id):
        if revision_id is not None:
            self.get(revision_id)
        atomic_json(self._path("state.json"), {"current_revision_id": revision_id})

    def iter_records(self):
        """Stream immutable manifests without loading all history into RAM."""
        for path in self.root.iterdir():
            if REVISION_ID.fullmatch(path.name):
                manifest = self._path(path.name, "revision.json")
                if manifest.exists():
                    yield self._read(manifest)

    def list(self):
        return sorted(self.iter_records(), key=lambda record: record["sequence"])

    def get(self, revision_id):
        if not isinstance(revision_id, str) or not REVISION_ID.fullmatch(revision_id):
            raise WorkspaceError(404, "저장한 버전을 찾을 수 없습니다.")
        return self._read(self._path(revision_id, "revision.json"))

    def discard_unactivated_candidate(self, revision_id):
        """Rollback only the new candidate supplied by the committing caller.

        This is not exposed as a user-history deletion API. The caller holds
        STATE_LOCK and supplies the ID it just created in this transaction.
        """
        self.get(revision_id)
        if self.state()["current_revision_id"] == revision_id:
            raise WorkspaceError(409, "현재 버전을 후보 정리 대상으로 사용할 수 없습니다.")
        path = self._path(revision_id)
        if path.parent.resolve() != self.root.resolve():
            raise WorkspaceError(422, "버전 경로가 저장소를 벗어납니다.")
        for current, directories, files in os.walk(path, followlinks=False):
            if any(_link(Path(current) / child) for child in directories + files):
                raise WorkspaceError(422, "버전 폴더에 링크가 있습니다.")
        shutil.rmtree(path)

    def load(self, revision_id):
        record = self.get(revision_id)
        snapshot = self._read(self._path(revision_id, "snapshot.json"))
        if digest(snapshot) != record["snapshot_sha256"]:
            raise WorkspaceError(409, "버전 파일의 해시가 일치하지 않습니다. 복원하지 않았습니다.")
        return record, snapshot

    @staticmethod
    def capture(workspace, project):
        files = {name: workspace._content(path) for name, path in workspace._main_files()}
        metadata = {key: deepcopy(project[key]) for key in METADATA_FIELDS}
        if "framework" in project:
            metadata["framework"] = project_framework(project)
        if "language" in project:
            metadata["language"] = project["language"]
        return {"files": files, "metadata": metadata}

    @staticmethod
    def validate_snapshot(workspace, snapshot, *, code_only=False):
        files = snapshot.get("files")
        metadata = snapshot.get("metadata")
        if not isinstance(metadata, dict):
            raise WorkspaceError(422, "버전의 보드 설정이 올바르지 않습니다.")
        main = ENTRYPOINT if code_only else entrypoint(metadata)
        if not isinstance(files, dict) or main not in files or not 1 <= len(files) <= MAX_FILES:
            raise WorkspaceError(422, "버전의 파일 목록이 올바르지 않습니다.")
        if code_only and set(files) != {ENTRYPOINT}:
            raise WorkspaceError(422, "이전 코드 버전에 예상하지 않은 파일이 있습니다.")
        names = set()
        total = 0
        for name, content in files.items():
            workspace._editable(name)
            workspace._validate_content(content)
            if name.casefold() in names:
                raise WorkspaceError(422, "버전에 대소문자가 중복된 파일이 있습니다.")
            names.add(name.casefold())
            total += len(content.encode("utf-8"))
        if total > MAX_TOTAL_BYTES:
            raise WorkspaceError(413, "버전의 전체 파일 크기가 2MB를 넘었습니다.")
        if not code_only and (not set(METADATA_FIELDS).issubset(metadata) or set(metadata) - set(METADATA_FIELDS) - {"framework", "language"}):
            raise WorkspaceError(422, "버전의 보드 설정이 올바르지 않습니다.")
        allowed_languages = ("c", "cpp") if metadata.get("framework", "arduino") == "arduino" else ("c",)
        if "language" in metadata and metadata["language"] not in allowed_languages:
            raise WorkspaceError(422, "지원하지 않는 프로젝트 언어입니다.")
        if not code_only and (not isinstance(metadata["board"], str) or not isinstance(metadata["model"], str) or
                              not isinstance(metadata["assignments"], list) or
                              not all(isinstance(item, dict) for item in metadata["assignments"]) or
                              not isinstance(metadata["library_ids"], list) or
                              not all(isinstance(item, str) for item in metadata["library_ids"])):
            raise WorkspaceError(422, "버전의 보드 설정 형식이 올바르지 않습니다.")

    def create(self, snapshot, *, kind, parent_id=None, user_prompt="", request_id=None,
               source_message_id=None, label=None, created_at=None):
        records = self.list()
        sequence = max((item["sequence"] for item in records), default=0) + 1
        numbered = kind in ("generation", "legacy_code_only")
        version = max((item["version_number"] or 0 for item in records), default=0) + 1 if numbered else None
        revision_id = f"rev-{sequence:08d}-{secrets.token_hex(6)}"
        directory = self._path(revision_id)
        directory.mkdir()
        record = {"id": revision_id, "sequence": sequence, "version_number": version,
                  "kind": kind, "scope": "code_only" if kind == "legacy_code_only" else "workspace",
                  "parent_id": parent_id, "created_at": created_at or datetime.now(timezone.utc).isoformat(),
                  "request_id": request_id, "source_message_id": source_message_id,
                  "user_prompt": user_prompt, "label": label,
                  "code_sha256": hashlib.sha256(snapshot["files"][entrypoint(snapshot.get("metadata", {}))].encode("utf-8")).hexdigest(),
                  "file_count": len(snapshot["files"]), "metadata_available": kind != "legacy_code_only",
                  "snapshot_sha256": digest(snapshot)}
        atomic_json(directory / "snapshot.json", snapshot)
        # The manifest is the commit marker. Incomplete directories are ignored.
        atomic_json(directory / "revision.json", record)
        return record

    def migrate_chat(self, messages, workspace):
        known = {record.get("source_message_id"): record for record in self.list()
                 if record.get("source_message_id")}
        parent = None
        prompts = {item.get("request_id"): item.get("content", "") for item in messages if item.get("role") == "user"}
        changed = False
        latest = None
        for item in messages:
            if item.get("role") != "assistant" or not item.get("saved") or item.get("status") != "completed":
                continue
            if item.get("revision_id"):
                parent = latest = item["revision_id"]
                continue
            source_id = item.get("id") or item.get("request_id")
            record = known.get(source_id)
            if record is None:
                snapshot = {"files": {ENTRYPOINT: item["content"]}, "metadata": {}}
                self.validate_snapshot(workspace, snapshot, code_only=True)
                record = self.create(snapshot, kind="legacy_code_only", parent_id=parent,
                                     user_prompt=prompts.get(item.get("request_id"), ""),
                                     request_id=item.get("request_id"), source_message_id=source_id,
                                     created_at=item.get("timestamp_utc"))
                known[source_id] = record
            item.update(revision_id=record["id"], version_number=record["version_number"], revision_scope="code_only")
            parent = latest = record["id"]
            changed = True
        if not self._path("state.json").exists():
            self.activate(latest)
        return changed

    def recent_prompts(self, revision_id, limit=2):
        prompts, seen = [], set()
        while revision_id and revision_id not in seen and len(prompts) < limit:
            seen.add(revision_id)
            record = self.get(revision_id)
            if record["kind"] in ("generation", "legacy_code_only") and record.get("user_prompt"):
                prompts.append(record["user_prompt"])
            revision_id = record.get("parent_id")
        return list(reversed(prompts))

    def status(self, workspace, project):
        current = self.state()["current_revision_id"]
        snapshot = self.capture(workspace, project)
        dirty = True
        if current:
            record, stored = self.load(current)
            dirty = (snapshot["files"].get(ENTRYPOINT) != stored["files"][ENTRYPOINT]
                     if record["scope"] == "code_only" else digest(snapshot) != digest(stored))
        return {"current_revision_id": current,
                "workspace_revision": digest({"snapshot": snapshot, "current_revision_id": current}),
                "has_uncommitted_changes": dirty}

    @staticmethod
    def _scratch(workspace, name):
        if not re.fullmatch(r"\.restore-(?:stage|backup|discard)-[a-f0-9]{24}", name):
            raise WorkspaceError(422, "복원 임시 경로가 올바르지 않습니다.")
        return _inside(workspace.root, [name])

    def _remove_scratch(self, workspace, name):
        path = self._scratch(workspace, name)
        if not path.exists():
            return
        # Verify the exact owned target and every child before recursive removal.
        if path.parent.resolve() != workspace.root.resolve():
            raise WorkspaceError(422, "복원 임시 경로가 작업 폴더를 벗어납니다.")
        for current, directories, files in os.walk(path, followlinks=False):
            if any(_link(Path(current) / child) for child in directories + files):
                raise WorkspaceError(422, "복원 임시 폴더에 링크가 있습니다.")
        shutil.rmtree(path)

    def recover(self, workspace, project_path):
        journal_path = self._path("restore-transaction.json")
        if not journal_path.exists():
            return
        transaction = self._read(journal_path)
        if transaction["phase"] != "committed":
            backup = self._scratch(workspace, transaction["backup"])
            main = _inside(workspace.root, ["main"])
            if backup.exists():
                if main.exists():
                    discard_name = ".restore-discard-" + secrets.token_hex(12)
                    main.rename(self._scratch(workspace, discard_name))
                    transaction["discard"] = discard_name
                    atomic_json(journal_path, transaction)
                backup.rename(main)
            atomic_json(project_path, transaction["previous_project"])
            workspace.initialize(transaction["previous_project"])
            self.activate(transaction["previous_revision_id"])
        for key in ("stage", "backup", "discard"):
            if transaction.get(key):
                try:
                    self._remove_scratch(workspace, transaction[key])
                except OSError:
                    if transaction["phase"] == "committed":
                        # The new workspace and head are committed. A Windows
                        # scanner may hold a backup; defer cleanup, not success.
                        return
                    raise
        journal_path.unlink()

    def restore(self, revision_id, workspace, project, project_path, save_project, *, checkpoint_label="복원 전 작업 상태"):
        self.recover(workspace, project_path)
        if self._path("restore-transaction.json").exists():
            raise WorkspaceError(409, "이전 저장의 임시 파일을 정리 중입니다. 잠시 후 다시 요청하세요.")
        record, target = self.load(revision_id)
        self.validate_snapshot(workspace, target, code_only=record["scope"] == "code_only")
        current = self.capture(workspace, project)
        desired = deepcopy(current)
        if record["scope"] == "code_only":
            if project_framework(project) != "arduino":
                # Old code-only records remain inspectable without offering a
                # second active compiler mode. Preserve current work first.
                desired["files"] = {ENTRYPOINT: target["files"][ENTRYPOINT]}
                desired["metadata"]["framework"] = "arduino"
                desired["metadata"].pop("language", None)
            else:
                desired["files"][ENTRYPOINT] = target["files"][ENTRYPOINT]
        else:
            desired = target
        self.validate_snapshot(workspace, desired)
        # Preserve all local work before changing the active version.
        previous_id = self.state()["current_revision_id"]
        checkpoint = self.create(current, kind="checkpoint", parent_id=previous_id, label=checkpoint_label)
        token = secrets.token_hex(12)
        stage_name, backup_name = ".restore-stage-" + token, ".restore-backup-" + token
        stage = self._scratch(workspace, stage_name)
        stage.mkdir()
        try:
            for name, content in desired["files"].items():
                path = stage.joinpath(*name.split("/")[1:])
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as output:
                    output.write(content.encode("utf-8"))
                    output.flush()
                    os.fsync(output.fileno())
            transaction = {"phase": "prepared", "stage": stage_name, "backup": backup_name,
                           "previous_project": deepcopy(project), "previous_revision_id": previous_id}
            journal_path = self._path("restore-transaction.json")
            atomic_json(journal_path, transaction)
            _inside(workspace.root, ["main"]).rename(self._scratch(workspace, backup_name))
            stage.rename(workspace.root / "main")
            restored = deepcopy(project)
            restored.update(desired["metadata"])
            if "framework" not in desired["metadata"]:
                restored.pop("framework", None)
            if "language" not in desired["metadata"]:
                restored.pop("language", None)
            restored["code"] = desired["files"][entrypoint(restored)]
            # project.prompt is deliberately retained: it is the user's composer.
            save_project(restored)
            self.activate(revision_id)
            transaction["phase"] = "committed"
            atomic_json(journal_path, transaction)
        except BaseException:
            self.recover(workspace, project_path)
            self._remove_scratch(workspace, stage_name)
            raise
        # If cleanup is interrupted, the committed journal completes it next time.
        self.recover(workspace, project_path)
        return restored, checkpoint
