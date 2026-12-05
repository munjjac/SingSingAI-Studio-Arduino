"""Resumable curated downloads. A model becomes visible only after SHA256 verification."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import threading
import time
import urllib.error
import urllib.request

from .model_catalog import MODELS, download_url, model_directory, model_installed, model_path

ACTIVE = {"starting", "downloading", "verifying", "cancelling"}


class DownloadError(ValueError):
    pass


class Cancelled(Exception):
    pass


class HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise DownloadError("안전한 다운로드 주소를 확인하지 못했습니다.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@contextmanager
def file_lock(path):
    # OS locks release on process exit, including crashes. The small lock file stays.
    with path.open("a+b") as handle:
        handle.seek(0, 2)
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise DownloadError("다른 앱 창에서 모델을 다운로드하고 있습니다. 완료 후 다시 시도하세요.") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


class ModelDownloads:
    def __init__(self, root, *, opener=None):
        self.root = Path(root)
        self.lock = threading.RLock()
        self.jobs = {}
        self.thread = None
        self.cancel_event = threading.Event()
        self.opener = opener or urllib.request.build_opener(HTTPSRedirect())

    def _model(self, model_id):
        if model_id not in MODELS:
            raise DownloadError("목록에 등록된 모델만 다운로드할 수 있습니다.")
        return MODELS[model_id]

    def partial_path(self, model_id):
        model = self._model(model_id)
        return model_directory(self.root) / (model["filename"] + "." + model["revision"][:12] + ".part")

    def _size(self, path):
        try:
            return path.stat().st_size
        except FileNotFoundError:
            return 0

    def status(self, model_id):
        model = self._model(model_id)
        with self.lock:
            job = dict(self.jobs.get(model_id, {}))
        installed = model_installed(self.root, model_id)
        partial = self._size(self.partial_path(model_id))
        if job.get("state") not in ACTIVE:
            if installed:
                job = {"state": "installed", "downloaded_bytes": model["bytes"]}
            elif not job or job.get("state") == "installed":
                job = {"state": "paused" if partial else "missing", "downloaded_bytes": partial}
            else:
                job["downloaded_bytes"] = partial
        return {"state": "missing", "downloaded_bytes": 0, "speed_bps": 0, "error": "",
                **job, "total_bytes": model["bytes"], "installed": installed, "resumable": bool(partial)}

    def start(self, model_id):
        self._model(model_id)
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise DownloadError("다른 다운로드가 진행 중입니다. 완료하거나 일시정지한 뒤 시작하세요.")
            if model_installed(self.root, model_id):
                return self.status(model_id)
            self.cancel_event = threading.Event()
            self.jobs[model_id] = {"state": "starting", "downloaded_bytes": 0}
            self.thread = threading.Thread(target=self._run, args=(model_id,), daemon=True,
                                           name="model-download")
            self.thread.start()
            return self.status(model_id)

    def cancel(self, model_id):
        self._model(model_id)
        with self.lock:
            if self.jobs.get(model_id, {}).get("state") in ACTIVE:
                self.cancel_event.set()
                self.jobs[model_id]["state"] = "cancelling"
        return self.status(model_id)

    def close(self):
        self.cancel_event.set()
        if self.thread:
            self.thread.join(timeout=2)

    def _check_cancel(self):
        if self.cancel_event.is_set():
            raise Cancelled()

    def _update(self, model_id, **values):
        with self.lock:
            self.jobs[model_id].update(values)

    def _verify(self, model_id, path):
        self._update(model_id, state="verifying", speed_bps=0, verified_bytes=0)
        digest = hashlib.sha256()
        count = 0
        with path.open("rb") as source:
            while chunk := source.read(4 * 1024 * 1024):
                self._check_cancel()
                digest.update(chunk)
                count += len(chunk)
                self._update(model_id, verified_bytes=count)
        return count == MODELS[model_id]["bytes"] and digest.hexdigest() == MODELS[model_id]["sha256"]

    def _transfer(self, model_id, part):
        model = MODELS[model_id]
        total = model["bytes"]
        offset = self._size(part)
        if offset > total:
            part.unlink()  # Only our revision-specific partial, never the installed model.
            offset = 0
        if offset == total:
            return
        required = total - offset + 32 * 1024 * 1024
        if shutil.disk_usage(part.parent).free < required:
            raise DownloadError(f"저장 공간이 부족합니다. 최소 {required / 1024**3:.2f} GiB를 확보한 뒤 이어받으세요.")
        headers = {"User-Agent": "HardwareStudio/0.3", "Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        self._update(model_id, state="downloading", downloaded_bytes=offset)
        request = urllib.request.Request(download_url(model), headers=headers)
        with self.opener.open(request, timeout=20) as response:
            self._check_cancel()
            if response.status == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if not match or tuple(map(int, match.groups())) != (offset, total - 1, total):
                    raise DownloadError("이어받기 응답이 올바르지 않습니다. 다시 시도하세요.")
            elif response.status == 200:
                offset = 0  # A server ignoring Range must replace, never append.
                if shutil.disk_usage(part.parent).free + self._size(part) < total + 32 * 1024 * 1024:
                    raise DownloadError("처음부터 다시 받기 위한 저장 공간이 부족합니다.")
            else:
                raise DownloadError("다운로드 서버 응답을 확인하지 못했습니다.")
            length = response.headers.get("Content-Length")
            if length is not None and int(length) != total - offset:
                raise DownloadError("모델 파일 크기가 등록된 버전과 다릅니다.")
            start, received = time.monotonic(), offset
            with part.open("ab" if offset else "wb") as output:
                while True:
                    self._check_cancel()
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    self._check_cancel()
                    if received + len(chunk) > total:
                        raise DownloadError("등록된 모델 크기를 초과한 응답입니다.")
                    output.write(chunk)
                    received += len(chunk)
                    self._update(model_id, downloaded_bytes=received,
                                 speed_bps=(received - offset) / max(time.monotonic() - start, .01))
                output.flush()
                os.fsync(output.fileno())
            if received != total:
                raise DownloadError("연결이 끊겨 다운로드가 완료되지 않았습니다. 이어받기를 눌러주세요.")

    def _run(self, model_id):
        try:
            directory = model_directory(self.root)
            directory.mkdir(parents=True, exist_ok=True)
            with file_lock(directory / ".hardware-studio-download.lock"):
                self._check_cancel()
                if not model_installed(self.root, model_id):
                    part = self.partial_path(model_id)
                    self._transfer(model_id, part)
                    if not self._verify(model_id, part):
                        part.unlink(missing_ok=True)
                        raise DownloadError("파일 검증에 실패했습니다. 손상된 다운로드를 지웠습니다. 다시 다운로드하세요.")
                    self._check_cancel()
                    os.replace(part, model_path(self.root, model_id))
                self._update(model_id, state="installed", downloaded_bytes=MODELS[model_id]["bytes"],
                             speed_bps=0, error="")
        except Cancelled:
            self._update(model_id, state="paused", speed_bps=0, error="")
        except Exception as exc:
            # Do not expose signed CDN redirect URLs in user-visible errors.
            if isinstance(exc, DownloadError):
                message = str(exc)
            elif isinstance(exc, urllib.error.HTTPError):
                message = f"Hugging Face 다운로드 오류({exc.code}). 인터넷 연결을 확인한 뒤 다시 시도하세요."
            elif isinstance(exc, PermissionError):
                message = "모델 폴더에 저장할 수 없습니다. 폴더 권한과 사용 중인 파일을 확인하세요."
            elif isinstance(exc, OSError) and exc.errno == 28:
                message = "저장 공간이 부족합니다. 공간을 확보한 뒤 이어받으세요."
            else:
                message = "다운로드를 완료하지 못했습니다. 인터넷 연결과 저장 공간을 확인한 뒤 다시 시도하세요."
            self._update(model_id, state="error", speed_bps=0, error=message)
