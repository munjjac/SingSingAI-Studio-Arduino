"""Native save/open dialogs for the local project document, no executable build."""
from pathlib import Path
import os
import secrets
import urllib.request
import urllib.error
import urllib.parse
import json
import re


class ProjectFiles:
    def __init__(self, base_url, state_path=None):
        self._base_url = base_url.rstrip("/")
        self._window = None
        self._destination = None
        self._destination_profile = None
        self._state_path = Path(state_path) if state_path else None
        self._sketch_records = {}
        if self._state_path and self._state_path.is_file():
            try:
                saved = json.loads(self._state_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict): self._sketch_records = saved
            except (OSError, ValueError): pass

    def _remember_sketch(self, info, path, hashes):
        self._sketch_records[info.get("document_key", info["profile"])] = {"path": str(path), "hashes": hashes}
        if self._state_path:
            from .revisions import atomic_json
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self._state_path, self._sketch_records)

    def _json_request(self, path, body):
        request = urllib.request.Request(self._base_url + path, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=60) as response: return json.load(response)

    def save_sketch_file(self, save_as=False):
        import webview
        from .sketch_files import save_sketch_file, sketch_name
        try:
            info = self._document_info()
            record = self._sketch_records.get(info.get("document_key", info["profile"])) if not save_as else None
            chosen = record.get("path") if isinstance(record, dict) else None
            if not chosen:
                name = sketch_name(info.get("name"))
                chosen = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name + ".ino", file_types=("Arduino sketch (*.ino)",))
                if not chosen: return {"cancelled": True}
                chosen = chosen[0] if isinstance(chosen, (tuple, list)) else chosen
            payload = json.loads(self._request("/api/project/sketch?profile=" + urllib.parse.quote(info["profile"], safe="")))
            path, hashes = save_sketch_file(chosen, payload, record.get("hashes") if record else None)
            self._remember_sketch(info, path, hashes)
            project = self._json_request("/api/project/name", {"profile": info["profile"], "name": path.stem, "saved_workspace_revision": payload.get("workspace_revision")})
            return {"saved": True, "path": str(path), "project": project}
        except Exception as exc:
            return {"error": str(exc)}

    def _request(self, path, data=None):
        request = urllib.request.Request(self._base_url + path, data=data,
                                         headers={"Content-Type": "application/octet-stream"} if data is not None else {})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            try:
                message = json.loads(exc.read()).get("detail", str(exc))
            except Exception:
                message = str(exc)
            raise ValueError(message) from exc

    def reset_project_file(self):
        self._destination = None
        self._destination_profile = None
        return {"reset": True}

    def open_model_source(self, model_id):
        """Open only a curated model's official revision in the system browser."""
        from .model_catalog import MODELS
        import webbrowser
        if not isinstance(model_id, str) or model_id not in MODELS:
            return {"error": "등록된 모델의 원본만 열 수 있습니다."}
        model = MODELS[model_id]
        url = f"https://huggingface.co/{model['repo']}/tree/{model['revision']}"
        try:
            if not webbrowser.open(url):
                return {"error": "기본 브라우저를 열지 못했습니다."}
            return {"opened": True}
        except OSError:
            return {"error": "기본 브라우저를 열지 못했습니다."}

    def _document_info(self):
        return json.loads(self._request("/api/project/document"))

    def open_library_folder(self, location="shared"):
        try:
            if location not in ("shared", "project"): raise ValueError("라이브러리 저장 위치를 선택하세요.")
            storage = json.loads(self._request("/api/libraries/storage"))
            path = Path(storage[location]).resolve()
            if not path.is_dir(): raise ValueError("라이브러리 폴더를 찾을 수 없습니다.")
            os.startfile(str(path))
            return {"opened": True, "path": str(path)}
        except Exception as exc: return {"error": str(exc)}

    def export_sketch_folder(self):
        import webview
        from .sketch_files import write_sketch
        try:
            info = self._document_info()
            chosen = self._window.create_file_dialog(webview.FileDialog.FOLDER)
            if not chosen: return {"cancelled": True}
            payload = json.loads(self._request("/api/project/sketch?profile=" + urllib.parse.quote(info["profile"], safe="")))
            path = write_sketch(chosen[0] if isinstance(chosen, (list, tuple)) else chosen, payload)
            return {"saved": True, "path": str(path), "files": len(payload["files"])}
        except Exception as exc:
            return {"error": str(exc)}

    def open_sketch_file(self, expected_workspace_revision):
        import webview
        from .workspace import MAX_FILES, MAX_TOTAL_BYTES, MAX_FILE_BYTES, _link
        try:
            chosen = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False, file_types=("Arduino sketch (*.ino)",))
            if not chosen: return {"cancelled": True}
            primary = Path(chosen[0] if isinstance(chosen, (list, tuple)) else chosen)
            if primary.suffix.lower() != ".ino" or _link(primary) or _link(primary.parent): raise ValueError("일반 .ino 파일을 선택하세요.")
            paths = list(primary.parent.glob("*"))
            source = primary.parent / "src"
            if source.exists():
                if _link(source): raise ValueError("링크된 소스 폴더는 열 수 없습니다.")
                paths.extend(source.rglob("*"))
            files = {}; total = 0
            for path in paths:
                if _link(path): raise ValueError("링크가 포함된 스케치는 열 수 없습니다.")
                if not path.is_file() or path.suffix.lower() not in {".ino", ".h", ".hpp", ".c", ".cpp", ".txt", ".md"}: continue
                total += path.stat().st_size
                if len(files) >= MAX_FILES or path.stat().st_size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES: raise ValueError("스케치는 파일별 256KB, 최대 64개, 합계 2MB입니다.")
                files[path.relative_to(primary.parent).as_posix()] = path.read_text(encoding="utf-8-sig")
            data = json.dumps({"name": primary.stem, "entrypoint": primary.name, "files": files, "expected_workspace_revision": expected_workspace_revision}).encode("utf-8")
            request = urllib.request.Request(self._base_url + "/api/project/sketch/open", data=data, headers={"Content-Type":"application/json"})
            with urllib.request.urlopen(request, timeout=60) as response: result = json.load(response)
            self.reset_project_file()
            import hashlib
            if primary.parent.name == primary.stem:
                self._remember_sketch(self._document_info(), primary, {name: hashlib.sha256((primary.parent/name).read_bytes()).hexdigest() for name in files})
            return result
        except Exception as exc:
            return {"error": str(exc)}

    def save_project_file(self, save_as=False):
        import webview
        try:
            info=self._document_info()
            destination = self._destination if not save_as and self._destination_profile==info["profile"] else None
            if destination is None:
                filename=re.sub(r'[\\/:*?"<>|\x00-\x1f]',"_",info.get("name") or "SingSingAI Studio").strip(". ") or "SingSingAI Studio"
                chosen = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=filename+".hwstudio",
                                                       file_types=("SingSingAI Studio project (*.hwstudio)",))
                if not chosen:
                    return {"cancelled": True}
                destination = Path(chosen[0] if isinstance(chosen, (list, tuple)) else chosen)
                if destination.suffix.lower() != ".hwstudio":
                    destination = destination.with_name(destination.name + ".hwstudio")
            content = self._request("/api/project/archive?profile="+urllib.parse.quote(info["profile"],safe=""))
            temporary = destination.with_name("." + destination.name + "." + secrets.token_hex(6) + ".tmp")
            try:
                with temporary.open("xb") as output:
                    output.write(content)
                    output.flush()
                    os.fsync(output.fileno())
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)
            self._destination = destination
            self._destination_profile = info["profile"]
            return {"saved": True, "path": str(destination), "bytes": len(content)}
        except Exception as exc:
            return {"error": str(exc)}

    def open_project_file(self):
        import webview
        try:
            chosen = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False,
                                                   file_types=("SingSingAI Studio project (*.hwstudio)",))
            if not chosen:
                return {"cancelled": True}
            source = Path(chosen[0] if isinstance(chosen, (list, tuple)) else chosen)
            if source.stat().st_size > 128 * 1024 * 1024:
                raise ValueError("프로젝트 파일은 128MB 이하만 열 수 있습니다.")
            result = json.loads(self._request("/api/project/open", source.read_bytes()))
            if result.get("opened"):
                self._destination = source
                self._destination_profile = result.get("profile") or self._document_info()["profile"]
            return result
        except Exception as exc:
            return {"error": str(exc)}
