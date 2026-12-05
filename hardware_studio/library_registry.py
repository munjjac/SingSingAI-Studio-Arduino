"""Arduino Library Manager index, dependency resolution and project snapshots."""
import copy
import gzip
import json
import re
import threading
from .embedded_packages import EmbeddedPackages, LIBRARY_INDEX, fetch


def version_key(value):
    main, _, suffix = value.partition("-")
    numbers = tuple(int(p) if p.isdigit() else 0 for p in main.split("."))
    return (*((numbers + (0, 0, 0))[:3]), not bool(suffix), suffix)


def satisfies(version, expression):
    expression = (expression or "").strip()
    if not expression or expression == "*": return True
    # Parenthesized ranges and && / || use Arduino's documented grammar.
    depth = 0
    for operator in ("||", "&&"):
        pieces, start = [], 0
        for i, char in enumerate(expression):
            if char == "(": depth += 1
            elif char == ")": depth -= 1
            if depth == 0 and expression[i:i+2] == operator:
                pieces.append(expression[start:i]); start = i + 2
        if pieces:
            pieces.append(expression[start:])
            results = [satisfies(version, part) for part in pieces]
            return any(results) if operator == "||" else all(results)
    if expression.startswith("(") and expression.endswith(")"): return satisfies(version, expression[1:-1])
    match = re.fullmatch(r"(>=|<=|!=|==|=|>|<)?\s*([0-9][\w.+-]*)", expression)
    if not match: raise ValueError("지원하지 않는 라이브러리 버전 조건: " + expression)
    a, b = version_key(version), version_key(match[2])
    return {">=": a >= b, "<=": a <= b, "!=": a != b, "==": a == b, "=": a == b, ">": a > b, "<": a < b}[match[1] or "="]


class LibraryRegistry:
    def __init__(self):
        self.store = EmbeddedPackages()
        self.lock = threading.Lock()
        self._state = {"active": False, "stage": "idle", "log": ""}
        self._records = None

    def records(self, refresh=False):
        with self.lock:
            if self._records is not None and not refresh: return self._records
        path = self.store.root / "indexes/library_index.json.gz"
        if not path.exists() or refresh: fetch(LIBRARY_INDEX, path, limit=24 * 1024**2)
        with gzip.open(path, "rb") as file:
            data = file.read(150 * 1024**2 + 1)
        if len(data) > 150 * 1024**2: raise ValueError("라이브러리 목록이 너무 큽니다.")
        grouped = {}
        for row in json.loads(data)["libraries"]: grouped.setdefault(row["name"], []).append(row)
        for rows in grouped.values(): rows.sort(key=lambda row: version_key(row["version"]), reverse=True)
        with self.lock: self._records = grouped
        return grouped

    def search(self, query, refresh=False):
        if not isinstance(query, str) or not 2 <= len(query.strip()) <= 100: raise ValueError("검색어를 2~100자로 입력하세요.")
        tokens = query.casefold().split()
        rows = [items[0] for name, items in self.records(refresh).items() if all(t in (name + " " + items[0].get("sentence", "")).casefold() for t in tokens)]
        rows.sort(key=lambda r: (r["name"].casefold() != query.casefold(), query.casefold() not in r["name"].casefold(), r["name"].casefold()))
        return [{key: row.get(key, "") for key in ("name", "version", "author", "sentence", "website", "architectures", "license", "dependencies")} | {"versions": [item["version"] for item in self.records()[row["name"]]]} for row in rows[:50]]

    def resolve(self, name, version):
        records = self.records()
        if name not in records or not any(r["version"] == version for r in records[name]): raise ValueError("목록에서 라이브러리와 버전을 선택하세요.")
        # Backtracking retains every incoming constraint, including diamonds.
        def solve(selected, constraints):
            if len(constraints) > 50: raise ValueError("라이브러리 의존성은 최대 50개까지 지원합니다.")
            for key, row in selected.items():
                if not all(satisfies(row["version"], c) for c in constraints[key]): return None
            pending = next((key for key in constraints if key not in selected), None)
            if pending is None: return selected
            for row in records.get(pending, []):
                if not all(satisfies(row["version"], c) for c in constraints[pending]): continue
                updated = {key: list(value) for key, value in constraints.items()}
                for dep in row.get("dependencies", []): updated.setdefault(dep["name"], []).append(dep.get("version", ""))
                result = solve({**selected, pending: row}, updated)
                if result is not None: return result
            return None
        result = solve({}, {name: ["=" + version]})
        if result is None: raise ValueError("서로 맞는 라이브러리 의존성 버전을 찾지 못했습니다.")
        return list(result.values())

    def progress(self):
        with self.lock: return copy.deepcopy(self._state)

    def update(self, **fields):
        with self.lock: self._state.update(fields)

    def install_sync(self, name, version, manager, progress=lambda text: None, *, shared=None):
        selected = self.resolve(name, version); result = []
        for row in selected:
            progress(f"{row['name']} {row['version']} 설치 중")
            # Content-addressed cache; project imports retain license/source files.
            checksum = row["checksum"]
            target = self.store.root / "downloads" / (checksum.split(":")[-1] + ".zip")
            fetch(row["url"], target, checksum=checksum, size=row.get("size"), limit=16 * 1024**2, progress=progress)
            imported = manager.import_zip(target.read_bytes(), row["archiveFileName"])
            result.append(imported.get("library", imported))
        by_name = {row["name"]: item["id"] for row, item in zip(selected, result)}
        for row, item in zip(selected, result):
            dependencies = [by_name[d["name"]] for d in row.get("dependencies", [])]
            item.update(manager.set_dependencies(item["id"], dependencies))
        if shared is not None:
            for item in result: shared.copy_from(manager, item["id"])
        return result

    def install(self, name, version, manager, *, build_lock, model_lock, project_id, shared=None):
        if not model_lock.acquire(blocking=False): raise RuntimeError("코드 생성 작업이 끝난 뒤 설치하세요.")
        if not build_lock.acquire(blocking=False):
            model_lock.release(); raise RuntimeError("컴파일·설치 작업이 끝난 뒤 다시 시도하세요.")
        self.update(active=True, stage="installing", success=None, libraries=[], project_id=project_id, log="라이브러리와 의존성을 확인합니다.")
        def worker():
            try:
                result = self.install_sync(name, version, manager, lambda text: self.update(log=text), shared=shared)
                self.update(stage="complete", success=True, libraries=result, log="설치 완료. 프로젝트에서 사용할 라이브러리를 선택하세요.")
            except Exception as exc: self.update(stage="failed", success=False, log=str(exc))
            finally:
                self.update(active=False); build_lock.release(); model_lock.release()
        try: threading.Thread(target=worker, daemon=True, name="library-install").start()
        except BaseException:
            self.update(active=False); build_lock.release(); model_lock.release(); raise
        return self.progress()
