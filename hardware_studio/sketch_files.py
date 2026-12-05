"""Portable Arduino sketch folders, distinct from complete .hwstudio archives."""
from pathlib import Path
import hashlib
import os
import re
import secrets
from .workspace import WorkspaceError, entrypoint, project_framework, WINDOWS_RESERVED


def import_sketch(s, body, *, example_library=None):
    from . import projects, project_archive
    from .workspace import Workspace, MAX_FILES, MAX_TOTAL_BYTES
    from .libraries import LibraryManager
    from .revisions import RevisionStore, atomic_json
    import secrets
    files = body.get("files")
    primary = body.get("entrypoint")
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES or not isinstance(primary, str) or not primary.endswith(".ino") or primary not in files:
        raise WorkspaceError(422, "주 스케치(.ino)와 최대 64개 소스 파일을 선택하세요.")
    if any(not isinstance(k, str) or not isinstance(v, str) for k, v in files.items()) or sum(len(v.encode("utf-8")) for v in files.values()) > MAX_TOTAL_BYTES:
        raise WorkspaceError(413, "스케치는 UTF-8 텍스트, 합계 2MB 이하여야 합니다.")
    if "/" in primary or "\\" in primary: raise WorkspaceError(422, "주 스케치는 폴더 바로 아래에 있어야 합니다.")
    with s.revision_mutation():
        current = s.read_project(); s.check_revision_guard(body, current)
        project = s.default_project()
        project.update(id=secrets.token_hex(12), name=projects.project_name(body.get("name") or Path(primary).stem), untitled=False, code=files[primary], model=current["model"])
        if project_framework(current) == "arduino": project["board"] = current["board"]
        destination = s.DATA_HOME / "projects" / ("opened-" + secrets.token_hex(12))
        from .workspace import _link
        if _link(destination.parent): raise WorkspaceError(422, "프로젝트 저장 위치에 링크가 있습니다.")
        workspace = Workspace(destination / "workspace", LibraryManager(destination / "libraries"))
        if example_library:
            from .library_workspace import snapshot
            project["library_ids"] = snapshot(s, workspace.libraries, [example_library])
            project["untitled"] = True
        mapped = {}
        for name, text in files.items():
            path = "main/sketch.ino" if name == primary else "main/" + name
            if path.casefold() in {p.casefold() for p in mapped}: raise WorkspaceError(422, "스케치 탭 이름이 겹칩니다.")
            workspace._editable("main/" + name)
            workspace._validate_content(text)
            mapped[path] = text
        for path, text in mapped.items(): workspace.write(path, text, create=True)
        workspace.initialize(project); atomic_json(destination / "project.json", project)
        revisions = RevisionStore(destination / "revisions")
        revision = revisions.create(revisions.capture(workspace, project), kind="checkpoint", label="Arduino 스케치 열기")
        revisions.activate(revision["id"])
        project_archive.activate_project(s, destination)
        return {"opened": True, "profile": projects.profile_id(s), "project": s.project_view(s.read_project())}


def sketch_name(value):
    name = re.sub(r"[^A-Za-z0-9_]", "_", value or "sketch").strip("_")[:48] or "sketch"
    if not name[0].isalpha() or name.upper() in WINDOWS_RESERVED: name = "sketch_" + name
    return name


def export_sketch(workspace, project):
    if project_framework(project) != "arduino":
        raise WorkspaceError(422, "Arduino 프로젝트에서 스케치를 내보내세요.")
    name = sketch_name(project.get("name"))
    main = entrypoint(project)
    files = {}
    for path, actual in workspace._main_files():
        if path == "main/regression.json": continue
        relative = path.removeprefix("main/")
        if path == main: relative = name + ".ino"
        if relative.casefold() in {p.casefold() for p in files}:
            raise WorkspaceError(422, "스케치 이름과 추가 탭 이름이 겹칩니다. 프로젝트 이름을 바꾸세요.")
        files[relative] = workspace._content(actual)
    return {"name": name, "entrypoint": name + ".ino", "files": files,
            "workspace_revision": project.get("workspace_revision"),
            "library_ids": project.get("library_ids", [])}


def write_sketch(parent, payload):
    """Create a new folder; never overwrite a user's existing sketch."""
    parent = Path(parent).resolve()
    base = sketch_name(payload["name"])
    for suffix in range(10000):
        name = base if suffix == 0 else f"{base}_{suffix}"
        destination = parent / name
        try: destination.mkdir()
        except FileExistsError: continue
        break
    else: raise ValueError("새 스케치 폴더를 만들 수 없습니다.")
    for relative, content in payload["files"].items():
        if relative == payload["entrypoint"]: relative = name + ".ino"
        path = destination / relative
        if not path.resolve().is_relative_to(destination) or "\\" in relative:
            raise ValueError("잘못된 스케치 경로입니다.")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="") as stream: stream.write(content)
    return destination / (name + ".ino")


def save_sketch_file(selected, payload, known=None):
    """Save an explicitly selected sketch. Guard unrelated and externally edited files."""
    from .workspace import _link
    selected = Path(selected).absolute()
    if selected.suffix.lower() != ".ino": selected = selected.with_name(selected.name + ".ino")
    name = selected.stem
    if sketch_name(name) != name:
        raise ValueError("스케치 파일 이름은 영문자로 시작하고 영문·숫자·밑줄을 사용하세요.")
    primary = selected if selected.parent.name == name else selected.parent / name / selected.name
    directory = primary.parent
    for ancestor in [directory, *directory.parents]:
        if _link(ancestor): raise ValueError("링크된 폴더에는 스케치를 저장할 수 없습니다.")
    if primary != selected and primary.exists() and known is None:
        raise ValueError(f"{primary} 파일이 이미 있습니다. 해당 파일을 직접 선택하거나 다른 이름을 사용하세요.")
    known = known or {}
    targets = {}; folded = set()
    for relative, text in payload["files"].items():
        if relative == payload["entrypoint"]: relative = primary.name
        path = directory / relative
        if "\\" in relative or not path.resolve().is_relative_to(directory.resolve()) or relative.casefold() in folded:
            raise ValueError("스케치 파일 이름이나 경로가 겹칩니다.")
        folded.add(relative.casefold())
        for item in [path, *path.parents]:
            if _link(item): raise ValueError("링크된 파일에는 스케치를 저장할 수 없습니다.")
            if item == directory: break
        content = text.encode("utf-8")
        if path.exists():
            old = path.read_bytes()
            if relative in known and hashlib.sha256(old).hexdigest() != known[relative]:
                raise ValueError(f"{relative} 파일이 다른 프로그램에서 변경됐습니다. 다시 열거나 다른 이름으로 저장하세요.")
            if relative not in known and path != selected and old != content:
                raise ValueError(f"기존 {relative} 파일을 보호했습니다. 빈 폴더나 다른 이름으로 저장하세요.")
        targets[path] = content
    staged = {}; previous = {}; replaced = []
    try:
        for path, content in targets.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            previous[path] = path.read_bytes() if path.exists() else None
            temporary = path.with_name("." + path.name + "." + secrets.token_hex(6) + ".tmp")
            staged[path] = temporary
            with temporary.open("xb") as stream:
                stream.write(content); stream.flush(); os.fsync(stream.fileno())
        for path in sorted(staged, key=lambda p: p == primary):
            staged[path].replace(path); replaced.append(path)
    except Exception:
        for path in reversed(replaced):
            if previous[path] is None: path.unlink(missing_ok=True)
            else: path.write_bytes(previous[path])
        raise
    finally:
        for temporary in staged.values(): temporary.unlink(missing_ok=True)
    return primary, {path.relative_to(directory).as_posix(): hashlib.sha256(data).hexdigest() for path, data in targets.items()}
