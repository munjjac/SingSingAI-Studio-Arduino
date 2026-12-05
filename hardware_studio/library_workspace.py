"""Shared installed libraries, project snapshots, and safe example sketches."""
from pathlib import Path
import re
from .libraries import _source_files, _safe_relative, _is_link
from .library_registry import satisfies, version_key
from .workspace import WorkspaceError, MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES


def inventory(s):
    result = {}
    for manager in (s.LIBRARY_STORE, s.LIBRARIES):
        for item in manager.list_libraries(): result[item["id"]] = (manager, item)
    return result


def selected_libraries(s, ids):
    if not isinstance(ids, list) or len(ids) > 50 or any(not isinstance(i, str) for i in ids):
        raise WorkspaceError(422, "라이브러리는 최대 50개까지 선택하세요.")
    available = inventory(s)
    pending, selected = list(ids), {}
    while pending:
        library_id = pending.pop(0)
        if library_id in selected: continue
        if library_id not in available: raise WorkspaceError(422, "필요한 라이브러리를 먼저 설치하세요: " + library_id)
        manager, item = available[library_id]
        if item.get("framework", "arduino") != "arduino": raise WorkspaceError(422, "Arduino 라이브러리를 선택하세요.")
        if len(selected) >= 50: raise WorkspaceError(422, "라이브러리 의존성은 최대 50개입니다.")
        if any(old[1]["name"] == item["name"] for old in selected.values()):
            raise WorkspaceError(422, item["name"] + "의 서로 다른 버전을 동시에 사용할 수 없습니다.")
        selected[library_id] = (manager, item)
        if "dependency_ids" in item:
            pending.extend(item["dependency_ids"])
        else:
            for dependency in item.get("depends", []):
                match = re.fullmatch(r"(.+?)(?:\s*\((.*)\))?", dependency.strip())
                name, constraint = match.groups()
                candidates = [(key, value) for key, value in available.items()
                              if value[1]["name"] == name.strip() and satisfies(value[1]["version"], constraint)]
                candidates.sort(key=lambda v: (v[0] in ids, v[1][0] is s.LIBRARIES, version_key(v[1][1]["version"])), reverse=True)
                if not candidates: raise WorkspaceError(422, f"{item['name']}에 필요한 {dependency} 라이브러리를 설치하세요.")
                pending.append(candidates[0][0])
    return selected


def snapshot(s, destination, ids):
    selected = selected_libraries(s, ids)
    existing = {row["id"] for row in destination.list_libraries()}
    for library_id, (source, _) in selected.items():
        if library_id not in existing: destination.copy_from(source, library_id)
    return list(selected)


def dht11_libraries(s, ids):
    name = "DHT sensor library"
    available = inventory(s)
    installed = [item for _, item in available.values() if item["name"] == name]
    installed.sort(key=lambda item: (item["id"] in ids, version_key(item["version"])), reverse=True)
    try:
        sensor = installed[0] if installed else None
        # A manually imported ZIP or interrupted installation may lack its dependency.
        if sensor is None or (sensor.get("depends") and
                               not any(item["name"] == "Adafruit Unified Sensor" for _, item in available.values())):
            versions = s.LIBRARY_REGISTRY.records().get(name)
            if not versions:
                raise ValueError(f"Arduino 라이브러리 목록에서 {name}를 찾을 수 없습니다.")
            version = sensor["version"] if sensor else versions[0]["version"]
            packages = s.LIBRARY_REGISTRY.install_sync(name, version, s.LIBRARY_STORE)
            if sensor is None:
                sensor = next(item for item in packages if item["name"] == name)
        return snapshot(s, s.LIBRARIES, list(dict.fromkeys([*ids, sensor["id"]])))
    except (ValueError, OSError, RuntimeError) as exc:
        raise ValueError(f"DHT11 라이브러리를 준비할 수 없습니다. 라이브러리 관리자에서 {name}와 Adafruit Unified Sensor의 설치 상태를 확인해 주세요. {exc}") from exc


def generation_library_context(manager, prompt, ids, contract, *, max_chars):
    if any(pin["call"] == "DHT" for pin in contract["pins"]):
        # dht11_guidance already supplies the precise API. Raw excerpts from
        # these two packages also advertise unrelated headers and can fill 4K.
        covered = {item["id"] for item in manager.list_libraries()
                   if item["name"] in ("DHT sensor library", "Adafruit Unified Sensor")}
        ids = [library_id for library_id in ids if library_id not in covered]
    return manager.context_for(prompt, ids, max_chars=max_chars)


def examples(manager, library_id):
    root = Path(manager.library_paths([library_id])[0])
    files = _source_files(root, managed=True)
    result = []
    for relative, _ in files:
        if len(relative.parts) >= 3 and relative.parts[0] == "examples" and relative.suffix.lower() == ".ino" and relative.stem == relative.parent.name:
            result.append({"path": relative.as_posix(), "name": relative.parent.relative_to("examples").as_posix()})
    return result


def read_example(manager, library_id, value):
    if not isinstance(value, str): raise ValueError("열 예제를 선택하세요.")
    relative = _safe_relative(value)
    if value not in {item["path"] for item in examples(manager, library_id)}:
        raise ValueError("설치된 라이브러리의 예제를 선택하세요.")
    root = Path(manager.library_paths([library_id])[0])
    folder = root / relative.parent
    files, total = {}, 0
    for path, actual in _source_files(folder):
        if len(path.parts) > 1 and path.parts[0] != "src": continue
        if path.suffix.lower() not in {".ino", ".h", ".hpp", ".c", ".cpp", ".txt", ".md"}: continue
        data = actual.read_bytes(); total += len(data)
        if len(files) >= MAX_FILES or len(data) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError("예제 스케치의 파일 수 또는 크기 한도를 초과했습니다.")
        files[path.as_posix()] = data.decode("utf-8-sig")
    return {"name": relative.stem, "entrypoint": relative.name, "files": files}
