"""Independent local projects and complete-history duplication."""
from pathlib import Path
import json
import re
import secrets

from . import project_archive
from .idf_codegen import initial_idf_code
from .arduino_project import initial_arduino_code
from .libraries import LibraryManager
from .revisions import RevisionStore, atomic_json
from .workspace import Workspace, WorkspaceError, _link
from .sketch_naming import next_sketch_name


def project_name(value):
    if not isinstance(value,str) or not value.strip() or len(value.strip())>80 or any(ord(c)<32 for c in value):
        raise WorkspaceError(422,"프로젝트 이름을 1~80자로 입력하세요.")
    return value.strip()


def profile_id(s):
    return "default" if s.DATA.resolve()==s.DATA_HOME.resolve() else s.DATA.name


def path_for(home, profile):
    home=Path(home).resolve()
    if profile=="default": return home
    if not isinstance(profile,str) or not re.fullmatch(r"opened-[a-f0-9]{24}",profile):
        raise WorkspaceError(422,"프로젝트를 목록에서 선택하세요.")
    parent=home/"projects";path=parent/profile
    if (_link(parent) or _link(path) or not path.resolve().is_relative_to(home)
        or not (path/"project.json").is_file() or not (path/".project-ready.json").is_file()):
        raise WorkspaceError(404,"프로젝트를 찾을 수 없습니다.")
    return path


def listing(s):
    candidates=[s.DATA_HOME]
    parent=s.DATA_HOME/"projects"
    if parent.exists() and not _link(parent):
        candidates += [p for p in parent.iterdir() if re.fullmatch(r"opened-[a-f0-9]{24}",p.name) and not _link(p)
                       and ((p/".project-ready.json").is_file() or p.resolve()==s.DATA.resolve())]
    rows=[]
    for path in candidates:
        file=path/"project.json"
        if not file.is_file() or _link(file): continue
        try:
            project=json.loads(file.read_text(encoding="utf-8"))
            rows.append({"profile":"default" if path==s.DATA_HOME else path.name,
                         "name":project.get("name") or "이름 없는 프로젝트", "modified":file.stat().st_mtime,
                         "framework":project.get("framework", "arduino"),
                         "current":path.resolve()==s.DATA.resolve()})
        except (ValueError,OSError): continue
    return sorted(rows,key=lambda row:row["modified"],reverse=True)


def create(s, body, *, clone=False):
    with s.revision_mutation():
        current=s.read_project();s.ensure_revision_history();s.check_revision_guard(body,current)
        untitled = not clone and body.get("name") is None
        name = next_sketch_name(s.DATA_HOME) if untitled else project_name(body.get("name"))
        if not s.PROJECT_PATH.exists(): s.save_project(current)
        if clone:
            destination=project_archive.import_project(project_archive.export_project(s),s.DATA_HOME)
            project=json.loads((destination/"project.json").read_text(encoding="utf-8"))
            project.update(id=secrets.token_hex(12),name=name,untitled=False)
            atomic_json(destination/"project.json",project)
        else:
            language=body.get("comment_language","ko")
            try: code=initial_arduino_code(language)
            except ValueError as exc: raise WorkspaceError(422,str(exc)) from exc
            parent=s.DATA_HOME/"projects"
            if _link(parent): raise WorkspaceError(422,"프로젝트 저장 위치에 링크가 있습니다.")
            destination=parent/("opened-"+secrets.token_hex(12));destination.mkdir(parents=True)
            project=s.default_project();project.update(id=secrets.token_hex(12),name=name,untitled=untitled,prompt="",code=code,model=current["model"])
            if current.get("framework", "arduino") == "arduino": project["board"] = current["board"]
            workspace=Workspace(destination/"workspace",LibraryManager(destination/"libraries"));workspace.initialize(project)
            atomic_json(destination/"project.json",project)
            atomic_json(destination/"project-settings.json",{"comment_language":language,"show_changes":False})
            revisions=RevisionStore(destination/"revisions")
            initial=revisions.create(revisions.capture(workspace,project),kind="checkpoint",label="새 프로젝트 시작")
            revisions.activate(initial["id"])
        project_archive.activate_project(s,destination)
        return {"opened":True,"created":not clone,"duplicated":clone,"profile":profile_id(s),"project":s.project_view(s.read_project())}


def switch(s, body):
    with s.revision_mutation():
        current=s.read_project();s.check_revision_guard(body,current)
        destination=path_for(s.DATA_HOME,body.get("profile"))
        project_archive.activate_project(s,destination)
        return {"opened":True,"profile":profile_id(s),"project":s.project_view(s.read_project())}
