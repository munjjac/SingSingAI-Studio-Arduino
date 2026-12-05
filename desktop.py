"""Windows desktop entry point for the project-local SingSingAI Studio IDE.

The executable launches the bundled Python backend, with a development .venv
fallback. Existing verified servers are borrowed, never owned.
"""
from __future__ import annotations

import argparse
import atexit
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


APP_ID = "hardware-studio"
TITLE = "SingSingAI Studio"
LEGACY_TITLE = "Hardware Studio"
DEFAULT_PORT = 8765
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
REQUIRED_ROUTES = {"/api/project", "/api/generate", "/api/compile", "/api/board", "/api/libraries"}


class DesktopError(RuntimeError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def runtime_python(root: Path) -> Path:
    """Prefer the self-contained distribution over a developer environment."""
    for relative in (".runtime/python/python.exe", ".venv/Scripts/python.exe"):
        candidate = root / relative
        if candidate.is_file():
            return candidate
    raise DesktopError("앱의 동봉 Python 실행기를 찾지 못했습니다. 설치 폴더 전체를 복원하거나 개발 환경의 setup.ps1을 실행하세요.")


def backend_environment() -> dict[str, str]:
    """Do not inherit another Python installation's module/home configuration."""
    env = os.environ.copy()
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONUTF8"] = "1"
    return env


def user_app_root() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "HardwareStudio"


def desktop_runtime_root(root: Path) -> Path:
    return user_app_root() / "desktop" if (root / "package.json").is_file() else root / ".runtime" / "desktop"


def default_data_root(root: Path) -> Path | None:
    explicit = os.environ.get("HARDWARE_STUDIO_DATA_ROOT")
    if explicit:
        return Path(explicit).resolve()
    return user_app_root() / "projects" / "default" if (root / "package.json").is_file() else None


def project_root(explicit: str | Path | None = None) -> Path:
    if explicit:
        candidates = [Path(explicit).expanduser().resolve()]
    else:
        origin = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
        candidates = [origin, origin.parent, origin.parent.parent]
    for candidate in candidates:
        if ((candidate / "hardware_studio" / "server.py").is_file()
                and (candidate / "web" / "index.html").is_file()
                and any((candidate / relative).is_file() for relative in
                        (".runtime/python/python.exe", ".venv/Scripts/python.exe"))):
            return candidate
    raise DesktopError("앱 폴더를 찾지 못했습니다. HardwareStudio.exe와 함께 배포된 .runtime, hardware_studio, web 폴더가 있는지 확인하세요.")


def allowed_url(value: str, port: int) -> bool:
    try:
        parsed = urllib.parse.urlsplit(value)
        return (parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
                and parsed.port == port and parsed.username is None and parsed.password is None)
    except ValueError:
        return False


class WindowsJob:
    """Own exactly the process tree assigned by this launcher."""
    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]
        class IOCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]
        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", IOCounters),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.kernel.SetInformationJobObject.restype = wintypes.BOOL
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise DesktopError("서버 프로세스 소유권을 설정하지 못했습니다.")
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            self.close()
            raise DesktopError("서버 종료 보호 설정에 실패했습니다.")

    def assign(self, process: subprocess.Popen):
        if self.handle and not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise DesktopError("새 서버를 전용 프로세스 그룹에 등록하지 못했습니다.")

    def contains_pid(self, pid: int) -> bool:
        """Account for Windows venv python.exe redirectors spawning the interpreter."""
        if not self.handle:
            return False
        import ctypes
        from ctypes import wintypes
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        self.kernel.IsProcessInJob.restype = wintypes.BOOL
        process_handle = self.kernel.OpenProcess(0x1000, False, pid)
        if not process_handle:
            return False
        try:
            contained = wintypes.BOOL(False)
            return bool(self.kernel.IsProcessInJob(process_handle, self.handle, ctypes.byref(contained)) and contained.value)
        finally:
            self.kernel.CloseHandle(process_handle)

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


@dataclass
class ServerProbe:
    state: str
    identity: dict | None = None
    reason: str = ""


class LocalServer:
    def __init__(self, root: Path, port: int = DEFAULT_PORT, data_root: Path | None = None,
                 model_port: int | None = None):
        if not isinstance(port, int) or not 1024 <= port <= 65535:
            raise DesktopError("포트 번호는 1024~65535여야 합니다.")
        self.root = Path(root).resolve()
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self.data_root = Path(data_root).resolve() if data_root is not None else default_data_root(self.root)
        self.model_port = model_port
        self.process: subprocess.Popen | None = None
        self.job: WindowsJob | None = None
        self.job_assigned = False
        self.log_file = None
        self.owner_token = None
        self.stop_path: Path | None = None
        self.identity: dict | None = None
        self.reused = False
        self.shutdown_result = None
        self._lock = threading.RLock()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def _json(self, route: str, timeout: float = 1.5):
        request = urllib.request.Request(self.url + route, headers={"Accept": "application/json"})
        with self.opener.open(request, timeout=timeout) as response:
            if not allowed_url(response.url, self.port):
                raise DesktopError("로컬 서버가 외부 주소로 이동하려고 했습니다.")
            return json.loads(response.read(2_000_000))

    def probe(self) -> ServerProbe:
        with socket.socket() as connection:
            connection.settimeout(0.5)
            if connection.connect_ex(("127.0.0.1", self.port)) != 0:
                return ServerProbe("absent")
        try:
            # Our owned helper always exposes this stronger per-process identity.
            for route in ("/api/desktop-identity", "/api/identity"):
                try:
                    identity = self._json(route)
                except urllib.error.HTTPError as error:
                    if error.code == 404:
                        continue
                    return ServerProbe("foreign", reason=f"Identity endpoint returned HTTP {error.code}")
                if not isinstance(identity, dict):
                    return ServerProbe("foreign", reason="Identity is not an object")
                application = identity.get("app", identity.get("application"))
                if application != APP_ID:
                    return ServerProbe("foreign", reason="Application identity differs")
                if identity.get("project_root") and Path(identity["project_root"]).resolve() != self.root:
                    return ServerProbe("foreign", reason=f"Another {TITLE} project owns this port")
                return ServerProbe("ready", {**identity, "verification": "explicit_identity"})
            # Compatibility with the already-running pre-desktop MVP. Never
            # infer identity merely from a successful HTTP response.
            schema = self._json("/openapi.json")
            board = self._json("/api/board")
            if (schema.get("info", {}).get("title") in (TITLE, LEGACY_TITLE)
                    and REQUIRED_ROUTES.issubset(schema.get("paths", {}))
                    and board.get("id") == "esp32-s3-devkitc-1-n8-v1.0"):
                return ServerProbe("ready", {"app": APP_ID, "verification": "legacy_schema_and_board",
                                              "version": schema["info"].get("version")})
            return ServerProbe("foreign", reason=f"Application schema does not match {TITLE}")
        except (OSError, ValueError, DesktopError, urllib.error.URLError) as error:
            return ServerProbe("foreign", reason=str(error))

    def ensure(self, timeout: float = 30.0) -> dict:
        with self._lock:
            probe = self.probe()
            if probe.state == "ready":
                self.reused = self.process is None
                self.identity = probe.identity
                return {"url": self.url, "owned": self.process is not None, "reused": self.reused,
                        "identity": self.identity}
            if probe.state != "absent":
                raise DesktopError(f"127.0.0.1:{self.port}에 다른 프로그램 또는 확인되지 않은 서버가 있습니다. 기존 프로그램을 종료하거나 다른 포트를 선택하세요. ({probe.reason})")
            python = runtime_python(self.root)
            entry = self.root / "desktop.py"
            if not python.is_file() or not entry.is_file():
                raise DesktopError("프로젝트 Python 환경 또는 desktop.py가 없습니다. 프로젝트 전체 폴더가 필요합니다.")
            owners = desktop_runtime_root(self.root) / "owners"
            owners.mkdir(parents=True, exist_ok=True)
            self.owner_token = secrets.token_hex(24)
            self.stop_path = owners / f"{self.owner_token}.stop.json"
            logs = desktop_runtime_root(self.root) / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            self.log_file = (logs / f"server-{self.port}-{time.time_ns()}.log").open("ab")
            env = backend_environment()
            if self.data_root:
                env["HARDWARE_STUDIO_DATA_ROOT"] = str(self.data_root.resolve())
            if self.model_port:
                env["HARDWARE_STUDIO_MODEL_PORT"] = str(self.model_port)
            arguments = [str(python), str(entry), "--serve", "--project", str(self.root), "--port", str(self.port),
                         "--owner-token", self.owner_token, "--stop-file", str(self.stop_path)]
            try:
                self.job = WindowsJob()
                self.process = subprocess.Popen(arguments, cwd=str(self.root), env=env,
                    stdin=subprocess.DEVNULL, stdout=self.log_file, stderr=subprocess.STDOUT,
                    creationflags=NO_WINDOW, shell=False)
                self.job.assign(self.process)
                self.job_assigned = True
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if self.process.poll() is not None:
                        raise DesktopError("로컬 서버가 시작 중 종료되었습니다. .runtime/desktop/logs를 확인하세요.")
                    probe = self.probe()
                    if probe.state == "ready":
                        if (probe.identity or {}).get("owner_token") != self.owner_token:
                            raise DesktopError("서버 시작 중 포트 소유자가 변경되었습니다.")
                        self.identity = probe.identity
                        return {"url": self.url, "owned": True, "reused": False,
                                "pid": self.process.pid, "identity": self.identity}
                    time.sleep(0.15)
                raise DesktopError("로컬 서버가 제한 시간 안에 준비되지 않았습니다.")
            except Exception:
                self.close()
                raise

    def close(self) -> dict:
        with self._lock:
            if self.shutdown_result:
                return self.shutdown_result
            if self.process is None:
                self.shutdown_result = {"owned": False, "action": "reused_server_left_running"}
                return self.shutdown_result
            process = self.process
            forced = False
            try:
                if process.poll() is None and self.stop_path:
                    self.stop_path.write_text(json.dumps({"owner_token": self.owner_token}), encoding="utf-8")
                    try:
                        process.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        forced = True
                        if self.job and self.job_assigned:
                            self.job.close()
                        else:
                            if os.name == "nt":
                                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=NO_WINDOW, timeout=5, check=False)
                            else:
                                process.terminate()
                        process.wait(timeout=5)
            finally:
                if self.job:
                    self.job.close()
                if self.log_file:
                    self.log_file.close()
                if self.stop_path and self.stop_path.is_file():
                    self.stop_path.unlink()
            self.shutdown_result = {"owned": True, "pid": process.pid,
                                    "action": "forced_owned_tree" if forced else "graceful_owned_server",
                                    "returncode": process.poll()}
            return self.shutdown_result


def serve_owned(root: Path, port: int, owner_token: str, stop_file: Path):
    if not re_full_token(owner_token):
        raise DesktopError("유효한 서버 소유권 토큰이 필요합니다.")
    expected_parent = (desktop_runtime_root(root) / "owners").resolve()
    stop_file = stop_file.resolve()
    if stop_file.parent != expected_parent or stop_file.name != owner_token + ".stop.json":
        raise DesktopError("서버 종료 파일 경로가 올바르지 않습니다.")
    import importlib
    uvicorn = importlib.import_module("uvicorn")
    app = importlib.import_module("hardware_studio.server").app

    def identity():
        return {"app": APP_ID, "project_root": str(root), "pid": os.getpid(), "owner_token": owner_token}
    app.add_api_route("/api/desktop-identity", identity, methods=["GET"])
    # StaticFiles is mounted at '/' by the application. Put this helper route
    # before that catch-all without changing the shared backend source.
    app.router.routes.insert(0, app.router.routes.pop())
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info",
                                         timeout_graceful_shutdown=8, access_log=False))
    finished = threading.Event()
    def watch_stop():
        while not finished.wait(0.2):
            try:
                if stop_file.exists() and json.loads(stop_file.read_text(encoding="utf-8")).get("owner_token") == owner_token:
                    server.should_exit = True
                    return
            except (OSError, ValueError):
                continue
    threading.Thread(target=watch_stop, daemon=True).start()
    try:
        server.run()
    finally:
        finished.set()


def re_full_token(value):
    return isinstance(value, str) and len(value) == 48 and all(ch in "0123456789abcdef" for ch in value)


def desktop_mutex(root: Path):
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    name = "Local\\HardwareStudioDesktop_" + hashlib.sha256(str(root).casefold().encode()).hexdigest()[:24]
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise DesktopError("앱 실행 상태를 확인하지 못했습니다.")
    already_running = ctypes.get_last_error() == 183
    return kernel, handle, already_running


def focus_existing():
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.FindWindowW.restype = wintypes.HWND
    handle = user.FindWindowW(None, TITLE) or user.FindWindowW(None, LEGACY_TITLE)
    if handle:
        user.ShowWindow(handle, 9)
        user.SetForegroundWindow(handle)


def attach_navigation_guard(window, port: int):
    """Use documented native WebView2 events before any external navigation."""
    native = window.native.webview
    def navigation(sender, event):
        uri = str(event.Uri)
        if uri != "about:blank" and not allowed_url(uri, port):
            event.Cancel = True
            logging.warning("Blocked non-loopback navigation")
    native.NavigationStarting += navigation
    def ready(sender, event=None):
        if event is not None and not event.IsSuccess:
            logging.error("WebView2 initialization failed: %s", event.InitializationException)
            return
        if getattr(window, "_desktop_resource_guard", None) is not None:
            return
        core = sender.CoreWebView2
        if core is None:
            return
        from Microsoft.Web.WebView2.Core import CoreWebView2WebResourceContext
        core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All)
        def resource(sender, event):
            uri = str(event.Request.Uri)
            if not allowed_url(uri, port):
                event.Response = core.Environment.CreateWebResourceResponse(None, 403, "Blocked", "Content-Type: text/plain")
                logging.warning("Blocked non-loopback resource")
        core.WebResourceRequested += resource
        # Retain Python delegates for the lifetime of the native window.
        window._desktop_resource_guard = resource
        logging.info("WebView2 exact-loopback navigation and resource guards initialized on port %d", port)
    native.CoreWebView2InitializationCompleted += ready
    if native.CoreWebView2 is not None:
        ready(native)
    window._desktop_navigation_guards = (navigation, ready)
    logging.info("WebView2 navigation guard attached before window display")


def engine_probe() -> dict:
    import importlib.metadata
    import webview
    from webview.guilib import initialize
    gui = initialize("edgechromium")
    return {"pywebview": importlib.metadata.version("pywebview"),
            "renderer": getattr(gui, "renderer", None), "native_window_created": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=f"{TITLE} local Windows desktop")
    parser.add_argument("--project")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--diagnose", action="store_true", help="Check engine/server without opening a window")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--owner-token", help=argparse.SUPPRESS)
    parser.add_argument("--stop-file", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    root = project_root(args.project)
    if args.serve:
        serve_owned(root, args.port, args.owner_token, args.stop_file)
        return 0
    logs = desktop_runtime_root(root) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=logs / "desktop.log", level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    manager = LocalServer(root, args.port)
    atexit.register(manager.close)
    mutex_kernel = mutex_handle = None
    try:
        if args.diagnose:
            result = {"project_root": str(root), "engine": engine_probe(), "server": manager.ensure()}
            result["shutdown"] = manager.close()
            result["verified_at_utc"] = datetime.now(timezone.utc).isoformat()
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            if sys.stdout:
                print(json.dumps(result, ensure_ascii=True, indent=2))
            return 0
        mutex_kernel, mutex_handle, already_running = desktop_mutex(root)
        if already_running:
            focus_existing()
            return 0
        connection = manager.ensure()
        import ctypes
        # Use the same shell identity as the Start menu shortcut, even under pythonw.
        shell = ctypes.windll.shell32
        shell.SetCurrentProcessExplicitAppUserModelID.argtypes = [ctypes.c_wchar_p]
        shell.SetCurrentProcessExplicitAppUserModelID("SingSingAI.Studio")
        import webview
        webview.settings["ALLOW_FILE_URLS"] = False
        webview.settings["ALLOW_DOWNLOADS"] = False
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
        webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False
        from hardware_studio.desktop_files import ProjectFiles
        project_files = ProjectFiles(connection["url"], desktop_runtime_root(root) / "sketch-files.json")
        # Persistent WebView profiles can otherwise reuse stale HTML after an update.
        ui_digest = hashlib.sha256()
        for asset in sorted((root / "web").glob("*")):
            if asset.suffix in {".html", ".js", ".css"}:
                ui_digest.update(asset.read_bytes())
        view_url = connection["url"].rstrip("/") + "/?ui=" + ui_digest.hexdigest()[:16]
        window = webview.create_window(TITLE, view_url, width=1440, height=940,
                                      min_size=(1000, 680), background_color="#ffffff",
                                      text_select=True, zoomable=True, js_api=project_files)
        project_files._window = window
        window.events.before_show += lambda: attach_navigation_guard(window, args.port)
        webview.start(gui="edgechromium", debug=False, private_mode=False, icon=str(root / "web" / "brand" / "app-icon.ico"),
                      storage_path=str(desktop_runtime_root(root) / "webview-profile"))
        return 0
    except Exception as error:
        logging.exception("Desktop startup or execution failed")
        if args.diagnose:
            if sys.stderr:
                print(str(error), file=sys.stderr)
        else:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(error), f"{TITLE} 시작 오류", 0x10)
        return 1
    finally:
        manager.close()
        if mutex_handle:
            import ctypes
            from ctypes import wintypes
            mutex_kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            mutex_kernel.CloseHandle(mutex_handle)


if __name__ == "__main__":
    raise SystemExit(main())
