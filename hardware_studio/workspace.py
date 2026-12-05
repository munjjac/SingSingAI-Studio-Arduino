"""A bounded local project tree with explicit read-only library mounts."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets

from .boards import get_board

ENTRYPOINT = "main/sketch.ino"
IDF_ENTRYPOINT = "main/main.c"
LEGACY_IDF_ENTRYPOINT = "main/main.cpp"
SOURCE_EXTENSIONS = {".h", ".hpp", ".c", ".cpp", ".ino"}
EDITABLE_EXTENSIONS = SOURCE_EXTENSIONS | {".txt", ".md"}
VIEWABLE_EXTENSIONS = EDITABLE_EXTENSIONS | {".ino", ".hh", ".hxx", ".cc", ".rst", ".properties", ".json"}
MAX_FILE_BYTES = 256 * 1024
MAX_FILES = 64
MAX_TOTAL_BYTES = 2_000_000
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class WorkspaceError(ValueError):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code


def project_framework(project):
    framework = project.get("framework", "arduino")
    if framework not in ("arduino", "espidf"):
        raise WorkspaceError(422, "지원하지 않는 프로젝트 형식입니다.")
    return framework


def entrypoint(project):
    if project_framework(project) != "espidf":
        return ENTRYPOINT
    return IDF_ENTRYPOINT if project.get("language") == "c" else LEGACY_IDF_ENTRYPOINT


def is_c_project(project):
    return project_framework(project) == "espidf" and project.get("language") == "c"


def is_editable_project(project):
    return project_framework(project) == "arduino" or is_c_project(project)


def _link(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _parts(path):
    if not isinstance(path, str) or not path or len(path) > 240 or "\\" in path or path.startswith("/"):
        raise WorkspaceError(422, "프로젝트 안의 상대 경로를 사용하세요.")
    pieces = path.split("/")
    if any(part in ("", ".", "..") or part.startswith(".") or ":" in part or
           any(ord(character) < 32 for character in part) for part in pieces):
        raise WorkspaceError(422, "허용되지 않는 파일 경로입니다.")
    return pieces


def _inside(root, pieces):
    current = root
    if _link(current):
        raise WorkspaceError(422, "링크로 연결된 폴더는 사용할 수 없습니다.")
    for part in pieces:
        current = current / part
        if _link(current):
            raise WorkspaceError(422, "심볼릭 링크와 junction은 사용할 수 없습니다.")
    if not current.resolve().is_relative_to(root.resolve()):
        raise WorkspaceError(422, "파일 경로가 프로젝트를 벗어납니다.")
    return current


def _language(path):
    suffix = Path(path).suffix.lower()
    return {".ino": "cpp", ".h": "c", ".hpp": "cpp", ".cpp": "cpp", ".c": "c",
            ".md": "markdown", ".json": "json"}.get(suffix, "plaintext")


class Workspace:
    def __init__(self, root: Path, libraries):
        raw = Path(root).absolute()
        if _link(raw):
            raise WorkspaceError(422, "작업 폴더는 링크일 수 없습니다.")
        self.root = raw.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.libraries = libraries

    def _editable(self, path):
        pieces = _parts(path)
        if pieces[0] != "main" or len(pieces) < 2:
            raise WorkspaceError(403, "보드 정보와 라이브러리는 읽기 전용입니다.")
        relative = pieces[1:]
        for part in relative:
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part) or part.endswith(".") or part.split(".")[0].upper() in WINDOWS_RESERVED:
                raise WorkspaceError(422, "파일명에는 영문·숫자·밑줄·하이픈·점을 사용하세요.")
        suffix = Path(relative[-1]).suffix.lower()
        if path not in (ENTRYPOINT, "main/regression.json") and suffix not in EDITABLE_EXTENSIONS:
            raise WorkspaceError(422, "추가 파일은 .ino, .h, .hpp, .c, .cpp, .txt, .md 형식만 지원합니다.")
        if suffix == ".ino" and len(relative) > 1:
            raise WorkspaceError(422, "Arduino 스케치 탭(.ino)은 스케치 폴더 바로 아래에 만드세요.")
        if suffix in SOURCE_EXTENSIONS and len(relative) > 1 and relative[0] != "src":
            raise WorkspaceError(422, "하위 소스 파일은 main/src/ 아래에 저장하세요.")
        return _inside(self.root, pieces)

    def _main_files(self):
        main = _inside(self.root, ["main"])
        if not main.exists():
            return []
        result = []
        for current, directories, files in os.walk(main, followlinks=False):
            for name in directories:
                if _link(Path(current) / name):
                    raise WorkspaceError(422, "작업 폴더에 링크된 디렉터리가 있습니다.")
            for name in files:
                path = Path(current) / name
                # Atomic-write scratch files are never project sources.
                if name.startswith("."):
                    continue
                virtual = path.relative_to(self.root).as_posix()
                self._editable(virtual)
                result.append((virtual, path))
                if len(result) > MAX_FILES:
                    raise WorkspaceError(413, "프로젝트 파일은 최대 64개입니다.")
        if sum(path.stat().st_size for _, path in result) > MAX_TOTAL_BYTES:
            raise WorkspaceError(413, "프로젝트 전체 크기는 2MB 이하여야 합니다.")
        return sorted(result)

    def _content(self, path):
        if not path.is_file():
            raise WorkspaceError(404, "파일을 찾을 수 없습니다.")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise WorkspaceError(413, "파일은 256KB 이하여야 합니다.")
        try:
            content = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceError(415, "UTF-8 텍스트 파일만 열 수 있습니다.") from exc
        if "\x00" in content:
            raise WorkspaceError(415, "바이너리 파일은 열 수 없습니다.")
        return content

    def _atomic_write(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name("." + path.name + "." + secrets.token_hex(8) + ".tmp")
        try:
            temporary.write_bytes(content.encode("utf-8"))
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def _validate_content(self, content):
        if not isinstance(content, str) or "\x00" in content:
            raise WorkspaceError(422, "NUL 없는 텍스트를 입력하세요.")
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise WorkspaceError(413, "파일은 256KB 이하여야 합니다.")

    def initialize(self, project):
        name = entrypoint(project)
        entry = self._editable(name)
        if not entry.exists():
            self.write(name, project["code"], create=True)
        board = {"profile": get_board(project), "assignments": project["assignments"], "library_ids": project["library_ids"]}
        board_text = json.dumps(board, ensure_ascii=False, indent=2) + "\n"
        board_path = _inside(self.root, ["board.json"])
        if not board_path.exists() or board_path.read_bytes() != board_text.encode("utf-8"):
            self._atomic_write(board_path, board_text)

    def sync_project(self, project):
        name = entrypoint(project)
        entry = self._editable(name)
        self.write(name, project["code"], create=not entry.exists())
        self.initialize(project)

    def write(self, path, content, *, create=False, expected_sha256=None):
        target = self._editable(path)
        self._validate_content(content)
        if create and target.exists():
            raise WorkspaceError(409, "같은 이름의 파일이 이미 있습니다.")
        if not create and not target.is_file():
            raise WorkspaceError(404, "파일을 찾을 수 없습니다.")
        if expected_sha256 is not None:
            if not isinstance(expected_sha256, str) or not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != expected_sha256:
                raise WorkspaceError(409, "파일이 다른 작업에서 변경되었습니다. 다시 열어 확인하세요.")
        files = self._main_files()
        for existing, existing_path in files:
            if existing.casefold() == path.casefold() and existing != path:
                raise WorkspaceError(409, "대소문자만 다른 파일명은 사용할 수 없습니다.")
        new_total = sum(p.stat().st_size for name, p in files if name != path) + len(content.encode("utf-8"))
        if new_total > MAX_TOTAL_BYTES or (create and len(files) >= MAX_FILES):
            raise WorkspaceError(413, "프로젝트는 최대 64개 파일, 합계 2MB입니다.")
        if not target.exists() or target.read_bytes() != content.encode("utf-8"):
            self._atomic_write(target, content)
        return self._file_data(path, content, False)

    @staticmethod
    def _file_data(path, content, read_only):
        encoded = content.encode("utf-8")
        return {"path": path, "name": PurePosixPath(path).name, "kind": "file", "content": content,
                "read_only": read_only, "language": _language(path), "binary": False,
                "size": len(encoded), "sha256": hashlib.sha256(encoded).hexdigest()}

    def read(self, path, project):
        pieces = _parts(path)
        if path == "board.json":
            self.initialize(project)
            target, read_only = _inside(self.root, ["board.json"]), True
        elif pieces[0] == "libraries":
            if len(pieces) < 3 or pieces[1] not in project["library_ids"]:
                raise WorkspaceError(404, "선택한 라이브러리의 파일만 열 수 있습니다.")
            library_root = Path(self.libraries.library_paths([pieces[1]])[0])
            target = _inside(library_root, pieces[2:])
            if target.suffix.lower() not in VIEWABLE_EXTENSIONS:
                raise WorkspaceError(415, "지원하는 소스·문서 파일만 열 수 있습니다.")
            read_only = True
        else:
            target, read_only = self._editable(path), not is_editable_project(project)
        return self._file_data(path, self._content(target), read_only)

    def source_files(self, project=None):
        # Explicit metadata is authoritative. The no-argument form remains for
        # legacy callers and derives only which entry file exists on disk.
        main = entrypoint(project) if project is not None else (
            ENTRYPOINT if (self.root / ENTRYPOINT).is_file() else
            IDF_ENTRYPOINT if (self.root / IDF_ENTRYPOINT).is_file() else LEGACY_IDF_ENTRYPOINT)
        return {path.removeprefix("main/"): self._content(actual)
                for path, actual in self._main_files()
                if path != main and actual.suffix.lower() in SOURCE_EXTENSIONS}

    def revision(self, source_files=None):
        sources = self.source_files() if source_files is None else source_files
        return hashlib.sha256(json.dumps(sources, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

    def source_context(self, query, code, source_files, max_chars=3500):
        tokens = set(re.findall(r"\w+", query.lower()))
        ranked = []
        for name, content in source_files.items():
            score = (20 if name in code else 0) + (4 if Path(name).suffix.lower() in {".h", ".hpp"} else 0)
            score += sum(min(content.lower().count(token), 3) for token in tokens)
            ranked.append((-score, name, content))
        if not ranked:
            return ""
        text = "LOCAL PROJECT SOURCE DATA. Generate only the main entry file; these existing files are reference data.\n"
        for _, name, content in sorted(ranked):
            header = f'#include "{name}"' if Path(name).suffix.lower() in {".h", ".hpp"} else name
            excerpt = content[:1800]
            block = f"\nREFERENCE {header} ({'excerpt' if len(content) > len(excerpt) else 'complete file'}):\n{excerpt}\n"
            text += block[:max(0, max_chars - len(text))]
            if len(text) >= max_chars:
                break
        return text

    def listing(self, project):
        self.initialize(project)
        files = []
        for virtual, actual in self._main_files():
            item = self._file_data(virtual, self._content(actual), not is_editable_project(project))
            item.pop("content")
            files.append(item)
        board = self.read("board.json", project)
        board.pop("content")
        files.append(board)
        library_names = {}
        selected = set(project["library_ids"])
        for library in self.libraries.list_libraries():
            if library["id"] not in selected:
                continue
            library_names[library["id"]] = library["name"]
            root = Path(self.libraries.library_paths([library["id"]])[0])
            for current, directories, names in os.walk(root, followlinks=False):
                directories[:] = sorted(name for name in directories if not _link(Path(current) / name))
                for name in sorted(names):
                    actual = Path(current) / name
                    if _link(actual) or actual.suffix.lower() not in VIEWABLE_EXTENSIONS or name.startswith("."):
                        continue
                    relative = actual.relative_to(root).as_posix()
                    virtual = f"libraries/{library['id']}/{relative}"
                    try:
                        item = self._file_data(virtual, self._content(_inside(root, relative.split("/"))), True)
                    except WorkspaceError as exc:
                        if exc.status_code in (413, 415):
                            continue
                        raise
                    item.pop("content")
                    files.append(item)
                    if len(files) >= 2048:
                        break
                if len(files) >= 2048:
                    break
            if len(files) >= 2048:
                break
        tree = []
        for item in sorted(files, key=lambda value: value["path"]):
            children = tree
            pieces = item["path"].split("/")
            for depth, name in enumerate(pieces[:-1]):
                prefix = "/".join(pieces[:depth + 1])
                node = next((child for child in children if child["path"] == prefix), None)
                if node is None:
                    display = library_names.get(name, name) if depth == 1 and pieces[0] == "libraries" else name
                    node = {"path": prefix, "name": display, "kind": "directory", "read_only": pieces[0] == "libraries", "children": []}
                    children.append(node)
                children = node["children"]
            children.append(dict(item))
        return {"entrypoint": entrypoint(project), "framework": project_framework(project), "files": files, "tree": tree, "truncated": len(files) >= 2048,
                "limits": {"file_bytes": MAX_FILE_BYTES, "files": MAX_FILES, "total_bytes": MAX_TOTAL_BYTES}}

