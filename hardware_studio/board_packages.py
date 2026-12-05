"""Explicit installation of reviewed Arduino board support packages."""
import copy
import threading
import time
from .embedded_packages import EmbeddedPackages, read_json, atomic_json

PACKAGES = (
    {"id": "arduino:avr", "name": "Arduino AVR Boards", "vendor": "Arduino", "version": "1.8.8", "kind": "기본",
     "description": "Uno R3 · Nano · Mega 2560 · Leonardo · Micro", "index_url": "", "dependencies": []},
    {"id": "SparkFun:avr", "name": "SparkFun AVR Boards", "vendor": "SparkFun", "version": "1.1.13", "kind": "기본 호환 보드",
     "description": "Pro Micro · 5V / 16MHz · 3.3V / 8MHz", "dependencies": ["arduino:avr"],
     "index_url": "https://raw.githubusercontent.com/sparkfun/Arduino_Boards/main/IDE_Board_Manager/package_sparkfun_index.json"},
    {"id": "esp32:esp32", "name": "ESP32 by Espressif Systems", "vendor": "Espressif", "version": "3.3.12", "kind": "확장",
     "description": "현재 검증 프로필: ESP32 4MB · ESP32-S3 N8 8MB", "dependencies": [],
     "index_url": "https://espressif.github.io/arduino-esp32/package_esp32_index.json"},
)


class BoardPackages:
    def __init__(self, builder):
        self.builder = builder
        self.store = EmbeddedPackages()
        self._extra = read_json(self.store.root / "extra-catalog.json", [])
        self.lock = threading.Lock()
        self._state = {"active": False, "stage": "idle", "package": None, "log": ""}
        self._cache = None
        self._cached_at = 0

    def progress(self):
        with self.lock: return copy.deepcopy(self._state)

    def _update(self, **values):
        with self.lock: self._state.update(values)

    def catalog(self, *, refresh=False):
        with self.lock:
            if self._cache is not None and (self._state["active"] or (not refresh and time.monotonic() - self._cached_at < 20)):
                return copy.deepcopy(self._cache)
        installed = {key: info["version"] for key, info in self.store.installed().items()}
        rows = [{**p, "versions": p.get("versions", [p["version"]]), "installed_version": installed.get(p["id"]),
                 "ready": bool(installed.get(p["id"])) and all(installed.get(d) for d in p["dependencies"])} for p in [*PACKAGES, *self._extra]]
        with self.lock:
            self._cache, self._cached_at = rows, time.monotonic()
        return copy.deepcopy(rows)

    def refresh_indexes(self, url=None):
        from .library_registry import version_key
        if url: self.store.register(url)
        catalog = self.store.available(refresh=not bool(url))
        grouped = {}
        for vendor, package in catalog.items():
            for platform in package.get("platforms", []):
                key = vendor + ":" + platform["architecture"]
                grouped.setdefault(key, []).append(platform)
        self._extra = []
        for key, platforms in grouped.items():
            if key in {p["id"] for p in PACKAGES}: continue
            platforms.sort(key=lambda p: version_key(p["version"]), reverse=True)
            spec = platforms[0]
            self._extra.append({"id": key, "name": spec["name"], "vendor": key.split(":")[0], "version": spec["version"],
                "versions": [p["version"] for p in platforms], "kind": "확장", "description": " · ".join(b["name"] for b in spec.get("boards", [])[:4]), "dependencies": []})
        atomic_json(self.store.root / "extra-catalog.json", self._extra)
        with self.lock: self._cache = None
        return self.catalog(refresh=True)

    def install(self, package_id, *, build_lock, model_lock, invalidate=lambda: None, version=None):
        package = next((p for p in [*PACKAGES, *self._extra] if p["id"] == package_id), None)
        if package is None: raise ValueError("등록된 보드 패키지를 선택하세요.")
        if not model_lock.acquire(blocking=False): raise RuntimeError("코드 생성 작업이 끝난 뒤 설치하세요.")
        if not build_lock.acquire(blocking=False):
            model_lock.release()
            raise RuntimeError("컴파일·업로드·설치 작업이 끝난 뒤 다시 시도하세요.")
        self._update(active=True, stage="index", package=package_id, log="공식 보드 목록을 확인하고 있습니다.", success=None)
        def worker():
            logs = []
            try:
                with self.builder._serialized():
                    for dep in [*package["dependencies"], package_id]:
                        spec = next(p for p in [*PACKAGES, *self._extra] if p["id"] == dep)
                        requested = version if dep == package_id and version else spec["version"]
                        def progress(message):
                            logs.append(message)
                            self._update(stage="installing", log="\n".join(logs)[-10000:])
                        self.store.install(dep, requested, progress)
                self._update(stage="verifying", log="설치된 버전을 확인하고 있습니다.")
                # End the active-cache short circuit before verifying on disk.
                with self.lock: self._cache = None
                rows = self.catalog(refresh=True)
                if not next(p for p in rows if p["id"] == package_id)["ready"]: raise RuntimeError("설치 버전을 확인하지 못했습니다.")
                self._update(stage="complete", success=True, log="설치 완료\n" + "\n".join(logs)[-10000:])
            except Exception as exc:
                self._update(stage="failed", success=False, log=str(exc) + "\n" + "\n".join(logs)[-10000:])
            finally:
                invalidate()
                self._update(active=False)
                build_lock.release()
                model_lock.release()
        try:
            threading.Thread(target=worker, name="board-package-install", daemon=True).start()
        except BaseException:
            self._update(active=False, stage="failed")
            build_lock.release(); model_lock.release()
            raise
        return self.progress()
